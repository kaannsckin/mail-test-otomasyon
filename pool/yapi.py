"""pool/yapi.py — Bozuk yapı: MIME sınırları, parça düzeni, aktarım kodlaması, satır sonları."""
from __future__ import annotations

import base64
import binascii

from pool import files
from pool.core import (CRLF, OWN_CONNECTION, PAST_BUG, TR, attach, b64, crlf, inline, leaf, line, multi,
                       qp, rfc822, text)

NOTE = "İkinci parça: küçük bir metin dosyası.\r\n".encode("utf-8")


def _note(name: str = "not.txt") -> bytes:
    return attach(name, NOTE, "text/plain; charset=utf-8")


def _raw_multi(content_type: str, body: bytes) -> bytes:
    return line("Content-Type", content_type) + CRLF + body


def _two(c, boundary: str, used: str = "", **kw) -> bytes:
    """Metin + ek; başlıkta ``boundary``, gövdede ``used`` sınırı."""
    entity = multi("mixed", text(c.body()), _note(), boundary=used or boundary, **kw)
    return entity.replace(f'boundary="{used or boundary}"'.encode(), f'boundary="{boundary}"'.encode(), 1)


def _header_boundary(c, declared: bytes, used: str) -> bytes:
    """``boundary=`` parametresi olduğu gibi yazılır."""
    entity = multi("mixed", text(c.body()), _note(), boundary=used)
    return entity.replace(f'boundary="{used}"'.encode(), declared, 1)


def _nest(entity: bytes, depth: int) -> bytes:
    for level in range(depth):
        entity = multi("mixed", entity, boundary=f"seviye_{level}_x")
    return entity


def register(r) -> None:
    add = r.add
    both = "Metin ve ek görünmeli."

    # ── Sınır (boundary) hataları ──────────────────────────────────
    add("Kapanış sınırı yok", "yuksek", "okunur",
        lambda c: c.msg(multi("mixed", text(c.body()), _note(), close=False)), both)
    add("Sınır tanımlı ama gövdede hiç sınır satırı yok", "yuksek", "okunur",
        lambda c: c.msg(_raw_multi('multipart/mixed; boundary="hic-yok"', crlf(c.body()))),
        "Metin kaybolmamalı.")
    add("boundary parametresi yok", "yuksek", "okunur",
        lambda c: c.msg(_header_boundary(c, b"x-bos=1", "sinir_1")), "Metin kaybolmamalı.")
    add("boundary parametresi boş", "orta", "okunur",
        lambda c: c.msg(_header_boundary(c, b'boundary=""', "sinir_2")), "Metin kaybolmamalı.")
    add("Başlıktaki sınır gövdedekinden farklı", "yuksek", "okunur",
        lambda c: c.msg(_two(c, "basliktaki", "govdedeki")), "Metin kaybolmamalı.")
    add("Sınırda büyük/küçük harf farkı", "orta", "okunur",
        lambda c: c.msg(_two(c, "SINIR-ABC", "sinir-abc")), "Metin kaybolmamalı.")
    add("Sınır 70 karakter (izin verilen en uzun)", "orta", "ayni",
        lambda c: c.msg(_two(c, "s" * 70)), both)
    add("Sınır 200 karakter (izin verilenden uzun)", "orta", "okunur",
        lambda c: c.msg(_two(c, "s" * 200)), both)
    add("Sınırın içinde boşluk var", "orta", "ayni", lambda c: c.msg(_two(c, "iki kelime sinir")), both)
    add("Sınırda izin verilen bütün özel karakterler", "orta", "ayni",
        lambda c: c.msg(_two(c, "a'()+_,-./:=?b")), both)
    add("Sınır tırnaksız yazılmış ve = içeriyor", "yuksek", "okunur",
        lambda c: c.msg(_header_boundary(c, b"boundary==_parca_1", "=_parca_1")), both)
    add("Sınır tırnaksız yazılmış ve iki nokta içeriyor", "orta", "okunur",
        lambda c: c.msg(_header_boundary(c, b"boundary=parca:1:2", "parca:1:2")), both)
    add("Sınır boşlukla bitiyor", "dusuk", "okunur", lambda c: c.msg(_two(c, "sonda-bosluk ")), both)
    add("Sınır satırlarının sonunda boşluk var", "orta", "ayni",
        lambda c: c.msg(_two(c, "dolgulu").replace(b"--dolgulu\r\n", b"--dolgulu   \r\n")), both)
    add("Sınır satırlarının sonunda sekme var", "dusuk", "ayni",
        lambda c: c.msg(_two(c, "sekmeli").replace(b"--sekmeli\r\n", b"--sekmeli\t\r\n")), both)
    add("İç sınır dış sınırın devamı (abc / abcd)", "yuksek", "ayni",
        lambda c: c.msg(multi("mixed", multi("alternative", text(c.body()), text(c.html(), subtype="html"),
                                             boundary="abcd"), _note(), boundary="abc")),
        "Metin, HTML hâli ve ek görünmeli.")
    add("İç ve dış sınır aynı", "yuksek", "okunur",
        lambda c: c.msg(multi("mixed", multi("alternative", text(c.body()), text(c.html(), subtype="html"),
                                             boundary="ayni"), _note(), boundary="ayni")),
        "Metin kaybolmamalı.")
    add("Sınır tirelerle başlıyor (Java Mail biçimi)", "yuksek", "ayni",
        lambda c: c.msg(_two(c, "----=_Part_1_1234.5678")), both)
    add("Metinde sınırla başlayan ama devamı farklı satır", "orta", "okunur",
        lambda c: c.msg(multi("mixed", text(c.body("--kisa-ve-devami\nBu satır sınır değildir."), cte="8bit"),
                              _note(), boundary="kisa")), both)
    add("Metinde -- ile başlayan satırlar", "orta", "ayni",
        lambda c: c.msg(multi("mixed", text(c.body("--\n-- \n--- kesik çizgi\n--baska-sinir--"), cte="8bit"),
                              _note())), both)
    add("Sınır, metnin son satırına yapışık", "orta", "okunur",
        lambda c: c.msg(multi("mixed", text(c.body() + "yapışık", cte="8bit"), _note(), boundary="yapisik")
                        .replace("yapışık\r\n--yapisik".encode(), "yapışık--yapisik".encode(), 1)),
        "Metin kaybolmamalı.")
    add("Kapanış sınırı iki kez yazılmış", "dusuk", "ayni",
        lambda c: c.msg(_two(c, "cift") + b"--cift--\r\n"), both)
    add("Kapanış sınırından sonra bir parça daha", "orta", "okunur",
        lambda c: c.msg(_two(c, "gec") + b"--gec\r\n" + _note("gec-kalan.txt") + b"\r\n--gec--\r\n"), both)
    add("Çok parçalı ileti ama hiç parça yok", "orta", "okunur",
        lambda c: c.msg(_raw_multi('multipart/mixed; boundary="bos"', b"--bos--\r\n")),
        "Konu görünmeli, gövde boş olmalı.")
    add("Tek parçalı multipart/mixed", "orta", "ayni", lambda c: c.msg(multi("mixed", text(c.body()))))
    add("Parçanın başlıkları yok (boş satırla başlıyor)", "yuksek", "ayni",
        lambda c: c.msg(multi("mixed", CRLF + crlf(c.body().replace(TR, "ASCII")
                                                   .encode("ascii", "replace")), _note())), both)
    add("Parça başlığı ile metin arasında boş satır yok", "yuksek", "okunur",
        lambda c: c.msg(multi("mixed", b"Content-Type: text/plain; charset=utf-8\r\n" + crlf(c.body()), _note())),
        "Metin kaybolmamalı.")
    add("İlk sınırdan önce uzun açıklama metni", "orta", "ayni",
        lambda c: c.msg(multi("mixed", text(c.body()), _note(),
                              preamble=b"This is a multi-part message in MIME format.\r\n" * 40)),
        "Açıklama metni gösterilmemeli.")
    add("Son sınırdan sonra metin", "orta", "ayni",
        lambda c: c.msg(multi("mixed", text(c.body()), _note(), epilogue=b"Sinirdan sonraki metin\r\n" * 5)),
        "Sondaki metin gösterilmeyebilir.")
    add("İlk sınırdan önce Türkçe ham metin", "dusuk", "okunur",
        lambda c: c.msg(multi("mixed", text(c.body()), _note(), preamble=TR.encode("utf-8"))), both)
    add("Sınır RFC 2231 ile iki parçaya bölünmüş", "orta", "ayni",
        lambda c: c.msg(_header_boundary(c, b'boundary*0="bolun";\r\n boundary*1="mus_sinir"', "bolunmus_sinir")), both)
    add("Sınır karakter seti etiketli (boundary*=)", "dusuk", "ayni",
        lambda c: c.msg(_header_boundary(c, b"boundary*=us-ascii''etiketli_sinir", "etiketli_sinir")), both)
    add("İki farklı boundary parametresi", "yuksek", "okunur",
        lambda c: c.msg(_header_boundary(c, b'boundary="birinci"; boundary="ikinci"', "birinci")), both)
    add("Sınırda Türkçe harf", "orta", "okunur", lambda c: c.msg(_two(c, "sınır-ğüş")), "Metin kaybolmamalı.")
    add("Sınır tek tırnak içinde", "orta", "okunur",
        lambda c: c.msg(_header_boundary(c, b"boundary='tek_tirnak'", "tek_tirnak")), "Metin kaybolmamalı.")
    add("Sınırda kaçışlı tırnak", "dusuk", "okunur",
        lambda c: c.msg(_header_boundary(c, b'boundary="kac\\"is"', 'kac"is')), "Metin kaybolmamalı.")
    add("boundary satırı katlanmış", "orta", "ayni",
        lambda c: c.msg(_two(c, "katli_sinir").replace(b"; boundary=", b";\r\n\tboundary=", 1)), both)

    # ── Content-Type hataları ──────────────────────────────────────
    ascii_body = lambda c: crlf(c.body().encode("ascii", "replace"))  # noqa: E731
    add("Content-Type başlığı yok", "yuksek", "ayni", lambda c: c.msg(leaf(None, ascii_body(c), None)))
    add("Content-Type boş", "orta", "okunur", lambda c: c.msg(leaf("", ascii_body(c), None)))
    add("Content-Type yalnızca \"text\" (alt tür yok)", "orta", "okunur",
        lambda c: c.msg(leaf("text", ascii_body(c), None)))
    add("Content-Type sonunda fazladan noktalı virgül", "orta", "ayni",
        lambda c: c.msg(text(c.body(), params=";")))
    add("Content-Type iki kez yazılmış (metin ve HTML)", "yuksek", "okunur",
        lambda c: c.msg(line("Content-Type", "text/plain; charset=utf-8") + text(c.body(), subtype="html")),
        "Metin kaybolmamalı.")
    add("Bilinmeyen içerik türü (x-ozel/x-veri)", "orta", "ayni",
        lambda c: c.msg(multi("mixed", text(c.body()), attach("veri.ozel", b"\x00\x01veri\xff" * 20, "x-ozel/x-veri"))),
        "Bilinmeyen dosya ek olarak görünmeli.")
    add("Düz metin, HTML diye etiketlenmiş", "orta", "ayni", lambda c: c.msg(text(c.body(), subtype="html")),
        "Metin tek paragraf gibi görünebilir ama okunmalı.")
    add("HTML içerik, düz metin diye etiketlenmiş", "orta", "ayni", lambda c: c.msg(text(c.html())),
        "HTML etiketleri metin olarak görünmeli.")
    add("Bilinmeyen çok parçalı tür (multipart/x-ozel)", "orta", "ayni",
        lambda c: c.msg(multi("x-ozel", text(c.body()), _note())), both)
    add("Çok parçalı iletinin tamamı base64 diye etiketli ama değil", "yuksek", "okunur",
        lambda c: c.msg(line("Content-Transfer-Encoding", "base64") + _two(c, "etiket64")), both)
    add("Çok parçalı iletinin tamamı gerçekten base64 kodlu", "yuksek", "serbest",
        lambda c: c.msg(_raw_multi('multipart/mixed; boundary="ic64"\r\nContent-Transfer-Encoding: base64',
                                   b64(_two(c, "ic64").partition(b"\r\n\r\n")[2]))))
    add("Çok parçalı ileti quoted-printable diye etiketli", "orta", "okunur",
        lambda c: c.msg(line("Content-Transfer-Encoding", "quoted-printable") + _two(c, "etiketqp")), both)
    add("MIME-Version yok ama ileti çok parçalı", "yuksek", "okunur",
        lambda c: c.msg(_two(c, "surumsuz"), mime=False), both)
    add("MIME-Version 2.0 yazılmış", "dusuk", "okunur",
        lambda c: c.msg(_two(c, "surum2"), ("MIME-Version", "2.0")), both)
    add("MIME-Version satırında açıklama var", "dusuk", "ayni",
        lambda c: c.msg(_two(c, "yorumlu"), ("MIME-Version", "1.0 (Eski Istemci 3.2)")), both)
    add("Content-Type içinde açıklama (parantez)", "dusuk", "ayni",
        lambda c: c.msg(leaf("text/plain (duz metin); charset=utf-8", crlf(c.body()))))
    add("Content-Type tamamen büyük harf", "orta", "ayni",
        lambda c: c.msg(leaf("TEXT/PLAIN; CHARSET=UTF-8", crlf(c.body()))))
    add("Content-Type parametreleri arasında noktalı virgül yok", "orta", "okunur",
        lambda c: c.msg(leaf("text/plain charset=utf-8 format=fixed", crlf(c.body()))))
    add("Content-Type değeri sekme ile katlanmış", "orta", "ayni",
        lambda c: c.msg(leaf("text/plain;\r\n\tcharset=utf-8;\r\n\tformat=fixed", crlf(c.body()))))
    add("Content-Type parametresinde eşittir çevresinde boşluk", "orta", "okunur",
        lambda c: c.msg(leaf("text/plain; charset = utf-8", crlf(c.body()))))

    # ── Parça düzeni ───────────────────────────────────────────────
    html = lambda c, extra="": text(c.html(extra), subtype="html")  # noqa: E731
    add("alternative: önce HTML sonra düz metin (ters sıra)", "orta", "ayni",
        lambda c: c.msg(multi("alternative", html(c), text(c.body()))),
        "HTML ya da düz metin hâli okunmalı.")
    add("alternative: düz metin, zengin metin ve HTML", "orta", "ayni",
        lambda c: c.msg(multi("alternative", text(c.body()), text(f"<bold>{c.marker}</bold> {TR}", subtype="enriched"),
                              html(c))), "HTML hâli görünmeli.")
    add("alternative içinde yalnızca HTML", "orta", "ayni", lambda c: c.msg(multi("alternative", html(c))))
    add("alternative: düz metin hâli boş, HTML dolu", "yuksek", "ayni",
        lambda c: c.msg(multi("alternative", text("\n"), html(c))), "Mesaj boş görünmemeli.")
    add("alternative: HTML hâli boş, düz metin dolu", "yuksek", "ayni",
        lambda c: c.msg(multi("alternative", text(c.body()), text("", subtype="html"))),
        "Mesaj boş görünebilir; düz metin hâli kaybolmamalı.")
    add("Ek, alternative bölümünün içinde", "yuksek", "ayni",
        lambda c: c.msg(multi("alternative", text(c.body()), html(c), _note())), "Ek görünmeli.")
    add("Metin, ek, metin sırası", "yuksek", "ayni",
        lambda c: c.msg(multi("mixed", text(c.body()), _note(), text(f"Ekten sonraki ikinci metin. {c.marker} {TR}\n"))),
        "Ekten sonraki metin de görünmeli.")
    add("Ek en başta, metin en sonda", "yuksek", "ayni",
        lambda c: c.msg(multi("mixed", _note(), text(c.body()))), both)
    add("Arka arkaya beş metin parçası", "orta", "ayni",
        lambda c: c.msg(multi("mixed", text(c.body()), *(text(f"Metin parçası {n}. {TR}\n") for n in range(2, 6)))),
        "Beş metnin hepsi görünmeli.")
    add("Düz metinden sonra HTML parça (mixed)", "orta", "ayni",
        lambda c: c.msg(multi("mixed", text(c.body()), html(c, "<p>HTML bölümü</p>"))), "İki bölüm de görünmeli.")
    add("related: asıl gövde start ile ikinci parça gösterilmiş", "orta", "ayni",
        lambda c: c.msg(multi("related", inline("resim@mto", files.png()),
                              leaf("text/html; charset=utf-8", crlf(c.html('<img src="cid:resim@mto">')), "base64",
                                   ("Content-ID", "<govde@mto>")), params='; start="<govde@mto>"; type="text/html"')),
        "Metin ve resim görünmeli.")
    add("related içinde HTML yok, yalnızca metin ve resim", "orta", "ayni",
        lambda c: c.msg(multi("related", text(c.body()), inline("resim@mto", files.png()))),
        "Metin ve resim (ek olarak da olabilir) görünmeli.")
    add("multipart/digest (parçalar türsüz mesaj)", "orta", "ayni",
        lambda c: c.msg(multi("mixed", text(c.body()), multi("digest", *(
            CRLF + c.headers(("Subject", f"Ozet {n}")) + text(f"Özet mesajı {n}: {TR}\n") for n in (1, 2, 3))))),
        "Üç mesaj da açılabilmeli.")
    add("multipart/parallel", "dusuk", "ayni", lambda c: c.msg(multi("parallel", text(c.body()), _note())), both)
    for depth, severity, rule in ((5, "orta", "ayni"), (20, "orta", "ayni"), (60, "yuksek", "serbest"),
                                  (200, "yuksek", "serbest")):
        add(f"{depth} kat iç içe çok parçalı yapı", severity, rule,
            lambda c, d=depth: c.msg(_nest(text(c.body()), d)), "Sunucu ve istemci donmamalı.")
    for count, severity, rule in ((100, "orta", "ayni"), (500, "orta", "serbest")):
        add(f"{count} küçük metin parçası", severity, rule,
            lambda c, n=count: c.msg(multi("mixed", text(c.body()), *(text(f"Parça {i}\n", cte="7bit")
                                                                      for i in range(2, n + 1)))),
            "Sunucu ve istemci donmamalı.")

    def nested(c) -> bytes:
        third = rfc822(c.msg(text(c.body("Üçüncü kat"))))
        second = rfc822(c.msg(multi("mixed", text(c.body("İkinci kat")), third)))
        return c.msg(multi("mixed", text(c.body()), second))

    add("Mesaj içinde mesaj içinde mesaj", "orta", "ayni", nested, "İçteki iki mesaj da açılabilmeli.")
    add("Eklenmiş mesaj base64 ile kodlanmış", "yuksek", "okunur",
        lambda c: c.msg(multi("mixed", text(c.body()), leaf("message/rfc822", c.msg(text(c.body("Ekteki mesaj")))))),
        "Ekteki mesaj açılabilmeli.")
    add("Bölünmüş mesajın ilk yarısı (message/partial)", "dusuk", "serbest",
        lambda c: c.msg(leaf(f'message/partial; id="bolum@{c.domain}"; number=1; total=2',
                             c.msg(text(c.body())), "7bit")))
    add("İçeriği dışarıda duran ek (message/external-body)", "dusuk", "okunur",
        lambda c: c.msg(multi("mixed", text(c.body()), leaf(
            'message/external-body; access-type=URL; URL="http://ornek.test/dosya.txt"',
            b"Content-Type: text/plain\r\nContent-ID: <disarida@mto>\r\n\r\n", None))))
    add("İçi boş eklenmiş mesaj", "orta", "okunur",
        lambda c: c.msg(multi("mixed", text(c.body()), leaf("message/rfc822", b"", None))))
    add("Gövde yok (yalnızca başlıklar)", "yuksek", "okunur", lambda c: c.headers() + CRLF,
        "Konu görünmeli, gövde boş olmalı.")
    add("Başlıklar bitince boş satır yok, metin hemen başlıyor", "yuksek", "okunur",
        lambda c: c.headers() + b"Content-Type: text/plain; charset=utf-8\r\n" + crlf(c.body()),
        "Metin kaybolmamalı.")
    add("Mesaj boş satırla başlıyor, başlıklar gövdeye düşüyor", "yuksek", "serbest",
        lambda c: CRLF + c.msg(text(c.body())))
    add("İlk parça sıfır bayt, asıl metin ikinci parçada", "orta", "ayni",
        lambda c: c.msg(multi("mixed", leaf("text/plain; charset=utf-8", b"", "7bit"), text(c.body()))),
        "Mesaj boş görünmemeli.")

    # ── Aktarım kodlaması (Content-Transfer-Encoding) ──────────────
    data = lambda c, extra="": crlf(c.body(extra))  # noqa: E731
    plain = "text/plain; charset=utf-8"
    add("Bilinmeyen aktarım kodlaması (x-ozel)", "orta", "okunur",
        lambda c: c.msg(leaf(plain, data(c), "x-ozel")), "Metin olduğu gibi görünebilir.")
    add("Aktarım kodlaması yazılmamış, metin 8 bit", "yuksek", "okunur", lambda c: c.msg(leaf(plain, data(c), None)))
    add("7bit yazılmış ama metin 8 bit", "yuksek", "okunur", lambda c: c.msg(leaf(plain, data(c), "7bit")))
    add("base64 yazılmış ama metin düz", "yuksek", "okunur",
        lambda c: c.msg(line("Content-Type", plain) + line("Content-Transfer-Encoding", "base64") + CRLF + data(c)),
        "Metin anlamsız karakterlere dönüşmemeli.")
    add("quoted-printable yazılmış ama metin base64", "orta", "serbest",
        lambda c: c.msg(line("Content-Type", plain) + line("Content-Transfer-Encoding", "quoted-printable") + CRLF
                        + b64(data(c))))
    add("Kodlama adı yanlış yazılmış (base-64)", "orta", "serbest",
        lambda c: c.msg(line("Content-Type", plain) + line("Content-Transfer-Encoding", "base-64") + CRLF
                        + b64(data(c))))
    add("Kodlama adı büyük harf (BASE64)", "orta", "ayni",
        lambda c: c.msg(line("Content-Type", plain) + line("Content-Transfer-Encoding", "BASE64") + CRLF
                        + b64(data(c))))
    add("Kodlama adından sonra noktalı virgül (base64;)", "orta", "okunur",
        lambda c: c.msg(line("Content-Type", plain) + line("Content-Transfer-Encoding", "base64;") + CRLF
                        + b64(data(c))))

    def coded(c, encoded: bytes, cte: str = "base64") -> bytes:
        return c.msg(line("Content-Type", plain) + line("Content-Transfer-Encoding", cte) + CRLF + encoded)

    add("base64 tek uzun satır", "yuksek", "okunur",
        lambda c: coded(c, base64.b64encode(data(c, "Uzun satır sınaması. " * 120)) + CRLF))
    add("base64 satırları 4 karakter", "dusuk", "ayni", lambda c: coded(c, b64(data(c), 4)))
    add("base64 satırları arasında boş satırlar", "orta", "ayni", lambda c: coded(c, b64(data(c), 76, CRLF * 2)))
    add("base64 sonundaki = işaretleri eksik", "yuksek", "okunur",
        lambda c: coded(c, b64(data(c) + b"." * ((1 - len(data(c))) % 3)).replace(b"=", b"")))
    add("base64 sonunda fazladan = işaretleri", "orta", "okunur",
        lambda c: coded(c, b64(data(c)).rstrip() + b"====\r\n"))
    add("İki base64 blok art arda (ortada = var)", "yuksek", "okunur",
        lambda c: coded(c, b64("Birinci blok.\r\n".encode()) + b64(data(c))),
        "İkinci blok da okunmalı.")
    add("base64 içinde geçersiz karakterler", "orta", "okunur",
        lambda c: coded(c, b"".join(row[:20] + b"!*" + row[20:] for row in b64(data(c)).splitlines(True))))
    add("base64 metnin ardına düz metin altbilgi eklenmiş", "yuksek", "okunur",
        lambda c: coded(c, b64(data(c)) + b"\r\n-- \r\nBu ileti liste sunucusu tarafindan dagitildi.\r\n"),
        "Asıl metin okunmalı; altbilgi bozuk görünebilir.")
    add("base64 yerine URL'ye uygun alfabe (- ve _)", "dusuk", "okunur",
        lambda c: coded(c, base64.urlsafe_b64encode(data(c, "???>>>~~~ÿÿÿ")) + CRLF))
    add("quoted-printable küçük harfli kodlar (=c3=bc)", "orta", "ayni",
        lambda c: coded(c, b"\r\n".join(b"".join(b"=%02x" % b if b > 126 or b == 61 else bytes([b]) for b in row)
                                        for row in data(c).split(CRLF)), "quoted-printable"))
    add("quoted-printable geçersiz kaçışlar (=XY, yalnız =)", "orta", "okunur",
        lambda c: coded(c, qp(data(c)) + b"Gecersiz: =XY ve = isareti, a=b\r\n", "quoted-printable"))
    add("quoted-printable, mesajın sonunda tek =", "dusuk", "okunur",
        lambda c: coded(c, qp(data(c)) + b"son satir=", "quoted-printable"))
    add("quoted-printable, 76 karakterden uzun satır", "orta", "okunur",
        lambda c: coded(c, qp(data(c)) + b"uzun satir " * 40 + CRLF, "quoted-printable"))
    add("quoted-printable, satır sonu boşlukları kodlanmamış", "orta", "okunur",
        lambda c: coded(c, qp(data(c)) + b"sonunda bosluk var   \r\nsonunda sekme var\t\r\n", "quoted-printable"))
    add("quoted-printable, Türkçe harf iki satıra bölünmüş", "yuksek", "ayni",
        lambda c: coded(c, qp(data(c)) + b"b=C3=\r\n=B6l=C3=BCnm=C3=BC=C5=\r\n=9F\r\n", "quoted-printable"),
        "Son satırda \"bölünmüş\" yazmalı.")
    add("quoted-printable içinde ham Türkçe harfler", "yuksek", "okunur",
        lambda c: coded(c, data(c), "quoted-printable"))
    add("binary aktarım kodlaması", "orta", "serbest", lambda c: c.msg(leaf(plain, data(c), "binary")))
    add("Gövde uuencode ile kodlanmış", "orta", "okunur",
        lambda c: coded(c, b"begin 644 govde.txt\r\n" + b"".join(
            binascii.b2a_uu(data(c)[i:i + 45]).rstrip(b"\n") + CRLF for i in range(0, len(data(c)), 45))
            + b"`\r\nend\r\n", "x-uuencode"))
    add("Metnin içine uuencode dosya gömülmüş (eski sistem)", "orta", "ayni",
        lambda c: c.msg(text(c.body("begin 644 eski.txt\n" + "".join(
            binascii.b2a_uu(NOTE[i:i + 45]).decode() for i in range(0, len(NOTE), 45)) + "`\nend"), cte="8bit")),
        "Dosya ek olarak ya da kodlu metin olarak görünmeli.")

    # ── Satır sonları ve özel satırlar ─────────────────────────────
    raw8 = lambda c, body: c.msg(leaf(plain, body, "8bit"))  # noqa: E731
    add("Bütün satır sonları yalnızca LF", "yuksek", "serbest",
        lambda c: raw8(c, data(c)).replace(CRLF, b"\n"), "", OWN_CONNECTION)
    add("Gövdedeki satır sonları yalnızca CR", "orta", "serbest",
        lambda c: c.headers() + line("Content-Type", plain) + CRLF + data(c).replace(CRLF, b"\r") + CRLF,
        "", OWN_CONNECTION)
    add("CRLF ve LF satır sonları karışık", "yuksek", "serbest",
        lambda c: raw8(c, data(c).replace(CRLF, b"\n", 5)), "", OWN_CONNECTION)
    add("Satır sonları CR CR LF", "orta", "serbest",
        lambda c: raw8(c, data(c).replace(CRLF, b"\r\r\n")), "", OWN_CONNECTION)
    add("Tek noktadan oluşan satır", "kritik", "ayni",
        lambda c: raw8(c, data(c, "Önceki satır\n.\nNoktadan sonraki satır")),
        "Noktadan sonraki satır kaybolmamalı.", PAST_BUG)
    add("Nokta ile başlayan satırlar", "yuksek", "ayni",
        lambda c: raw8(c, data(c, ".gitignore\n.htaccess dosyası\n.NET sürümü")), "Baştaki noktalar korunmalı.")
    add("İki ve üç noktadan oluşan satırlar", "yuksek", "ayni",
        lambda c: raw8(c, data(c, "..\n...\n..iki nokta")), "Nokta sayıları değişmemeli.")
    add("Mesaj tek nokta satırıyla bitiyor", "kritik", "ayni",
        lambda c: raw8(c, data(c) + b".\r\n"), "Son satırda nokta görünmeli.", PAST_BUG)
    add("Gövdede \"From \" ile başlayan satır", "yuksek", "ayni",
        lambda c: raw8(c, data(c, "From İstanbul to Ankara\nFrom ile başlayan satır")),
        "Satırın başına > eklenmemeli.")
    add("Gövdede sıfır (NUL) baytı", "orta", "serbest", lambda c: raw8(c, data(c) + b"once\x00sonra\r\n"))
    add("Gövdede kontrol karakterleri", "orta", "serbest",
        lambda c: raw8(c, data(c) + bytes(b for b in range(1, 32) if b not in (10, 13)) + CRLF))
    add("Mesajın son satırı satır sonu ile bitmiyor", "orta", "ayni",
        lambda c: raw8(c, data(c) + "satır sonu yok".encode()))
    add("Gövde 200 boş satırla bitiyor", "dusuk", "okunur", lambda c: raw8(c, data(c) + CRLF * 200))
    add("Gövde 20 boş satırla başlıyor", "dusuk", "ayni", lambda c: raw8(c, CRLF * 20 + data(c)),
        "Metin aşağıda görünmeli.")
    add("Satır sonlarında boşluklar", "dusuk", "ayni",
        lambda c: raw8(c, data(c, "üç boşluk   \nsekme\t\n    girintili satır")))
    add("Sayfa sonu ve dikey sekme karakterleri", "dusuk", "okunur",
        lambda c: raw8(c, data(c, "sayfa\x0csonu\x0bdikey")))
