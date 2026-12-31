"""pool/adres.py — Alıcılar ve adresler: görünen adlar, adres biçimleri, zarf alıcıları."""
from __future__ import annotations

from pool.core import PAST_BUG, SECOND_BOX, TWIN_BOX, UTF8_SMTP, PoolMessage, line, text, word


def register(r) -> None:
    add = r.add
    say = lambda c, extra="": text(c.body(extra))  # noqa: E731
    head = lambda name, make: lambda c: c.msg(say(c), (name, make(c)))  # noqa: E731

    # ── Zarf alıcıları: mesaj kime gerçekten gitti? ────────────────
    add("Gizli kopya: alıcı hiçbir başlıkta yazmıyor", "kritik", "ayni", lambda c: c.msg(
        say(c), ("To", "<baska@ornek.test>")), "Mesaj gelmeli; adresiniz alıcılarda görünmez.", PAST_BUG)
    add("Yalnızca gizli kopya: To ve Cc yok, iki alıcı", "kritik", "ayni", lambda c: PoolMessage(
        c.msg(say(c), drop=("To",)), ("to", "second")), "İki kutuya da gelmeli; alıcı alanı boş görünür.", SECOND_BOX, PAST_BUG)
    add("Yalnızca Cc var, To yok", "yuksek", "ayni", lambda c: c.msg(say(c), ("Cc", f"<{c.to}>"), drop=("To",)), "Mesaj gelmeli.")
    add("Bcc başlığı mesajın içinde kalmış", "kritik", "okunur", lambda c: c.msg(
        say(c), ("Bcc", f"<{c.to}>, <gizli@ornek.test>")), "gizli@ornek.test alıcıya gösterilmemeli.")
    add("İki alıcı aynı anda (To ve Cc)", "yuksek", "ayni", lambda c: PoolMessage(
        c.msg(say(c), ("Cc", f"<{c.second}>")), ("to", "second")), "İki kutuya da gelmeli.", SECOND_BOX)
    add("Üç alıcı: To, Cc ve gizli kopya", "yuksek", "ayni", lambda c: PoolMessage(
        c.msg(say(c), ("Cc", f"<{c.second}>")), ("to", "second", "third")), "Üç kutuya da gelmeli; gizli alıcı görünmemeli.", SECOND_BOX)
    add("Aynı kullanıcı adı, iki farklı alan adı", "kritik", "ayni", lambda c: PoolMessage(
        c.msg(say(c), ("To", f"<{c.to}>, <{c.twin}>")), ("to", "twin")), "İki kutuya da gelmeli.", TWIN_BOX, PAST_BUG)
    bad = lambda c, n=1: f"olmayan-kisi-{n}@{c.to.rpartition('@')[2]}"  # noqa: E731
    for title, order in (("başta", lambda c: (bad(c), "to")), ("sonda", lambda c: ("to", bad(c))),
                         ("ortada", lambda c: ("to", bad(c), "second"))):
        add(f"Geçerli alıcıların yanında olmayan bir adres ({title})", "kritik", "ayni", lambda c, o=order: PoolMessage(
            c.msg(say(c), ("Cc", f"<{bad(c)}>")), o(c), expect={"refuse": [bad(c)]}),
            "Olmayan adres reddedilmeli, geçerli alıcılara mesaj gitmeli.", PAST_BUG, *((SECOND_BOX,) if title == "ortada" else ()))
    add("Beş olmayan adres ve bir geçerli alıcı", "yuksek", "ayni", lambda c: PoolMessage(
        c.msg(say(c)), (*(bad(c, n) for n in range(1, 6)), "to"), expect={"refuse": [bad(c, n) for n in range(1, 6)]}),
        "Geçerli alıcıya mesaj gitmeli.", PAST_BUG)
    add("Biçimi bozuk adres ve bir geçerli alıcı", "yuksek", "ayni", lambda c: PoolMessage(
        c.msg(say(c)), ("adres-degil", "to"), expect={"refuse": ["adres-degil"]}), "Geçerli alıcıya mesaj gitmeli.", PAST_BUG)
    add("Aynı alıcı zarfa iki kez yazılmış", "yuksek", "ayni", lambda c: PoolMessage(c.msg(say(c)), ("to", "to")),
        "Mesaj bir kez gelmeli.")
    add("Aynı alıcı hem To hem Cc'de", "orta", "ayni", lambda c: c.msg(say(c), ("Cc", f"<{c.to}>")), "Mesaj bir kez gelmeli.")
    add("Zarfta alıcı adresi büyük harfle", "yuksek", "ayni", lambda c: PoolMessage(c.msg(say(c)), (c.to.upper(),)), "Mesaj gelmeli.")
    add("Artı işaretli adres (ad+etiket@)", "orta", "serbest", lambda c: (lambda a: PoolMessage(
        c.msg(say(c), ("To", f"<{a}>")), (a,)))(c.to.replace("@", "+etiket@")), "Destekleniyorsa mesaj aynı kutuya gelmeli.")
    add("Boş zarf göndereni (MAIL FROM:<>)", "yuksek", "serbest", lambda c: PoolMessage(c.msg(say(c)), mail_from=""),
        "Otomatik bildirimler böyle gönderilir.")
    add("Zarf göndereni, From'dan farklı", "yuksek", "serbest", lambda c: c.msg(say(c), ("From", "Bulten <bulten@ornek.test>")),
        "Sunucu adına gönderime izin vermiyorsa reddetmeli.")
    add("Kendine gönderim (From ve To aynı)", "orta", "ayni", lambda c: c.msg(
        say(c), ("From", f"<{c.to}>"), ("To", f"<{c.to}>"), ("Sender", f"<{c.sender}>")), "Mesaj gelen kutusunda olmalı.")

    # ── Görünen ad ─────────────────────────────────────────────────
    for title, value, severity, rule, look in (
            ("virgüllü, tırnak içinde", '"Veli, Ali" <{}>', "yuksek", "ayni", "Tek gönderen: Veli, Ali"),
            ("virgüllü, tırnaksız", "Veli, Ali <{}>", "yuksek", "serbest", "Adres kaybolmamalı."),
            ("noktalı, tırnaksız", "Dr. Ali V. Yilmaz <{}>", "orta", "ayni", "Gönderen: Dr. Ali V. Yilmaz"),
            ("parantezli açıklama", "Ali Veli (Bilgi Islem) <{}>", "orta", "ayni", ""),
            ("kaçışlı tırnak", '"Ali \\"Patron\\" Veli" <{}>', "orta", "ayni", 'Gönderen: Ali "Patron" Veli'),
            ("kesme işareti", "\"D'Angelo\" <{}>", "orta", "ayni", ""),
            ("noktalı virgül", '"Veli; Ali" <{}>', "orta", "ayni", ""),
            ("iki nokta, tırnaksız", "Destek: Ali <{}>", "orta", "serbest", "Adres kaybolmamalı."),
            ("eğik çizgi ve &", '"Satis/Pazarlama & Ortaklari" <{}>', "dusuk", "ayni", ""),
            ("yalnızca boşluk", '" " <{}>', "dusuk", "okunur", "Adres görünmeli."),
            ("boş tırnak", '"" <{}>', "dusuk", "okunur", "Adres görünmeli."),
            ("rakamla başlıyor", "4444 Destek <{}>", "dusuk", "ayni", ""),
            ("200 karakter", '"' + "Uzun Ad " * 25 + '" <{}>', "orta", "okunur", "Ekran düzeni bozulmamalı."),
            ("kapanmayan tırnak", '"Ali Veli <{}>', "yuksek", "serbest", "Adres kaybolmamalı."),
            ("ters eğik çizgi", '"ORNEK\\\\ali" <{}>', "dusuk", "ayni", "Gönderen: ORNEK\\ali"),
            ("köşeli ayraç", "[Destek] Ali <{}>", "dusuk", "okunur", "")):
        add(f"Gönderen adı: {title}", severity, rule, lambda c, v=value: c.msg(say(c), ("From", v.format(c.sender))), look)

    # ── From adres biçimi ──────────────────────────────────────────
    for title, make, severity, rule in (
            ("Gönderen yalnızca adres (ayraçsız)", lambda c: c.sender, "yuksek", "ayni"),
            ("Gönderen eski biçim: adres (Ad Soyad)", lambda c: f"{c.sender} (Ali Veli)", "orta", "ayni"),
            ("Gönderen adı, adresin aynısı", lambda c: f'"{c.sender}" <{c.sender}>', "orta", "ayni"),
            ("Gönderende yalnızca ad, adres yok", lambda c: "Ali Veli", "yuksek", "serbest"),
            ("Gönderende çift açılı ayraç", lambda c: f"Ali <<{c.sender}>>", "orta", "serbest"),
            ("Gönderende kapanmayan açılı ayraç", lambda c: f"Ali <{c.sender}", "yuksek", "serbest"),
            ("Gönderende açılmayan açılı ayraç", lambda c: f"Ali {c.sender}>", "orta", "serbest"),
            ("Gönderen adresinde boşluk", lambda c: f"Ali <{c.sender.replace('@', ' @')}>", "orta", "serbest"),
            ("Gönderen adresinin etrafında boşluk", lambda c: f"Ali < {c.sender} >", "orta", "okunur"),
            ("Gönderen: alan adı büyük harf", lambda c: f"<{c.sender.split('@')[0]}@{c.domain.upper()}>", "orta", "ayni"),
            ("Gönderen: grup sözdizimi", lambda c: f"Ekip: Ali <{c.sender}>;", "dusuk", "serbest"),
            ("Gönderen: yönlendirmeli eski adres", lambda c: f"<@aktarici.test:{c.sender}>", "dusuk", "serbest"),
            ("Gönderen satırı katlanmış", lambda c: f"Mail Test Havuzu\r\n <{c.sender}>", "orta", "ayni")):
        add(title, severity, rule, head("From", make), "Gönderen anlaşılır olmalı.")

    # ── To / Cc biçimi (zarf alıcısı hep sizsiniz) ─────────────────
    others = lambda n: [f"Kişi {i} <kisi{i}@ornek.test>" for i in range(1, n + 1)]  # noqa: E731
    encoded = lambda rows: b",\r\n ".join(word(x.split(" <")[0]) + b" <" + x.split(" <")[1].encode() for x in rows)  # noqa: E731
    for count, severity, tags in ((5, "yuksek", ()), (50, "orta", ()), (200, "orta", ()), (1000, "orta", ())):
        add(f"To satırında {count} alıcı", severity, "ayni" if count < 1000 else "serbest", lambda c, n=count: c.msg(
            say(c), ("To", f"<{c.to}>,\r\n ".encode() + encoded(others(n - 1)))), "Alıcı listesi açılabilmeli.", *tags)
    for title, make, severity, rule in (
            ("Alıcı yalnızca adres (ayraçsız)", lambda c: c.to, "orta", "ayni"),
            ("Alıcılar noktalı virgülle ayrılmış (Outlook alışkanlığı)", lambda c: f"{c.to}; baska@ornek.test", "yuksek", "okunur"),
            ("Alıcı listesi virgülle bitiyor", lambda c: f"<{c.to}>, <baska@ornek.test>,", "orta", "okunur"),
            ("Alıcı listesi virgülle başlıyor", lambda c: f", <{c.to}>", "dusuk", "okunur"),
            ("Alıcı listesinde art arda virgüller", lambda c: f"<{c.to}>,,, <baska@ornek.test>", "dusuk", "okunur"),
            ("Alıcılar arasında ayırıcı yok", lambda c: f"<{c.to}> <baska@ornek.test>", "orta", "okunur"),
            ("Alıcı adresinin ortasından katlanmış satır", lambda c: f"Ali <{c.to.replace('@', chr(13) + chr(10) + ' @')}>", "orta", "okunur"),
            ("Alıcı satırı her adreste katlanmış", lambda c: f"<{c.to}>,\r\n\t<bir@ornek.test>,\r\n\t<iki@ornek.test>", "orta", "ayni"),
            ("undisclosed-recipients:;", lambda c: "undisclosed-recipients:;", "yuksek", "ayni"),
            ("Dolu alıcı grubu (Ekip: a, b;)", lambda c: f"Ekip: <{c.to}>, <baska@ornek.test>;", "orta", "okunur"),
            ("To satırında mailto: öneki", lambda c: f"<mailto:{c.to}>", "orta", "okunur"),
            ("To satırında yalnızca ad", lambda c: "Butun Calisanlar", "orta", "okunur"),
            ("To satırında tırnaklı kullanıcı adı", lambda c: '"ali veli"@ornek.test', "dusuk", "ayni"),
            ("To satırında IP adresli alan", lambda c: "<ali@[192.0.2.1]>", "dusuk", "ayni"),
            ("To satırında 64 karakterlik kullanıcı adı", lambda c: f"<{'k' * 64}@ornek.test>", "dusuk", "ayni"),
            ("To satırında 250 karakterlik alan adı", lambda c: "<a@" + ".".join(["alan" * 12] * 5) + "a.test>", "dusuk", "okunur"),
            ("To satırında punycode alan adı (örnek.test)", lambda c: b"<bilgi@" + "örnek.test".encode("idna") + b">", "orta", "ayni"),
            ("To satırında alan adı noktayla bitiyor", lambda c: "<ali@ornek.test.>", "dusuk", "okunur"),
            ("To satırında alan adı noktasız", lambda c: "<ali@sunucu>", "dusuk", "ayni"),
            ("To satırında adres içinde yorum", lambda c: "ali(yorum)@(yorum)ornek.test", "dusuk", "okunur"),
            ("To satırında özel karakterli kullanıcı adı", lambda c: "<a!#$%&'*+-/=?^_`{|}~b@ornek.test>", "dusuk", "ayni")):
        add(title, severity, rule, head("To", make), "Mesaj normal açılmalı.")
    add("Aynı adres To satırında üç kez", "dusuk", "ayni", head("To", lambda c: ", ".join([f"<{c.to}>"] * 3)), "Mesaj bir kez gelmeli.")
    add("Cc'de adı virgüllü ve Türkçe alıcı", "yuksek", "ayni", head("Cc", lambda c: word("Çalışkan, Ayşe") + b" <ayse@ornek.test>"),
        "Kopya alanında tek kişi görünmeli.")
    add("Cc'de kodlu adın içinde adres", "orta", "okunur", head("Cc", lambda c: word("Ayşe <ayse@ornek.test>")), "Mesaj açılmalı.")

    # ── Türkçe karakterli adresler (SMTPUTF8) ──────────────────────
    add("Türkçe harfli kullanıcı adı (şükrü@)", "orta", "serbest", head("To", lambda c: f"<{c.to}>, <şükrü@ornek.test>"),
        "Destekleniyorsa adres doğru görünmeli.", UTF8_SMTP)
    add("Türkçe harfli alan adı (@örnek.test)", "orta", "serbest", head("Cc", lambda c: "<bilgi@örnek.test>"),
        "Destekleniyorsa adres doğru görünmeli.", UTF8_SMTP)
    add("Gönderen satırı tamamen UTF-8 (kodsuz)", "orta", "serbest", head("From", lambda c: f"Şükrü Öğüt <{c.sender}>"),
        "Destekleniyorsa ad doğru görünmeli.", UTF8_SMTP)
    add("Olmayan Türkçe adrese gönderim", "orta", "serbest", lambda c: PoolMessage(
        c.msg(say(c)), (f"şükrü@{c.to.rpartition('@')[2]}", "to")), "Geçerli alıcıya mesaj gitmeli ya da açık hata dönmeli.", UTF8_SMTP)
    add("Aynı adres iki farklı adla", "dusuk", "ayni", lambda c: c.msg(
        say(c), ("To", f"Birinci <{c.to}>"), ("Cc", f"Ikinci <{c.to}>")), "Mesaj bir kez gelmeli.")
    add("Teslim edilen adres başlığı elle yazılmış (Delivered-To)", "orta", "serbest", lambda c: c.msg(
        say(c), first=line("Delivered-To", c.to)), "Sunucu döngü sanıp reddedebilir; kaybetmemeli.")
