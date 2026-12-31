"""
sandbox_faults.py — Deneme ortamının açılıp kapatılabilen hataları.

Her hata gerçek posta sunucularında görülen bir davranışı taklit eder. İçerik
hataları mesajı ``email`` paketiyle yeniden yazmaz: yalnızca ilgili parçanın
baytları değişir, geri kalanı olduğu gibi kalır. Böylece araç bir fark
bildirdiğinde bunun kaynağı kesinlikle açılan hatadır.

``zararsiz`` grubundakiler standartların izin verdiği dönüşümlerdir (ör. içerik
aynı kalırken aktarım kodlamasının değişmesi); araç bunları HATA saymamalıdır.
"""
from __future__ import annotations

import base64
import quopri
import re
import threading
from dataclasses import dataclass
from email.message import Message
from typing import Callable, Optional

import mime_safe

MAX_DEPTH = 40          # bundan derin iç içe parçalar düzenlenmez
DROP = object()         # edit_parts işlevinden dönerse parça kaldırılır


# ────────────────────────────────────────────────────────────────────
#  Bayt düzeyinde MIME düzenleme
# ────────────────────────────────────────────────────────────────────
_HEAD_END = re.compile(rb"\r?\n\r?\n")


def split_message(raw: bytes) -> tuple:
    """(başlıklar, ayraç, gövde). Ayraç, boş satırı ve öncesindeki satır sonunu içerir."""
    for newline in (b"\r\n", b"\n"):
        if raw.startswith(newline):
            return b"", newline, raw[len(newline):]
    match = _HEAD_END.search(raw)
    if not match:
        return raw, b"", b""
    return raw[:match.start()], match.group(0), raw[match.end():]


@dataclass
class Part:
    head: bytes
    sep: bytes
    body: bytes
    info: Message                    # yalnızca başlıkları ayrıştırılmış

    @property
    def ctype(self) -> str:
        return mime_safe.content_type(self.info)

    @property
    def is_attachment(self) -> bool:
        disposition = mime_safe.header(self.info, "Content-Disposition")
        return disposition.split(";", 1)[0].strip().lower() == "attachment"

    @property
    def is_inline_image(self) -> bool:
        return bool(self.info.get("Content-ID")) and self.ctype.startswith("image/")

    @property
    def content(self) -> bytes:
        """Aktarım kodlaması çözülmüş içerik."""
        return mime_safe.payload(mime_safe.parse(self.head + b"\r\n\r\n" + self.body))

    @property
    def text(self) -> str:
        return mime_safe.decode_text(self.content, mime_safe.charset(self.info))

    def with_content(self, data: bytes, cte: str = "base64", content_type: str = "",
                     width: int = 76) -> bytes:
        """Aynı başlıklarla, içeriği değiştirilmiş parça."""
        head = set_header(self.head, "Content-Transfer-Encoding", cte)
        if content_type:
            head = set_header(head, "Content-Type", content_type)
        if cte == "base64":
            encoded = base64.b64encode(data)
            body = b"\r\n".join(encoded[i:i + width] for i in range(0, len(encoded), width))
        else:
            body = quopri.encodestring(data.replace(b"\r\n", b"\n")).replace(b"\n", b"\r\n")
        return head + (self.sep or b"\r\n\r\n") + body


def _header_re(name: str):
    return re.compile(rb"(?im)^" + re.escape(name.encode("ascii"))
                      + rb"[ \t]*:.*(?:\n[ \t].*)*(?:\n|\Z)")


def set_header(head: bytes, name: str, value: Optional[str]) -> bytes:
    """Başlığı (katlanmış satırlarıyla) değiştirir; ``None`` siler, yoksa ekler."""
    pattern = _header_re(name)
    found = pattern.search(head)
    if value is None:
        return pattern.sub(b"", head).rstrip(b"\r\n") if found else head
    line = f"{name}: {value}".encode("utf-8")
    if not found:
        return head + (b"\r\n" if head else b"") + line
    tail = head[found.end():]
    return head[:found.start()] + line + ((b"\r\n" + tail) if tail else b"")


def boundary_of(info: Message) -> Optional[bytes]:
    try:
        boundary = info.get_boundary()
    except Exception:  # noqa: BLE001 — bozuk parametre: bölünemez sayılır
        return None
    return boundary.encode("utf-8", "surrogateescape") if boundary else None


def split_multipart(body: bytes, boundary: bytes) -> tuple:
    """(önsöz, [(ayraç satırı, parça, satır sonu), …], kalan)."""
    marks = list(re.finditer(rb"(?:(?<=\n)|\A)--" + re.escape(boundary)
                             + rb"(--)?[ \t]*(?:\r?\n|\Z)", body))
    if not marks:
        return body, [], b""
    parts = []
    for i, mark in enumerate(marks):
        if mark.group(1):                                  # kapanış ayracı
            return body[:marks[0].start()], parts, body[mark.start():]
        end = marks[i + 1].start() if i + 1 < len(marks) else len(body)
        segment, newline = body[mark.end():end], b""
        if i + 1 < len(marks):
            newline = b"\r\n" if segment.endswith(b"\r\n") else b"\n" if segment.endswith(b"\n") else b""
        parts.append((mark.group(0), segment[:len(segment) - len(newline)], newline))
    return body[:marks[0].start()], parts, b""


def edit_parts(raw: bytes, edit: Callable[[Part], object], depth: int = 0):
    """Yaprak parçaları ``edit`` ile değiştirir: None → aynı kalır, bytes → yenisi,
    DROP → kaldırılır. Dokunulmayan parçalar bayt bayt korunur."""
    head, sep, body = split_message(raw)
    info = mime_safe.parse(head + b"\r\n\r\n")
    if mime_safe.content_type(info).startswith("multipart/") and depth < MAX_DEPTH:
        boundary = boundary_of(info)
        if boundary:
            preamble, parts, rest = split_multipart(body, boundary)
            out = [head, sep, preamble]
            for mark, part, newline in parts:
                edited = edit_parts(part, edit, depth + 1)
                if edited is not DROP:
                    out += [mark, edited, newline]
            return b"".join(out + [rest])
    result = edit(Part(head, sep, body, info))
    return raw if result is None else result


def _edit(raw: bytes, edit: Callable[[Part], object]) -> bytes:
    result = edit_parts(raw, edit)
    if result is not DROP:
        return result
    # Mesajın tamamı tek parçaydı ve kaldırıldı: boş düz metin gövde kalır.
    head = split_message(raw)[0]
    for name in ("Content-Type", "Content-Transfer-Encoding", "Content-Disposition"):
        head = set_header(head, name, None)
    return head + b"\r\n\r\n"


# ────────────────────────────────────────────────────────────────────
#  İçerik hataları
# ────────────────────────────────────────────────────────────────────
def _strip_attachments(raw: bytes, _p: dict) -> bytes:
    return _edit(raw, lambda part: DROP if part.is_attachment else None)


def _corrupt_attachments(raw: bytes, _p: dict) -> bytes:
    def edit(part: Part):
        data = bytearray(part.content)
        if not part.is_attachment or not data:
            return None
        middle = len(data) // 2
        for i in range(middle, min(middle + 16, len(data))):
            data[i] ^= 0x5A
        return part.with_content(bytes(data))
    return _edit(raw, edit)


def _rename_attachments(raw: bytes, _p: dict) -> bytes:
    def edit(part: Part):
        name = mime_safe.filename(part.info)
        if not part.is_attachment or name.isascii():
            return None
        plain = "".join(c if c.isascii() else "_" for c in name).replace('"', "_")
        head = set_header(part.head, "Content-Disposition", f'attachment; filename="{plain}"')
        head = set_header(head, "Content-Type", f'{part.ctype}; name="{plain}"')
        return head + part.sep + part.body
    return _edit(raw, edit)


def _drop_inline_images(raw: bytes, _p: dict) -> bytes:
    return _edit(raw, lambda part: DROP if part.is_inline_image else None)


def _mojibake(raw: bytes, _p: dict) -> bytes:
    """UTF-8 baytlarını Windows-1254 sanıp yeniden kodlayan sunucu: ğ → ÄŸ."""
    def edit(part: Part):
        text = part.text
        if not part.ctype.startswith("text/") or part.is_attachment or text.isascii():
            return None
        broken = text.encode("utf-8").decode("cp1254", "replace")
        return part.with_content(broken.encode("utf-8"), content_type=f"{part.ctype}; charset=utf-8")
    return _edit(raw, edit)


def _encoded_word(text: str) -> str:
    return "=?utf-8?B?" + base64.b64encode(text.encode("utf-8")).decode("ascii") + "?="


def _double_encode_subject(raw: bytes, _p: dict) -> bytes:
    head, sep, body = split_message(raw)
    subject = mime_safe.header(mime_safe.parse(head + b"\r\n\r\n"), "Subject")
    if not subject:
        return raw
    # Dış katman çözülünce ekranda "=?utf-8?B?…?=" görünür.
    chunks = [subject[i:i + 12] for i in range(0, len(subject), 12)]
    outer = "\r\n ".join(_encoded_word(_encoded_word(chunk)) for chunk in chunks)
    return set_header(head, "Subject", outer) + sep + body


def _truncate(raw: bytes, _p: dict) -> bytes:
    head, sep, body = split_message(raw)
    return head + sep + body[:len(body) // 2]


def _drop_html(raw: bytes, _p: dict) -> bytes:
    def edit(part: Part):
        if part.ctype != "text/html" or part.is_attachment:
            return None
        text = re.sub(r"<[^>]*>", " ", re.sub(r"(?is)<(style|script).*?</\1>", " ", part.text))
        return part.with_content(" ".join(text.split()).encode("utf-8"),
                                 content_type="text/plain; charset=utf-8")
    return _edit(raw, edit)


_CUSTOM_HEADERS = ("Reply-To", "In-Reply-To", "References", "Importance", "X-Priority",
                   "Priority", "Sensitivity", "Disposition-Notification-To", "List-Unsubscribe",
                   "List-Id", "Keywords", "Comments", "Organization", "Thread-Topic")


def _drop_headers(raw: bytes, _p: dict) -> bytes:
    head, sep, body = split_message(raw)
    custom = re.findall(rb"(?im)^(X-[A-Za-z0-9-]+)[ \t]*:", head)
    for name in _CUSTOM_HEADERS + tuple(n.decode("ascii") for n in custom):
        head = set_header(head, name, None)
    return head + sep + body


FOOTER = "Bu e-posta deneme sunucusu tarafından taranmıştır. Yasal uyarı."


def _add_footer(raw: bytes, _p: dict) -> bytes:
    def edit(part: Part):
        if part.is_attachment or part.ctype not in ("text/plain", "text/html"):
            return None
        text = part.text
        if part.ctype == "text/html":
            note = f"<p>{FOOTER}</p>"
            where = text.lower().rfind("</body")
            text = text[:where] + note + text[where:] if where >= 0 else text + note
        else:
            text = text.rstrip("\r\n") + "\r\n\r\n-- \r\n" + FOOTER + "\r\n"
        return part.with_content(text.encode("utf-8"), content_type=f"{part.ctype}; charset=utf-8")
    return _edit(raw, edit)


def _keep_dots(raw: bytes, _p: dict) -> bytes:
    """Alıcı sunucu nokta kaçışını geri almaz: '.' ile başlayan satır '..' olur."""
    head, sep, body = split_message(raw)
    return head + sep + re.sub(rb"(\A|\r\n)\.", rb"\1..", body)


def _break_long_lines(raw: bytes, _p: dict) -> bytes:
    """998 karakteri aşan satırları '!' + satır sonu + boşluk ile böler (sendmail davranışı)."""
    limit, out = 990, []
    for line in raw.split(b"\r\n"):
        while len(line) > 998:
            out.append(line[:limit] + b"!")
            line = b" " + line[limit:]
        out.append(line)
    return b"\r\n".join(out)


def _strip_high_bit(raw: bytes, _p: dict) -> bytes:
    """8BITMIME bilmeyen eski aktarıcı: her baytın üst biti silinir."""
    return raw.translate(bytes(b & 0x7F for b in range(256)))


def _rewrite_message_id(raw: bytes, _p: dict) -> bytes:
    head, sep, body = split_message(raw)
    old = mime_safe.header(mime_safe.parse(head + b"\r\n\r\n"), "Message-ID").strip("<>")
    return set_header(head, "Message-ID", f"<yeni.{abs(hash(old)) % 10**10}@deneme.test>") + sep + body


# ── Zararsız dönüşümler ─────────────────────────────────────────────
def _reencode(raw: bytes, _p: dict) -> bytes:
    """Aynı içerik, farklı aktarım kodlaması (base64 ↔ quoted-printable) ve satır boyu."""
    def edit(part: Part):
        if part.ctype.startswith(("message/", "multipart/")):
            return None
        cte = mime_safe.header(part.info, "Content-Transfer-Encoding").lower()
        # Ekler hep base64 kalır: QP metin sayar ve ekin satır sonlarını değiştirirdi.
        if part.ctype.startswith("text/") and cte == "base64" and not part.is_attachment:
            return part.with_content(part.content, "quoted-printable")
        return part.with_content(part.content, "base64", width=60)
    # İmzalı/şifreli mesaj yeniden kodlanamaz: imza bozulurdu.
    if re.search(rb"(?i)multipart/(signed|encrypted)|pkcs7-mime", split_message(raw)[0]):
        return raw
    return _edit(raw, edit)


def _add_trace(raw: bytes, _p: dict) -> bytes:
    return (b"X-Deneme-Tarama: temiz\r\nX-Spam-Score: 0.1\r\n"
            b"Received: from ara.deneme.test by son.deneme.test; "
            b"Thu, 1 Jan 2026 00:00:00 +0300\r\n") + raw


# ────────────────────────────────────────────────────────────────────
#  Katalog
# ────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Fault:
    key: str
    label: str
    group: str
    description: str                       # sunucu ne yapar
    expected: str                          # araç ne demeli
    transform: Optional[Callable[[bytes, dict], bytes]] = None
    param: Optional[tuple] = None          # (etiket, varsayılan, en az, en çok)

    def as_dict(self) -> dict:
        out = {"key": self.key, "label": self.label, "group": self.group,
               "description": self.description, "expected": self.expected, "param": None}
        if self.param:
            label, default, low, high = self.param
            out["param"] = {"label": label, "default": default, "min": low, "max": high}
        return out


GROUPS = {
    "teslim": "Teslim",
    "baglanti": "Bağlantı ve kabul",
    "icerik": "İçerik bozulması",
    "kutu": "Posta kutusu",
    "zararsiz": "Zararsız değişiklikler (hata sayılmamalı)",
}

_ALL = (
    Fault("drop", "Kayıp mesaj", "teslim",
          "Mesajı kabul eder (250) ama hiçbir kutuya koymaz.",
          "FAIL — mesaj teslim edilemedi"),
    Fault("delay", "Gecikme", "teslim",
          "Mesajı kabul eder, kutuya belirtilen süre sonra koyar.",
          "Bekleme süresi yeterse PASS, yetmezse FAIL", param=("Saniye", 20, 1, 3600)),
    Fault("junk", "Spam'e düşürme", "teslim",
          "Mesajı gelen kutusu yerine Gereksiz klasörüne koyar.",
          "FAIL — mesaj Gereksiz klasöründe bulundu"),
    Fault("duplicate", "Çift teslim", "teslim",
          "Aynı mesajı kutuya iki kez koyar.",
          "FAIL — mesajın birden çok kopyası var"),
    Fault("pop3_hide", "POP3'te görünmeme", "teslim",
          "Mesaj IMAP'te görünür, POP3 listesinde yer almaz.",
          "FAIL — POP3 kanalında bulunamadı"),
    Fault("drop_recipient", "Bir alıcıyı atlama", "teslim",
          "Birden çok alıcılı mesajı son alıcıya teslim etmez.",
          "FAIL — bir alıcıya ulaşmadı"),

    Fault("reject", "Kalıcı ret", "baglanti",
          "Mesajı 554 koduyla reddeder.", "FAIL — sunucu mesajı reddetti (554)"),
    Fault("tempfail", "Geçici ret", "baglanti",
          "Mesajı 451 koduyla geri çevirir.", "FAIL — geçici ret (451)"),
    Fault("size_limit", "Boyut sınırı", "baglanti",
          "Sınırı aşan mesajı 552 ile reddeder.",
          "Büyük mesajda FAIL, küçük mesajda PASS", param=("KB", 1024, 1, 1048576)),
    Fault("conn_limit", "Bağlantı başına mesaj sınırı", "baglanti",
          "Aynı bağlantıda belirtilen sayıdan sonra 421 ile kapatır.",
          "Araç yeni bağlantı açıp sürdürmeli", param=("Mesaj", 20, 1, 100000)),
    Fault("slow", "Yavaş yanıt", "baglanti",
          "Mesajı aldıktan sonra onayı geciktirir.",
          "PASS — yalnızca süre uzar", param=("Saniye", 3, 1, 600)),
    Fault("auth_fail", "Şifre reddi", "baglanti",
          "SMTP, IMAP ve POP3 girişini reddeder.",
          "FAIL — kimlik doğrulama reddedildi, kalan senaryolar denenmez"),
    Fault("login_drop", "Girişte kopma", "baglanti",
          "SMTP girişinde yanıt vermeden bağlantıyı keser.",
          "FAIL — sunucu girişte bağlantıyı kesti"),

    Fault("strip_attachment", "Ek silme", "icerik",
          "Mesajdaki ekleri kaldırır.", "FAIL — ek kayıp", _strip_attachments),
    Fault("corrupt_attachment", "Ek bozma", "icerik",
          "Eklerin içinden birkaç baytı değiştirir (dosya açılmaz).",
          "FAIL — ekin içeriği değişmiş", _corrupt_attachments),
    Fault("rename_attachment", "Ek adını bozma", "icerik",
          "Ek adındaki Türkçe karakterleri '_' yapar.",
          "FAIL — ek adı değişmiş", _rename_attachments),
    Fault("drop_inline", "Gömülü resmi silme", "icerik",
          "Gövdeye gömülü resimleri kaldırır.", "FAIL — gömülü resim kayıp", _drop_inline_images),
    Fault("mojibake", "Türkçe karakter bozma", "icerik",
          "Gövdede ğ → ÄŸ türü bozulma yapar.", "FAIL — gövde metni değişmiş", _mojibake),
    Fault("double_subject", "Konuyu iki kez kodlama", "icerik",
          "Konu satırı ekranda =?utf-8?B?…?= olarak görünür.",
          "FAIL — konu değişmiş", _double_encode_subject),
    Fault("truncate", "Mesajı yarıda kesme", "icerik",
          "Gövdenin ikinci yarısını atar.", "FAIL — gövde ya da ek eksik", _truncate),
    Fault("drop_html", "HTML'i düz metne çevirme", "icerik",
          "HTML gövdeyi düz metinle değiştirir.", "FAIL — HTML gövde kayıp", _drop_html),
    Fault("drop_headers", "Özel başlıkları silme", "icerik",
          "Yanıt adresi, konuşma, öncelik ve X- başlıklarını kaldırır.",
          "FAIL — korunması gereken başlık kayıp", _drop_headers),
    Fault("footer", "Yasal uyarı ekleme", "icerik",
          "Gövdenin sonuna metin ekler (dijital imzayı da bozar).",
          "PASS ve not: \"sunucu ek içerik eklemiş\"", _add_footer),
    Fault("keep_dots", "Nokta kaçışı hatası", "icerik",
          "'.' ile başlayan satırları '..' olarak bırakır.",
          "FAIL — gövde metni değişmiş", _keep_dots),
    Fault("break_lines", "Uzun satırı bölme", "icerik",
          "998 karakteri aşan satırları araya '!' koyarak böler.",
          "Uzun satırlı mesajda FAIL", _break_long_lines),
    Fault("strip_8bit", "8-bit içeriği bozma", "icerik",
          "Her baytın üst bitini siler (çok eski aktarıcı).",
          "8-bit mesajda FAIL", _strip_high_bit),
    Fault("rewrite_id", "Message-ID değiştirme", "icerik",
          "Mesajın kimliğini yeniden yazar.", "FAIL — mesaj özgün kimliğiyle bulunamadı",
          _rewrite_message_id),

    Fault("flags_lost", "Okundu/bayrak bilgisini unutma", "kutu",
          "İşaretlemeyi onaylar ama kaydetmez.", "FAIL — okundu bilgisi yeni oturumda kayıp"),
    Fault("search_tr", "Türkçe aramayı reddetme", "kutu",
          "UTF-8 aramayı desteklemez.", "FAIL — Türkçe arama reddedildi"),

    Fault("reencode", "Kodlamayı değiştirme", "zararsiz",
          "İçerik aynı kalır, aktarım kodlaması değişir (Exchange'in yaptığı gibi).",
          "PASS — içerik aynı", _reencode),
    Fault("add_trace", "İz başlıkları ekleme", "zararsiz",
          "Tarama ve Received başlıkları ekler.", "PASS — içerik aynı", _add_trace),
)
FAULTS: dict = {fault.key: fault for fault in _ALL}


class FaultSet:
    """Açık hataların durumu; arayüz ve sunucu iş parçacıkları birlikte kullanır."""

    def __init__(self):
        self._lock = threading.Lock()
        self._active: dict = {}            # anahtar → {"value": int|None, "every": int}
        self._seen: dict = {}

    def set(self, key: str, enabled: bool = True, value=None, every=1) -> None:
        """``every``: hatayı her N mesajda bir uygula (ara sıra görülen hata)."""
        fault = FAULTS.get(key)
        if fault is None:
            raise ValueError(f"Bilinmeyen hata: {key}")
        if not enabled:
            with self._lock:
                self._active.pop(key, None)
            return
        entry = {"value": None, "every": _bounded(every, 1, 1, 100000, "Sıklık")}
        if fault.param:
            label, default, low, high = fault.param
            entry["value"] = _bounded(value, default, low, high, f"{fault.label} — {label}")
        with self._lock:
            self._active[key] = entry
            self._seen[key] = 0

    def clear(self) -> None:
        with self._lock:
            self._active.clear()

    def active(self) -> dict:
        with self._lock:
            return {k: dict(v) for k, v in self._active.items()}

    def value(self, key: str) -> Optional[int]:
        """Mesajdan bağımsız hatanın değeri; kapalıysa None."""
        with self._lock:
            entry = self._active.get(key)
            return None if entry is None else (entry["value"] if entry["value"] is not None else 1)

    def hit(self, key: str) -> bool:
        """Hata bu mesaja uygulanacak mı? (sayaç ilerler)"""
        with self._lock:
            entry = self._active.get(key)
            if entry is None:
                return False
            self._seen[key] = self._seen.get(key, 0) + 1
            return self._seen[key] % entry["every"] == 0

    def transform(self, raw: bytes) -> tuple:
        """(yeni ham mesaj, gerçekten değişiklik yapan hataların listesi)"""
        applied = []
        for key in [k for k in FAULTS if FAULTS[k].transform]:
            if self.hit(key):
                changed = FAULTS[key].transform(raw, {})
                if changed != raw:
                    raw = changed
                    applied.append(key)
        return raw, applied


def _bounded(value, default: int, low: int, high: int, label: str) -> int:
    if value in (None, ""):
        return default
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError(f"{label}: sayı olmalı ({value!r})") from None
    if not low <= number <= high:
        raise ValueError(f"{label}: {low} ile {high} arasında olmalı ({number})")
    return number


def parse_fault_arg(text: str) -> tuple:
    """Komut satırı biçimi: 'delay', 'delay=30', 'drop%10', 'delay=30%5' →
    (anahtar, değer, sıklık)."""
    match = re.fullmatch(r"([a-z0-9_]+)(?:=(\d+))?(?:%(\d+))?", str(text).strip().lower())
    if not match or match.group(1) not in FAULTS:
        raise ValueError(f"Bilinmeyen hata: {text!r} (seçenekler: {', '.join(FAULTS)})")
    return match.group(1), match.group(2), match.group(3) or 1


def catalog() -> dict:
    return {"groups": [{"key": k, "label": v} for k, v in GROUPS.items()],
            "faults": [fault.as_dict() for fault in _ALL]}
