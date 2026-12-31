"""pool/html.py — HTML gövde: tablolar, stil, bağlantılar, bozuk HTML, bülten kalıpları."""
from __future__ import annotations

from pool import files
from pool.core import PAST_BUG, TR, attach, crlf, inline, leaf, multi, text

ROWS = "".join(f"<tr><td>{n}</td><td>Ürün {n}</td><td align=right>{n * 10},50 ₺</td></tr>" for n in range(1, 6))
TABLE = f'<table border="1" cellpadding="4"><tr><th>No</th><th>Ürün</th><th>Tutar</th></tr>{ROWS}</table>'

EXCEL = """<style><!--table {mso-displayed-decimal-separator:"\\,"; mso-displayed-thousand-separator:"\\.";}
.xl65 {mso-number-format:"\\@"; border:.5pt solid windowtext;}
.xl66 {mso-number-format:"\\#\\,\\#\\#0\\.00"; border:.5pt solid windowtext; background:yellow;} --></style>
<table border=0 cellpadding=0 cellspacing=0 width=256 style='border-collapse:collapse;width:192pt'>
<col width=64 span=4 style='width:48pt'><tr height=20 style='height:15.0pt'>
<td height=20 class=xl65 width=64 style='height:15.0pt;width:48pt'>Şehir</td><td class=xl65 width=64>Ocak</td>
<td class=xl65 width=64>Şubat</td><td class=xl65 width=64>Toplam</td></tr>
<tr height=20><td height=20 class=xl65>Iğdır</td><td class=xl66 align=right x:num="1250.5">1.250,50</td>
<td class=xl66 align=right x:num>300</td><td class=xl66 align=right x:num="1550.5" x:fmla="=SUM(B2:C2)">1.550,50</td></tr></table>"""

WORD = """<!--[if gte mso 9]><xml><o:OfficeDocumentSettings><o:AllowPNG/></o:OfficeDocumentSettings></xml><![endif]-->
<style><!-- @font-face {font-family:Calibri; panose-1:2 15 5 2 2 2 4 3 2 4;}
p.MsoNormal {margin:0cm; font-size:11.0pt; font-family:"Calibri",sans-serif; mso-fareast-language:EN-US;} --></style>
<div class=WordSection1><p class=MsoNormal>Sayın <span style='mso-spacerun:yes'>  </span>yetkili,<o:p></o:p></p>
<p class=MsoNormal><o:p>&nbsp;</o:p></p><p class=MsoListParagraph style='text-indent:-18.0pt;mso-list:l0 level1 lfo1'>
<![if !supportLists]><span style='font-family:Symbol'>·<span style='font:7.0pt "Times New Roman"'>&nbsp;&nbsp;&nbsp;</span></span>
<![endif]>Birinci madde<o:p></o:p></p></div>"""

NEWSLETTER = """<style>@media only screen and (max-width:600px){.kutu{width:100%!important}.sutun{display:block!important;width:100%!important}}
</style><div style="display:none;max-height:0;overflow:hidden">Ön izleme metni</div>
<table role="presentation" width="100%" bgcolor="#f4f4f4"><tr><td align="center">
<table role="presentation" class="kutu" width="600" bgcolor="#ffffff" style="border-collapse:collapse">
<tr><td style="background:#0072ce;color:#fff;padding:24px;font:bold 22px Arial">Ocak bülteni</td></tr>
<tr><td><table width="100%"><tr><td class="sutun" width="50%" style="padding:12px">Sol sütun: ğüşıöç</td>
<td class="sutun" width="50%" style="padding:12px">Sağ sütun: ĞÜŞİÖÇ</td></tr></table></td></tr>
<tr><td align="center" style="padding:24px"><a href="https://ornek.test/kampanya?id=1&amp;kaynak=eposta"
style="background:#e4572e;color:#fff;padding:12px 24px;text-decoration:none;display:inline-block">İncele</a></td></tr>
<tr><td style="font-size:11px;color:#777;padding:12px">Listeden çıkmak için <a href="https://ornek.test/cik">tıklayın</a></td></tr>
</table></td></tr></table>"""

BUTTON = """<!--[if mso]><v:roundrect xmlns:v="urn:schemas-microsoft-com:vml" href="https://ornek.test/onay" arcsize="10%"
style="height:40px;v-text-anchor:middle;width:200px" fillcolor="#0072ce"><center style="color:#fff">Onayla</center></v:roundrect>
<![endif]--><!--[if !mso]><!--><a href="https://ornek.test/onay" style="background:#0072ce;color:#fff;border-radius:4px;
display:inline-block;line-height:40px;text-align:center;width:200px">Onayla</a><!--<![endif]-->"""

# (başlık, gövdeye eklenen HTML, önem, istemcide ne görülmeli)
BLOCKS = (
    ("Basit tablo", TABLE, "yuksek", "5 satırlık tablo düzgün görünmeli."),
    ("İç içe üç tablo", f"<table border=1><tr><td>Dış<table border=1><tr><td>Orta{TABLE}</td></tr></table></td></tr></table>",
     "orta", "Üç tablo da görünmeli."),
    ("Birleştirilmiş hücreler", "<table border=1><tr><th colspan=2>Başlık</th></tr><tr><td rowspan=2>A</td><td>B</td></tr>"
     "<tr><td>C</td></tr></table>", "orta", "Başlık iki sütunu kaplamalı."),
    ("Excel'den yapıştırılmış tablo", EXCEL, "yuksek", "Tablo kenarlıkları ve sarı hücreler görünmeli."),
    ("Word'den yapıştırılmış metin", WORD, "yuksek", "Madde işareti ve boşluklar doğru görünmeli."),
    ("Bülten: iki sütun, mobil uyumlu", NEWSLETTER, "yuksek", "Telefonda sütunlar alt alta gelmeli, yatay kaydırma olmamalı."),
    ("Outlook'a özel düğme (VML)", BUTTON, "yuksek", "Yalnızca bir \"Onayla\" düğmesi görünmeli."),
    ("Madde ve numara listeleri", "<ul><li>Bir<ul><li>İç madde</li></ul></li></ul><ol start=5 type=a><li>Beş</li></ol>", "orta", ""),
    ("Başlık düzeyleri", "".join(f"<h{n}>Başlık {n}</h{n}>" for n in range(1, 7)), "dusuk", ""),
    ("Yazı biçimleri", "<b>kalın</b> <i>eğik</i> <u>altı çizili</u> <s>üstü çizili</s> x<sup>2</sup> H<sub>2</sub>O", "orta", ""),
    ("Yazı tipi etiketi (font)", '<font face="Comic Sans MS" size=5 color=red>Eski biçim</font>', "dusuk", ""),
    ("Hizalama ve ortalama", "<center>Orta</center><p align=right>Sağ</p><p style='text-align:justify'>İki yana</p>", "dusuk", ""),
    ("Hazır biçimli metin (pre)", "<pre>sütun1   sütun2\n  girinti\tsekme</pre>", "orta", "Boşluklar korunmalı."),
    ("Yatay çizgi ve satır sonu", "Üst<hr width=50% noshade>Alt<br><br/>Son", "dusuk", ""),
    ("Bölünemez boşluklarla hizalama", "A&nbsp;&nbsp;&nbsp;&nbsp;B&ensp;C&emsp;D", "dusuk", ""),
    ("Sağdan sola bölüm", '<p dir="rtl" lang="ar">مرحبا بالعالم 123</p>', "orta", "Arapça satır sağa yaslı olmalı."),
    ("Türkçe büyük harf dönüşümü", '<p lang="tr" style="text-transform:uppercase">istanbul ığdır</p>', "orta",
     "\"İSTANBUL IĞDIR\" görünmeli."),
    ("Çok küçük ve çok büyük yazı", '<span style="font-size:1px">küçük</span> <span style="font-size:72pt">büyük</span>', "dusuk", ""),
    ("Koyu arka plan, açık yazı", '<div style="background:#111;color:#eee;padding:16px">Koyu kutu</div>', "orta",
     "Koyu ve açık temada okunmalı."),
    ("Koyu tema desteği (prefers-color-scheme)", "<style>:root{color-scheme:light dark}@media (prefers-color-scheme:dark)"
     "{.k{background:#000!important;color:#fff!important}}</style><p class=k style='background:#fff;color:#000'>Tema kutusu</p>", "orta", "İki temada da okunmalı."),
    ("Stil bölümü gövdenin içinde", "<style>.g{color:#c00;font-weight:bold}</style><p class=g>Kırmızı ve kalın</p>", "orta", ""),
    ("Stil dosyasına bağlantı", '<link rel="stylesheet" href="https://ornek.test/stil.css"><p>Dış stil</p>', "dusuk",
     "Dış dosya kendiliğinden yüklenmemeli."),
    ("Esnek kutu ve ızgara düzeni", '<div style="display:flex;gap:8px"><div>Bir</div><div>İki</div></div>'
     '<div style="display:grid;grid-template-columns:1fr 1fr"><div>Üç</div><div>Dört</div></div>', "dusuk", "Dört sözcük de okunmalı."),
    ("Konumlandırılmış öğe", '<div style="position:absolute;top:0;left:0;background:red">Üstte</div>', "yuksek",
     "Kutu, posta programının düğmelerini örtmemeli."),
    ("Sabit konumlu tam ekran katman", '<div style="position:fixed;inset:0;background:rgba(255,0,0,.5);z-index:99999">Katman</div>',
     "yuksek", "Katman, posta programının ekranını kaplamamalı."),
    ("Yüzen kutu (float)", '<div style="float:left;width:50%">Sol</div><div style="float:right;width:50%">Sağ</div><br clear=all>', "dusuk", ""),
    ("Hareketli stil (animation)", "<style>@keyframes y{to{opacity:.2}}.y{animation:y 1s infinite alternate}</style><p class=y>Yanıp söner</p>", "dusuk", ""),
    ("Gizli ön izleme metni", '<div style="display:none;font-size:0">Gizli ön izleme</div><p>Görünen metin</p>', "orta",
     "Gizli metin yalnızca listede görünebilir."),
    ("CSS değişkenleri", "<style>:root{--r:#080}</style><p style='color:var(--r)'>Yeşil</p>", "dusuk", ""),
    ("Çok geniş tablo (2000 piksel)", '<table width="2000" border=1><tr><td>Sol uç</td><td align=right>Sağ uç</td></tr></table>',
     "orta", "Telefonda metin okunur kalmalı."),
    ("1.000 satırlık tablo", "<table>" + "".join(f"<tr><td>{n}</td><td>satır</td></tr>" for n in range(1000)) + "</table>",
     "orta", "Son satır (999) görünmeli."),
    ("50 kat iç içe tablo", "<table><tr><td>" * 50 + "En iç" + "</td></tr></table>" * 50, "orta", "\"En iç\" yazısı görünmeli."),
    ("500 kat iç içe div", "<div>" * 500 + "En iç" + "</div>" * 500, "dusuk", "Program donmamalı."),
    # Bağlantılar
    ("Web bağlantısı", '<a href="https://ornek.test/sayfa">Bağlantı</a>', "yuksek", "Tıklanabilir olmalı."),
    ("Bağlantıda parametreler", '<a href="https://ornek.test/a?x=1&amp;y=2&amp;copy=3#bolum">Parametreli</a>', "yuksek",
     "Adresin tamamı korunmalı."),
    ("Bağlantıda kaçışsız & işareti", '<a href="https://ornek.test/a?x=1&copy=2&reg=3">Kaçışsız</a>', "orta",
     "Adres ©/® işaretine dönüşmemeli."),
    ("Bağlantıda Türkçe harf", '<a href="https://ornek.test/şifre/güncelle?ad=İğdır">Türkçe adres</a>', "orta", ""),
    ("Türkçe alan adı", '<a href="https://örnek.test/">örnek.test</a>', "orta", ""),
    ("2.000 karakterlik bağlantı", f'<a href="https://ornek.test/?a={"x" * 1978}">Uzun bağlantı</a>', "yuksek", "Adres kesilmemeli."),
    ("E-posta bağlantısı (mailto)", '<a href="mailto:destek@ornek.test?subject=%C5%9Eifre&amp;body=Merhaba%0AD%C3%BCnya">Yaz</a>', "orta",
     "Yeni mesaj \"Şifre\" konusuyla açılmalı."),
    ("Telefon bağlantısı", '<a href="tel:+905550000000">0555 000 00 00</a>', "dusuk", ""),
    ("Sayfa içi bağlantı", '<a href="#alt">Aşağı in</a>' + "<br>" * 60 + '<a name="alt">Aşağısı</a>', "dusuk", ""),
    ("Bağlantıda satır sonu", '<a href="https://ornek.test/\nbolunmus">Bölünmüş</a>', "orta", ""),
    ("Tırnaksız bağlantı adresi", "<a href=https://ornek.test/tirnaksiz>Tırnaksız</a>", "dusuk", ""),
    ("Düz yazılmış web adresi", "<p>Adres: https://ornek.test/duz?x=1 (tıklanabilir olabilir)</p>", "dusuk", ""),
    ("base etiketi ile göreli bağlantı", '<base href="https://ornek.test/kok/"><a href="sayfa">Göreli</a>', "orta", ""),
    # Bozuk HTML
    ("Kapanmamış etiketler", "<p>Bir<b>İki<i>Üç<div>Dört", "yuksek", "Dört sözcük de okunmalı."),
    ("Yanlış sırada kapanan etiketler", "<b><i>Kalın eğik</b> eğik</i> düz", "orta", ""),
    ("Kapanmamış yorum", "<p>Önce</p><!-- kapanmayan yorum <p>Sonra</p>", "yuksek", "Sonraki metin kaybolabilir; program donmamalı."),
    ("Kapanmamış özellik tırnağı", '<p title="kapanmadı>Metin</p><p>Sonraki</p>', "yuksek", "Program donmamalı."),
    ("Kapanmamış style etiketi", "<style>p{color:red}<p>Stil içinde kalan metin</p>", "yuksek", "Üstteki metin okunmalı."),
    ("Tırnaksız ve tekrarlı özellikler", "<p align=center align=left class=a class=b id=1>Çift özellik</p>", "dusuk", ""),
    ("Büyük harfli etiketler", "<P ALIGN=CENTER><FONT COLOR=BLUE>BÜYÜK</FONT></P>", "dusuk", ""),
    ("Geçersiz karakter kodları", "&bilinmeyen; &#0; &#xFFFFFF; &#128512; & tek &amp;amp;", "orta", "😀 görünmeli, gerisi metin kalmalı."),
    ("Bilinmeyen etiketler", "<ozel-etiket>İçerik</ozel-etiket><x:y>Ad alanlı</x:y>", "orta", "İçerik okunmalı."),
    ("Fazladan kapanış etiketleri", "</div></td></tr></table></p>Metin</body></html>Sonradan", "orta", ""),
    ("Tablo dışında kalan satır", "<tr><td>Yalnız satır</td></tr>", "dusuk", ""),
    ("Küçüktür işareti metinde", "<p>5 < 6 ve a<b ama c>d</p>", "orta", ""),
    ("Koşullu yorumlar iç içe", "<!--[if mso]><!--[if gte mso 9]>Outlook<![endif]--><![endif]--><p>Herkes</p>", "orta", "\"Herkes\" okunmalı."),
    ("CDATA bölümü", "<![CDATA[ Gizli mi? ]]><p>CDATA sonrası</p>", "dusuk", ""),
    ("Çerçeve sayfası (frameset)", "<frameset cols=50%,50%><frame src=a><frame src=b></frameset><noframes>Çerçevesiz metin</noframes>", "dusuk", ""),
    # Diğer öğeler
    ("Gövde içi SVG çizimi", files.SVG.decode(), "orta", ""),
    ("MathML formülü", "<math><mfrac><mi>a</mi><mi>b</mi></mfrac></math>", "dusuk", ""),
    ("Video ve ses etiketi", '<video controls poster="https://ornek.test/v.png">Video desteklenmiyor</video><audio controls></audio>', "dusuk", ""),
    ("Açılır bölüm (details)", "<details><summary>Ayrıntı</summary>Gizli bölüm</details>", "dusuk", ""),
    ("Uzak resim", '<img src="https://ornek.test/logo.png" width=120 height=40 alt="Logo metni">', "yuksek",
     "Resim izinsiz yüklenmemeli; \"Logo metni\" görünmeli."),
    ("Arka plan resmi", '<table background="https://ornek.test/a.png" style="background-image:url(https://ornek.test/b.png)">'
     "<tr><td>Arka planlı</td></tr></table>", "orta", "Resim izinsiz yüklenmemeli."),
)

QUOTES = (
    ("Banka bildirimi kalıbı", "<table width=600><tr><td><b>Hesap hareketi</b></td></tr><tr><td>Tutar: <b>1.250,50 TL</b><br>"
     "Tarih: 15.01.2026 10:30</td></tr></table>", "Tutar ve tarih doğru görünmeli."),
    ("Doğrulama kodu kalıbı", '<p>Doğrulama kodunuz:</p><p style="font:bold 32px monospace;letter-spacing:8px">482913</p>',
     "Kod tek parça kopyalanabilmeli."),
    ("Kargo takip kalıbı", '<p>Kargonuz yola çıktı.</p><ul><li>Takip no: 1234 5678 9012</li><li>Şube: Çankaya</li></ul>', ""),
    ("Fatura kalıbı", TABLE + "<p align=right><b>Genel toplam: 152,50 ₺</b></p>", "Tutarlar sağa yaslı olmalı."),
)


def register(r) -> None:
    add = r.add
    page = lambda c, extra: text(c.html(extra), subtype="html")  # noqa: E731
    for title, extra, severity, look in BLOCKS:
        add(f"HTML: {title}", severity, "ayni", lambda c, x=extra: c.msg(page(c, x)), look,
            *((PAST_BUG,) if title.startswith(("Excel", "Bülten")) else ()))
    for title, extra, look in QUOTES:
        add(f"HTML: {title}", "orta", "ayni",
            lambda c, x=extra: c.msg(multi("alternative", text(c.body()), page(c, x))), look)

    add("HTML: satır sonları yalnızca LF (base64 içinde)", "orta", "ayni", lambda c: c.msg(leaf(
        "text/html; charset=utf-8", c.html("<pre>birinci satır\nikinci satır</pre>").encode())), "İki satır alt alta görünmeli.")
    add("HTML: tamamen boş", "orta", "ayni", lambda c: c.msg(leaf("text/html; charset=utf-8", b"", "7bit")), "Konu görünmeli.")
    add("HTML: yalnızca bir resimden oluşuyor", "orta", "ayni", lambda c: c.msg(multi(
        "related", text(f'<img src="cid:afis@mto" alt="{c.marker}">', subtype="html"), inline("afis@mto", files.png(300, 200)))),
        "Resim görünmeli.")
    add("HTML: iki html ve iki body etiketi", "orta", "ayni", lambda c: c.msg(text(c.html() + c.html("<p>İkinci sayfa</p>"), subtype="html")),
        "\"İkinci sayfa\" da okunmalı.")
    for title, doctype in (("HTML5 belge türü", "<!DOCTYPE html>"),
                           ("XHTML belge türü", '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 '
                            'Transitional//EN" "http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">'),
                           ("Word'ün belge başlığı", '<html xmlns:v="urn:schemas-microsoft-com:vml" xmlns:o="urn:schemas-microsoft-com:office:office">')):
        add(f"HTML: {title}", "dusuk", "ayni", lambda c, d=doctype: c.msg(text(d + "\n" + c.html(), subtype="html")))
    add("HTML: düz metin hâli yok", "yuksek", "ayni", lambda c: c.msg(page(c, "<p>Yalnızca HTML</p>")), "Metin okunmalı.")
    add("HTML: düz metin hâli bambaşka", "orta", "ayni", lambda c: c.msg(multi(
        "alternative", text(f"Düz metin hâli farklıdır. {c.marker}\n"), page(c, "<p>HTML hâli</p>"))), "HTML hâli görünmeli.")
    add("HTML: etkileşimli sürüm de var (AMP)", "dusuk", "ayni", lambda c: c.msg(multi(
        "alternative", text(c.body()), text("<!doctype html><html amp4email><body>AMP</body></html>", subtype="x-amp-html"), page(c, ""))),
        "HTML hâli görünmeli.")
    add("HTML: 102 KB'tan büyük (Gmail kısaltma sınırı)", "yuksek", "ayni",
        lambda c: c.msg(page(c, "".join(f"<p>Paragraf {n}: {TR} {'dolgu ' * 12}</p>" for n in range(1100)) + "<p>SON PARAGRAF</p>")),
        "\"SON PARAGRAF\" görünmeli ya da \"tamamını göster\" denmeli.")
    add("HTML: tek satırda 20 KB", "yuksek", "ayni",
        lambda c: c.msg(page(c, "".join(f"<span>{n} ığüşöç </span>" for n in range(680)))), "Araya boşluk ya da ünlem girmemeli.")
    add("HTML: 8 bit ve 5.000 karakterlik satır", "yuksek", "serbest",
        lambda c: c.msg(leaf("text/html; charset=utf-8", crlf(c.html("<span>satır </span>" * 250)), "8bit")),
        "Sunucu satırı bölerse araya ünlem ya da boşluk girmemeli.")
    add("HTML: quoted-printable, bağlantı satır ortasından bölünmüş", "yuksek", "ayni",
        lambda c: c.msg(text(c.html(f'<a href="https://ornek.test/dogrula?kod={"a1b2" * 40}">Doğrula</a>'), cte="quoted-printable", subtype="html")),
        "Bağlantı tam olarak çalışmalı.")
    add("HTML: içerikte = işaretleri, quoted-printable", "orta", "ayni",
        lambda c: c.msg(text(c.html('<a href="https://ornek.test/?a=3D&b==&c=20">a=b, x==y</a>'), cte="quoted-printable", subtype="html")))
    add("HTML: tablo ve aynı tablonun Excel eki", "orta", "ayni", lambda c: c.msg(multi(
        "mixed", page(c, TABLE), attach("tablo.xlsx", files.xlsx()))), "Tablo gövdede, Excel ek olarak görünmeli.")
