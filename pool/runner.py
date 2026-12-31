"""
pool/runner.py — Havuzu toplu gönderir, kutulardan toplu okur ve her mesajı
gönderilen baytlarla karşılaştırır.

Kutuların durumu kaydedilir → mesajlar tek SMTP bağlantısından sırayla gönderilir,
arada kutular okunur → gelen her mesaj gönderilenle karşılaştırılır → istenirse
aynı mesajlar POP3'ten de okunur → geçen mesajlar kutudan silinir.

``reports/runs/<kimlik>/pool.jsonl`` günlüğü yarıda kalan koşuyu sürdürmek içindir:
gönderilmiş mesaj yeniden gönderilmez, sonuçlar kutudan yeniden okunur. Mesajlar
koşu kimliğinden her seferinde aynı baytlarla üretilir.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import smtplib
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from email.message import Message
from email.utils import formatdate
from pathlib import Path
from typing import Callable, Iterable, Optional

import mime_safe
import run_history
from mail_compare import HARD, INFO, compare, compare_listing, readable_text, read_parts
from mail_transport import SMTPLoginDisconnected
from pool.boxes import INBOX, Arrival, Box, BoxError, PopBox
from pool.core import (CATEGORIES, LARGE, MARKER_RE, OWN_CONNECTION, RISKY, SECOND_BOX, SEVERITIES, TWIN_BOX,
                       UTF8_SMTP, Case, Ctx, PoolMessage, build)

logger = logging.getLogger(__name__)

JOURNAL = "pool.jsonl"
EXTRA_BOXES = {"second": "İkinci alıcı kutusu", "third": "Üçüncü alıcı kutusu", "twin": "Aynı kullanıcı adlı ikinci kutu"}
CACHE_LIMIT = 1 << 20                            # bundan büyük mesaj bellekte tutulmaz
CONNECT_WAITS = (2, 10, 30)                      # kurulamayan SMTP bağlantısı için bekleme (sn)


class PoolStop(Exception):
    """Koşu bu durumda ilerleyemez; kalan mesajlar sonra sürdürülebilir."""


@dataclass
class Options:
    wait_seconds: float = 120                    # mesajın kutuya gelmesi için en uzun süre
    pause_seconds: float = 0.1                   # mesajlar arası bekleme
    poll_seconds: float = 1.0                    # kutuya bakma aralığı
    settle_seconds: float = 3.0                  # sonda, ikinci kopya gelirse diye beklenen süre
    retry_waits: tuple = (5, 20, 60)             # geçici ret (4xx) sonrası yeniden denemeler
    max_refusals: int = 3                        # art arda bu kadar mesaj geçici ret alırsa dur (0: durma)
    pop3: bool = False
    risky: bool = False                          # virüs/spam deneme mesajları da gönderilsin
    keep: str = "failed"                         # kutuda kalacaklar: failed | all | none
    trial: bool = False                          # yerel deneme ortamı


@dataclass
class Copy:
    """Bir mesajın bir kutuya gelen kopyası (ham içerik saklanmaz)."""
    role: str
    folder: str
    uid: int
    junk: bool
    seconds: Optional[float]                     # teslim süresi; sürdürülen koşuda bilinmez
    digest: str
    checks: list
    bounce: str = ""                             # geri dönüş mesajıysa nedeni


@dataclass
class Item:
    case: Case
    result_id: str
    targets: dict = field(default_factory=dict)  # kutu → adres
    refuse: tuple = ()                           # reddedilmesi beklenen adresler
    sent: Optional[dict] = None
    copies: list = field(default_factory=list)
    pop3: Optional[dict] = None                  # POP3 kontrolü
    evidence: dict = field(default_factory=dict)
    result: Optional[dict] = None

    @property
    def arrived(self) -> bool:
        """Beklenen her kutuya geldi mi (ya da geri mi döndü)?"""
        return any(c.bounce for c in self.copies) or \
            set(self.targets) <= {c.role for c in self.copies}


# ────────────────────────────────────────────────────────────────────
#  Gelen mesajı tanıma
# ────────────────────────────────────────────────────────────────────
_CODE = rb"([0-9a-f]{8})[-.]([A-Za-z]{2,10}-\d{3,4})"
_TOP_MARKS = tuple(re.compile(p, re.I | re.M) for p in (
    rb"^X-MTO-Case:[ \t]*MTO-" + _CODE, rb"^Message-ID:\s*<mto\." + _CODE + rb"@", rb"^Subject:\s*\[MTO-" + _CODE + rb"\]"))
_ROBOTS = re.compile(r"mailer-daemon|postmaster|microsoftexchange|mail delivery", re.I)


def digest(raw: bytes) -> str:
    """Satır sonu türünden ve sondaki boş satırdan bağımsız özet."""
    return hashlib.sha256(raw.replace(b"\r\n", b"\n").rstrip(b"\n")).hexdigest()


def identify(raw: bytes, run: str, message_ids: dict) -> tuple:
    """(mesaj kodu, yalnızca gövdede mi bulundu). Bu koşunun mesajı değilse kod boştur.

    Sunucu X- başlıklarını silebilir ya da Message-ID'yi değiştirebilir; bu yüzden
    işaret sırayla başlıkta, kimlikte, konuda, en son gövdede aranır.
    """
    head = mime_safe.split_message(raw)[0]
    for pattern in _TOP_MARKS:
        match = pattern.search(head)
        if match and match.group(1).decode() == run:
            return match.group(2).decode().upper(), False
    message = None
    if message_ids:                              # kullanıcının kendi mesajları
        message = mime_safe.parse(head + b"\r\n\r\n")
        code = message_ids.get(mime_safe.header(message, "Message-ID"))
        if code:
            return code, False
    for source in (lambda: raw, lambda: readable_text(read_parts(mime_safe.parse(raw))[0]).encode("utf-8", "replace")):
        for match in MARKER_RE.finditer(source()):
            if match.group(1).decode() == run:
                return match.group(2).decode(), True
    return "", False


def bounce_reason(raw: bytes) -> str:
    """Geri dönüş (teslim edilemedi) mesajıysa nedeni, değilse ""."""
    message = mime_safe.parse(raw)
    report = mime_safe.content_type(message) == "multipart/report"
    if not report and not _ROBOTS.search(mime_safe.header(message, "From")):
        return ""
    for part in mime_safe.walk(message):
        if mime_safe.content_type(part) in ("message/delivery-status", "message/global-delivery-status"):
            for block in part._payload if isinstance(part._payload, list) else ():
                if isinstance(block, Message) and (block.get("Status") or block.get("Diagnostic-Code")):
                    return " ".join(filter(None, (mime_safe.header(block, "Status"),
                                                  mime_safe.header(block, "Diagnostic-Code"))))[:200]
    return mime_safe.header(message, "Subject")[:200] or "neden yazılmamış"


# ────────────────────────────────────────────────────────────────────
#  Karar
# ────────────────────────────────────────────────────────────────────
def _check(name: str, passed: bool, detail: str, hard: bool = True) -> dict:
    if hard:
        return {"name": HARD + name, "passed": bool(passed), "detail": detail}
    return {"name": INFO + name, "passed": True, "detail": detail, **({} if passed else {"diff": True})}


def _temporary(sent: dict) -> bool:
    """Sunucu mesajı şimdilik almadı: 4xx ya da hata kodu vermeden kopan bağlantı."""
    code = sent.get("code")
    return not sent.get("accepted") and not sent.get("unsupported") and not (isinstance(code, int) and code >= 500)


def _smtp_reply(sent: dict) -> str:
    return " ".join(filter(None, (str(sent.get("code") or ""), str(sent.get("response") or ""))))[:300]


def _seconds(value) -> str:
    return f"{value:.1f}".replace(".", ",") + " sn"


def _refusal_checks(item: Item, sent: dict) -> list:
    """Sunucu mesajı almadı: açık ve kalıcı hata kodu kabul edilebilir mi?"""
    code, where = sent.get("code"), f"{sent.get('stage')}: {_smtp_reply(sent)}"
    permanent = isinstance(code, int) and 500 <= code < 600
    if permanent and item.refuse and not item.targets:
        return [_check("Geçersiz alıcının reddi", True, where)]
    if permanent:
        return [_check("Teslim", item.case.rule == "serbest", f"Sunucu mesajı reddetti ({where})")]
    if isinstance(code, int):
        return [_check("Teslim", False, f"Sunucu geçici hata verdi ({where}); gönderen günlerce yeniden dener, "
                       "kullanıcı ne mesajı ne hatayı görür")]
    return [_check("Teslim", False, f"Sunucu hata kodu vermeden bağlantıyı kesti ({where})")]


def _delivery_checks(item: Item, sent: dict, wait: float) -> list:
    """Mesaj kabul edildi: doğru kutulara, birer kez ve zamanında geldi mi?"""
    checks, free = [], item.case.rule == "serbest"
    refused, bounces = sent.get("refused") or {}, [c for c in item.copies if c.bounce]
    for address in item.refuse:
        if address in refused:
            checks.append(_check("Geçersiz alıcının reddi", True, f"{address}: {refused[address]}"))
        elif bounces:
            checks.append(_check("Geçersiz alıcının reddi", False, f"{address} kabul edildi, hata sonradan e-postayla bildirildi: "
                                 f"{bounces[0].bounce}", hard=False))
        else:
            checks.append(_check("Geçersiz alıcının reddi", free, f"{address} kabul edildi ve hata bildirilmedi: "
                                 "gönderen mesajın ulaşmadığını bilmez"))
    for role, address in item.targets.items():
        name = "Teslim" if role == "to" else "Diğer alıcıya teslim"
        copies = [c for c in item.copies if c.role == role and not c.bounce]
        if address in refused:
            checks.append(_check(name, free, f"Sunucu geçerli alıcıyı reddetti: {address} — {refused[address]}"))
        elif not copies and bounces:
            checks.append(_check(name, free, f"Mesaj geri döndü: {bounces[0].bounce}"))
        elif not copies:
            checks.append(_check(name, False, f"Mesaj teslim edilemedi: sunucu kabul etti ({_smtp_reply(sent)}) ama {_seconds(wait)} "
                                 f"içinde {address} kutusuna gelmedi, hata da bildirilmedi"))
        else:
            seconds = copies[0].seconds
            late = seconds is not None and seconds > wait
            checks.append(_check(name, not late, "Kutuya ulaştı" if seconds is None else
                                 f"{_seconds(seconds)} sonra geldi" + (f" (sınır {_seconds(wait)})" if late else "")))
            if copies[0].junk:
                checks.append(_check("Gelen kutusu", False, f"Mesaj {copies[0].folder} klasörüne düştü", hard=not free))
            if len(copies) > 1:
                checks.append(_check("Tek kopya", False, f"{address} kutusuna {len(copies)} kopya geldi: "
                                     "kullanıcı mesajı birden çok kez görür"))
    stray = {c.role for c in item.copies if not c.bounce} - set(item.targets) - {"from"}
    if stray:
        checks.append(_check("Yalnızca alıcılara teslim", False, "Mesaj, alıcısı olmayan bir kutuya da geldi"))
    return checks


def decide(item: Item, options: Options) -> dict:
    """Mesajın kararı (rapordaki ``analysis`` bölümü)."""
    sent = item.sent or {}
    if not sent.get("accepted"):
        checks = _refusal_checks(item, sent)
    else:
        checks = _delivery_checks(item, sent, options.wait_seconds)
        shown = set()
        for copy in item.copies:                 # aynı farkı her kutu için yineleme
            for check in copy.checks:
                key = (check["name"], check["detail"])
                if key not in shown:
                    shown.add(key)
                    checks.append(check)
        if item.pop3:
            checks.append(item.pop3)
        if RISKY in item.case.tags and not options.trial and any(not c.junk and not c.bounce for c in item.copies):
            checks.append(_check("Virüs ve spam süzgeci", False, "Deneme dizgisi gelen kutusuna kadar geldi: "
                                 "sunucunun süzgeci yakalamadı", hard=False))
    failed = [c for c in checks if not c["passed"]]
    noted = [c for c in checks if c.get("diff")]
    title = lambda check: check["name"].split("] ", 1)[-1]  # noqa: E731
    if failed:
        summary = f"{title(failed[0])}: {failed[0]['detail']}"
    elif not sent.get("accepted"):
        summary = f"Sunucu beklendiği gibi reddetti: {_smtp_reply(sent)}"
    elif noted:
        summary = "Teslim edildi; not: " + ", ".join(dict.fromkeys(title(c) for c in noted))
    elif not any(c for c in item.copies if not c.bounce):
        summary = checks[0]["detail"] if checks else "Sunucu kabul etti"
    else:
        seconds = item.copies[0].seconds
        summary = "Teslim edildi" + (f" ({_seconds(seconds)})" if seconds is not None else "") + ", içerik aynı"
    keep = {"Teslim", "Diğer alıcıya teslim", "Geçersiz alıcının reddi", "POP3 kanalı"}
    same = [title(c) for c in checks if c["passed"] and not c.get("diff") and title(c) not in keep]
    rows = [c for c in checks if not c["passed"] or c.get("diff") or title(c) in keep]
    if same:                                     # rapor kısa kalsın: değişmeyen alanlar tek satır
        rows.append(_check("Değişmeyen alanlar", True, ", ".join(dict.fromkeys(same))))
    return {"passed": not failed, "confidence": "HIGH", "summary": summary, "checks": rows,
            "issues": [f"{title(c)}: {c['detail']}" for c in failed], "recommendations": []}


# ────────────────────────────────────────────────────────────────────
#  Günlük
# ────────────────────────────────────────────────────────────────────
class Journal:
    """Yarıda kalan koşuyu sürdürmek için satır satır yazılan kayıt."""

    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, kind: str, **data) -> None:
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"type": kind, **data}, ensure_ascii=False, default=str) + "\n")

    @staticmethod
    def load(path: Path) -> dict:
        """{"start": …, "sent": {kod: …}, "end": …|None}; yarım kalmış son satır atlanır."""
        out = {"start": None, "sent": {}, "end": None}
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return out
        for text in lines:
            try:
                row = json.loads(text)
            except ValueError:
                continue
            kind = row.pop("type", "")
            if kind == "sent":
                out["sent"][row.get("item")] = row
            elif kind == "start":
                out["start"] = out["start"] or row
                out["end"] = None                # sürdürülen koşu yeniden açıldı
            elif kind == "end":
                out["end"] = row
        return out


def pool_runs(reports_dir) -> list:
    """Günlüğü olan havuz koşuları, yeniden eskiye."""
    base = run_history.runs_dir(reports_dir)
    names = sorted((p.name for p in base.iterdir() if run_history.RUN_ID_RE.match(p.name)), reverse=True) if base.is_dir() else []
    return [name for name in names if (base / name / JOURNAL).is_file()]


# ────────────────────────────────────────────────────────────────────
#  Koşu
# ────────────────────────────────────────────────────────────────────
class PoolRun:
    """Seçilen mesajların tek bir koşusu.

    ``boxes``: {"to": Box, "second": Box, …}; "from" gönderenin kutusudur ve yalnızca
    geri dönen mesajlar için izlenir. ``update`` her değişiklikte çağrılır.
    ``about`` günlüğe yazılır (sürdürürken aynı seçim ve yol kullanılsın diye).
    """

    def __init__(self, cases: Iterable, options: Options, sender, boxes: dict, run_dir, pop: Optional[PopBox] = None,
                 update: Optional[Callable[["PoolRun"], None]] = None, evidence_mb: float = run_history.DEFAULT_EVIDENCE_MAX_MB,
                 about: Optional[dict] = None):
        self.options, self.sender, self.boxes, self.pop, self.about = options, sender, boxes, pop, about or {}
        self.run_dir, self.update, self.evidence_mb = Path(run_dir), update or (lambda run: None), evidence_mb
        self.items = {case.code: Item(case, uuid.uuid4().hex[:8]) for case in cases}
        self.key, self.date = uuid.uuid4().hex[:8], formatdate(localtime=True)
        self.journal = Journal(self.run_dir / JOURNAL)
        self.phase, self.stopped, self.interrupted = "hazırlık", "", False
        self.warnings: list = []
        self._smtp = None
        self._refusals = 0
        self._polled = 0.0
        self._resuming = False
        self._cache: dict = {}
        self._ids: dict = {}                     # kullanıcının mesajları: Message-ID → kod

    # ── Sonuçlar ─────────────────────────────────────────────────────
    @property
    def results(self) -> list:
        return [item.result for item in self.items.values() if item.result]

    @property
    def progress(self) -> dict:
        return run_history.progress(self.results, len(self.items), phase=self.phase,
                                    sent=sum(item.sent is not None for item in self.items.values()))

    def warn(self, text: str) -> None:
        if text and text not in self.warnings:
            self.warnings.append(text)
            logger.warning(text)

    # ── Akış ─────────────────────────────────────────────────────────
    def run(self, resume: Optional[dict] = None) -> None:
        """Koşuyu baştan sona yürütür. ``resume``: Journal.load çıktısı."""
        try:
            self.update(self)
            self._open(resume)
            self._send_all()
            self._await()
            self._read_pop3()
            self._clean()
            self.phase = "bitti"
            self.journal.write("end")
        except (PoolStop, BoxError) as e:
            self.stopped = str(e)
            logger.error(f"⛔ {e}")
        except KeyboardInterrupt:
            self.interrupted = True
            logger.warning("⏹ Havuz koşusu durduruldu.")
        finally:
            self._drop_smtp()
            for box in self.boxes.values():
                box.close()
            self.update(self)

    def _open(self, resume: Optional[dict]) -> None:
        start, same = (resume or {}).get("start") or {}, True
        accounts = {"sender": self.sender.from_address, **{role: box.address for role, box in self.boxes.items()}}
        if start:
            if start.get("accounts", accounts) != accounts:
                raise PoolStop("Hesaplar bu koşudan sonra değişmiş; koşu sürdürülemez. Yeni bir koşu başlatın.")
            self.key, self.date, self._resuming = start["key"], start["date"], True
        for role, box in list(self.boxes.items()):
            try:
                same = box.open((start.get("marks") or {}).get(role)) and same
            except BoxError as e:
                if role != "from":
                    raise
                self.warn(f"Gönderenin kutusu izlenemiyor, geri dönen mesajlar görülmeyecek: {e}")
                del self.boxes[role]
        if self.pop:
            try:
                self.pop.open(start.get("pop3") if start and same else None)
            except BoxError as e:
                self.warn(f"{e} — POP3 denetimi yapılmayacak.")
                self.pop = None
        for item in self.items.values():
            reason = self._skip_reason(item.case)
            if reason:
                self._skip(item, reason)
        if start:
            for code, row in (resume or {}).get("sent", {}).items():
                # Şimdilik alınmayanlar ve (kutu değiştiyse) artık bulunamayacak olanlar yeniden gönderilir.
                if code in self.items and not _temporary(row) and (same or not row.get("accepted")):
                    self._describe(self.items[code])
                    self.items[code].sent = row
            if not same:
                self.warn("Posta kutusu yarıda kalan koşudan sonra değişmiş; sonuçlanmamış mesajlar yeniden gönderilecek.")
        self.journal.write("start", **self.about, key=self.key, date=self.date, codes=list(self.items),
                           trial=self.options.trial, risky=self.options.risky, accounts=accounts, marks={role: box.marks for role, box in self.boxes.items()},
                           pop3=sorted(self.pop.before) if self.pop else None)
        if start and same:
            self.phase = "kutu okunuyor"
            self._watch(force=True)
        self._resuming = False
        for item in self.items.values():
            if item.sent and not item.sent.get("accepted"):
                self._judge(item)

    def _skip_reason(self, case: Case) -> str:
        if RISKY in case.tags and not (self.options.risky or self.options.trial):
            return "Virüs/spam deneme mesajı: gerçek sunucuya yalnızca siz açarsanız gönderilir (--pool-risky)."
        wanted = ("second",) if SECOND_BOX in case.tags else ("twin",) if TWIN_BOX in case.tags else ()
        if wanted:
            try:
                wanted = [r for r in self.message(case).recipients if r in EXTRA_BOXES]
            except OSError:
                pass
        missing = [EXTRA_BOXES[r] for r in wanted if r not in self.boxes]
        return f"{' ve '.join(missing)} tanımlı değil (config.yaml → pool)." if missing else ""

    # ── Mesaj ────────────────────────────────────────────────────────
    def message(self, case: Case) -> PoolMessage:
        """Mesajın bu koşudaki hâli (her çağrıda aynı baytlar)."""
        if case.code in self._cache:
            return self._cache[case.code]
        built = build(case, self._context(case))
        if len(built.raw) < CACHE_LIMIT:
            self._cache[case.code] = built
        return built

    def _context(self, case: Case) -> Ctx:
        others = {role: self.boxes[role].address for role in ("second", "third", "twin") if role in self.boxes}
        return Ctx(case, self.key, self.sender.from_address, self.boxes["to"].address, date=self.date, **others)

    def _describe(self, item: Item) -> PoolMessage:
        """Mesajı kurar; hangi kutularda bekleneceğini belirler."""
        message = self.message(item.case)
        item.refuse = tuple(message.expect.get("refuse", ()))
        item.targets = {}
        for recipient in message.recipients:
            address = self.boxes[recipient].address if recipient in self.boxes else recipient
            role = next((r for r, box in self.boxes.items() if r != "from" and _same_box(box.address, address)), "")
            if role and address not in item.refuse:
                item.targets.setdefault(role, address)
        if item.case.category == "kendi":
            own = mime_safe.header(self._head(item.case), "Message-ID")
            if own:
                self._ids[own] = item.case.code
        return message

    def _head(self, case: Case) -> Message:
        """Mesajın yalnızca başlıkları."""
        return mime_safe.parse(mime_safe.split_message(self.message(case).raw)[0] + b"\r\n\r\n")

    # ── Gönderme ─────────────────────────────────────────────────────
    def _send_all(self) -> None:
        self.phase = "gönderiliyor"
        waiting = [item for item in self.items.values() if item.sent is None and not item.result]
        for item in sorted(waiting, key=lambda i: LARGE in i.case.tags):         # büyük mesajlar en sona
            try:
                message = self._describe(item)
            except OSError as e:                 # kullanıcının dosyası silinmiş ya da okunamıyor
                self._skip(item, f"Dosya okunamadı: {e}")
                continue
            item.sent = self._send(item, message)
            self.journal.write("sent", item=item.case.code, **item.sent)
            if item.sent.get("unsupported"):
                self._skip(item, f"Sunucu Türkçe karakterli adresleri (SMTPUTF8) desteklemiyor: {_smtp_reply(item.sent)}")
            elif not item.sent["accepted"]:
                self._judge(item)
            self._watch()
            if self.options.pause_seconds:
                time.sleep(self.options.pause_seconds)

    def _send(self, item: Item, message: PoolMessage) -> dict:
        alone = OWN_CONNECTION in item.case.tags
        recipients = [self.boxes[r].address if r in self.boxes else r for r in message.recipients]
        outcome, waits = {}, iter(self.options.retry_waits)
        if alone:
            self._drop_smtp()
        while True:
            fresh = self._smtp is None
            outcome = self.sender.send_raw(message.raw, recipients, message.mail_from, smtp=self._connected(),
                                           smtputf8=UTF8_SMTP in item.case.tags)
            if outcome.get("connection_lost") or alone:
                self._drop_smtp()
            if not _temporary(outcome):
                break
            if outcome.get("connection_lost") and not fresh:
                continue                         # eski bağlantı kapanmıştı: yeni bağlantıyla dene
            if self._refusals >= max(1, self.options.max_refusals):
                break                            # sunucu genel olarak kabul etmiyor: her mesajda bekleme
            wait = next(waits, None)
            if wait is None or (outcome.get("code") is None and wait != self.options.retry_waits[0]):
                break                            # kodsuz kopma yalnızca bir kez yinelenir
            logger.info(f"⏳ {item.case.code}: sunucu şimdilik kabul etmedi ({_smtp_reply(outcome)}); {wait:g} sn sonra yeniden denenecek.")
            self._sleep(wait)
        self._refusals = self._refusals + 1 if _temporary(outcome) else 0
        if self.options.max_refusals and self._refusals >= self.options.max_refusals:
            raise PoolStop(f"Sunucu art arda {self._refusals} mesajı kabul etmedi ({_smtp_reply(outcome)}). "
                           "Sunucuyu zorlamamak için koşu durduruldu.")
        return {**outcome, "sha": digest(message.raw)}

    def _connected(self):
        """Açık SMTP bağlantısı; yoksa kurar."""
        if self._smtp is not None:
            return self._smtp
        for wait in (*(() if self.options.trial else CONNECT_WAITS), None):
            try:
                self._smtp = self.sender._connect()
                return self._smtp
            except (OSError, smtplib.SMTPException) as e:
                code = getattr(e, "smtp_code", 0)
                refused = isinstance(e, SMTPLoginDisconnected) or (
                    isinstance(e, smtplib.SMTPAuthenticationError) and not 400 <= (code or 0) < 500)
                reason = " ".join(str(e).split())[:200] or type(e).__name__
                if refused:                      # yinelenen giriş denemesi hesabı kilitler
                    raise PoolStop(f"SMTP girişi reddedildi ({self.sender.host}): {reason}") from e
                if wait is None:
                    raise PoolStop(f"SMTP sunucusuna bağlanılamıyor ({self.sender.host}): {reason}") from e
                logger.warning(f"SMTP bağlantısı kurulamadı ({reason}); {wait:g} sn sonra yeniden denenecek.")
                self._sleep(wait)

    def _drop_smtp(self) -> None:
        smtp, self._smtp = self._smtp, None
        if smtp is not None:
            try:
                smtp.quit()
            except Exception:  # noqa: BLE001 — bağlantı zaten kopmuş olabilir
                pass

    def _sleep(self, seconds: float) -> None:
        """Beklerken gelen mesajları okumayı sürdürür."""
        until = time.time() + seconds
        while time.time() < until:
            time.sleep(min(self.options.poll_seconds, max(0.0, until - time.time())))
            self._watch()

    # ── Okuma ────────────────────────────────────────────────────────
    def _waiting(self) -> list:
        return [item for item in self.items.values()
                if item.sent and item.sent.get("accepted") and item.targets and not item.arrived]

    def _watch(self, force: bool = False) -> None:
        """Kutulara yeni gelenleri okur (en sık ``poll_seconds`` aralıkla)."""
        if not force and time.time() - self._polled < self.options.poll_seconds:
            return
        roles = {role for item in self._waiting() for role in item.targets}
        for role, box in self.boxes.items():
            if force or role in roles:
                for arrival in box.poll():
                    self._receive(arrival)
        self._polled = now = time.time()
        for item in self._waiting():             # süresi dolan: geç gelirse karar güncellenir
            if not item.result and now > item.sent["sent_at"] + self.options.wait_seconds:
                self._judge(item)
        self.update(self)

    def _receive(self, arrival: Arrival) -> None:
        if arrival.raw is None:
            self._receive_unreadable(arrival)
            return
        code, inside = identify(arrival.raw, self.key, self._ids)
        item = self.items.get(code)
        if item is None:
            return                               # koşudan bağımsız bir mesaj
        bounce = bounce_reason(arrival.raw) if inside else ""
        if arrival.role == "from" and not bounce:
            return                               # gönderenin kutusunda yalnızca geri dönenler aranır
        if item.sent is None:                    # günlüğe yazılamadan kesilmiş gönderim
            item.sent = {"accepted": True, "code": 250, "response": "", "sent_at": arrival.at}
        message = self._describe(item)
        if item.sent.get("sha", digest(message.raw)) != digest(message.raw):
            raise PoolStop("Havuzun mesajları bu koşudan sonra değişmiş; koşu sürdürülemez. Yeni bir koşu başlatın.")
        checks = [] if bounce else self._compare(item.case, message, arrival)
        self._add_copy(item, arrival, digest(arrival.raw), checks, bounce)
        twice = any(c.role == arrival.role for c in item.copies[:-1])
        if any(not c["passed"] for c in checks) or bounce or arrival.junk or twice or arrival.role not in item.targets:
            self._keep_evidence(item, message, {"to": "imap", "from": "geridonus"}.get(arrival.role, arrival.role), arrival.raw)
        if item.arrived:
            self._judge(item)

    def _receive_unreadable(self, arrival: Arrival) -> None:
        """Listede görünen ama açılamayan mesaj: hangisi olduğu liste bilgisinden bulunur."""
        listed = [value if isinstance(value, bytes) else b"" for value in arrival.listed or []]
        head = b"".join(name + listed[at] + b"\r\n" for at, name in ((9, b"Message-ID: "), (1, b"Subject: ")) if len(listed) > at)
        item = self.items.get(identify(head + b"\r\n", self.key, self._ids)[0])
        if item is None or item.sent is None or arrival.role == "from":
            self.warn(f"{self.boxes[arrival.role].address}: UID {arrival.uid} listede görünüyor ama okunamıyor ({arrival.error}).")
            return
        self._describe(item)
        self._add_copy(item, arrival, "", [_check(
            "Mesaj açılabiliyor", False, f"Mesaj kutuda listeleniyor ama sunucu içeriğini vermiyor ({arrival.error})")])
        if item.arrived:
            self._judge(item)

    def _add_copy(self, item: Item, arrival: Arrival, key: str, checks: list, bounce: str = "") -> None:
        seconds = None if self._resuming else round(max(0.0, arrival.at - item.sent["sent_at"]), 1)
        item.copies.append(Copy(arrival.role, arrival.folder, arrival.uid, arrival.junk, seconds, key, checks, bounce))

    def _compare(self, case: Case, message: PoolMessage, arrival: Arrival) -> list:
        lines = [] if RISKY in case.tags or case.category == "kendi" else \
            [row for row in self._context(case).body().splitlines()[2:] if row]
        if message.expect.get("text"):
            lines.append(message.expect["text"])
        checks = compare(message.raw, arrival.raw, case.rule == "ayni", message.expect.get("keep", ()), lines,
                         cleanup_ok=case.category == "guvenlik" and case.rule == "serbest")
        return checks + [compare_listing(arrival.raw, arrival.listed, arrival.list_error)]

    def _await(self) -> None:
        """Yoldaki mesajları, sonra olası ikinci kopyaları bekler."""
        self.phase = "bekleniyor"
        self._watch(force=True)
        while True:
            waiting = self._waiting()
            until = max((item.sent["sent_at"] for item in waiting), default=0) + self.options.wait_seconds
            if not waiting or time.time() > until:
                break
            time.sleep(min(self.options.poll_seconds, max(0.05, until - time.time())))
            self._watch(force=True)
        if self.options.settle_seconds:
            time.sleep(self.options.settle_seconds)
            self._watch(force=True)
        for item in self.items.values():
            if item.sent and not item.result:
                self._judge(item)

    def _read_pop3(self) -> None:
        wanted = {item.case.code: item for item in self.items.values()
                  if any(c.role == "to" and c.folder == INBOX and not c.bounce for c in item.copies)}
        if not self.pop or not wanted:
            return
        self.phase = "POP3 okunuyor"
        self.update(self)
        try:
            for raw, error in self.pop.read_new():
                if raw is None:
                    self.warn(f"POP3: bir mesaj okunamadı ({error}).")
                    continue
                item = wanted.get(identify(raw, self.key, self._ids)[0])
                if item is None or item.pop3:
                    continue
                same = digest(raw) in {c.digest for c in item.copies}
                failed = [] if same else [c for c in compare(self.message(item.case).raw, raw, item.case.rule == "ayni",
                                                             cleanup_ok=item.case.rule == "serbest") if not c["passed"]]
                item.pop3 = _check("POP3 kanalı", not failed, "POP3'ten okunan mesaj IMAP'tekiyle aynı" if not failed else
                                   "POP3'ten okunan mesaj farklı: " + "; ".join(c["detail"] for c in failed[:3]))
                if failed:
                    self._keep_evidence(item, self.message(item.case), "pop3", raw)
        except BoxError as e:
            self.warn(f"{e} — POP3 denetimi yarıda kaldı.")
            return
        for item in wanted.values():
            item.pop3 = item.pop3 or _check("POP3 kanalı", False, "Mesaj IMAP'te var ama POP3 listesinde yok: Outlook (POP3) kullanan bu mesajı görmez")
            self._judge(item)

    # ── Karar ve kayıt ───────────────────────────────────────────────
    def _keep_evidence(self, item: Item, message: PoolMessage, channel: str, raw: bytes) -> None:
        # Virüs/spam deneme dizgisi diske yazılmaz: bilgisayarın virüs programı alarm verirdi.
        if self.evidence_mb > 0 and RISKY not in item.case.tags:
            item.evidence.update(run_history.save_evidence(
                self.run_dir, item.result_id, {"sent": message.raw, channel: raw}, self.evidence_mb))

    def _base(self, item: Item) -> dict:
        case = item.case
        return {"combination": f"Mesaj havuzu · {CATEGORIES[case.category][1]}", "scenario_type": f"{case.code} {case.title}",
                "scenario_key": case.code, "result_id": item.result_id, "test_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "category": case.category, "severity": SEVERITIES[case.severity], "rule": case.rule, "expected": case.expected,
                "tags": list(case.tags)}

    def _skip(self, item: Item, reason: str) -> None:
        item.result = {**self._base(item), "skipped": True, "received": False, "analysis": {
            "passed": None, "confidence": "N/A", "summary": reason, "checks": [], "issues": [], "recommendations": []}}

    def _judge(self, item: Item) -> None:
        analysis, sent = decide(item, self.options), item.sent
        delivered = [c for c in item.copies if not c.bounce]
        if not analysis["passed"] and not item.evidence:
            self._keep_evidence(item, self.message(item.case), "imap", b"")
        stays = self.options.keep == "all" or (self.options.keep == "failed" and not analysis["passed"])
        before = item.result
        item.result = {
            **self._base(item), "received": bool(delivered), "analysis": analysis,
            "delivery_seconds": delivered[0].seconds if delivered else None,
            "subject": mime_safe.header(self._head(item.case), "Subject")[:300], "search": f"MTO-{self.key}-{item.case.code}",
            "receiver_server": self.about.get("route", "").rpartition(":")[2],
            "send_meta": {"smtp": _smtp_reply(sent), "sent_at": datetime.fromtimestamp(sent["sent_at"]).strftime("%Y-%m-%d %H:%M:%S"),
                          "to": list(item.targets.values())},
            # Kutuda kalmayan mesaja istemcide bakılamaz.
            "manual_steps": [item.case.look] if item.case.look else [],
            "manual_scope": "" if stays and delivered and item.case.look else "none",
            **({"evidence": item.evidence} if item.evidence else {})}
        if before:
            item.result["test_time"] = before["test_time"]
        if not analysis["passed"] and not (before and before["analysis"]["passed"] is False):
            logger.error(f"❌ {item.case.code} {item.case.title} — {analysis['summary']}")
        if item.arrived:
            self._cache.pop(item.case.code, None)

    # ── Temizlik ─────────────────────────────────────────────────────
    def _clean(self) -> None:
        """Test mesajlarını kutulardan siler; kalanlar istemcide incelenebilir."""
        if self.options.keep == "all":
            return
        self.phase = "temizlik"
        self.update(self)
        doomed: dict = {}
        for item in self.items.values():
            if self.options.keep == "none" or (item.result and item.result["analysis"]["passed"]):
                for copy in item.copies:
                    doomed.setdefault(copy.role, {}).setdefault(copy.folder, []).append(copy.uid)
        count = sum(len(uids) for folders in doomed.values() for uids in folders.values())
        for role, folders in doomed.items():
            try:
                self.warn(self.boxes[role].delete(folders))
            except BoxError as e:
                self.warn(f"Test mesajları silinemedi: {e}")
                return
        left = sum(len(item.copies) for item in self.items.values()) - count
        logger.info(f"🧹 {count} test mesajı kutudan silindi" + (f"; başarısız {left} mesaj incelemeniz için bırakıldı." if left else "."))


def _same_box(box: str, address: str) -> bool:
    """ad+etiket@ ve büyük harf farkı aynı kutudur."""
    plain = lambda value: re.sub(r"\+[^@]*@", "@", value.strip().casefold())  # noqa: E731
    return plain(box) == plain(address)
