"""pool/ek.py — Ekler: dosya türleri, dosya adları, bozuk ve çok sayıda ek."""
from __future__ import annotations

import base64
import binascii
from unicodedata import normalize

from pool import files
from pool.core import (CRLF, PAST_BUG, TR, PoolMessage, attach, b64, crlf, inline, leaf, line, multi, qp, rfc2231,
                       rfc822, text, word, words)

TXT = f"Deneme dosyası. {TR}\r\n".encode("utf-8")
CSV = "Ürün;Adet;Tutar\r\nKâğıt;12;1.250,50\r\nÇanta;3;99,90\r\n"

# (tür adı, dosya adı, içerik türü, içerik, önem)
TYPES = (
    ("PDF", "rapor.pdf", "application/pdf", lambda c: files.pdf(), "kritik"),
    ("Word (docx)", "dilekce.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
     lambda c: files.docx(), "kritik"),
    ("Excel (xlsx)", "liste.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
     lambda c: files.xlsx(), "kritik"),
    ("Eski Word (doc)", "eski.doc", "application/msword", lambda c: files.ole("doc"), "yuksek"),
    ("Eski Excel (xls)", "eski.xls", "application/vnd.ms-excel", lambda c: files.ole("xls"), "yuksek"),
    ("Eski PowerPoint (ppt)", "eski.ppt", "application/vnd.ms-powerpoint", lambda c: files.ole("ppt"), "orta"),
    ("Outlook iletisi (msg)", "ileti.msg", "application/vnd.ms-outlook", lambda c: files.ole("msg"), "orta"),
    ("LibreOffice (odt)", "belge.odt", "application/vnd.oasis.opendocument.text", lambda c: files.odt(), "orta"),
    ("RTF", "belge.rtf", "application/rtf", lambda c: files.RTF, "orta"),
    ("CSV, UTF-8", "liste.csv", "text/csv; charset=utf-8", lambda c: b"\xef\xbb\xbf" + CSV.encode(), "yuksek"),
    ("CSV, windows-1254", "liste-1254.csv", "text/csv; charset=windows-1254", lambda c: CSV.encode("windows-1254"), "yuksek"),
    ("CSV, karakter seti yazılmamış", "liste-etiketsiz.csv", "text/csv", lambda c: CSV.encode("windows-1254"), "orta"),
    ("Metin, UTF-8", "not.txt", "text/plain; charset=utf-8", lambda c: TXT, "orta"),
    ("Metin, windows-1254", "not-1254.txt", "text/plain; charset=windows-1254",
     lambda c: TXT.decode().encode("windows-1254"), "orta"),
    ("Metin, UTF-16", "not-utf16.txt", "text/plain; charset=utf-16", lambda c: TXT.decode().encode("utf-16"), "orta"),
    ("Metin, yalnızca LF satır sonlu", "linux.txt", "text/plain; charset=utf-8", lambda c: b"bir\niki\n\xc3\xbc\xc3\xa7\n", "orta"),
    ("HTML dosyası", "sayfa.html", "text/html; charset=utf-8", lambda c: c.html("<p>Bu bir ektir</p>").encode(), "yuksek"),
    ("XML", "veri.xml", "application/xml", lambda c: f'<?xml version="1.0" encoding="UTF-8"?>\n<a>{TR}</a>\n'.encode(), "orta"),
    ("JSON", "veri.json", "application/json", lambda c: f'{{"metin": "{TR}"}}\n'.encode(), "dusuk"),
    ("ZIP", "arsiv.zip", "application/zip", lambda c: files.archive({"not.txt": TXT, "klasör/çıktı.txt": TXT}), "yuksek"),
    ("Parolalı ZIP", "parolali.zip", "application/zip", lambda c: files.locked_zip(), "yuksek"),
    ("GZIP", "gunluk.log.gz", "application/gzip", lambda c: files.gz(TXT * 20), "dusuk"),
    ("TAR", "arsiv.tar", "application/x-tar", lambda c: files.tar({"not.txt": TXT}), "dusuk"),
    ("TAR.GZ", "arsiv.tar.gz", "application/gzip", lambda c: files.gz(files.tar({"not.txt": TXT})), "dusuk"),
    ("PNG resim", "resim.png", "image/png", lambda c: files.png(), "yuksek"),
    ("JPEG resim", "foto.jpg", "image/jpeg", lambda c: files.JPEG, "yuksek"),
    ("GIF resim", "resim.gif", "image/gif", lambda c: files.gif(), "orta"),
    ("BMP resim", "resim.bmp", "image/bmp", lambda c: files.bmp(), "dusuk"),
    ("TIFF resim (faks, tarama)", "tarama.tif", "image/tiff", lambda c: files.tiff(), "orta"),
    ("WebP resim", "resim.webp", "image/webp", lambda c: files.WEBP, "orta"),
    ("SVG resim", "logo.svg", "image/svg+xml", lambda c: files.SVG, "orta"),
    ("Simge (ico)", "simge.ico", "image/x-icon", lambda c: files.ico(), "dusuk"),
    ("Ses kaydı (wav)", "ses.wav", "audio/wav", lambda c: files.wav(), "orta"),
    ("Kartvizit (vcf)", "kisi.vcf", "text/vcard; charset=utf-8", lambda c: files.VCARD, "orta"),
    ("SQL betiği", "yedek.sql", "application/sql", lambda c: b"SELECT 1;\r\n-- \xc3\xa7\xc4\xb1kt\xc4\xb1\r\n", "dusuk"),
    ("Markdown", "beni-oku.md", "text/markdown; charset=utf-8", lambda c: f"# Başlık\n\n- {TR}\n".encode(), "dusuk"),
    ("PEM sertifika metni", "sertifika.crt", "application/x-x509-ca-cert",
     lambda c: b"-----BEGIN CERTIFICATE-----\r\nZGVuZW1l\r\n-----END CERTIFICATE-----\r\n", "dusuk"),
    ("Bütün bayt değerleri (0-255)", "baytlar.bin", "application/octet-stream", lambda c: bytes(range(256)) * 8, "kritik"),
)

# Dosya adları: (başlık, ad, önem, kural)
NAMES = (
    ("Türkçe harfler", "Öğrenci İşleri Çağrı Şablonu ığüşöç.pdf", "kritik", "ayni"),
    ("büyük Türkçe harfler", "İSTANBUL IĞDIR ŞIRNAK ÇORUM.PDF", "yuksek", "ayni"),
    ("ayrık yazılmış Türkçe harfler (macOS)", normalize("NFD", "ğüşiöç dosyası.pdf"), "yuksek", "ayni"),
    ("boşluklar", "yıl sonu raporu son hali.pdf", "yuksek", "ayni"),
    ("başında ve sonunda boşluk", " basta ve sonda bosluk .pdf", "dusuk", "okunur"),
    ("art arda boşluklar", "iki  bosluk   uc.pdf", "dusuk", "ayni"),
    ("noktalı virgül", "a;b;c.pdf", "yuksek", "ayni"),
    ("virgül ve eşittir", "a,b=c.pdf", "orta", "ayni"),
    ("tırnak işareti", 'ad "tirnakli".pdf', "yuksek", "ayni"),
    ("kesme işareti", "Ali'nin raporu.pdf", "orta", "ayni"),
    ("eğik çizgi", "2026/01/rapor.pdf", "yuksek", "okunur"),
    ("iki nokta (saat)", "toplanti 14:30.pdf", "orta", "ayni"),
    ("Windows'ta yasak karakterler", "a?b*c|d<e>f.pdf", "yuksek", "ayni"),
    ("Windows'ta ayrılmış ad (CON)", "CON.pdf", "orta", "ayni"),
    ("noktayla bitiyor", "rapor.", "orta", "ayni"),
    ("yalnızca uzantı", ".pdf", "orta", "ayni"),
    ("uzantı yok", "RAPOR", "orta", "ayni"),
    ("iki uzantı", "rapor.pdf.txt", "orta", "ayni"),
    ("çok noktalı", "rapor.v1.2.son.pdf", "dusuk", "ayni"),
    ("& + # @ ! karakterleri", "a&b+c#d@e!.pdf", "orta", "ayni"),
    ("yüzde işareti ve kodu", "%20indirim%C3%A7.pdf", "orta", "ayni"),
    ("köşeli ve süslü ayraç", "rapor [1] {son} (2).pdf", "dusuk", "ayni"),
    ("emoji", "rapor 📎✅.pdf", "orta", "ayni"),
    ("Çince", "报告.pdf", "dusuk", "ayni"),
    ("Arapça", "تقرير.pdf", "dusuk", "ayni"),
    ("Rusça", "Отчёт за январь.pdf", "dusuk", "ayni"),
    ("128 karakter", "u" * 124 + ".pdf", "orta", "ayni"),
    ("255 karakter", "u" * 251 + ".pdf", "yuksek", "ayni"),
    ("300 karakter", "u" * 296 + ".pdf", "orta", "okunur"),
    ("200 Türkçe harf", "ş" * 196 + ".pdf", "yuksek", "okunur"),
    ("tek harf", "a", "dusuk", "ayni"),
    ("yalnızca rakam", "2026", "dusuk", "ayni"),
)


def register(r) -> None:
    add = r.add
    opens = "Ek görünmeli ve açılmalı."
    withtext = lambda c, *parts: c.msg(multi("mixed", text(c.body()), *parts))  # noqa: E731

    # ── Dosya türleri ──────────────────────────────────────────────
    for label, name, ctype, make, severity in TYPES:
        add(f"Ek türü: {label}", severity, "ayni",
            lambda c, n=name, t=ctype, m=make: withtext(c, attach(n, m(c), t)), opens)
    add("Ek türü: eklenmiş e-posta (eml)", "yuksek", "ayni",
        lambda c: withtext(c, rfc822(c.msg(text(c.body("Ekteki mesaj"))),
                                     ("Content-Disposition", 'attachment; filename="ileti.eml"'))), opens)
    add("Ek türü: e-posta, sıradan dosya olarak", "orta", "ayni",
        lambda c: withtext(c, attach("ileti.eml", c.msg(text(c.body("Dosya olarak eklenen mesaj"))))), opens)
    add("Ek türü: winmail.dat (Outlook zengin metin)", "yuksek", "ayni",
        lambda c: withtext(c, attach("winmail.dat", files.tnef(), "application/ms-tnef")),
        "İçindeki rapor.txt dosyasına ulaşılabilmeli.")
    add("Ek türü: AppleDouble (macOS)", "orta", "ayni", lambda c: withtext(c, multi(
        "appledouble", attach("rapor.pdf", b"\x00\x05\x16\x07\x00\x02\x00\x00" + bytes(18), "application/applefile"),
        attach("rapor.pdf", files.pdf(), "application/pdf"))), "Yalnızca bir rapor.pdf görünmeli ve açılmalı.")

    # ── PDF: sahada bozulmuş ek ────────────────────────────────────
    pdf = files.pdf()
    pdf_ok = "PDF açılmalı."
    for title, cte, severity in (("quoted-printable ile", "quoted-printable", "yuksek"), ("8bit olarak", "8bit", "yuksek"),
                                 ("binary olarak", "binary", "orta")):
        add(f"PDF {title} gönderilmiş", severity, "ayni" if cte == "quoted-printable" else "serbest",
            lambda c, e=cte: withtext(c, attach("rapor.pdf", files.pdf(eol=CRLF), "application/pdf", e)), pdf_ok, PAST_BUG)
    for title, ctype, severity in (("text/plain", "text/plain; charset=utf-8", "yuksek"),
                                   ("application/octet-stream", "application/octet-stream", "yuksek"),
                                   ("application/x-pdf", "application/x-pdf", "orta"),
                                   ("application/download", "application/download", "orta"),
                                   ("image/pdf", "image/pdf", "dusuk")):
        add(f"PDF, türü {title} yazılmış", severity, "ayni",
            lambda c, t=ctype: withtext(c, attach("rapor.pdf", pdf, t)), pdf_ok, PAST_BUG)
    head = (("Content-Disposition", 'attachment; filename="rapor.pdf"'),)
    coded = lambda c, payload: withtext(c, line("Content-Type", 'application/pdf; name="rapor.pdf"')  # noqa: E731
                                        + line("Content-Transfer-Encoding", "base64") + line(*head[0]) + CRLF + payload)
    add("PDF base64'ü tek uzun satır", "yuksek", "okunur", lambda c: coded(c, base64.b64encode(files.pdf(pages=3)) + CRLF),
        pdf_ok, PAST_BUG)
    add("PDF base64'ünün sonunda = eksik", "yuksek", "okunur",
        lambda c: coded(c, b64(pdf + b"\n" * ((1 - len(pdf)) % 3)).replace(b"=", b"")), pdf_ok, PAST_BUG)
    add("PDF base64'ünün ardında düz metin var", "yuksek", "okunur",
        lambda c: coded(c, b64(pdf) + b"\r\nBu ileti virus taramasindan gecmistir.\r\n"), pdf_ok, PAST_BUG)
    add("PDF base64'ünde satır içi boşluklar", "orta", "okunur",
        lambda c: coded(c, b" " + b64(pdf).replace(CRLF, b" \r\n ") + CRLF), pdf_ok, PAST_BUG)
    add("PDF yarıda kesilmiş (kaynağında bozuk)", "orta", "ayni", lambda c: withtext(c, attach("yarim.pdf", pdf[:400], "application/pdf")),
        "Ek görünmeli; açılmaması normaldir.", PAST_BUG)
    add("Üç sayfalık PDF ve aynı PDF'in kopyası", "orta", "ayni",
        lambda c: withtext(c, attach("a.pdf", files.pdf(pages=3), "application/pdf"),
                           attach("b.pdf", files.pdf(pages=3), "application/pdf")), "İki ek de görünmeli.")

    # ── Dosya adları ───────────────────────────────────────────────
    for title, name, severity, rule in NAMES:
        add(f"Ek adı: {title}", severity, rule, lambda c, n=name: PoolMessage(
            withtext(c, attach(n, pdf, "application/pdf"))), f"Ek adı: {name if len(name) < 80 else name[:40] + '…'}")
    turkish = "Çağrı Şablonu.pdf"

    def named(c, type_params: bytes, disposition: bytes) -> bytes:
        rows = line("Content-Type", b"application/pdf" + type_params) + line("Content-Transfer-Encoding", "base64")
        if disposition:
            rows += line("Content-Disposition", disposition)
        return withtext(c, rows + CRLF + b64(pdf))

    q = lambda value: b'"' + value + b'"'  # noqa: E731
    shown = f"Ek adı: {turkish}"
    for title, type_params, disposition, severity, rule in (
            ("Ek adı RFC 2047 ile, tırnak içinde (Outlook biçimi)", b"; name=" + q(word(turkish)),
             b"attachment; filename=" + q(word(turkish)), "kritik", "ayni"),
            ("Ek adı RFC 2047 Q kodlamasıyla", b"; name=" + q(word(turkish, how="Q")),
             b"attachment; filename=" + q(word(turkish, how="Q")), "yuksek", "ayni"),
            ("Ek adı RFC 2047 ile, iso-8859-9", b"; name=" + q(word(turkish, "iso-8859-9", "Q")),
             b"attachment; filename=" + q(word(turkish, "iso-8859-9", "Q")), "yuksek", "ayni"),
            ("Ek adı iki kodlu sözcüğe bölünmüş", b"", b"attachment;\r\n filename=" + q(
                words("Öğrenci İşleri Şube Müdürlüğü Güz Dönemi Raporu.pdf", first=10)), "yuksek", "okunur"),
            ("Ek adı ham UTF-8", b"", b"attachment; filename=" + q(turkish.encode()), "yuksek", "okunur"),
            ("Ek adı ham windows-1254", b"", b"attachment; filename=" + q(turkish.encode("windows-1254")), "yuksek", "okunur"),
            ("Ek adı RFC 2231 ile, iso-8859-9", b"", b"attachment; " + rfc2231("filename", turkish, "iso-8859-9"), "yuksek", "ayni"),
            ("Ek adı RFC 2231 ile, dil etiketli", b"", b"attachment; " + rfc2231("filename", turkish, language="tr"), "orta", "ayni"),
            ("Ek adı RFC 2231 ile parçalara bölünmüş", b"", b"attachment;\r\n filename*0*=utf-8''%C3%87a%C4%9Fr;\r\n"
             b" filename*1*=%C4%B1%20%C5%9Eab;\r\n filename*2=lonu.pdf", "yuksek", "ayni"),
            ("Ek adı RFC 2231 parçaları karışık sırada", b"", b"attachment;\r\n filename*1*=%C4%B1%20%C5%9Eablonu.pdf;\r\n"
             b" filename*0*=utf-8''%C3%87a%C4%9Fr", "orta", "ayni"),
            ("Ek adı RFC 2231 ile, karakter seti boş", b"", b"attachment; filename*=''%C3%87a%C4%9Fr%C4%B1.pdf", "orta", "okunur"),
            ("Ek adı RFC 2231 ile, bozuk yüzde kodu", b"", b"attachment; filename*=utf-8''%C3%87a%ZZr%4.pdf", "orta", "okunur"),
            ("Ek adı iki biçimde birden (filename ve filename*)", b"", b'attachment; filename="Cagri Sablonu.pdf"; '
             + rfc2231("filename", turkish), "yuksek", "okunur"),
            ("Ek adı yalnızca Content-Type'ta", b"; " + rfc2231("name", turkish), b"attachment", "yuksek", "ayni"),
            ("Ek adı iki başlıkta farklı", b'; name="tur-adi.pdf"', b'attachment; filename="ek-adi.pdf"', "yuksek", "ayni"),
            ("Ekin adı hiçbir yerde yok", b"", b"attachment", "yuksek", "ayni"),
            ("Ekin adı boş", b'; name=""', b'attachment; filename=""', "orta", "ayni"),
            ("Ek adı tırnaksız ve boşluklu", b"", b"attachment; filename=yil sonu raporu.pdf", "yuksek", "okunur"),
            ("Ek adında kapanmayan tırnak", b"", b'attachment; filename="rapor.pdf', "yuksek", "okunur"),
            ("Ek adında kaçışsız iç tırnak", b"", b'attachment; filename="a"b".pdf"', "yuksek", "okunur"),
            ("Ek adı satıra katlanmış", b"", b'attachment; filename="uzun ad\r\n devami.pdf"', "orta", "okunur"),
            ("Ek adında sekme", b"", b'attachment; filename="a\tb.pdf"', "dusuk", "okunur"),
            ("Ek adı HTML karakter koduyla", b"", b'attachment; filename="&#199;a&#287;r&#305;.pdf"', "dusuk", "ayni"),
            ("Ek adı iki kez kodlanmış", b"", b"attachment; filename=" + q(word(word("Çağrı.pdf").decode())), "orta", "okunur"),
            ("filename parametresi iki kez", b"", b'attachment; filename="bir.pdf"; filename="iki.pdf"', "yuksek", "okunur"),
            ("Ek adı parametresi büyük harf (FILENAME)", b"", b'attachment; FILENAME="rapor.pdf"', "dusuk", "ayni")):
        look = shown if rule == "ayni" and "RFC" in title or turkish.encode() in disposition else opens
        add(title, severity, rule, lambda c, t=type_params, d=disposition: named(c, t, d), look, PAST_BUG)

    # ── Content-Disposition ────────────────────────────────────────
    for title, disposition, severity, rule in (
            ("Content-Disposition yok", b"", "yuksek", "ayni"),
            ("Content-Disposition inline yazılmış PDF", b'inline; filename="rapor.pdf"', "yuksek", "ayni"),
            ("Content-Disposition değeri bilinmiyor (ek)", b'ek; filename="rapor.pdf"', "orta", "ayni"),
            ("Content-Disposition büyük harf (ATTACHMENT)", b'ATTACHMENT; filename="rapor.pdf"', "orta", "ayni"),
            ("Content-Disposition yalnızca dosya adı", b'filename="rapor.pdf"', "yuksek", "okunur"),
            ("Content-Disposition boş", b" ", "orta", "okunur"),
            ("Boyut ve tarih bilgisi olan ek", b'attachment; filename="rapor.pdf";\r\n size=1234;\r\n '
             b'creation-date="Thu, 15 Jan 2026 07:30:00 GMT";\r\n modification-date="Thu, 15 Jan 2026 07:30:00 GMT"',
             "orta", "ayni")):
        add(title, severity, rule, lambda c, d=disposition: named(c, b'; name="rapor.pdf"', d), opens)
    add("Aynı ekte iki Content-Disposition", "orta", "okunur", lambda c: named(
        c, b'; name="rapor.pdf"', b'attachment; filename="rapor.pdf"\r\nContent-Disposition: inline'), opens)

    # ── Ek sayısı ve düzeni ────────────────────────────────────────
    numbered = lambda n: [attach(f"dosya-{i:03d}.txt", f"Dosya {i}\r\n".encode(), "text/plain") for i in range(1, n + 1)]  # noqa: E731
    for count, severity, rule in ((2, "yuksek", "ayni"), (10, "yuksek", "ayni"), (50, "orta", "ayni"),
                                  (100, "orta", "serbest"), (300, "dusuk", "serbest")):
        add(f"{count} ek", severity, rule, lambda c, n=count: withtext(c, *numbered(n)),
            f"{count} ekin hepsi bir kez görünmeli.", *((PAST_BUG,) if count == 10 else ()))
    add("Metin yok, yalnızca PDF", "yuksek", "ayni", lambda c: c.msg(attach("rapor.pdf", pdf, "application/pdf")), opens)
    add("Metin yok, yalnızca resim", "orta", "ayni", lambda c: c.msg(attach("foto.jpg", files.JPEG, "image/jpeg")), opens)
    add("Sıfır baytlık ek", "yuksek", "ayni", lambda c: withtext(c, attach("bos.txt", b"", "application/octet-stream")),
        "Boş ek görünmeli; mesaj açılmalı.")
    add("Bir baytlık ek", "dusuk", "ayni", lambda c: withtext(c, attach("bir.bin", b"\x00")), opens)
    add("Aynı adlı iki ek, içerikleri farklı", "yuksek", "ayni", lambda c: withtext(
        c, attach("rapor.txt", b"Birinci dosya\r\n"), attach("rapor.txt", b"Ikinci dosya\r\n")), "İki ek de açılmalı.", PAST_BUG)
    add("Adları yalnızca harf büyüklüğünde ayrılan iki ek", "orta", "ayni", lambda c: withtext(
        c, attach("Rapor.txt", b"Buyuk R\r\n"), attach("rapor.txt", b"Kucuk r\r\n")), "İki ek de açılmalı.")
    add("Gövdede çağrılmayan Content-ID taşıyan ekler", "yuksek", "ayni", lambda c: withtext(
        c, attach("a.pdf", pdf, "application/pdf", "base64", ("Content-ID", "<ek-a@mto>")),
        attach("b.png", files.png(), "image/png", "base64", ("Content-ID", "<ek-b@mto>"))), "İki ek de görünmeli.", PAST_BUG)
    add("Aynı Content-ID'yi taşıyan iki ek", "orta", "ayni", lambda c: withtext(
        c, attach("a.pdf", pdf, "application/pdf", "base64", ("Content-ID", "<ayni@mto>")),
        attach("b.pdf", files.pdf(pages=2), "application/pdf", "base64", ("Content-ID", "<ayni@mto>"))),
        "İki ek de görünmeli.")
    add("Gömülü resim ve üç ek bir arada", "yuksek", "ayni", lambda c: c.msg(multi(
        "mixed", multi("related", text(c.html('<img src="cid:logo@mto">'), subtype="html"), inline("logo@mto", files.png())),
        attach("a.pdf", pdf, "application/pdf"), attach("b.xlsx", files.xlsx()), attach("c.txt", TXT, "text/plain; charset=utf-8"))),
        "Resim gövdede, üç dosya ek olarak görünmeli.")
    add("Ek, related bölümünün içinde kalmış", "yuksek", "ayni", lambda c: c.msg(multi(
        "related", text(c.html('<img src="cid:logo@mto">'), subtype="html"), inline("logo@mto", files.png()),
        attach("rapor.pdf", pdf, "application/pdf"))), "PDF ek olarak görünmeli.", PAST_BUG)
    add("ZIP içinde ZIP içinde ZIP", "orta", "ayni", lambda c: withtext(c, attach("ic-ice.zip", files.archive(
        {"iki.zip": files.archive({"uc.zip": files.archive({"not.txt": TXT})})}), "application/zip")), opens)
    add("Dosya türü ile uzantısı çelişiyor (png adlı PDF)", "orta", "ayni",
        lambda c: withtext(c, attach("resim.png", pdf, "application/pdf")), "Ek görünmeli.")

    # ── Eski posta sisteminden taşınmış ekler ──────────────────────
    old = "Eski sistemden taşınmış ek:"
    uu = b"begin 644 rapor.pdf\r\n" + b"".join(
        binascii.b2a_uu(pdf[i:i + 45]).rstrip(b"\n") + CRLF for i in range(0, len(pdf), 45)) + b"`\r\nend\r\n"
    add(f"{old} uuencode", "yuksek", "okunur", lambda c: withtext(
        c, leaf('application/pdf; name="rapor.pdf"', uu, "x-uuencode", head[0])), opens, PAST_BUG)
    add(f"{old} tür ve ad yok", "yuksek", "ayni", lambda c: withtext(c, leaf(None, pdf)), "İçerik kaybolmamalı.", PAST_BUG)
    add(f"{old} tür \"application\" (yarım)", "yuksek", "okunur", lambda c: withtext(
        c, leaf('application; name="rapor.pdf"', pdf, "base64", head[0])), opens, PAST_BUG)
    add(f"{old} ad kodsuz DOS karakterleriyle", "yuksek", "okunur", lambda c: withtext(
        c, leaf("application/octet-stream", pdf, "base64",
                ("Content-Disposition", b'attachment; filename="' + "Çağrı.pdf".encode("cp857") + b'"'))), opens, PAST_BUG)
    add(f"{old} BinHex dosya", "dusuk", "ayni", lambda c: withtext(
        c, attach("rapor.hqx", b"(This file must be converted with BinHex 4.0)\r\n:$f*TEQKPH#edFQ8!!!:\r\n",
                  "application/mac-binhex40", "7bit")), "Ek görünmeli.", PAST_BUG)
    add(f"{old} ad satırı sekmeyle katlanmış ve kodsuz Türkçe", "yuksek", "okunur", lambda c: withtext(
        c, leaf("application/octet-stream", pdf, "base64", ("Content-Disposition", b"attachment;\r\n\tfilename=\""
                + "Çağrı Şablonu.pdf".encode("windows-1254") + b'"'))), opens, PAST_BUG)
    add(f"{old} quoted-printable Word dosyası", "yuksek", "ayni", lambda c: withtext(
        c, line("Content-Type", 'application/msword; name="eski.doc"') + line("Content-Transfer-Encoding", "quoted-printable")
        + line("Content-Disposition", 'attachment; filename="eski.doc"') + CRLF + qp(files.ole("doc")) + b"=\r\n"), opens, PAST_BUG)
