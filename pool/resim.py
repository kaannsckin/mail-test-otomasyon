"""pool/resim.py — Gömülü resim: imza logoları, cid bağlantıları, istemcilere özgü düzenler."""
from __future__ import annotations

import base64

from pool import files
from pool.core import CRLF, PAST_BUG, attach, b64, crlf, inline, leaf, line, multi, rfc822, text

SIGNATURE = ('<table><tr><td><img src="cid:{0}" width=48 height=24 alt="Logo"></td><td><b>Ayşe Gül Çalışkan</b><br>'
             'Bilgi İşlem</td></tr></table>')


def register(r) -> None:
    add = r.add
    seen = "Resim gövdede görünmeli."
    page = lambda c, extra: text(c.html(extra), subtype="html")  # noqa: E731
    img = lambda cid, more="": f'<img src="cid:{cid}" alt="Resim"{more}>'  # noqa: E731
    related = lambda c, extra, *parts: c.msg(multi("related", page(c, extra), *parts))  # noqa: E731

    for label, ctype, name, make, severity in (
            ("PNG", "image/png", "r.png", files.png, "kritik"), ("JPEG", "image/jpeg", "r.jpg", lambda: files.JPEG, "yuksek"),
            ("GIF", "image/gif", "r.gif", files.gif, "orta"), ("hareketli GIF", "image/gif", "h.gif", lambda: files.gif(3), "orta"),
            ("WebP", "image/webp", "r.webp", lambda: files.WEBP, "orta"), ("SVG", "image/svg+xml", "r.svg", lambda: files.SVG, "orta"),
            ("BMP", "image/bmp", "r.bmp", files.bmp, "dusuk"), ("TIFF", "image/tiff", "r.tif", files.tiff, "dusuk")):
        add(f"Gömülü {label} resim", severity, "ayni",
            lambda c, t=ctype, n=name, m=make: related(c, img("resim@mto"), inline("resim@mto", m(), t, n)), seen)

    logo = files.png()
    one = lambda c, part, cid="resim@mto": related(c, img(cid), part)  # noqa: E731
    add("Aynı resim gövdede iki kez", "orta", "ayni",
        lambda c: related(c, img("resim@mto") + "<br>" + img("resim@mto"), inline("resim@mto", logo)), "Resim iki yerde görünmeli.")
    add("On gömülü resim", "orta", "ayni", lambda c: related(
        c, "".join(img(f"r{n}@mto") for n in range(10)), *(inline(f"r{n}@mto", files.png(20 + n, 20, (n * 25, 90, 160))) for n in range(10))),
        "On resim de görünmeli.")
    add("Content-ID açılı ayraçsız", "yuksek", "ayni",
        lambda c: one(c, inline("resim@mto", logo).replace(b"<resim@mto>", b"resim@mto")), seen, PAST_BUG)
    add("Content-ID'de @ yok", "yuksek", "ayni", lambda c: one(c, inline("resim1", logo), "resim1"), seen, PAST_BUG)
    add("cid adresinde %40 kodlu @", "orta", "ayni", lambda c: one(c, inline("resim@mto", logo), "resim%40mto"), seen)
    add("cid ile Content-ID'nin harf büyüklüğü farklı", "orta", "ayni", lambda c: one(c, inline("Resim@MTO", logo), "resim@mto"),
        "Resim görünmeyebilir; ek olarak ulaşılabilmeli.")
    add("Content-ID'de boşluk ve Türkçe harf", "orta", "okunur", lambda c: one(c, inline("resim bir ş@mto", logo), "resim bir ş@mto"),
        "Resim ya gövdede ya ek olarak görünmeli.")
    add("Content-ID alt satıra katlanmış", "orta", "ayni",
        lambda c: one(c, inline("resim@mto", logo).replace(b"Content-ID: ", b"Content-ID:\r\n ")), seen)
    add("Gövdedeki cid'in resmi mesajda yok", "yuksek", "ayni", lambda c: related(c, img("kayip@mto"), inline("baska@mto", logo)),
        "Kırık resim yerine \"Resim\" yazısı, diğer resim ek olarak görünmeli.")
    add("Gömülü resim gövdede hiç çağrılmıyor", "yuksek", "ayni", lambda c: related(c, "", inline("resim@mto", logo, name="logo.png")),
        "Resim ek olarak görünmeli.")
    add("İki resim aynı Content-ID ile", "orta", "ayni", lambda c: related(
        c, img("resim@mto"), inline("resim@mto", logo), inline("resim@mto", files.png(48, 24, (200, 40, 40)))), "Mesaj açılmalı.")
    add("İmza logosu related yerine mixed içinde", "kritik", "ayni", lambda c: c.msg(multi(
        "mixed", page(c, SIGNATURE.format("logo@mto")), inline("logo@mto", logo, name="logo.png"))), "Logo imzada görünmeli.", PAST_BUG)
    add("İmza logosu attachment diye işaretli", "yuksek", "ayni", lambda c: related(
        c, SIGNATURE.format("logo@mto"), attach("logo.png", logo, "image/png", "base64", ("Content-ID", "<logo@mto>"))),
        "Logo imzada görünmeli.", PAST_BUG)
    add("İmza logosunun türü application/octet-stream", "yuksek", "ayni", lambda c: related(
        c, SIGNATURE.format("logo@mto"), inline("logo@mto", logo, "application/octet-stream", "logo.png")),
        "Logo imzada görünmeli.", PAST_BUG)
    add("İmza logosunda Content-Disposition yok", "yuksek", "ayni", lambda c: related(
        c, SIGNATURE.format("logo@mto"), leaf('image/png; name="logo.png"', logo, "base64", ("Content-ID", "<logo@mto>"))),
        "Logo imzada görünmeli.", PAST_BUG)
    add("İmzada logo ve üç sosyal medya simgesi", "yuksek", "ayni", lambda c: related(
        c, SIGNATURE.format("logo@mto") + "".join(img(f"s{n}@mto", " width=16") for n in range(3)), inline("logo@mto", logo),
        *(inline(f"s{n}@mto", files.png(16, 16, (60 * n, 80, 200))) for n in range(3))), "Dört resim de görünmeli.", PAST_BUG)
    add("Resmin türü yanlış (PNG, image/jpeg diye)", "orta", "ayni", lambda c: one(c, inline("resim@mto", logo, "image/jpeg", "r.jpg")), seen)
    add("Resmin türü image/jpg yazılmış", "orta", "ayni", lambda c: one(c, inline("resim@mto", files.JPEG, "image/jpg", "r.jpg")), seen)
    add("Resmin adı yok", "orta", "ayni", lambda c: one(c, inline("resim@mto", logo)), seen)
    add("Resim Content-Location ile bağlı (cid yok)", "dusuk", "ayni", lambda c: c.msg(multi(
        "related", page(c, '<img src="https://ornek.test/logo.png" alt="Resim">'),
        leaf("image/png", logo, "base64", ("Content-Location", "https://ornek.test/logo.png")))), "Resim ya gövdede ya ek olarak görünmeli.")
    add("Resim gövdenin içinde (data: adresi)", "yuksek", "ayni", lambda c: c.msg(page(
        c, f'<img alt="Resim" src="data:image/png;base64,{base64.b64encode(logo).decode()}">')), "Bazı programlar göstermeyebilir.")
    add("60 KB'lık data: resmi", "orta", "ayni", lambda c: c.msg(page(
        c, f'<img alt="Resim" src="data:image/bmp;base64,{base64.b64encode(files.bmp() + c.rng().randbytes(45000)).decode()}">')),
        "Mesaj açılmalı.")
    add("Resim adında Türkçe harf", "orta", "ayni", lambda c: related(c, img("resim@mto"), attach(
        "şirket logosu.png", logo, "image/png", "base64", ("Content-ID", "<resim@mto>"), disposition="inline")), seen)
    add("related, alternative'in içinde (doğru düzen)", "yuksek", "ayni", lambda c: c.msg(multi(
        "alternative", text(c.body()), multi("related", page(c, img("resim@mto")), inline("resim@mto", logo)))), seen)
    add("alternative, related'ın içinde (Outlook düzeni)", "yuksek", "ayni", lambda c: c.msg(multi(
        "related", multi("alternative", text(c.body()), page(c, img("resim@mto"))), inline("resim@mto", logo))), seen)
    add("Outlook biçimi cid (image001.png@01DC…)", "yuksek", "ayni", lambda c: c.msg(multi(
        "related", multi("alternative", text(c.body()), page(c, img("image001.png@01DC8A6B.4F2E1D30"))),
        leaf('image/png; name="image001.png"', logo, "base64", ("Content-Description", "image001.png"),
             ("Content-Disposition", 'inline; filename="image001.png"; size=120'), ("Content-ID", "<image001.png@01DC8A6B.4F2E1D30>")))), seen)
    add("Gmail biçimi cid (ii_… ve X-Attachment-Id)", "orta", "ayni", lambda c: one(c, inline(
        "ii_mk1abc0", logo, "image/png", "logo.png", ("X-Attachment-Id", "ii_mk1abc0")), "ii_mk1abc0"), seen)
    add("Thunderbird biçimi cid (part1.…)", "orta", "ayni", lambda c: one(c, inline(
        "part1.AbC0dEf1.2GhI3jKl@deneme.test", logo), "part1.AbC0dEf1.2GhI3jKl@deneme.test"), seen)
    add("Apple Mail düzeni: metin, resim, metin", "yuksek", "ayni", lambda c: c.msg(multi(
        "mixed", page(c, "<p>Resimden önce</p>"), leaf('image/png; name="foto.png"', logo, "base64", ("Content-Disposition", 'inline; filename="foto.png"')),
        text("<html><body>Resimden sonra</body></html>", subtype="html"))), "Metin, resim, metin sırası korunmalı.")
    add("iPhone düzeni: yalnızca satır içi fotoğraf", "orta", "ayni", lambda c: c.msg(multi(
        "mixed", text(c.body()), leaf('image/jpeg; name="IMG_0001.JPG"', files.JPEG, "base64", ("Content-Disposition", "inline; filename=IMG_0001.JPG"),
                                      ("X-Apple-Content-Length", "307")), text("\niPhone'umdan gönderildi\n"))), "Fotoğraf görünmeli.")
    add("Satır içi PDF (inline)", "orta", "ayni", lambda c: related(
        c, '<a href="cid:belge@mto">Belge</a>', inline("belge@mto", files.pdf(), "application/pdf", "belge.pdf")), "PDF'e ulaşılabilmeli.")
    add("Gömülü resim ve aynı resim ek olarak", "orta", "ayni", lambda c: c.msg(multi(
        "mixed", multi("related", page(c, img("resim@mto")), inline("resim@mto", logo)), attach("logo.png", logo, "image/png"))),
        "Resim gövdede ve ek olarak görünmeli.")
    add("İletilen mesajın içindeki gömülü resim", "yuksek", "ayni", lambda c: c.msg(multi(
        "mixed", text(c.body()), rfc822(related(c, img("ic@mto"), inline("ic@mto", logo))))), "Ekteki mesaj açılınca resim görünmeli.")
    add("Resmin yalnızca CSS'te kullanılması (url(cid:))", "dusuk", "ayni", lambda c: related(
        c, '<div style="background:url(cid:resim@mto);width:48px;height:24px"></div>', inline("resim@mto", logo)),
        "Resim ya arka planda ya ek olarak görünmeli.")
    add("Tıklanabilir gömülü resim", "orta", "ayni", lambda c: related(
        c, f'<a href="https://ornek.test/">{img("resim@mto")}</a>', inline("resim@mto", logo)), "Resme tıklanınca bağlantı açılmalı.")
    add("Resim haritası (usemap)", "dusuk", "ayni", lambda c: related(
        c, img("resim@mto", ' usemap="#h"') + '<map name=h><area shape=rect coords="0,0,24,24" href="https://ornek.test/a"></map>', inline("resim@mto", logo)))
    add("1 x 1 piksel saydam resim", "dusuk", "ayni", lambda c: one(c, inline("resim@mto", files.png(1, 1, (0, 0, 0, 0)))), "Mesaj normal görünmeli.")
    add("Çok yüksek çözünürlük (12.000 x 12.000)", "yuksek", "ayni", lambda c: one(c, inline("resim@mto", files.png_mono(12000))),
        "Program donmamalı.")
    add("Verisi bozuk PNG", "orta", "ayni", lambda c: one(c, inline("resim@mto", logo[:40] + b"\xff\xff" + logo[42:])), "Kırık resim görünmeli, mesaj açılmalı.")
    add("Yarıda kesilmiş JPEG", "orta", "ayni", lambda c: one(c, inline("resim@mto", files.JPEG[:150], "image/jpeg")), "Mesaj açılmalı.")
    add("Sıfır baytlık resim", "orta", "ayni", lambda c: one(c, inline("resim@mto", b"")), "Mesaj açılmalı.")
    add("Resmin base64'ü 60 karakterlik satırlarla", "dusuk", "ayni", lambda c: one(
        c, line("Content-Type", "image/png") + line("Content-Transfer-Encoding", "base64") + line("Content-ID", "<resim@mto>") + CRLF + b64(logo, 60)), seen)
    add("Genişlik ve yükseklik oranı bozuk verilmiş", "dusuk", "ayni", lambda c: related(
        c, img("resim@mto", " width=400 height=20"), inline("resim@mto", logo)))
    add("Ekran yoğunluğuna göre resim (srcset)", "dusuk", "ayni", lambda c: related(
        c, img("resim@mto", ' srcset="cid:buyuk@mto 2x"'), inline("resim@mto", logo), inline("buyuk@mto", files.png(96, 48))), "En az bir resim görünmeli.")
    add("Düz metin hâlinde [cid:…] yazısı (Outlook)", "dusuk", "ayni", lambda c: c.msg(multi(
        "related", multi("alternative", text(c.body("[cid:resim@mto]")), page(c, img("resim@mto"))), inline("resim@mto", logo))), seen)
    add("Resimli HTML 8 bit, sınır tek harf", "orta", "ayni", lambda c: c.msg(multi(
        "related", leaf("text/html; charset=utf-8", crlf(c.html(img("resim@mto"))), "8bit"), inline("resim@mto", logo), boundary="r")), seen)
