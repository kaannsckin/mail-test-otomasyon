"""pool/boyut.py — Boyut sınırları: büyük mesajlar, uzun satırlar, tampon sınırları."""
from __future__ import annotations

from pool.core import CRLF, LARGE, PAST_BUG, attach, crlf, leaf, multi, text


def _filled(c, offset: int, tail: bytes) -> bytes:
    """``tail`` mesajın tam ``offset``'inci baytında başlasın diye doldurulmuş 8 bit metin."""
    raw = c.msg(leaf("text/plain; charset=utf-8", crlf(c.body()), "8bit"))
    missing = offset - len(raw)
    row = b"dolgu satiri " * 5 + CRLF
    full, rest = divmod(missing, len(row))
    if rest < 2:                                  # son dolgu satırı en az CRLF taşımalı
        full, rest = full - 1, rest + len(row)
    return raw + row * full + b"x" * (rest - 2) + CRLF + tail


def register(r) -> None:
    add = r.add
    whole = "Mesajın tamamı gelmeli."

    row = "Satır dolgusu ığüşöç\n"
    number = lambda n: f"{n:,}".replace(",", ".")  # noqa: E731

    # ── Toplam boyut ───────────────────────────────────────────────
    for label, size, severity, rule, tags in (
            ("10 KB", 10_000, "orta", "ayni", ()), ("100 KB", 100_000, "yuksek", "ayni", ()),
            ("1 MB", 1 << 20, "yuksek", "ayni", ()), ("3 MB", 3 << 20, "yuksek", "ayni", ()),
            ("7 MB", 7 << 20, "yuksek", "serbest", (LARGE,)), ("15 MB", 15 << 20, "yuksek", "serbest", (LARGE,)),
            ("20 MB", 20 << 20, "yuksek", "serbest", (LARGE,)), ("36 MB", 36 << 20, "orta", "serbest", (LARGE,))):
        add(f"{label} ek", severity, rule, lambda c, n=size, lb=label: c.msg(multi(
            "mixed", text(c.body()), attach(f"buyuk-{lb.replace(' ', '').lower()}.bin", c.rng().randbytes(n)))),
            "Sınır aşılıyorsa açık bir boyut hatası dönmeli." if rule == "serbest" else "Ek eksiksiz gelmeli.", *tags)
    add("Dört ek, toplam 4 MB", "yuksek", "ayni", lambda c: (lambda g: c.msg(multi("mixed", text(c.body()), *(
        attach(f"parca-{n}.bin", g.randbytes(1 << 20)) for n in range(1, 5)))))(c.rng()), "Dört ek de eksiksiz gelmeli.")
    add("Metin gövdesi 2 MB", "orta", "ayni", lambda c: c.msg(text(c.body(row * (1 + (2 << 20) // len(row.encode()))))), whole)
    add("Bir karakterlik metin", "dusuk", "ayni", lambda c: c.msg(leaf("text/plain; charset=us-ascii", b"x", "7bit")), "Yalnızca \"x\" görünmeli.")
    add("20.000 kısa satır", "orta", "ayni", lambda c: c.msg(leaf(
        "text/plain; charset=utf-8", crlf(c.body()) + b"kisa\r\n" * 20_000 + b"SON SATIR\r\n", "8bit")), "\"SON SATIR\" görünmeli.")
    for size in (65_535, 65_536, 65_537):
        add(f"Mesaj tam {number(size)} bayt", "yuksek", "ayni", lambda c, n=size: _filled(c, n - 5, b"SON\r\n"),
            "Son satırda SON yazmalı.")

    # ── Satır uzunluğu ─────────────────────────────────────────────
    for length, severity, rule in ((76, "dusuk", "ayni"), (78, "dusuk", "ayni"), (79, "orta", "ayni"), (256, "orta", "ayni"),
                                   (512, "orta", "ayni"), (998, "yuksek", "ayni"), (999, "yuksek", "serbest"), (1000, "yuksek", "serbest"),
                                   (1001, "orta", "serbest"), (2047, "orta", "serbest"), (2049, "orta", "serbest"),
                                   (4096, "orta", "serbest"), (10_000, "yuksek", "serbest"), (100_000, "orta", "serbest")):
        add(f"{number(length)} karakterlik satır", severity, rule, lambda c, n=length: c.msg(leaf(
            "text/plain; charset=utf-8", crlf(c.body()) + b"<" + b"u" * (n - 2) + b">\r\n", "8bit")),
            "Satır < ile başlayıp > ile bitmeli, araya boşluk ya da ünlem girmemeli.")
    add("998 baytlık satır, Türkçe harflerle dolu", "yuksek", "ayni", lambda c: c.msg(leaf(
        "text/plain; charset=utf-8", crlf(c.body()) + "ş".encode() * 499 + CRLF, "8bit")), "Son satırda yalnızca ş harfleri olmalı.")

    # ── Mesaj sonu ve harfler tam tampon sınırında ─────────────────
    dot = b".\r\nNOKTADAN SONRA\r\n"
    for offset in (2048, 4096, 8192, 16_384, 32_768):
        add(f"Tek noktalı satır tam {number(offset)} bayt sonra", "kritik", "ayni", lambda c, n=offset: _filled(c, n, dot),
            "\"NOKTADAN SONRA\" görünmeli.", PAST_BUG)
    for label, shift in (("satır sonunun ortasında", 1), ("noktadan hemen sonra", -1), ("noktanın ardındaki satır sonunun ortasında", -2)):
        for offset in (4096, 8192):
            add(f"Tek noktalı satır, {number(offset)} bayt sınırı {label}", "yuksek", "ayni",
                lambda c, n=offset, s=shift: _filled(c, n + s, dot), "\"NOKTADAN SONRA\" görünmeli.", PAST_BUG)
    for offset in (2048, 4096, 8192, 65_536):
        add(f"Türkçe harf {number(offset)} bayt sınırının iki yanında", "yuksek", "ayni",
            lambda c, n=offset: _filled(c, n - 1, "şşşş SON\r\n".encode()), "Son satır: şşşş SON")
