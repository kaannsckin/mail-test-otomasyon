"""pool/kodlama.py — Türkçe karakter ve kodlama: karakter setleri, konu/ad kodlaması, yanlış beyanlar."""
from __future__ import annotations

import base64
from unicodedata import normalize

from pool.core import CRLF, PAST_BUG, TR, PoolMessage, crlf, leaf, line, multi, qp, rfc2231, text, word, words

PANGRAM = "Pijamalı hasta yağız şoföre çabucak güvendi."

# karakter seti → o sette yazılabilen örnek metin
SAMPLES = {
    "us-ascii": "The quick brown fox jumps over the lazy dog.",
    "iso-8859-1": "Déjà vu, señor Müller, façade, Ærø, £100",
    "iso-8859-2": "Zażółć gęślą jaźń, Příliš žluťoučký kůň",
    "iso-8859-3": "Ħobż, ġnien, ċavetta, ĵaŭdo",
    "iso-8859-4": "Ķēniņš, šķūnis, ģērbt, ūdens",
    "iso-8859-5": "Съешь ещё этих мягких булок",
    "iso-8859-6": "مرحبا بالعالم",
    "iso-8859-7": "Καλημέρα κόσμε",
    "iso-8859-8": "שלום עולם",
    "iso-8859-10": "Þórður, Ŧ, ŋ, sámi: čáhci",
    "iso-8859-13": "Įlinkdama fechtuotojo špaga",
    "iso-8859-14": "Ẁẃ ŵŷ Ḃḋ, llongyfarchiadau",
    "iso-8859-15": "Prix: 100 €, œuvre, Šimon, Žižka",
    "iso-8859-16": "Țară, școală, București",
    "windows-1250": "Zażółć gęślą jaźń – „cytat”",
    "windows-1251": "Привет, мир — «кавычки» №5",
    "windows-1252": "“Smart quotes” – dash — €100 ™",
    "windows-1253": "Καλημέρα – €100",
    "windows-1255": "שלום עולם – €100",
    "windows-1256": "مرحبا بالعالم – ،",
    "windows-1257": "Įlinkdama špaga – €100",
    "windows-1258": "Đà Nẵng".replace("ẵ", "ă"),
    "koi8-r": "Съешь ещё этих булок",
    "koi8-u": "Щастя, їжак, ґанок, єдність",
    "gb2312": "你好,世界",
    "gbk": "你好,世界:繁體",
    "gb18030": "你好,世界 € 𠀀",
    "big5": "你好,世界",
    "shift_jis": "こんにちは世界、テスト",
    "euc-jp": "こんにちは世界、テスト",
    "iso-2022-jp": "こんにちは世界、テスト",
    "euc-kr": "안녕하세요 세계",
    "iso-2022-kr": "안녕하세요 세계",
    "tis-620": "สวัสดีชาวโลก",
    "utf-7": f"UTF-7: {TR}",
    "utf-16": f"UTF-16: {TR} 你好",
    "utf-32": f"UTF-32: {TR} 你好",
    "cp857": f"DOS Türkçe (857): {TR}",
}
MODERN = {"us-ascii", "iso-8859-1", "iso-8859-15", "windows-1252", "windows-1251", "gb18030", "shift_jis",
          "iso-2022-jp", "big5", "euc-kr"}

UNICODE = (
    ("Emoji", "👍 🎉 🚀 ❤️", "orta"),
    ("Birleşik emoji (aile, ten rengi, bayrak)", "👨‍👩‍👧‍👦 👩🏽‍💻 🇹🇷 🏳️‍🌈", "orta"),
    ("Ayrık yazılmış Türkçe harfler (NFD)", normalize("NFD", "ğ ü ş ö ç İ"), "yuksek"),
    ("Noktalı/noktasız i çiftleri", "ISPARTA ısparta İZMİR izmir Iğdır iğdir", "yuksek"),
    ("Şapkalı harfler", "kâğıt, hâlâ, resmî, sükûnet, millî", "orta"),
    ("Türk lirası simgesi", "1.250,50 ₺ ve ₺99,90", "yuksek"),
    ("Arapça ve Türkçe aynı satırda", "Merhaba مرحبا dünya بالعالم son", "orta"),
    ("İbranice metin", "שלום עולם, bu Türkçe devamı", "dusuk"),
    ("Yön değiştiren gizli karakterler", "başla \u202eters\u202c düz \u200fsağ\u200e sol", "orta"),
    ("Sıfır genişlikli karakterler", "sı\u200bfır\u200c ge\u200dniş\ufeffli", "orta"),
    ("Bölünemez boşluk ve yumuşak tire", "10\u00a0000\u00a0TL, uzun\u00adkelime", "orta"),
    ("Akıllı tırnak ve uzun tire", "“çift” ‘tek’ – kısa — uzun … ·", "yuksek"),
    ("Çince, Japonca, Korece", "你好 こんにちは 안녕하세요", "orta"),
    ("Nadir Çince harfler (4 baytlık)", "𠀀 𠮷 𪚥", "dusuk"),
    ("Matematik harfleri (4 baytlık)", "𝐌𝐞𝐫𝐡𝐚𝐛𝐚 𝟙𝟚𝟛 ∑ ∞ ≠", "dusuk"),
    ("Azerbaycan ve Kazak harfleri", "Gəncə, Әлем, Қазақстан, Өзбекистон", "orta"),
    ("Unicode satır ayırıcıları", "bir\u2028iki\u2029üç\u0085dört", "orta"),
    ("Özel kullanım alanı karakterleri", "\ue000 \uf8ff", "dusuk"),
    ("Üst üste birleşen işaretler", "Z̸̢̛a̷̧l̵̨g̶o̴ metni", "dusuk"),
    ("Tay, Hint, Gürcü, Ermeni yazıları", "สวัสดี नमस्ते გამარჯობა Բարեւ", "dusuk"),
)


def register(r) -> None:
    add = r.add
    letters = "Bütün Türkçe harfler doğru görünmeli."

    # ── Gövde: Türkçe setler × aktarım kodlaması ───────────────────
    for charset in ("utf-8", "iso-8859-9", "windows-1254"):
        for cte in ("base64", "quoted-printable", "8bit"):
            add(f"Türkçe gövde: {charset}, {cte}", "kritik" if charset == "utf-8" else "yuksek", "ayni",
                lambda c, cs=charset, e=cte: c.msg(text(c.body(PANGRAM), cs, e)), letters)
            add(f"Türkçe HTML gövde: {charset}, {cte}", "yuksek", "ayni",
                lambda c, cs=charset, e=cte: c.msg(text(c.html(f"<p>{PANGRAM}</p>"), cs, e, "html")), letters)

    # ── Gövde: diğer karakter setleri ──────────────────────────────
    for charset, sample in SAMPLES.items():
        severity = "orta" if charset in MODERN else "dusuk"
        add(f"Gövde {charset} karakter setinde", severity, "ayni" if charset not in ("utf-7", "utf-32") else "okunur",
            lambda c, cs=charset, s=sample: c.msg(leaf(
                f"text/plain; charset={cs}",
                f"{s}\r\n\r\nKod: {c.code}\r\n{c.marker}\r\n".encode(cs))), f"Metin: {sample}")

    # ── Gövde: karakter seti yanlış ya da eksik ────────────────────
    body = lambda c: c.body(PANGRAM)  # noqa: E731
    for title, actual, label, severity in (
            ("UTF-8 metin, iso-8859-9 diye etiketli", "utf-8", "iso-8859-9", "yuksek"),
            ("UTF-8 metin, us-ascii diye etiketli", "utf-8", "us-ascii", "yuksek"),
            ("windows-1254 metin, utf-8 diye etiketli", "windows-1254", "utf-8", "yuksek"),
            ("windows-1254 metin, iso-8859-1 diye etiketli", "windows-1254", "iso-8859-1", "yuksek"),
            ("windows-1254 metin, us-ascii diye etiketli", "windows-1254", "us-ascii", "orta"),
            ("Akıllı tırnaklı windows-1254 metin, iso-8859-9 diye etiketli", "windows-1254", "iso-8859-9", "orta")):
        extra = "“akıllı tırnak” – €" if "tırnaklı" in title else PANGRAM
        add(title, severity, "okunur", lambda c, a=actual, lb=label, x=extra: c.msg(text(c.body(x), a, label=lb)),
            "Türkçe harfler bozuk görünebilir; mesaj açılmalı.")
    for title, label, severity in (
            ("Karakter seti utf8 (tiresiz) yazılmış", "utf8", "yuksek"),
            ("Karakter seti UTF_8 yazılmış", "UTF_8", "orta"),
            ("Karakter seti tırnak içinde", '"utf-8"', "orta"),
            ("Karakter seti tek tırnak içinde", "'utf-8'", "orta"),
            ("Karakter seti boş", '""', "yuksek"),
            ("Karakter seti bilinmeyen ad (x-unknown)", "x-unknown", "yuksek"),
            ("Karakter seti \"default\"", "default", "orta"),
            ("Karakter seti \"binary\"", "binary", "orta"),
            ("Karakter seti dil kodu (tr)", "tr", "orta"),
            ("Karakter seti \"unicode\"", "unicode", "orta"),
            ("Karakter seti adında boşluk", '" utf-8 "', "dusuk"),
            ("Karakter seti adı 500 karakter", "u" * 500, "dusuk")):
        add(title, severity, "okunur", lambda c, lb=label: c.msg(text(body(c), label=lb)), letters)
    for title, actual, label in (("Karakter seti latin5 yazılmış", "iso-8859-9", "latin5"),
                                 ("Karakter seti cp1254 yazılmış", "windows-1254", "cp1254"),
                                 ("Karakter seti x-mac-turkish", "mac_turkish", "x-mac-turkish")):
        add(title, "orta", "okunur", lambda c, a=actual, lb=label: c.msg(text(body(c), a, label=lb)), letters)
    add("Karakter seti yazılmamış, metin UTF-8", "yuksek", "okunur",
        lambda c: c.msg(leaf("text/plain", crlf(body(c)))), letters)
    add("Karakter seti yazılmamış, metin windows-1254", "yuksek", "okunur",
        lambda c: c.msg(leaf("text/plain", crlf(body(c).encode("windows-1254")))),
        "Türkçe harfler bozuk görünebilir; mesaj açılmalı.")
    add("İki farklı karakter seti yazılmış", "orta", "okunur",
        lambda c: c.msg(leaf("text/plain; charset=utf-8; charset=iso-8859-9", crlf(body(c)))))
    add("Düz metin ve HTML farklı karakter setlerinde", "yuksek", "ayni",
        lambda c: c.msg(multi("alternative", text(body(c), "iso-8859-9"), text(c.html(), "utf-8", subtype="html"))), letters)

    def html_meta(c, actual: str, label: str, meta: str) -> bytes:
        page = c.html(f"<p>{PANGRAM}</p>").replace(
            "<html>", f'<html><head><meta http-equiv="Content-Type" content="text/html; charset={meta}"></head>')
        content_type = "text/html" + (f"; charset={label}" if label else "")
        return c.msg(leaf(content_type, crlf(page.encode(actual))))

    add("HTML: başlıkta utf-8, meta etiketinde iso-8859-9", "yuksek", "ayni",
        lambda c: html_meta(c, "utf-8", "utf-8", "iso-8859-9"), letters)
    add("HTML: başlıkta iso-8859-9, meta etiketinde utf-8", "yuksek", "ayni",
        lambda c: html_meta(c, "iso-8859-9", "iso-8859-9", "utf-8"), letters)
    add("HTML: karakter seti yalnızca meta etiketinde", "yuksek", "okunur",
        lambda c: html_meta(c, "windows-1254", "", "windows-1254"), letters)

    # ── Bozuk UTF-8 ────────────────────────────────────────────────
    raw8 = lambda c, tail: c.msg(leaf("text/plain; charset=utf-8", crlf(c.body()) + tail + CRLF))  # noqa: E731
    for title, tail, severity in (
            ("UTF-8 metin harfin ortasında kesilmiş", "kesik ş".encode()[:-1], "orta"),
            ("UTF-8: gereğinden uzun kodlama", b"uzun \xc0\xaf \xe0\x80\xaf", "orta"),
            ("UTF-8: tek başına devam baytı", b"devam \x80\xbf bayti", "orta"),
            ("UTF-8: vekil çiftle yazılmış emoji (CESU-8)", b"vekil \xed\xa0\xbd\xed\xb8\x80", "orta"),
            ("UTF-8: hiç geçmemesi gereken baytlar (FE FF)", b"gecersiz \xfe\xff", "orta"),
            ("UTF-8 ve windows-1254 aynı gövdede", "utf8: ş, 1254: ".encode() + "ş".encode("windows-1254"), "yuksek")):
        add(title, severity, "okunur", lambda c, t=tail: raw8(c, t), "Bozuk kısım dışında metin okunmalı.")
    add("UTF-8 metin BOM ile başlıyor", "orta", "ayni",
        lambda c: c.msg(leaf("text/plain; charset=utf-8", b"\xef\xbb\xbf" + crlf(c.body()))),
        "Başta garip karakter görünmemeli.")
    add("İki kez UTF-8'e çevrilmiş metin", "orta", "ayni",
        lambda c: c.msg(text(c.body("Åžifre gÃ¼ncelleme"))), "Son satır bozuk görünür; kaynağı da öyledir.")

    # ── Unicode içerik ─────────────────────────────────────────────
    for title, sample, severity in UNICODE:
        add(f"{title}: gövdede", severity, "ayni", lambda c, s=sample: c.msg(text(c.body(s))), f"Son satır: {sample}")
        add(f"{title}: konuda", severity, "ayni" if "ayırıcı" not in title else "okunur",
            lambda c, s=sample: c.msg(text(c.body()), subject=c.subject(s)), f"Konunun sonu: {sample}")

    # ── Konu kodlaması ─────────────────────────────────────────────
    topic = "Şifre güncelleme: İçişleri çağrısı"
    subj = lambda make: lambda c: c.msg(text(c.body()), subject=c.marker.encode() + b" " + make(c))  # noqa: E731
    shown = f"Konunun sonu: {topic}"
    for charset in ("utf-8", "iso-8859-9", "windows-1254"):
        for how in ("B", "Q"):
            add(f"Türkçe konu: {charset}, {how} kodlaması", "kritik" if charset == "utf-8" else "yuksek", "ayni",
                subj(lambda c, cs=charset, h=how: words(topic, cs, h, 36)), shown, PAST_BUG)
    add("Türkçe konu ham UTF-8 (kodlanmamış)", "yuksek", "okunur", subj(lambda c: topic.encode()), shown, PAST_BUG)
    add("Türkçe konu ham windows-1254 (kodlanmamış)", "yuksek", "okunur",
        subj(lambda c: topic.encode("windows-1254")), "Mesaj açılmalı.", PAST_BUG)
    add("Konu iki kez kodlanmış (web formu hatası)", "yuksek", "ayni",
        subj(lambda c: word(word("Şifre güncelleme").decode())),
        "Konuda =?utf-8?B?…?= görünmesi kaynaktaki hatadır; mesaj açılmalı.", PAST_BUG)
    add("Konu sözcükleri Türkçe harfin ortasından bölünmüş", "yuksek", "okunur", subj(lambda c: (
        lambda d: b"=?utf-8?B?" + base64.b64encode(d[:1]) + b"?=\r\n =?utf-8?B?" + base64.b64encode(d[1:]) + b"?=")(
        topic.encode())), shown)
    add("Konu sözcükleri arasında boşluk yok", "orta", "okunur",
        subj(lambda c: word("Şifre ") + word("güncelleme")), "Konu okunur olmalı.")
    add("Konuda düz metin, kodlu sözcük, düz metin", "yuksek", "ayni",
        subj(lambda c: b"Bilgi " + word("güncelleme") + b" son"), "Boşluklar korunmalı.")
    add("Konuda iki farklı karakter seti", "orta", "ayni",
        subj(lambda c: word("Şifre ", "iso-8859-9", "Q") + b"\r\n " + word("güncelleme", "utf-8")), "Konunun sonu: Şifre güncelleme")
    add("Konu 75 karakterden uzun tek kodlu sözcük", "orta", "ayni", subj(lambda c: word(topic * 3)))
    add("Konu kodlamasında dil etiketi (utf-8*tr)", "dusuk", "okunur",
        subj(lambda c: word("Şifre güncelleme").replace(b"utf-8", b"utf-8*tr")))
    add("Konu kodlama harfi küçük (b)", "orta", "ayni",
        subj(lambda c: word("Şifre güncelleme").replace(b"?B?", b"?b?")), "Konunun sonu: Şifre güncelleme")
    add("Konu kodlaması kapanmamış (?= eksik)", "orta", "okunur", subj(lambda c: word("Şifre")[:-2]))
    add("Konu base64'ünde = işaretleri eksik", "orta", "okunur",
        subj(lambda c: b"=?utf-8?B?" + base64.b64encode("Şifre ığ".encode()).rstrip(b"=") + b"?="))
    add("Konu Q kodlamasında ham boşluk", "orta", "okunur",
        subj(lambda c: b"=?utf-8?Q?=C5=9Eifre g=C3=BCncelleme?="))
    add("Konu Q kodlamasında alt çizgi ve soru işareti", "orta", "ayni",
        subj(lambda c: b"=?utf-8?Q?dosya=5Fad=C4=B1=3F_tamam?="), "Konunun sonu: dosya_adı? tamam")
    add("Konuda bilinmeyen karakter seti", "orta", "okunur",
        subj(lambda c: word("Şifre").replace(b"utf-8", b"x-bilinmeyen")))
    add("Konuda karakter seti utf8 (tiresiz)", "orta", "okunur", subj(lambda c: word("Şifre").replace(b"utf-8", b"utf8")))
    add("Konuda boş kodlu sözcük", "dusuk", "okunur", subj(lambda c: b"=?utf-8?B??= son"))
    add("Konu kodlu sözcüğün ortasında kesilmiş", "orta", "okunur", subj(lambda c: word(topic)[:-14]))
    add("Konuda HTML karakter kodu", "dusuk", "ayni", subj(lambda c: b"&#350;ifre g&uuml;ncelleme"),
        "Kodlar olduğu gibi görünmeli.")
    add("Konu UTF-16 ile kodlanmış", "dusuk", "okunur", subj(lambda c: word("Şifre", "utf-16")))
    add("Konu iso-2022-jp ile kodlanmış", "dusuk", "ayni", subj(lambda c: word("テスト", "iso-2022-jp")), "Konunun sonu: テスト")

    # ── Gönderen adı ───────────────────────────────────────────────
    name = "Ayşe Gül Çalışkan"
    frm = lambda make: lambda c: c.msg(text(c.body()), ("From", make(c) + f" <{c.sender}>".encode()))  # noqa: E731
    who = f"Gönderen: {name}"
    for charset, how in (("utf-8", "B"), ("utf-8", "Q"), ("iso-8859-9", "Q"), ("windows-1254", "B")):
        add(f"Türkçe gönderen adı: {charset}, {how} kodlaması", "yuksek", "ayni",
            frm(lambda c, cs=charset, h=how: word(name, cs, h)), who, PAST_BUG)
    add("Türkçe gönderen adı ham UTF-8", "yuksek", "okunur", frm(lambda c: f'"{name}"'.encode()), who, PAST_BUG)
    add("Türkçe gönderen adı ham windows-1254", "yuksek", "okunur",
        frm(lambda c: f'"{name}"'.encode("windows-1254")), "Mesaj açılmalı.", PAST_BUG)
    add("Kodlu gönderen adı tırnak içinde", "yuksek", "okunur", frm(lambda c: b'"' + word(name) + b'"'),
        f"{who} (kodlu hâli görünmemeli)")
    add("Gönderen adı iki kez kodlanmış", "orta", "okunur", frm(lambda c: word(word(name).decode())))
    add("Gönderen adı ve adresi birlikte kodlanmış", "yuksek", "serbest",
        lambda c: c.msg(text(c.body()), ("From", word(f"{name} <{c.sender}>"))), "Adres kaybolmamalı.")
    add("Kodlu gönderen adında virgül", "yuksek", "ayni", frm(lambda c: word("Çalışkan, Ayşe")), "Tek gönderen görünmeli.")
    add("Gönderen adında emoji", "orta", "ayni", frm(lambda c: word("Destek 🎧")), "Gönderen: Destek 🎧")
    add("Gönderen adı Arapça", "dusuk", "ayni", frm(lambda c: word("محمد")), "Gönderen: محمد")
    add("Gönderen adı çok uzun, dört kodlu sözcük", "orta", "ayni",
        frm(lambda c: words("Öğrenci İşleri Daire Başkanlığı Kayıt Kabul ve Mezuniyet Şube Müdürlüğü Çağrı Birimi", first=8)))
    add("Alıcı adı Türkçe ve kodlu", "yuksek", "ayni",
        lambda c: c.msg(text(c.body()), ("To", words("Öğretim Görevlisi Şükrü Iğdır", first=6) + f"\r\n <{c.to}>".encode())))

    # ── Diğer ──────────────────────────────────────────────────────
    flowed = "Bu paragraf format=flowed ile yazılmıştır; satırlar boşlukla \nbiter ve istemci bunları tek paragraf \nolarak birleştirir."
    add("Akan metin (format=flowed)", "orta", "ayni",
        lambda c: c.msg(text(c.body(flowed), cte="8bit", params="; format=flowed")), "Paragraf tek parça görünmeli.")
    add("Akan metin, boşluk silinerek (delsp=yes)", "dusuk", "ayni",
        lambda c: c.msg(text(c.body("çok uzun birleş \nik kelime"), cte="8bit", params="; format=flowed; delsp=yes")),
        "\"birleşik\" bitişik görünmeli.")
    add("Akan metinde alıntı satırları", "orta", "ayni",
        lambda c: c.msg(text(c.body("> alıntı satırı \n> devam ediyor\n>> ikinci düzey"), cte="8bit", params="; format=flowed")))
    add("Türkçe metin tamamen HTML karakter koduyla", "orta", "ayni",
        lambda c: c.msg(text(c.html("<p>" + PANGRAM.encode("ascii", "xmlcharrefreplace").decode() + "</p>"), subtype="html")), PANGRAM)
    add("Dosya adı, konu ve gövde üç ayrı karakter setinde", "yuksek", "ayni",
        lambda c: PoolMessage(c.msg(multi("mixed", text(body(c), "iso-8859-9"), leaf(
            b"text/plain; charset=windows-1254;\r\n " + rfc2231("name", "çağrı.txt", "windows-1254"),
            crlf(PANGRAM.encode("windows-1254")), "base64",
            ("Content-Disposition", b"attachment;\r\n " + rfc2231("filename", "çağrı.txt", "windows-1254")))),
            subject=c.subject("Şube çağrısı")), expect={"attachments": ["çağrı.txt"]}), "Ek adı: çağrı.txt")
    add("quoted-printable Türkçe metin, satırlar tam 76 karakter", "orta", "ayni",
        lambda c: c.msg(line("Content-Type", "text/plain; charset=utf-8") + line("Content-Transfer-Encoding", "quoted-printable")
                        + CRLF + qp(crlf(c.body("ş" * 120)))), "Son satırda 120 adet ş olmalı.")
