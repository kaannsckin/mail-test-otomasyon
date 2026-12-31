"""
mime_safe.py — Bozuk iletiye dayanıklı MIME okuma.

Python'un ``email`` paketi bozuk iletide "defect" kaydedip devam etmek üzere
yazılmıştır ama birkaç girdide yine de exception atar: charset adında NUL
baytı (ValueError), metin çözmeye uygun olmayan Python codec'leri
(``idna``, ``undefined`` → UnicodeError), RFC 2231 dosya adında aynı
charset'ler ve çok derin iç içe multipart (RecursionError).

Bu araç bozuk mesajları BİLEREK gönderdiği için alıcı/doğrulayıcı tarafında
çökmek kabul edilemez: teslim edilmiş bir mesaj "IMAP kontrol edilemedi" diye
raporlanırdı. Buradaki yardımcıların hiçbiri exception atmaz; çözülemeyen
değer U+FFFD içeren metin olarak döner.
"""
from __future__ import annotations

import base64
import binascii
import codecs
import email
import quopri
import re
from email.header import decode_header
from email.message import Message
from email.parser import BytesHeaderParser
from typing import Iterator, Optional

# Python'a özgü codec'ler gerçek MIME charset'i değildir; bazıları decode'da
# hata politikasını (errors="replace") hiç desteklemez.
_NOT_MIME_CHARSETS = {"idna", "punycode", "undefined", "unicode_escape",
                      "raw_unicode_escape", "unicode-escape", "raw-unicode-escape",
                      "mbcs", "oem"}

# walk() en çok bu kadar parça üretir (milyonlarca boş parçalı ileti koşuyu kilitlemesin).
MAX_PARTS = 20000


class TooDeepDefect(Exception):
    """Mesaj ayrıştırılamayacak kadar derin iç içe; yalnızca başlıkları okundu."""


def parse(raw: bytes) -> Message:
    """Ham baytları ayrıştırır. Ayrıştırılamayan iletide yalnızca başlıkları
    okunmuş, gövdesi tek parça ham metin olan mesaj döner ve
    ``unreadable_reason`` özniteliği nedeni taşır."""
    raw = raw or b""
    try:
        msg = email.message_from_bytes(raw)
        msg.unreadable_reason = ""
        return msg
    except RecursionError:
        reason = "MIME yapısı ayrıştırılamayacak kadar derin iç içe"
    except Exception as e:  # noqa: BLE001 — hangi bozukluk olursa olsun mesaj okunmuş sayılmalı
        reason = f"MIME yapısı ayrıştırılamadı ({type(e).__name__}: {str(e)[:80]})"
    try:
        msg = BytesHeaderParser().parsebytes(raw)
    except Exception:  # noqa: BLE001
        msg = Message()
        msg.set_payload(raw.decode("ascii", "surrogateescape"))
    msg.unreadable_reason = reason
    return msg


def walk(msg: Message, into_rfc822: bool = True) -> Iterator[Message]:
    """``msg.walk()`` ile aynı sıra, ama özyinelemesiz (derin yapıda taşmaz)."""
    stack, produced = [msg], 0
    while stack and produced < MAX_PARTS:
        part = stack.pop()
        yield part
        produced += 1
        payload = getattr(part, "_payload", None)
        if isinstance(payload, list) and (into_rfc822 or content_type(part) != "message/rfc822"):
            stack.extend(p for p in reversed(payload) if isinstance(p, Message))


def content_type(part: Message) -> str:
    try:
        return part.get_content_type()
    except Exception:  # noqa: BLE001
        return "application/octet-stream"


def charset(part: Message) -> Optional[str]:
    try:
        return part.get_content_charset()
    except Exception:  # noqa: BLE001 — charset="utf-8\\0" → ValueError
        return None


def decode_text(data: bytes, charset_name: Optional[str]) -> str:
    """Baytları metne çevirir; bilinmeyen/bozuk charset'te UTF-8 dener."""
    if not data:
        return ""
    name = str(charset_name or "").strip()
    if name:
        try:
            info = codecs.lookup(name)
            if info.name not in _NOT_MIME_CHARSETS:
                return data.decode(name, errors="replace")
        except Exception:  # noqa: BLE001 — LookupError, ValueError (NUL), UnicodeError
            pass
    return data.decode("utf-8", errors="replace")


def _raw_payload(part: Message) -> bytes:
    payload = getattr(part, "_payload", None)
    if isinstance(payload, bytes):
        return payload
    if not isinstance(payload, str):
        return b""
    try:
        return payload.encode("ascii", "surrogateescape")
    except UnicodeEncodeError:
        return payload.encode("utf-8", "replace")


def payload(part: Message) -> bytes:
    """Parçanın aktarım kodlaması çözülmüş baytları (kapsayıcıda boş)."""
    try:
        data = part.get_payload(decode=True)
        if isinstance(data, bytes):
            return data
        return b""
    except Exception:  # noqa: BLE001
        pass
    data = _raw_payload(part)
    cte = header(part, "Content-Transfer-Encoding").lower()
    try:
        if cte == "base64":
            return base64.b64decode(data)
        if cte == "quoted-printable":
            return quopri.decodestring(data)
    except (binascii.Error, ValueError):
        pass
    return data


def part_text(part: Message) -> str:
    return decode_text(payload(part), charset(part))


def decode_header_value(value) -> str:
    """RFC 2047 başlık değerini metne çevirir; hiçbir girdide exception atmaz."""
    if not value:
        return ""
    try:
        chunks = decode_header(value)
    except Exception:  # noqa: BLE001 — bozuk encoded-word: ham metni koru
        return printable(str(value))
    out = []
    for text, cs in chunks:
        out.append(decode_text(text, cs) if isinstance(text, bytes) else str(text))
    return printable("".join(out))


def printable(text: str) -> str:
    """Yalnız vekil (surrogate) kod noktalarını U+FFFD yapar: JSON/HTML/CSV
    UTF-8 yazarken UnicodeEncodeError vermesin."""
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace") \
        if any("\ud800" <= ch <= "\udfff" for ch in text) else text


def unfold(value) -> str:
    """RFC 5322 §2.2.3 — katlanmış başlık değerini tek satıra indirger."""
    if not value:
        return ""
    if not isinstance(value, str):
        # Ham 8-bit başlıkta compat32 str yerine email.header.Header döndürür.
        value = decode_header_value(value)
    return " ".join(printable(value).split())


def header(msg: Message, name: str) -> str:
    """Çözülmüş ve tek satıra indirgenmiş başlık değeri ('' = yok)."""
    try:
        return unfold(decode_header_value(msg.get(name, "")))
    except Exception:  # noqa: BLE001
        return ""


_FILENAME_RE = re.compile(r"""filename\s*\*?\s*=\s*(?:"([^"]*)"|([^;\r\n]*))""", re.I)


def _one_line(text: str) -> str:
    """Yalnızca satır katlamasını açar; ad içindeki boşluklara dokunmaz."""
    return text.replace("\r", "").replace("\n", "").strip()


def filename(part: Message) -> str:
    """Ek dosya adı (RFC 2231 / RFC 2047 çözülmüş); bozuksa elden geldiğince."""
    try:
        return _one_line(decode_header_value(part.get_filename() or ""))
    except Exception:  # noqa: BLE001 — ör. filename*=idna''…
        pass
    try:
        value = part.get_param("filename", None, "content-disposition")
        if isinstance(value, tuple) and len(value) == 3:
            return _one_line(decode_text(str(value[2]).encode("latin-1", "replace"), value[0]))
    except Exception:  # noqa: BLE001
        pass
    match = _FILENAME_RE.search(header(part, "Content-Disposition"))
    return (match.group(1) or match.group(2) or "").strip() if match else ""


def serialized_size(msg: Message) -> int:
    """Mesajın yaklaşık bayt boyutu; yeniden yazılamayan bozuk mesajda parça toplamı."""
    try:
        return len(msg.as_bytes())
    except Exception:  # noqa: BLE001 (RecursionError dahil)
        return sum(len(_raw_payload(p)) for p in walk(msg))


# ────────────────────────────────────────────────────────────────────
#  Ham bayt düzeyinde bölme (mesaj yeniden yazılmaz)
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
