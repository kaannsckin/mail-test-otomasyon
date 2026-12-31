"""
pool/core.py — Havuzun veri yapıları ve ham mesaj kurma yardımcıları.

Python'un ``email`` paketi yazarken mesajı düzeltir; burada her şey bayt
düzeyinde kurulur. Bir MIME bölümü ("entity") başlıkları ve gövdesiyle birlikte
``bytes``'tır; mesaj, zarf başlıkları + en dıştaki bölümdür.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import random
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Iterable, Optional, Union

CRLF = b"\r\n"
TR = "ğüşıöç ĞÜŞİÖÇ"

SEVERITIES = {"kritik": "Kritik", "yuksek": "Yüksek", "orta": "Orta", "dusuk": "Düşük"}

RULES = {
    "ayni": "Teslim edilmeli; içerik aynı kalmalı.",
    "okunur": "Teslim edilmeli; sunucu yapıyı düzeltebilir ama metin okunur kalmalı.",
    "serbest": "Ya teslim edilmeli ya da açık bir hata koduyla reddedilmeli; sessizce kaybolmamalı.",
}

# anahtar → (kod öneki, ad, açıklama)
CATEGORIES = {
    "yapi": ("YAPI", "Bozuk yapı", "MIME sınırları, parça düzeni, aktarım kodlaması ve satır sonu hataları"),
    "baslik": ("BASLIK", "Bozuk başlık", "Eksik, tekrarlı, uzun ya da hatalı başlıklar"),
    "kodlama": ("KODLAMA", "Türkçe karakter ve kodlama", "Karakter setleri, konu kodlaması, yanlış beyanlar"),
    "ek": ("EK", "Ekler", "Dosya türleri, dosya adları, bozuk ve çok sayıda ek"),
    "html": ("HTML", "HTML gövde", "Tablolar, stil, bağlantılar, bozuk HTML, bülten kalıpları"),
    "resim": ("RESIM", "Gömülü resim", "İmza logoları ve gövde içi resimler"),
    "takvim": ("TAKVIM", "Takvim", "Toplantı daveti, yanıt, iptal, yineleme ve saat dilimi"),
    "yanit": ("YANIT", "Yanıt zinciri", "Yanıtlar, iletiler, alıntılar ve konuşma başlıkları"),
    "adres": ("ADRES", "Alıcılar ve adresler", "Görünen adlar, adres biçimleri, zarf alıcıları"),
    "boyut": ("BOYUT", "Boyut sınırları", "Büyük mesajlar, uzun satırlar, tampon sınırları"),
    "guvenlik": ("GUVENLIK", "Güvenlik", "Sahtecilik, zararlı görünümlü ek ve HTML (içerik zararsızdır)"),
    "imza": ("IMZA", "İmza ve şifreleme", "S/MIME ve PGP; imzalı bölüm bayt düzeyinde korunmalı"),
    "bildirim": ("BILDIRIM", "Bildirim mesajları", "Teslim raporu, okundu bilgisi, otomatik yanıt, liste"),
    "kendi": ("KENDI", "Kendi mesajlarım", "Havuza eklediğiniz .eml dosyaları"),
}

# Etiketler (Case.tags)
PAST_BUG = "gecmis-hata"            # sahada gerçekten yaşanmış hata
RISKY = "riskli"                    # virüs/spam deneme dizgisi: yalnızca izinle gerçek sunucuya gider
LARGE = "buyuk"                     # sunucunun boyut sınırına takılabilir; en son gönderilir
UTF8_SMTP = "smtputf8"              # sunucuda SMTPUTF8 desteği gerekir
OWN_CONNECTION = "ayri-baglanti"    # bağlantıyı bozabilir; tek başına gönderilir
SECOND_BOX = "ikinci-kutu"          # ikinci bir alıcı kutusu gerekir
TWIN_BOX = "ikiz-kutu"              # başka alan adında aynı kullanıcı adlı kutu gerekir
TAGS = {
    PAST_BUG: "Sahada yaşanmış hata", RISKY: "Virüs/spam denemesi", LARGE: "Büyük mesaj",
    UTF8_SMTP: "Türkçe karakterli adres", OWN_CONNECTION: "Ayrı bağlantıyla gönderilir",
    SECOND_BOX: "Ek alıcı kutusu ister", TWIN_BOX: "İkiz alıcı kutusu ister"}

MARKER_RE = re.compile(rb"MTO-([0-9a-f]{8})-([A-Z]{2,10}-\d{3,4})")
MARKER_HEADER = "X-MTO-Case"


# ────────────────────────────────────────────────────────────────────
#  Veri yapıları
# ────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class PoolMessage:
    raw: bytes
    recipients: tuple = ("to",)          # "to" | "second" | "third" | "twin" | düz adres
    mail_from: Optional[str] = None      # None: gönderen hesap, "": boş gönderen
    # Alıcıda ayrıca aranacaklar (kural "ayni" bunlarsız da bütün içeriği karşılaştırır):
    #   subject: str · attachments: [ad] · signed: True (imzalı bölüm bayt düzeyinde aynı)
    #   refuse: [adres] (bu alıcının reddedilmesi beklenir) · keep: [başlık adı]
    #   text: metinde geçmesi gereken dizge (gövdesinde işaret bulunmayan mesajlar için)
    expect: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Case:
    code: str
    category: str
    severity: str
    title: str
    rule: str
    maker: Callable[["Ctx"], Union[bytes, PoolMessage]]
    look: str = ""                       # istemcide açınca ne görülmeli
    tags: tuple = ()

    @property
    def expected(self) -> str:
        return RULES[self.rule] + (f" {self.look}" if self.look else "")

    def as_dict(self) -> dict:
        return {"code": self.code, "category": self.category, "severity": self.severity,
                "title": self.title, "rule": self.rule, "expected": self.expected,
                "tags": list(self.tags)}


@dataclass(frozen=True)
class Ctx:
    """Bir mesajın kurulduğu bağlam: adresler, koşu kimliği ve mesajın kendisi."""
    case: Case
    run: str = "00000000"
    sender: str = "ems@deneme.test"
    to: str = "gmail@deneme.test"
    second: str = "ikinci@deneme.test"
    third: str = "ucuncu@deneme.test"
    twin: str = "gmail@baska.test"       # to ile aynı kullanıcı adı, farklı alan adı
    date: str = "Thu, 15 Jan 2026 10:30:00 +0300"

    @property
    def code(self) -> str:
        return self.case.code

    @property
    def marker(self) -> str:
        return f"[MTO-{self.run}-{self.code}]"

    @property
    def domain(self) -> str:
        return self.sender.rpartition("@")[2] or "deneme.test"

    def mid(self, name: str = "") -> str:
        """Message-ID. ``name``: başka bir mesajın kimliği (yanıt zinciri, aynı kimlik)."""
        return f"<mto.{self.run}.{(name or self.code).lower()}@{self.domain}>"

    def rng(self) -> random.Random:
        """Aynı mesaj her koşuda aynı baytlarla üretilir."""
        return random.Random(f"mto:{self.code}")

    def body(self, extra: str = "") -> str:
        """Standart gövde: mesajı istemcide açan kişi neye bakacağını görür."""
        lines = ["Bu mesaj Mail Otomasyon test havuzundandır.", "",
                 f"Kod: {self.code}", f"Sınanan: {self.case.title}",
                 f"Beklenen: {self.case.expected}", f"Karakter denetimi: {TR}"]
        if extra:
            lines += ["", extra]
        return "\n".join([*lines, "", self.marker, ""])

    def html(self, extra: str = "") -> str:
        """Standart gövdenin HTML hâli."""
        return ("<html><body><p>Bu mesaj Mail Otomasyon test havuzundandır.</p>"
                f"<p><b>Kod:</b> {self.code}<br><b>Sınanan:</b> {escape(self.case.title)}<br>"
                f"<b>Beklenen:</b> {escape(self.case.expected)}<br>"
                f"<b>Karakter denetimi:</b> {TR}</p>\n{extra}\n<p>{self.marker}</p></body></html>\n")

    def headers(self, *extra, drop: Iterable = (), subject: Optional[bytes] = None,
                first: bytes = b"", mime: bool = True) -> bytes:
        """Zarf başlıkları. ``extra``: (ad, değer) — aynı adlı standart başlığın yerine
        geçer, yoksa sona eklenir. Değer ``bytes`` ise olduğu gibi yazılır."""
        rows = [
            (MARKER_HEADER, self.marker[1:-1]),
            ("From", f"Mail Test Havuzu <{self.sender}>"), ("To", f"<{self.to}>"),
            ("Subject", subject if subject is not None else self.subject()),
            ("Date", self.date), ("Message-ID", self.mid())]
        if mime:
            rows.append(("MIME-Version", "1.0"))
        replaced = {name.lower() for name, _ in extra}
        dropped = {name.lower() for name in drop}
        out, done = [first], set()
        for name, value in rows:
            key = name.lower()
            if key in dropped:
                continue
            if key in replaced:
                if key not in done:
                    out += [line(n, v) for n, v in extra if n.lower() == key]
                    done.add(key)
                continue
            out.append(line(name, value))
        out += [line(n, v) for n, v in extra if n.lower() not in done]
        return b"".join(out)

    def subject(self, text: str = "") -> bytes:
        """Kodlu konu: "[MTO-…] başlık" (işaret ASCII kalır, metin RFC 2047)."""
        return self.marker.encode() + b" " + words(text or self.case.title, first=36)

    def msg(self, entity: Optional[bytes] = None, *extra, **options) -> bytes:
        """Tam mesaj: zarf başlıkları + MIME bölümü."""
        return self.headers(*extra, **options) + (entity if entity is not None else text(self.body()))


class Registry:
    """Bir kategorinin mesajları; kod, ekleme sırasına göre verilir (bkz. katalog.csv)."""

    def __init__(self, category: str):
        self.category, self.cases = category, []

    def add(self, title: str, severity: str, rule: str, maker: Callable, look: str = "",
            *tags: str) -> None:
        if severity not in SEVERITIES or rule not in RULES:
            raise ValueError(f"{title}: bilinmeyen önem/kural {severity}/{rule}")
        prefix = CATEGORIES[self.category][0]
        self.cases.append(Case(f"{prefix}-{len(self.cases) + 1:03d}", self.category, severity,
                               title, rule, maker, look, tuple(tags)))


def build(case: Case, ctx: Ctx) -> PoolMessage:
    """Mesajı üretir; ``ctx.case`` bu mesaja ayarlanır."""
    out = case.maker(replace(ctx, case=case))
    return out if isinstance(out, PoolMessage) else PoolMessage(out)


_loaded: list = []


def load_cases() -> list:
    """Havuzdaki bütün yerleşik mesajlar (kategori sırasıyla)."""
    if not _loaded:
        from pool import (adres, baslik, bildirim, boyut, ek, guvenlik, html, imza, kodlama, resim,
                          takvim, yanit, yapi)
        for module in (yapi, baslik, kodlama, ek, html, resim, takvim, yanit, adres, boyut,
                       guvenlik, imza, bildirim):
            registry = Registry(module.__name__.rpartition(".")[2])
            module.register(registry)
            _loaded.extend(registry.cases)
    return list(_loaded)


def user_files(folder) -> dict:
    """Kullanıcının klasöründeki .eml dosyaları: kod → dosya. Kod, dosya adından
    türetilir ki klasöre yeni dosya eklenince eskilerin kodu değişmesin."""
    files = {}
    for path in sorted(Path(folder).glob("*.eml")) if folder and Path(folder).is_dir() else []:
        number = int(hashlib.sha256(path.name.encode("utf-8", "surrogateescape")).hexdigest(), 16) % 9000 + 1000
        while f"KENDI-{number}" in files:
            number = number + 1 if number < 9999 else 1000
        files[f"KENDI-{number}"] = path
    return files


def user_cases(folder) -> list:
    """Kullanıcının .eml dosyalarından havuz mesajları."""
    return [Case(code, "kendi", "yuksek", path.stem[:120], "ayni", _user_maker(path))
            for code, path in user_files(folder).items()]


_FOLD = str.maketrans("ıİğĞüÜşŞöÖçÇ", "iigguussoocc")


def _words(text: str) -> list:
    """Seçim metninin sözcükleri: (yazıldığı gibi, karşılaştırma için sadeleştirilmiş)."""
    return [(word, word.translate(_FOLD).lower()) for word in re.split(r"[,;\s]+", str(text or "")) if word]


def selection_label(text: str = "") -> str:
    """Seçimin okunur adı: ``yapi,yuksek`` → "Bozuk yapı, Yüksek"."""
    names = {**{key: name for key, (_, name, _) in CATEGORIES.items()}, **SEVERITIES, **TAGS}
    words = [names.get(key, word.upper()) for word, key in _words(text)]
    return ", ".join(words[:4]) + (f" ve {len(words) - 4} seçim daha" if len(words) > 4 else "") or "bütün havuz"


def select_cases(cases: Iterable, text: str = "") -> list:
    """Seçime uyan mesajlar; boş seçim hepsidir.

    Seçim, virgülle ayrılmış kategori, önem, etiket ve mesaj kodlarıdır. Aynı türden
    olanlar "ya da", farklı türler "ve" ile birleşir; kodlar listeye ayrıca eklenir:
    ``yapi,ek,yuksek,YANIT-012`` → bozuk yapı ve eklerin yüksek önemlileri + YANIT-012.
    """
    cases = list(cases)
    names = {**{name: ("category", key) for key, (prefix, *_) in CATEGORIES.items() for name in (key, prefix.lower())},
             **{key: ("severity", key) for key in SEVERITIES}, **{tag: ("tag", tag) for tag in TAGS}}
    codes, chosen, unknown = {c.code.lower(): c.code for c in cases}, {}, []
    for word, key in _words(text):
        if key in names:
            chosen.setdefault(names[key][0], set()).add(names[key][1])
        elif key in codes:
            chosen.setdefault("code", set()).add(codes[key])
        else:
            unknown.append(word)
    if unknown:
        raise ValueError(f"Havuzda böyle bir seçim yok: {', '.join(unknown)}. Kategoriler: {', '.join(CATEGORIES)}. "
                         f"Önem: {', '.join(SEVERITIES)}. Etiketler: {', '.join(TAGS)}. Tek mesaj için kodu: YAPI-012")
    if not chosen:
        return cases
    single = chosen.pop("code", set())
    fits = lambda case: bool(chosen) and all(  # noqa: E731
        (set(case.tags) & wanted) if kind == "tag" else getattr(case, kind) in wanted for kind, wanted in chosen.items())
    return [case for case in cases if case.code in single or fits(case)]


def _user_maker(path: Path) -> Callable:
    def make(ctx: Ctx) -> PoolMessage:
        raw = path.read_bytes()
        if b"\r\n" not in raw:
            raw = raw.replace(b"\n", CRLF)       # Linux/macOS'ta kaydedilmiş dosya
        return PoolMessage(line(MARKER_HEADER, ctx.marker[1:-1]) + raw)
    return make


# ────────────────────────────────────────────────────────────────────
#  Kodlayıcılar
# ────────────────────────────────────────────────────────────────────
def _bytes(value) -> bytes:
    return value if isinstance(value, bytes) else str(value).encode("utf-8")


def line(name, value) -> bytes:
    return _bytes(name) + b": " + _bytes(value) + CRLF


def crlf(data) -> bytes:
    """Metni standart satır sonuna çevirir."""
    return _bytes(data).replace(b"\r\n", b"\n").replace(b"\n", CRLF)


def escape(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def b64(data: bytes, width: int = 76, eol: bytes = CRLF) -> bytes:
    encoded = base64.b64encode(data)
    return b"".join(encoded[i:i + width] + eol for i in range(0, len(encoded), width)) or eol


def qp(data: bytes) -> bytes:
    """Quoted-printable (satır sonları CRLF, satırlar en çok 76 karakter)."""
    return CRLF.join(binascii.b2a_qp(row, istext=False).replace(b"=\n", b"=\r\n")
                     for row in data.split(CRLF))


def word(value: str, charset: str = "utf-8", how: str = "B") -> bytes:
    """Tek bir RFC 2047 sözcüğü (uzunluk sınırına bakmaz)."""
    data = value.encode(charset)
    if how.upper() == "B":
        encoded = base64.b64encode(data)
    else:
        encoded = b"".join(bytes([c]) if chr(c).isalnum() and c < 128 else b"_" if c == 32
                           else b"=%02X" % c for c in data)
    return b"=?" + charset.encode() + b"?" + how.encode() + b"?" + encoded + b"?="


def words(value: str, charset: str = "utf-8", how: str = "B", first: int = 0) -> bytes:
    """Metni 75 karakteri aşmayan sözcüklere böler ve katlar (karakter ortasından bölmez)."""
    if value.isascii() and "=?" not in value:
        return value.encode()
    out, current = [], ""
    for char in value:
        limit = 75 - (first if not out else 0)
        if current and len(word(current + char, charset, how)) > limit:
            out.append(word(current, charset, how))
            current = ""
        current += char
    out.append(word(current, charset, how))
    return b"\r\n ".join(out)


def rfc2231(name: str, value: str, charset: str = "utf-8", language: str = "") -> bytes:
    """``name*=utf-8''...`` parametresi."""
    safe = b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~"
    encoded = b"".join(bytes([c]) if c in safe else b"%%%02X" % c for c in value.encode(charset))
    return f"{name}*={charset}'{language}'".encode() + encoded


# ────────────────────────────────────────────────────────────────────
#  MIME bölümleri
# ────────────────────────────────────────────────────────────────────
def leaf(content_type, data: bytes, cte: Optional[str] = "base64", *headers) -> bytes:
    """Tek parça. ``cte``: base64 | quoted-printable | 7bit | 8bit | binary | None (başlıksız)."""
    if cte == "base64":
        payload = b64(data)
    elif cte == "quoted-printable":
        payload = qp(data)
    else:
        payload = data
    head = line("Content-Type", content_type) if content_type is not None else b""
    if cte:
        head += line("Content-Transfer-Encoding", cte)
    return head + b"".join(line(n, v) for n, v in headers) + CRLF + payload


def text(body: str, charset: str = "utf-8", cte: str = "base64", subtype: str = "plain",
         *headers, label: Optional[str] = None, params: str = "") -> bytes:
    """Metin bölümü. ``label``: gövdeden farklı bir karakter seti beyanı."""
    data = body.replace("\r\n", "\n").replace("\n", "\r\n").encode(charset)
    return leaf(f"text/{subtype}; charset={label or charset}{params}", data, cte, *headers)


def multi(subtype: str, *parts: bytes, boundary: str = "", params: str = "",
          preamble: bytes = b"", epilogue: bytes = b"", close: bool = True) -> bytes:
    """multipart/<subtype>; sınır, içerikten türetilir (her koşuda aynı)."""
    if not boundary:
        boundary = "=_mto_" + hashlib.sha1(b"|".join(parts) + subtype.encode()).hexdigest()[:20]
    mark = b"--" + boundary.encode("utf-8")
    body = preamble + (CRLF if preamble else b"")
    body += b"".join(mark + CRLF + part + CRLF for part in parts)
    if close:
        body += mark + b"--" + CRLF
    return line("Content-Type", f'multipart/{subtype}; boundary="{boundary}"{params}') + CRLF + body + epilogue


def attach(name: str, data: bytes, ctype: str = "application/octet-stream", cte: str = "base64",
           *headers, disposition: str = "attachment") -> bytes:
    """Dosya eki; ASCII dışı ad RFC 2231 ile yazılır."""
    quoted = name.replace("\\", "\\\\").replace('"', '\\"')
    if name.isascii():
        type_value, disp = f'{ctype}; name="{quoted}"', f'{disposition}; filename="{quoted}"'
    else:
        type_value = ctype.encode() + b";\r\n " + rfc2231("name", name)
        disp = disposition.encode() + b";\r\n " + rfc2231("filename", name)
    return leaf(type_value, data, cte, ("Content-Disposition", disp), *headers)


def inline(cid: str, data: bytes, ctype: str = "image/png", name: str = "", *headers) -> bytes:
    """Gövdeye gömülü resim (cid: ile çağrılır)."""
    extra = f'; filename="{name}"' if name else ""
    return leaf(ctype + (f'; name="{name}"' if name else ""), data, "base64",
                ("Content-ID", f"<{cid}>"), ("Content-Disposition", "inline" + extra), *headers)


def rfc822(raw: bytes, *headers) -> bytes:
    return line("Content-Type", "message/rfc822") + b"".join(line(n, v) for n, v in headers) + CRLF + raw
