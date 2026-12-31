"""pool/baslik.py — Bozuk başlık: eksik, tekrarlı, uzun, hatalı biçimli başlıklar."""
from __future__ import annotations

from pool.core import CRLF, OWN_CONNECTION, PAST_BUG, TR, PoolMessage, crlf, line, multi, text, word, words


def register(r) -> None:
    add = r.add

    def plain(*extra, **options):
        return lambda c: c.msg(text(c.body()), *extra, **options)

    # ── Eksik ve boş başlıklar ─────────────────────────────────────
    add("To başlığı yok", "kritik", "ayni", plain(drop=("To",)), "Mesaj açılmalı; alıcı alanı boş olabilir.", PAST_BUG)
    add("From başlığı yok", "kritik", "serbest", plain(drop=("From",)))
    add("Konu başlığı yok", "yuksek", "ayni", plain(drop=("Subject",)), "\"(Konu yok)\" gibi bir ifade görünmeli.")
    add("Date başlığı yok", "yuksek", "okunur", plain(drop=("Date",)), "Tarih olarak alınma zamanı görünmeli.")
    add("Message-ID başlığı yok", "yuksek", "okunur", plain(drop=("Message-ID",)))
    add("MIME-Version yok, metin Türkçe", "orta", "okunur", plain(mime=False))
    add("Yalnızca From ve konu var, başka başlık yok", "orta", "okunur",
        lambda c: c.headers(drop=("To", "Date", "Message-ID"), mime=False) + CRLF
        + crlf(c.body().encode("ascii", "replace")))
    for name, severity, rule in (("To", "orta", "okunur"), ("From", "yuksek", "serbest"), ("Subject", "orta", "ayni"),
                                 ("Cc", "dusuk", "okunur"), ("Date", "orta", "okunur"),
                                 ("Message-ID", "orta", "okunur"), ("Reply-To", "orta", "okunur")):
        add(f"{name} başlığı var ama boş", severity, rule, plain((name, "")))

    # ── Tekrarlı başlıklar ─────────────────────────────────────────
    add("İki farklı konu satırı", "yuksek", "okunur",
        lambda c: c.msg(text(c.body()), ("Subject", c.subject("Birinci konu")), ("Subject", c.subject("İkinci konu"))),
        "Listede ve açılan mesajda aynı konu görünmeli.", PAST_BUG)
    add("İki farklı From satırı", "kritik", "serbest",
        lambda c: c.msg(text(c.body()), ("From", f"<{c.sender}>"), ("From", "Baska Biri <baska@ornek.test>")),
        "Listede ve açılan mesajda aynı gönderen görünmeli.", PAST_BUG)
    add("İki To satırı", "orta", "okunur",
        lambda c: c.msg(text(c.body()), ("To", f"<{c.to}>"), ("To", "<baska@ornek.test>")))
    add("İki Cc satırı", "orta", "okunur",
        lambda c: c.msg(text(c.body()), ("Cc", "<bir@ornek.test>"), ("Cc", "<iki@ornek.test>")))
    add("İki farklı tarih satırı", "orta", "okunur",
        lambda c: c.msg(text(c.body()), ("Date", c.date), ("Date", "Mon, 03 Mar 2025 08:00:00 +0300")))
    add("İki farklı Message-ID", "yuksek", "okunur",
        lambda c: c.msg(text(c.body()), ("Message-ID", c.mid()), ("Message-ID", c.mid("ikinci-kimlik"))))
    add("İki MIME-Version satırı", "dusuk", "okunur", plain(("MIME-Version", "1.0"), ("MIME-Version", "1.0")))
    add("İki Content-Transfer-Encoding satırı (çelişkili)", "yuksek", "okunur",
        lambda c: c.msg(line("Content-Transfer-Encoding", "7bit") + text(c.body())))
    add("Aynı özel başlık 100 kez", "orta", "okunur", plain(*[("X-Tekrar", f"deger-{n}") for n in range(100)]))
    add("30 Received satırı", "orta", "ayni", plain(*[
        ("Received", f"from sunucu{n}.ornek.test by sunucu{n + 1}.ornek.test; Thu, 15 Jan 2026 10:{n:02d}:00 +0300")
        for n in range(30)]))
    add("120 Received satırı (posta döngüsü koruması)", "orta", "serbest", plain(*[
        ("Received", f"from sunucu{n}.ornek.test by sunucu{n + 1}.ornek.test; Thu, 15 Jan 2026 10:30:{n % 60:02d} +0300")
        for n in range(120)]), "Sunucu döngü sanıp reddedebilir.")

    # ── Tarih ──────────────────────────────────────────────────────
    for title, value, severity, rule in (
            ("Tarih 1 Ocak 1970", "Thu, 01 Jan 1970 00:00:00 +0000", "orta", "ayni"),
            ("Tarih 1970'ten önce (1900)", "Mon, 01 Jan 1900 00:00:00 +0000", "dusuk", "okunur"),
            ("Tarih 2038 sonrası (2040)", "Sun, 01 Jan 2040 12:00:00 +0300", "orta", "ayni"),
            ("Yıl beş haneli (10000)", "Sat, 01 Jan 10000 12:00:00 +0300", "dusuk", "okunur"),
            ("Yıl iki haneli (26)", "Thu, 15 Jan 26 10:30:00 +0300", "orta", "okunur"),
            ("Saat dilimi adla yazılmış (EST)", "Thu, 15 Jan 2026 10:30:00 EST", "orta", "okunur"),
            ("Saat dilimi GMT", "Thu, 15 Jan 2026 07:30:00 GMT", "orta", "ayni"),
            ("Saat dilimi bilinmeyen ad (TRT)", "Thu, 15 Jan 2026 10:30:00 TRT", "orta", "okunur"),
            ("Saat diliminden sonra açıklama", "Thu, 15 Jan 2026 10:30:00 +0300 (GMT+03:00)", "orta", "ayni"),
            ("Saat dilimi yok", "Thu, 15 Jan 2026 10:30:00", "orta", "okunur"),
            ("Yarım saatlik dilim (+0530)", "Thu, 15 Jan 2026 13:00:00 +0530", "orta", "ayni"),
            ("En ileri saat dilimi (+1400)", "Thu, 15 Jan 2026 21:30:00 +1400", "dusuk", "ayni"),
            ("Geçersiz saat dilimi (+9999)", "Thu, 15 Jan 2026 10:30:00 +9999", "dusuk", "okunur"),
            ("Türkçe gün ve ay adı", "Per, 15 Oca 2026 10:30:00 +0300", "yuksek", "okunur"),
            ("ISO biçiminde tarih", "2026-01-15T10:30:00+03:00", "orta", "okunur"),
            ("Artık saniye (23:59:60)", "Sat, 31 Dec 2016 23:59:60 +0000", "dusuk", "okunur"),
            ("Olmayan gün (30 Şubat)", "Mon, 30 Feb 2026 10:30:00 +0300", "orta", "okunur"),
            ("Haftanın günü yanlış", "Mon, 15 Jan 2026 10:30:00 +0300", "dusuk", "okunur"),
            ("Haftanın günü yazılmamış", "15 Jan 2026 10:30:00 +0300", "orta", "ayni"),
            ("Gün tek haneli", "Mon, 5 Jan 2026 10:30:00 +0300", "orta", "ayni"),
            ("Saniye yazılmamış", "Thu, 15 Jan 2026 10:30 +0300", "orta", "ayni"),
            ("Saat tek haneli (9:5:3)", "Thu, 15 Jan 2026 9:5:3 +0300", "dusuk", "okunur"),
            ("Tarih yerine anlamsız metin", "dun aksam ustu", "orta", "okunur"),
            ("Tarih gelecekte (10 yıl sonra)", "Tue, 15 Jan 2036 10:30:00 +0300", "orta", "ayni")):
        add(title, severity, rule, plain(("Date", value)), "Mesaj listede kaybolmamalı.")

    # ── Message-ID ─────────────────────────────────────────────────
    add("Aynı kimlikli iki mesaj: birinci", "kritik", "ayni",
        lambda c: c.msg(text(c.body("Bu, aynı kimlikli iki mesajın BİRİNCİSİDİR.")), ("Message-ID", c.mid("ayni-kimlik"))),
        "İki mesaj da kutuda olmalı.", PAST_BUG)
    add("Aynı kimlikli iki mesaj: ikinci", "kritik", "ayni",
        lambda c: c.msg(text(c.body("Bu, aynı kimlikli iki mesajın İKİNCİSİDİR.")), ("Message-ID", c.mid("ayni-kimlik"))),
        "İki mesaj da kutuda olmalı.", PAST_BUG)
    for title, make, severity, rule in (
            ("Message-ID açılı ayraçsız", lambda c: c.mid().strip("<>"), "orta", "okunur"),
            ("Message-ID içinde boşluk", lambda c: c.mid().replace("mto.", "mto bosluk "), "orta", "okunur"),
            ("Message-ID içinde @ yok", lambda c: c.mid().replace("@", "."), "orta", "okunur"),
            ("Message-ID 400 karakter", lambda c: "<" + c.mid()[1:].rjust(399, "u"), "orta", "okunur"),
            ("Message-ID içinde Türkçe harf", lambda c: c.mid().replace("mto", "ğüş"), "orta", "okunur"),
            ("Message-ID alt satıra katlanmış", lambda c: b"\r\n " + c.mid().encode(), "yuksek", "ayni"),
            ("Message-ID alan adı yerine IP", lambda c: c.mid().replace(f"@{c.domain}", "@[192.0.2.10]"), "dusuk", "ayni"),
            ("Message-ID tırnaklı", lambda c: '<"iki kelime".' + c.mid()[1:], "dusuk", "okunur"),
            ("Message-ID büyük/küçük harf karışık", lambda c: c.mid().replace("mto", "MtO.AbCdEf"), "orta", "ayni")):
        add(title, severity, rule, lambda c, m=make: c.msg(text(c.body()), ("Message-ID", m(c))))

    # ── Katlama ve biçim ───────────────────────────────────────────
    fold = "Bu konu satırı bilerek birkaç satıra katlanacak kadar uzun yazılmıştır ve tek satır görünmelidir"
    add("Konu üç satıra katlanmış", "yuksek", "ayni", lambda c: c.msg(text(c.body()), subject=c.subject(fold)),
        "Konu tek satır ve boşlukları doğru görünmeli.")
    add("Konu sekme ile katlanmış", "orta", "ayni",
        lambda c: c.msg(text(c.body()), subject=c.subject(fold).replace(b"\r\n ", b"\r\n\t")),
        "Konuda sekme görünmemeli.")
    add("ASCII konu kelime ortasından katlanmış", "orta", "ayni",
        lambda c: c.msg(text(c.body()), subject=c.marker.encode() + b" ASCII konu\r\n devami burada\r\n ve burada"))
    add("Katlama satırlarından biri yalnızca boşluk", "orta", "okunur",
        lambda c: c.msg(text(c.body()), subject=c.marker.encode() + b" Once\r\n   \r\n sonra"))
    add("Başlık adından sonra boşluk (Subject :)", "yuksek", "okunur",
        lambda c: c.msg(text(c.body()), drop=("Subject",), first=b"Subject : " + c.subject() + CRLF))
    add("İki noktadan sonra boşluk yok", "orta", "ayni",
        lambda c: c.msg(text(c.body()), drop=("Subject",), first=b"Subject:" + c.subject() + CRLF))
    add("Başlıkların arasında iki noktasız satır", "yuksek", "okunur",
        lambda c: c.msg(text(c.body()), first=b"Bu satir baslik degil\r\n"))
    add("İlk başlık satırı boşlukla başlıyor", "orta", "okunur",
        lambda c: c.msg(text(c.body()), first=b" X-Girintili: deger\r\n"))
    add("Başlık adının içinde boşluk", "orta", "okunur", lambda c: c.msg(text(c.body()), first=b"X Iki Kelime: deger\r\n"))
    add("Başlık adında Türkçe harf", "orta", "serbest", plain(("X-Öncelik", "yüksek")))
    add("Başlık adları tamamen küçük harf", "orta", "ayni",
        lambda c: c.msg(text(c.body()), drop=("Subject", "To", "From"), first=(
            b"subject: " + c.subject() + CRLF + line("to", f"<{c.to}>") + line("from", f"<{c.sender}>"))))
    add("Başlık adları tamamen büyük harf", "orta", "ayni",
        lambda c: c.msg(text(c.body()), drop=("Subject", "To", "From"), first=(
            b"SUBJECT: " + c.subject() + CRLF + line("TO", f"<{c.to}>") + line("FROM", f"<{c.sender}>"))))
    add("Başlıklar ters sırada", "dusuk", "ayni",
        lambda c: (lambda rows: CRLF.join(reversed(rows)) + CRLF)(
            c.headers(subject=c.marker.encode() + b" Ters sira").rstrip(CRLF).split(CRLF)) + text(c.body()))
    add("998 karakterlik başlık satırı (üst sınır)", "orta", "ayni", plain(("X-Uzun", "u" * (998 - 8))))
    add("999 karakterlik başlık satırı (sınırın üstü)", "orta", "serbest", plain(("X-Uzun", "u" * (999 - 8))))
    add("Konu 1.500 karakter, tek satır", "orta", "serbest",
        lambda c: c.msg(text(c.body()), subject=c.marker.encode() + b" " + (b"uzun konu " * 150)[:1499 - len(c.marker)]))
    add("Konu 1.000 karakter, düzgün katlanmış", "orta", "ayni",
        lambda c: c.msg(text(c.body()), subject=c.subject(("Çok uzun konu: " + "ığdır şişli çorum " * 60)[:998 - len(c.marker)] + "!")),
        "Konu listede kısaltılabilir; açılan mesajda tamamı görünmeli.")
    add("Konu 255 karakter", "orta", "ayni",
        lambda c: c.msg(text(c.body()), subject=c.subject(("ğüşıöç " * 40)[:253 - len(c.marker)] + "!")))
    add("30 KB'lık tek başlık", "orta", "serbest",
        plain(("X-Veri", b"\r\n ".join([b"v" * 70] * 420))), "Sunucu reddedebilir ya da başlığı atabilir.")
    add("Toplam 100 KB başlık", "orta", "serbest", plain(*[("X-Veri-%d" % n, "v" * 180) for n in range(520)]))
    add("1.000 başlık satırı", "orta", "serbest", plain(*[("X-S%d" % n, "1") for n in range(1000)]))
    add("Değeri boş özel başlık", "dusuk", "ayni", plain(("X-Bos", "")))
    add("Başlıkta sıfır (NUL) baytı", "orta", "serbest", plain(("X-Sifir", b"once\x00sonra")))
    add("Konuda tek başına CR karakteri", "yuksek", "serbest",
        lambda c: c.msg(text(c.body()), subject=c.marker.encode() + b" once\rsonra"), "", OWN_CONNECTION)
    add("Konuda kontrol karakteri", "dusuk", "serbest",
        lambda c: c.msg(text(c.body()), subject=c.marker.encode() + b" zil \x07 karakteri"))
    add("Mesaj \"From \" satırıyla başlıyor (mbox artığı)", "yuksek", "okunur",
        lambda c: c.msg(text(c.body()), first=b"From eski@ornek.test Thu Jan 15 10:30:00 2026\r\n"),
        "Gönderen ve konu doğru görünmeli.")
    add("Mesaj \">From \" satırıyla başlıyor", "orta", "okunur",
        lambda c: c.msg(text(c.body()), first=b">From eski@ornek.test Thu Jan 15 10:30:00 2026\r\n"),
        "Gönderen ve konu doğru görünmeli.")

    # ── Konu içeriği ───────────────────────────────────────────────
    add("Konu yalnızca boşluktan oluşuyor", "orta", "okunur", lambda c: c.msg(text(c.body()), subject=b"     "))
    add("Konuda sekme karakteri", "dusuk", "okunur",
        lambda c: c.msg(text(c.body()), subject=c.marker.encode() + b" bir\tiki\tuc"))
    add("Konuda art arda boşluklar", "dusuk", "ayni",
        lambda c: c.msg(text(c.body()), subject=c.marker.encode() + b" bir   iki     uc"))
    add("Konuda programcı karakterleri", "orta", "ayni",
        lambda c: c.msg(text(c.body()), subject=c.marker.encode() + b""" "'`;\\|&%$#{}[]()<>~^*+=/"""),
        "Karakterler olduğu gibi görünmeli.")
    add("Konuda yüzde kodlu metin", "dusuk", "ayni",
        lambda c: c.msg(text(c.body()), subject=c.marker.encode() + b" %C5%9Fifre%20yenileme"),
        "Metin olduğu gibi görünmeli.")
    add("Konu yalnızca bir noktalama işareti", "dusuk", "ayni", lambda c: c.msg(text(c.body()), subject=b"."))
    add("Konu çok uzun tek kelime", "dusuk", "ayni",
        lambda c: c.msg(text(c.body()), subject=c.marker.encode() + b" " + b"w" * 300), "Ekran düzeni bozulmamalı.")

    # ── Gönderen ve yanıt başlıkları ───────────────────────────────
    add("Sender, From'dan farklı (adına gönderim)", "yuksek", "ayni",
        lambda c: c.msg(text(c.body()), ("From", "Mudur <mudur@ornek.test>"), ("Sender", f"Asistan <{c.sender}>")),
        "\"… adına\" bilgisi görünebilir.")
    add("From satırında iki yazar", "orta", "serbest",
        lambda c: c.msg(text(c.body()), ("From", f"Birinci <{c.sender}>, Ikinci <iki@ornek.test>"),
                        ("Sender", f"<{c.sender}>")))
    add("Reply-To farklı bir adres", "yuksek", "ayni", plain(("Reply-To", "Destek <destek@ornek.test>")),
        "Yanıtla deyince destek@ornek.test gelmeli.")
    add("Reply-To iki adres", "orta", "ayni", plain(("Reply-To", "<bir@ornek.test>, <iki@ornek.test>")),
        "Yanıtla deyince iki adres de gelmeli.")
    add("Reply-To geçersiz adres", "orta", "okunur", plain(("Reply-To", "adres degil")))
    add("Elle eklenmiş Return-Path", "orta", "okunur", plain(("Return-Path", "<baska@ornek.test>")))
    add("Yeniden yönlendirilmiş mesaj (Resent-*)", "orta", "ayni",
        lambda c: c.msg(text(c.body()), first=(
            line("Resent-Date", c.date) + line("Resent-From", f"<{c.sender}>") + line("Resent-To", f"<{c.to}>")
            + line("Resent-Message-ID", c.mid("yeniden")))))
    add("Bozuk Received satırı", "dusuk", "okunur", plain(("Received", ";;; from by with")))

    # ── Öncelik, gizlilik ve diğer bilgi başlıkları ────────────────
    keep = lambda *rows: lambda c: PoolMessage(  # noqa: E731
        c.msg(text(c.body()), *rows), expect={"keep": [name for name, _ in rows]})
    add("Yalnızca X-Priority: 1", "orta", "ayni", keep(("X-Priority", "1")), "Yüksek önem simgesi görünmeli.")
    add("Yalnızca Importance: High", "orta", "ayni", keep(("Importance", "High")), "Yüksek önem simgesi görünmeli.")
    add("Yalnızca X-MSMail-Priority: Low", "dusuk", "ayni", keep(("X-MSMail-Priority", "Low")),
        "Düşük önem simgesi görünebilir.")
    add("Çelişen öncelik (X-Priority 1, Importance low)", "dusuk", "ayni",
        keep(("X-Priority", "1"), ("Importance", "low")))
    add("Geçersiz öncelik (X-Priority: 99)", "dusuk", "ayni", keep(("X-Priority", "99")), "Mesaj normal görünmeli.")
    for value in ("Personal", "Private", "Company-Confidential"):
        add(f"Gizlilik düzeyi {value}", "orta", "ayni", keep(("Sensitivity", value)), "Gizlilik bilgisi görünebilir.")
    add("Anahtar kelime ve açıklama başlıkları", "dusuk", "ayni",
        keep(("Keywords", "deneme, posta"), ("Comments", words("Açıklama: " + TR))))
    add("Son geçerlilik tarihi (Expires)", "dusuk", "ayni", keep(("Expires", "Sun, 01 Feb 2026 00:00:00 +0300")),
        "Mesaj silinmiş ya da üstü çizili görünebilir.")
    add("Dil başlığı (Content-Language: tr)", "dusuk", "ayni", keep(("Content-Language", "tr-TR")))
    add("Uzun özel başlık değeri korunmalı", "orta", "ayni",
        keep(("X-Ozel-Kimlik", "a1b2c3d4-" * 7 + "son")))
    add("Özel başlıkta Türkçe (kodlu)", "orta", "ayni", keep(("X-Birim", words("Öğrenci İşleri Müdürlüğü"))))
    add("Özel başlıkta ham Türkçe", "orta", "okunur", plain(("X-Birim", "Öğrenci İşleri")))
    add("X-Mailer değerinde kodlanmış ad", "dusuk", "okunur", plain(("X-Mailer", word("Eski İstemci 3.2"))))
    add("Parçanın içinde zarf başlıkları (Subject, From)", "yuksek", "ayni",
        lambda c: c.msg(multi("mixed", line("Subject", "Parca ici konu") + line("From", "<parca@ornek.test>")
                              + text(c.body()))), "Asıl konu ve gönderen görünmeli.")
