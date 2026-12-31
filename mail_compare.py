"""
mail_compare.py — Gönderilen ham mesajı kutudan okunan ham mesajla karşılaştırır.

verifier.py senaryonun yazdığı beklentiye bakar; burada beklenti gönderilen
baytların kendisidir, bu yüzden her mesaja uygulanabilir (mesaj havuzu,
kullanıcının kendi .eml dosyası). İki mesaj da aynı hoşgörülü ayrıştırıcıyla
okunur: aktarım kodlaması, satır katlama, tırnak gibi standardın izin verdiği
değişiklikler fark sayılmaz.

Her alan (konu, ekler, gövde…) tek bir kontrol üretir:
  [Kesin]  fark varsa mesaj hatalıdır
  [Bilgi]  fark kaydedilir ama karar değişmez (kontrolde ``"diff": True``)

``strict=False`` bilerek bozuk gönderilen mesaj içindir: bozuk olan parçanın
değişmesi [Bilgi]'dir (sunucu düzeltebilir), sağlam parçalar yine değişmemelidir.

Exchange iletiyi saklarken parçalarına ayırıp okunurken yeniden üretir; onun
üzerinden geçen mesajda metin, HTML ve takvimin biçimi değil görünen içeriği aranır.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from email.message import Message
from email.utils import getaddresses, parsedate_to_datetime
from os.path import commonprefix
from typing import Iterable, Optional

import mime_safe
from mime_safe import boundary_of, split_message, split_multipart
from verifier import visible_text

HARD = "[Kesin] "
INFO = "[Bilgi] "
MAX_LISTED = 5                 # bir kontrolün ayrıntısında en çok bu kadar fark yazılır

HEADER_AREAS = (
    ("Konu", ("Subject",)),
    ("Gönderen", ("From", "Sender")),
    ("Alıcı başlıkları", ("To", "Cc")),
    ("Yanıt adresi", ("Reply-To",)),
    ("Tarih", ("Date",)),
    ("Konuşma başlıkları", ("Message-ID", "In-Reply-To", "References", "Thread-Topic", "Thread-Index")),
    ("Öncelik ve gizlilik", ("Importance", "X-Priority", "X-MSMail-Priority", "Priority", "Sensitivity")),
    ("Bildirim ve liste başlıkları", (
        "Disposition-Notification-To", "Return-Receipt-To", "Auto-Submitted", "Precedence", "List-Id",
        "List-Unsubscribe", "List-Unsubscribe-Post", "List-Post", "List-Help", "List-Archive")),
)
_ADDRESSES = {"from", "sender", "to", "cc", "reply-to", "disposition-notification-to", "return-receipt-to"}
_IDS = {"message-id", "in-reply-to", "references"}
# Yolda eklenmesi, silinmesi ya da değişmesi olağan başlıklar.
_TRANSPORT = re.compile(r"(?i)^(received|return-path|delivered-to|x-original-to|envelope-to|bcc|mime-version|lines|status"
                        r"|dkim-signature|domainkey-signature|authentication-results|received-spf|arc-.*|content-.*"
                        r"|x-spam.*|x-virus.*|x-ms-exchange-.*|x-forefront-.*|x-microsoft-.*)$")
_LEAF_AREAS = {"text": "Gövde metni", "html": "HTML gövde", "calendar": "Takvim verisi",
               "image": "Gömülü resimler", "attachment": "Ekler"}
_WORD = re.compile(r"=\?[^?\s]+\?[BbQq]\?")
_ID = re.compile(r"<[^<>\s@]+@[^<>\s@]+>")
_BODY_CLOSE = re.compile(r"(?:</(?:div|center|font|body|html)\s*>|\s)*\Z", re.I)
_BODY_OPEN = re.compile(r"<body[^>]*>\s*\Z", re.I)


def _check(name: str, passed: bool, detail: str, hard: bool = True) -> dict:
    """[Bilgi] kontrolü karar değiştirmez; farkı ``diff`` ile işaretler."""
    if hard:
        return {"name": HARD + name, "passed": bool(passed), "detail": detail}
    return {"name": INFO + name, "passed": True, "detail": detail, **({} if passed else {"diff": True})}


def _short(value: str, limit: int = 60) -> str:
    return repr(value if len(value) <= limit else value[:limit] + "…")


def first_diff(want: str, got: str) -> str:
    at = len(commonprefix((want, got)))
    return f"{at + 1}. karakterden sonra farklı — giden {want[at:at + 30]!r}, gelen {got[at:at + 30]!r}"


# ────────────────────────────────────────────────────────────────────
#  Başlıklar
# ────────────────────────────────────────────────────────────────────
def _values(msg: Message, name: str) -> list:
    try:
        return msg.get_all(name) or []
    except Exception:  # noqa: BLE001 — bozuk başlık: yok sayılır
        return []


def _decoded(values: list) -> list:
    return [mime_safe.unfold(mime_safe.decode_header_value(v)) for v in values]


def _pairs(values: list) -> list:
    """[(görünen ad, adres)] — tırnak ve kodlama farkından bağımsız."""
    try:
        found = getaddresses([mime_safe.unfold(v) if not isinstance(v, str) else " ".join(v.split()) for v in values])
    except Exception:  # noqa: BLE001
        return []
    return [(" ".join(mime_safe.decode_header_value(name).split()), address.lower()) for name, address in found
            if name or address]


def _names_added(sent: list, got: list) -> bool:
    """Adresler aynı; sunucu yalnızca eksik olan görünen adı tamamlamış."""
    before, after = _pairs(sent), _pairs(got)
    return bool(before) and len(before) == len(after) and all(
        want[1] == seen[1] and want[0] in ("", seen[0]) for want, seen in zip(before, after))


def _instant(values: list):
    try:
        return parsedate_to_datetime(" ".join(str(values[0]).split())).timestamp()
    except Exception:  # noqa: BLE001 — geçersiz tarih
        return None


def _same_header(name: str, sent: list, got: list) -> bool:
    if _decoded(sent) == _decoded(got):
        return True
    key = name.lower()
    if key in _ADDRESSES:
        pairs = _pairs(sent)
        return bool(pairs) and any("@" in a for _, a in pairs) and pairs == _pairs(got)
    if key == "date":
        return _instant(sent) is not None and _instant(sent) == _instant(got)
    return False


def _sound_header(name: str, values: list) -> bool:
    """Başlık standarda uygun mu? Uygunsa sunucunun onu değiştirmesi için neden yoktur."""
    if len(values) != 1 or not isinstance(values[0], str) or not values[0].isascii():
        return False
    raw, text = values[0], mime_safe.decode_header_value(values[0])
    if "\ufffd" in text or _WORD.search(text) or any(len(row) > 900 for row in raw.splitlines()) \
            or any(ord(c) < 32 for c in mime_safe.unfold(text)):
        return False
    key = name.lower()
    if key in _ADDRESSES:
        pairs = _pairs(values)
        return bool(pairs) and all("@" in address and " " not in address for _, address in pairs)
    if key == "date":
        return _instant(values) is not None
    if key in _IDS:
        return bool(raw.split()) and all(_ID.fullmatch(part) for part in raw.split())
    return True


def _header_diff(name: str, sent: list, got: list) -> str:
    if not got:
        return f"{name} silinmiş"
    if len(sent) != len(got):
        return f"{name} {len(sent)} yerine {len(got)} kez var"
    want, seen = " | ".join(_decoded(sent)), " | ".join(_decoded(got))
    if len(want) > 60 or len(seen) > 60:
        return f"{name} değişmiş: {first_diff(want, seen)}"
    return f"{name} değişmiş: giden {want!r}, gelen {seen!r}"


def _header_area(area: str, names: Iterable, sent: Message, got: Message, strict: bool) -> Optional[dict]:
    present, hard, soft = 0, [], []
    for name in names:
        want, seen = _values(sent, name), _values(got, name)
        if not want:
            if seen and name in ("To", "Date", "Message-ID", "From"):
                soft.append(f"{name} yoktu, sunucu eklemiş")
            continue
        present += 1
        if _same_header(name, want, seen):
            continue
        harmless = name.lower() in _ADDRESSES and _names_added(want, seen)
        (hard if not harmless and (strict or _sound_header(name, want)) else soft).append(_header_diff(name, want, seen))
    if hard:
        return _check(area, False, "; ".join(hard + soft))
    if soft:
        return _check(area, False, "; ".join(soft), hard=False)
    return _check(area, True, "Aynı") if present else None


def _other_headers(sent: Message, got: Message, known: set) -> Optional[dict]:
    lost, changed = [], []
    for name in dict.fromkeys(key for key in sent.keys() if key.lower() not in known and not _TRANSPORT.match(key)):
        want, seen = _values(sent, name), _values(got, name)
        if not seen:
            lost.append(name)
        elif not _same_header(name, want, seen):
            changed.append(name)
    if not lost and not changed:
        return None
    return _check("Diğer başlıklar", False, "; ".join(
        f"{verb}: {', '.join(names[:MAX_LISTED])}" + (f" ve {len(names) - MAX_LISTED} başlık daha" if len(names) > MAX_LISTED else "")
        for verb, names in (("silinen", lost), ("değişen", changed)) if names), hard=False)


# ────────────────────────────────────────────────────────────────────
#  Parçalar
# ────────────────────────────────────────────────────────────────────
@dataclass
class Leaf:
    area: str
    ctype: str
    name: str
    cid: str
    disposition: str
    data: bytes
    text: Optional[str]                    # yalnızca text/* (satır sonları \n)
    sound: bool
    nested: bool                           # iletilmiş (iç) mesajın içinde
    loose_end: bool                        # base64 değil: sondaki satır sonu içerik sayılmaz
    keys: tuple = field(default=())        # eşleştirme özetleri (içerik, metin)

    def same_data(self, other: "Leaf") -> bool:
        if self.loose_end or other.loose_end:
            return self.keys[0] == other.keys[0]
        return self.data == other.data

    @property
    def blank(self) -> bool:
        return not (self.data if self.text is None else self.text).strip()

    @property
    def label(self) -> str:
        inside = "iç mesajda " if self.nested else ""
        if self.area in ("attachment", "image"):
            return inside + (self.name or self.cid or f"adsız {self.ctype}")
        return inside + {"text": "metin", "html": "HTML", "calendar": "takvim"}[self.area]


def _disposition(part: Message) -> str:
    return mime_safe.header(part, "Content-Disposition").split(";", 1)[0].strip().lower()


def _normal(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")


def _sound_body(part: Message, data: bytes) -> bool:
    """Aktarım kodlaması ve karakter seti kurallara uygun mu?"""
    cte = mime_safe.header(part, "Content-Transfer-Encoding").lower() or "7bit"
    raw = part._payload if isinstance(part._payload, str) else ""
    if part.defects or cte not in ("7bit", "8bit", "base64", "quoted-printable"):
        return False
    if any(len(row) > 998 for row in raw.split("\n")) or "\0" in raw or re.search(r"(?<!\r)\n|\r(?!\n)", raw):
        return False
    if cte == "quoted-printable" and re.search(r"=(?![0-9A-Fa-f]{2}|[ \t]*\r?\n|\Z)", raw):
        return False
    if cte in ("7bit", "quoted-printable") and not raw.isascii():
        return False
    if mime_safe.content_type(part).startswith("text/"):
        try:
            data.decode(mime_safe.charset(part) or "us-ascii")
        except Exception:  # noqa: BLE001 — bilinmeyen ya da yanlış karakter seti
            return False
    return True


def _leaf(part: Message, nested: bool, sound: bool) -> Leaf:
    ctype, name = mime_safe.content_type(part), mime_safe.filename(part)
    cid = mime_safe.header(part, "Content-ID").strip("<>")
    disposition, loose = _disposition(part), True
    if isinstance(part._payload, list):                       # teslim raporu: başlık biçiminde satırlar
        blocks = [block for block in part._payload if isinstance(block, Message)]
        data = "\n".join([f"{k}: {mime_safe.unfold(v)}" for block in blocks for k, v in block.items()]
                         + [mime_safe.part_text(block) for block in blocks]).encode("utf-8", "replace")
    else:
        data = mime_safe.payload(part)
        sound = sound and _sound_body(part, data)
        loose = mime_safe.header(part, "Content-Transfer-Encoding").lower() != "base64"
    text = _normal(mime_safe.decode_text(data, mime_safe.charset(part))) if ctype.startswith("text/") else None
    if disposition == "attachment" or (name and not (cid and ctype.startswith("image/"))):
        area = "attachment"
    elif ctype.startswith("image/") and (cid or disposition == "inline"):
        area = "image"
    elif text is None:
        area = "attachment"
    else:
        area = {"text/html": "html", "text/calendar": "calendar"}.get(ctype, "text")
    keys = (hashlib.sha256(data.rstrip(b"\r\n")).digest(),) + (
        (hashlib.sha256(text.encode("utf-8", "surrogatepass")).digest(),) if text is not None else ())
    return Leaf(area, ctype, name, cid, disposition, data, text, sound, nested, loose, keys)


def read_parts(msg: Message) -> tuple:
    """(yapraklar, [(dosya adı, iç mesaj)], ağaç) — özyinelemesiz, çok derin yapıda da çalışır."""
    leaves, inner, tree = [], [], []
    stack = [(msg, False, not msg.defects, 0)]
    while stack and len(leaves) < mime_safe.MAX_PARTS:
        part, nested, sound, depth = stack.pop()
        ctype, children = mime_safe.content_type(part), getattr(part, "_payload", None)
        tree.append(f"{min(depth, 99)}:{ctype}")
        blocks = isinstance(children, list) and ctype.startswith("message/") and ctype != "message/rfc822"
        if not isinstance(children, list) or blocks:
            leaves.append(_leaf(part, nested, sound))
            continue
        children = [c for c in children if isinstance(c, Message)]
        if ctype == "message/rfc822":
            inner += [(mime_safe.filename(part), child) for child in children[:1]]
            nested = True
        stack.extend((c, nested, sound and not part.defects and not c.defects, depth + 1) for c in reversed(children))
    return leaves, inner, tree


def _added_only(want: str, got: str) -> bool:
    """Metin korunmuş, yalnızca başına ya da sonuna (HTML'de </body> öncesine) bir şey mi eklenmiş?

    Araya giren tek karakter ('.' → '..', satır ortasında '!') ekleme değil bozulmadır.
    """
    if len(got) - len(want) < 10:
        return False
    # Ekleme [first, last] aralığındaki bir noktadadır ("<p>" ile "</body>" aynı harfle başlar).
    last, first = len(commonprefix((want, got))), len(want) - len(commonprefix((want[::-1], got[::-1])))
    if first > last:
        return False
    if not want[:first].strip() or not want[last:].strip():
        return True
    return any(_BODY_CLOSE.match(want, at) or _BODY_OPEN.search(want, max(0, at - 500), at)
               for at in range(first, min(last, first + 200) + 1))


def _pair_up(sent: list, got: list) -> tuple:
    """Yaprakları eşleştirir: önce aynı içerik, sonra aynı ad, sonra aynı tür."""
    pairs, free = {}, dict(enumerate(got))
    ways = (lambda leaf: (leaf.keys[0], leaf.area, leaf.name, leaf.nested),
            lambda leaf: (leaf.keys[0], leaf.area, leaf.name), lambda leaf: (leaf.keys[-1], leaf.area, leaf.name),
            lambda leaf: leaf.keys[-1],
            lambda leaf: (leaf.area, leaf.name, leaf.cid) if leaf.name or leaf.cid else None,
            lambda leaf: (leaf.area, leaf.ctype, leaf.nested), lambda leaf: (leaf.area, leaf.nested))
    for way in ways:
        waiting = defaultdict(deque)
        for index, leaf in free.items():
            waiting[way(leaf)].append(index)
        for index, leaf in enumerate(sent):
            key = way(leaf)
            if index not in pairs and key is not None and waiting.get(key):
                pairs[index] = waiting[key].popleft()
                del free[pairs[index]]
    return pairs, list(free.values())


def _leaf_diff(want: Leaf, seen: Leaf) -> tuple:
    """(fark metinleri, zararsız not) — içerik, ad ve cid."""
    problems, note = [], ""
    same = want.same_data(seen)
    if not same and not (want.text is not None and want.text == seen.text):
        if want.text is not None and seen.text is not None:
            if want.area != "attachment" and _added_only(want.text, seen.text):
                note = f"{want.label}: korunmuş, sunucu {len(seen.text) - len(want.text)} karakter ek içerik eklemiş"
            else:
                problems.append(f"{want.label} değişmiş: {first_diff(want.text, seen.text)}")
        else:
            problems.append(f"{want.label}: içerik değişmiş (giden {len(want.data)} bayt, gelen {len(seen.data)} bayt)")
    elif not same and want.area == "attachment" and want.sound:
        note = f"{want.label}: yalnızca satır sonları değişmiş"
    if want.name != seen.name:
        problems.append(f"{want.label}: adı {_short(seen.name)} olmuş" if seen.name else f"{want.label}: adı kaybolmuş")
    if want.area == "image" and want.cid != seen.cid:
        problems.append(f"{want.label}: gövdedeki bağlantısı (Content-ID) değişmiş")
    return problems, note


def _rebuilt_by_exchange(sent: Message, got: Message) -> bool:
    before, after = (any(name.lower().startswith("x-ms-exchange-") for name in msg.keys()) for msg in (sent, got))
    return after and not before


def _same_content(want: Leaf, seen: Leaf) -> bool:
    """Biçimi değişse de görünen metni (takvimde kimlik, başlık ve yer) aynı mı?"""
    if want.area == "calendar":
        rows = re.findall(r"(?m)^(?:UID|METHOD|SUMMARY|LOCATION)\b[^:\n]*:(.+)$", want.text.replace("\n ", ""))
        return all(row in seen.text.replace("\n ", "") for row in rows)
    before, after = (visible_text(leaf.text) if leaf.area == "html" else " ".join(leaf.text.split()) for leaf in (want, seen))
    return before in after


def _leaf_checks(sent: list, got: list, strict: bool, cleanup_ok: bool, rebuilt: bool = False) -> list:
    pairs, extra = _pair_up(sent, got)
    hard, soft, count, notes = defaultdict(list), defaultdict(list), Counter(), []
    if cleanup_ok:
        hard = soft                                # güvenlik süzgeci içeriği temizleyebilir
    after, has_html = None, any(leaf.area == "html" for leaf in sent)
    for index, want in enumerate(sent):
        count[want.area] += 1
        bucket = hard if strict or want.sound else soft
        seen = got[pairs[index]] if index in pairs else None
        if seen is None or (seen.blank and not want.blank):
            # Parça bozuk olsa da tamamen kaybolması içerik kaybıdır; metni başka yerde duruyorsa değildir.
            after = readable_text(got) if after is None else after
            gone = not want.blank and not (want.text is not None and want.text.strip() in after)
            (hard if gone else bucket)[want.area].append(f"{want.label}: {'kayıp' if seen is None else 'boş gelmiş'}")
            continue
        problems, note = _leaf_diff(want, seen)
        if problems and rebuilt and want.area in ("text", "html", "calendar") and want.name == seen.name and (
                _same_content(want, seen) or want.area == "text" and has_html):    # düz metin HTML'den üretilir
            problems, note = [], f"{want.label}: Exchange yeniden yazmış, görünen içerik aynı"
        bucket[want.area] += problems
        if note:
            soft[want.area].append(note)
        if want.ctype != seen.ctype:
            notes.append(f"{want.label}: türü {want.ctype} yerine {seen.ctype}")
        elif want.disposition != seen.disposition:
            notes.append(f"{want.label}: yerleşimi {want.disposition or 'belirtilmemiş'} yerine {seen.disposition or 'belirtilmemiş'}")
    known = {key for leaf in sent for key in leaf.keys if leaf.data}
    for leaf in extra:
        if leaf.data and leaf.keys[0] in known:
            (hard if strict else soft)[leaf.area].append(f"{leaf.label}: fazladan bir kopyası gelmiş")
        elif leaf.data.strip():
            notes.append(f"{leaf.label}: sunucu eklemiş ({len(leaf.data)} bayt)")
    checks = []
    for area, title in _LEAF_AREAS.items():
        found = soft[area] if cleanup_ok else hard[area] + soft[area]
        if found:
            more = f"; ve {len(found) - MAX_LISTED} fark daha" if len(found) > MAX_LISTED else ""
            checks.append(_check(title, False, "; ".join(found[:MAX_LISTED]) + more, hard=bool(hard[area]) and not cleanup_ok))
        elif count[area]:
            total = sum(len(leaf.data) for leaf in sent if leaf.area == area)
            checks.append(_check(title, True, f"Aynı ({count[area]} parça, {total} bayt)"))
    if notes:
        checks.append(_check("Parça türü ve eklenenler", False, "; ".join(notes[:MAX_LISTED]), hard=False))
    return checks


def _inner_check(sent: list, got: list, strict: bool) -> Optional[dict]:
    problems = []
    for (file_a, want), (file_b, seen) in zip(sent, got):
        if file_a != file_b:
            problems.append(f"dosya adı {_short(file_a)} iken {_short(file_b)} olmuş")
        for name in ("Subject", "From", "To", "Cc", "Date", "Message-ID"):
            a, b = _values(want, name), _values(seen, name)
            if a and not _same_header(name, a, b):
                problems.append(_header_diff(name, a, b))
    if len(sent) > len(got):
        problems.append(f"{len(sent)} iç mesajdan {len(got)} tanesi var")
    if not sent:
        return None
    return _check("İletilen mesajın başlıkları", not problems, "; ".join(problems[:MAX_LISTED]) or "Aynı", hard=strict or not problems)


# ────────────────────────────────────────────────────────────────────
#  İmza ve okunurluk
# ────────────────────────────────────────────────────────────────────
def signed_parts(raw: bytes, depth: int = 0) -> list:
    """multipart/signed bölümlerinin imzalanan baytları (imza bu baytlar üzerindendir)."""
    head, _, body = split_message(raw)
    info = mime_safe.parse(head + b"\r\n\r\n")
    ctype = mime_safe.content_type(info)
    boundary = boundary_of(info) if ctype.startswith("multipart/") and depth < 20 else None
    if not boundary:
        return []
    parts = [part for _, part, _ in split_multipart(body, boundary)[1]]
    if ctype == "multipart/signed":
        return parts[:1]
    return [found for part in parts for found in signed_parts(part, depth + 1)]


def _signature_check(sent: bytes, got: bytes) -> Optional[dict]:
    want = signed_parts(sent) if b"multipart/signed" in sent.lower() else []
    if not want:
        return None
    seen = signed_parts(got)
    same = [w.replace(b"\r\n", b"\n") for w in want] == [s.replace(b"\r\n", b"\n") for s in seen]
    return _check("İmzalı bölüm", same, "Bayt düzeyinde aynı" if same else
                  "İmzalanan bölümün baytları değişmiş: imza artık geçersiz görünür" if seen else
                  "İmzalı yapı (multipart/signed) kaybolmuş")


def readable_text(leaves: list) -> str:
    return "\n".join(leaf.text for leaf in leaves if leaf.text is not None)


def _lines_check(must: Iterable, sent: list, got: list, received: bytes) -> Optional[dict]:
    """Gönderilen mesajda okunabilen zorunlu satırlar gelende de okunuyor mu?"""
    before, after = readable_text(sent), None
    wanted = [row for row in dict.fromkeys(must) if row.strip() and row in before]
    if not wanted:
        return None
    after = readable_text(got)
    lost = [row for row in wanted if row not in after]
    return _check("Okunabilir metin", not lost, f"{len(wanted)} satırın tamamı okunuyor" if not lost else
                  f"{len(wanted)} satırdan {len(lost)} tanesi okunmuyor: " + ", ".join(_short(row) for row in lost[:3]))


# ────────────────────────────────────────────────────────────────────
#  Mesaj listesi (IMAP ENVELOPE)
# ────────────────────────────────────────────────────────────────────
def compare_listing(received: bytes, envelope: Optional[list], error: str = "") -> dict:
    """İstemcinin mesaj listesinde gösterdiği konu ve gönderen, mesajın kendisiyle aynı mı?

    ``envelope``: imap_folders.parse_fetch'in ENVELOPE değeri. Bozuk başlıkta
    sunucunun yorumu farklı olabilir; yalnızca kurala uygun başlık karşılaştırılır.
    """
    title = "Liste görünümü"
    if envelope is None or error:
        return _check(title, False, f"Sunucu mesajın liste bilgisini veremedi: {error or 'yanıt yok'}")
    head = mime_safe.parse(split_message(received)[0] + b"\r\n\r\n")
    subject, sender, problems = _values(head, "Subject"), _values(head, "From"), []
    text = lambda value: value.decode("utf-8", "surrogateescape") if isinstance(value, bytes) else ""  # noqa: E731
    if _sound_header("Subject", subject):
        listed = _decoded([text(envelope[1] if len(envelope) > 1 else "")])
        if listed != _decoded(subject):
            problems.append(f"listede konu {_short(listed[0])}, mesajda {_short(_decoded(subject)[0])}")
    if _sound_header("From", sender):
        people = envelope[2] if len(envelope) > 2 and isinstance(envelope[2], list) else []
        listed = [f"{text(p[2])}@{text(p[3])}".lower() for p in people if isinstance(p, list) and len(p) > 3]
        if listed != [address for _, address in _pairs(sender)]:
            problems.append(f"listede gönderen {', '.join(listed) or 'yok'}, mesajda {_pairs(sender)[0][1]}")
    return _check(title, not problems, "; ".join(problems) or "Listedeki konu ve gönderen mesajla aynı")


# ────────────────────────────────────────────────────────────────────
#  Giriş noktası
# ────────────────────────────────────────────────────────────────────
def compare(sent: bytes, received: bytes, strict: bool = True, keep: Iterable = (), must: Iterable = (),
            cleanup_ok: bool = False) -> list:
    """Kontrol listesi döndürür.

    ``keep``: ayrıca korunması gereken başlıklar. ``must``: gönderilende okunabiliyorsa
    gelende de okunması gereken satırlar (bozuk mesajda en az bu kadarı kalmalı).
    ``cleanup_ok``: sunucu tehlikeli eki ya da HTML'i silebilir (güvenlik mesajları).
    """
    if not received:
        return [_check("Ham mesaj", False, "Kutudan okunan mesaj boş")]
    a, b = mime_safe.parse(sent), mime_safe.parse(received)
    checks = []
    if b.unreadable_reason and not a.unreadable_reason:
        checks.append(_check("Mesaj yapısı", False, b.unreadable_reason))
    areas = HEADER_AREAS + ((("Korunması gereken başlıklar", tuple(keep)),) if keep else ())
    checks += [_header_area(area, names, a, b, strict) for area, names in areas]
    checks.append(_other_headers(a, b, {name.lower() for _, names in areas for name in names}))
    if _values(a, "Bcc"):
        shown = bool(_values(b, "Bcc"))
        checks.append(_check("Gizli alıcılar", not shown, "Bcc başlığı alıcıya kadar gelmiş: gizli alıcılar görünür" if shown
                             else "Bcc başlığı alıcıya gösterilmiyor", hard=False))
    (leaves_a, inner_a, tree_a), (leaves_b, inner_b, tree_b) = read_parts(a), read_parts(b)
    checks += _leaf_checks(leaves_a, leaves_b, strict, cleanup_ok, _rebuilt_by_exchange(a, b))
    checks.append(_inner_check(inner_a, inner_b, strict))
    if tree_a != tree_b:
        checks.append(_check("MIME yapısı", False, f"Parça düzeni değişmiş ({len(tree_a)} parça yerine {len(tree_b)})", hard=False))
    checks.append(_signature_check(sent, received))
    checks.append(_lines_check(must, leaves_a, leaves_b, received))
    return [check for check in checks if check]
