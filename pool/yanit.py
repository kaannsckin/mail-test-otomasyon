"""pool/yanit.py — Yanıt zinciri: konuşma başlıkları, alıntılar, iletilen mesajlar."""
from __future__ import annotations

from pool import files
from pool.core import CRLF, attach, inline, leaf, line, multi, rfc822, text, word

PREFIXES = (("Re:", "yuksek"), ("RE:", "yuksek"), ("Ynt:", "kritik"), ("YNT:", "yuksek"), ("Yan:", "orta"), ("Cvp:", "orta"),
            ("AW:", "dusuk"), ("SV:", "dusuk"), ("Re[2]:", "dusuk"), ("Fwd:", "yuksek"), ("FW:", "yuksek"), ("İlt:", "yuksek"))


def register(r) -> None:
    add = r.add
    page = lambda c, extra: text(c.html(extra), subtype="html")  # noqa: E731
    linked = lambda c, entity=None, *rows, parent="ilk-mesaj", **kw: c.msg(  # noqa: E731
        entity or text(c.body()), ("In-Reply-To", c.mid(parent)), ("References", c.mid(parent)), *rows, **kw)
    chain = "Konuşma görünümünde ilgili mesajlarla birlikte durmalı."

    # ── Bir konuşmanın mesajları ───────────────────────────────────
    topic = "Konuşma sınaması"
    add("Konuşmanın ilk mesajı", "yuksek", "ayni", lambda c: c.msg(
        text(c.body("Bu mesaj üç mesajlık konuşmanın BİRİNCİSİDİR.")), ("Message-ID", c.mid("konusma-1")), subject=word(topic)), chain)
    add("Konuşmanın ikinci mesajı", "yuksek", "ayni", lambda c: c.msg(
        text(c.body("Bu mesaj üç mesajlık konuşmanın İKİNCİSİDİR.")), ("Message-ID", c.mid("konusma-2")), ("In-Reply-To", c.mid("konusma-1")),
        ("References", c.mid("konusma-1")), subject=b"Re: " + word(topic)), chain)
    add("Konuşmanın üçüncü mesajı", "yuksek", "ayni", lambda c: c.msg(
        text(c.body("Bu mesaj üç mesajlık konuşmanın ÜÇÜNCÜSÜDÜR.")), ("Message-ID", c.mid("konusma-3")), ("In-Reply-To", c.mid("konusma-2")),
        ("References", c.mid("konusma-1") + " " + c.mid("konusma-2")), subject=b"Re: " + word(topic)), chain)
    add("Aynı konulu ama ilgisiz mesaj", "orta", "ayni", lambda c: c.msg(
        text(c.body("Konusu aynı, konuşması farklıdır.")), subject=word(topic)), "Üç mesajlık konuşmaya karışmamalı.")
    add("Konuşmada konu değişmiş", "orta", "ayni", lambda c: linked(c, parent="konusma-3", subject=c.subject("Yeni konu başlığı")),
        "Gmail ayrı, Outlook aynı konuşmada gösterebilir.")

    # ── Konuşma başlıkları ─────────────────────────────────────────
    ids = lambda c, n: [c.mid(f"zincir-{i}") for i in range(n)]  # noqa: E731
    for title, make, severity, rule in (
            ("In-Reply-To ve References doğru", lambda c: (("In-Reply-To", c.mid("a")), ("References", c.mid("a"))), "yuksek", "ayni"),
            ("Yalnızca In-Reply-To", lambda c: (("In-Reply-To", c.mid("a")),), "orta", "ayni"),
            ("Yalnızca References", lambda c: (("References", c.mid("a")),), "orta", "ayni"),
            ("References 50 kimlik, katlanmış", lambda c: (("References", "\r\n ".join(ids(c, 50))),), "orta", "ayni"),
            ("References 400 kimlik", lambda c: (("References", "\r\n ".join(ids(c, 400))),), "orta", "serbest"),
            ("References tek satırda, 1.500 karakterden uzun", lambda c: (("References", " ".join(ids(c, 60))),), "orta", "serbest"),
            ("References virgülle ayrılmış", lambda c: (("References", ", ".join(ids(c, 3))),), "dusuk", "okunur"),
            ("References arasında boşluk yok", lambda c: (("References", "".join(ids(c, 3))),), "dusuk", "okunur"),
            ("References açılı ayraçsız", lambda c: (("References", " ".join(i.strip("<>") for i in ids(c, 3))),), "dusuk", "okunur"),
            ("References mesajın kendisini gösteriyor", lambda c: (("References", c.mid()), ("In-Reply-To", c.mid())), "orta", "okunur"),
            ("In-Reply-To boş", lambda c: (("In-Reply-To", ""),), "dusuk", "okunur"),
            ("In-Reply-To içinde açıklama metni", lambda c: (("In-Reply-To", f"Mesajiniz ({c.mid('a')}) hakkinda"),), "dusuk", "okunur"),
            ("In-Reply-To iki kimlik", lambda c: (("In-Reply-To", f"{c.mid('a')} {c.mid('b')}"),), "dusuk", "ayni"),
            ("Outlook konuşma başlıkları (Thread-Index)", lambda c: (("Thread-Topic", word(topic)),
             ("Thread-Index", "AdyKazLy3QkGZ1dZRkSxVq0f0o3u8gAAAAAB")), "orta", "ayni"),
            ("Bozuk Thread-Index", lambda c: (("Thread-Index", "!!!gecersiz!!!"),), "dusuk", "ayni")):
        add(f"Konuşma başlığı: {title}", severity, rule, lambda c, m=make: c.msg(text(c.body()), *m(c)), "Mesaj normal açılmalı.")

    # ── Konu önekleri ──────────────────────────────────────────────
    for prefix, severity in PREFIXES:
        add(f"Konu öneki {prefix}", severity, "ayni", lambda c, p=prefix: linked(
            c, subject=(p.encode() if p.isascii() else word(p)) + b" " + c.subject("Şube çağrısı")), "Önek bir kez görünmeli.")
    add("Konuda dört kez Re:", "dusuk", "ayni", lambda c: linked(c, subject=b"Re: Re: RE: re: " + c.subject("Uzayan yazışma")), chain)
    add("Konuda karışık önekler (Ynt: Fwd: Re:)", "orta", "ayni", lambda c: linked(c, subject=b"Ynt: Fwd: Re: " + c.subject("Karışık")), chain)
    add("Konu öneki kodlu sözcüğün içinde", "orta", "ayni", lambda c: linked(c, subject=word("Ynt: Şube çağrısı") + b" " + c.marker.encode()), chain)
    add("Konu yalnızca Re:", "orta", "ayni", lambda c: linked(c, subject=b"Re:"), chain)

    # ── Alıntı biçimleri ───────────────────────────────────────────
    quoted = lambda title, severity, extra, look="", **kw: add(  # noqa: E731
        title, severity, "ayni", lambda c: linked(c, text(c.body(extra), cte="8bit", **kw)), look)
    quoted("Alıntı > işaretleriyle", "yuksek", "> Önceki mesajın birinci satırı\n> İkinci satırı", "Alıntı ayırt edilmeli.")
    quoted("On düzey iç içe alıntı", "orta", "\n".join(">" * n + f" Düzey {n}" for n in range(10, 0, -1)))
    quoted("Outlook alıntısı (-----Özgün İleti-----)", "yuksek",
           "-----Özgün İleti-----\nKimden: Ali Veli\nGönderildi: 14 Ocak 2026 Çarşamba 09:15\nKime: Destek\nKonu: Şube çağrısı\n\nÖnceki mesaj.")
    quoted("Gmail alıntısı (… şunu yazdı:)", "yuksek",
           "Ali Veli <ali@ornek.test>, 14 Oca 2026 Çar, 09:15 tarihinde şunu yazdı:\n\n> Önceki mesaj.")
    quoted("Alıntının altına yazılmış yanıt", "orta", "> Soru: Toplantı ne zaman?\n\nYanıt: Yarın 10:00.", "Yanıt gizlenmemeli.")
    quoted("Alıntı satırları arasına yazılmış yanıtlar", "orta", "> Birinci soru?\nEvet.\n> İkinci soru?\nHayır.", "İki yanıt da görünmeli.")
    quoted("Alıntıda | işareti", "dusuk", "| Eski biçim alıntı\n| ikinci satır")
    quoted("500 satırlık alıntı", "orta", "\n".join(f"> Eski satır {n}" for n in range(500)), "Alıntı daraltılabilir; tamamı açılabilmeli.")
    quoted("İmza ayırıcısı (-- ve boşluk)", "orta", "-- \nAyşe Gül Çalışkan\nBilgi İşlem", "İmza silinmemeli.")
    quoted("Yalnızca alıntıdan oluşan yanıt", "dusuk", "> Bütün metin alıntı")
    html_reply = lambda title, severity, extra, look="": add(  # noqa: E731
        title, severity, "ayni", lambda c: linked(c, multi("alternative", text(c.body()), page(c, extra))), look)
    html_reply("HTML alıntı (blockquote)", "yuksek", "<blockquote type=cite style='border-left:2px solid #00f;padding-left:8px'>Önceki mesaj</blockquote>",
               "Alıntı ayırt edilmeli.")
    html_reply("Gmail HTML alıntısı", "orta", '<div class="gmail_quote"><div dir="ltr" class="gmail_attr">14 Oca tarihinde şunu yazdı:<br></div>'
               '<blockquote class="gmail_quote" style="margin:0 0 0 .8ex;border-left:1px solid #ccc;padding-left:1ex">Önceki mesaj</blockquote></div>')
    html_reply("Outlook HTML alıntısı (çizgili başlık)", "yuksek", '<div style="border:none;border-top:solid #E1E1E1 1.0pt;padding:3.0pt 0cm 0cm 0cm">'
               "<p class=MsoNormal><b>Kimden:</b> Ali Veli<br><b>Gönderildi:</b> 14 Ocak 2026 09:15<br><b>Konu:</b> Şube çağrısı</p></div><p>Önceki mesaj</p>")
    html_reply("Yanıtta otuz kat iç içe HTML alıntı", "orta", "<blockquote>" * 30 + "En eski mesaj" + "</blockquote>" * 30, "Telefonda okunur kalmalı.")

    # ── İletilen mesajlar ──────────────────────────────────────────
    inner = lambda c, entity=None, *rows, **kw: c.msg(entity or text(c.body("İletilen özgün mesaj")), *rows, **kw)  # noqa: E731
    fwd = lambda c, *parts: c.msg(multi("mixed", text(c.body()), *parts), subject=b"Fwd: " + c.subject())  # noqa: E731
    add("İletilen mesaj ek olarak", "yuksek", "ayni", lambda c: fwd(c, rfc822(inner(c))), "Ekteki mesaj açılmalı.")
    add("İletilen mesaj gövdede", "yuksek", "ayni", lambda c: c.msg(text(c.body(
        "---------- Forwarded message ---------\nGönderen: Ali Veli <ali@ornek.test>\nDate: 14 Oca 2026 Çar, 09:15\nSubject: Şube çağrısı\n\nÖzgün mesaj.")),
        subject=b"Fwd: " + c.subject()))
    add("Ekli mesaj ek olarak iletilmiş", "yuksek", "ayni", lambda c: fwd(c, rfc822(inner(c, multi(
        "mixed", text(c.body("İçteki mesaj")), attach("rapor.pdf", files.pdf(), "application/pdf"))))), "İçteki mesajın PDF'i açılmalı.")
    add("İletilen mesajın ekleri dışa alınmış", "orta", "ayni", lambda c: fwd(
        c, attach("rapor.pdf", files.pdf(), "application/pdf"), attach("not.txt", b"Not\r\n", "text/plain")), "İki ek de görünmeli.")

    def deep(c, levels: int) -> bytes:
        raw = inner(c)
        for level in range(levels):
            raw = c.msg(multi("mixed", text(c.body(f"İletme düzeyi {level + 1}")), rfc822(raw)), subject=b"Fwd: " + c.subject())
        return raw

    add("Beş kez iletilmiş mesaj (iç içe ek)", "orta", "ayni", lambda c: deep(c, 5), "En içteki mesaj açılabilmeli.")
    add("Üç ayrı mesaj tek mesajda iletilmiş", "orta", "ayni", lambda c: fwd(c, *(
        rfc822(inner(c, text(c.body(f"{n}. özgün mesaj")), subject=c.subject(f"Özgün {n}"))) for n in (1, 2, 3))), "Üç mesaj da açılmalı.")
    add("İletilen mesajın konusu kodsuz Türkçe", "yuksek", "okunur", lambda c: fwd(c, rfc822(inner(
        c, subject="Şube çağrısı".encode("windows-1254")))), "Ekteki mesaj açılmalı.")
    add("İletilen mesajda To başlığı yok", "yuksek", "ayni", lambda c: fwd(c, rfc822(inner(c, drop=("To",)))), "Ekteki mesaj açılmalı.")
    add("İletilen mesajın dosya adı Türkçe (.eml)", "orta", "ayni", lambda c: fwd(c, rfc822(
        inner(c), ("Content-Disposition", "attachment;\r\n filename*=utf-8''%C5%9Eube%20%C3%A7a%C4%9Fr%C4%B1s%C4%B1.eml"))), "Ek adı: Şube çağrısı.eml")
    add("İletilen mesaj quoted-printable diye etiketli", "orta", "okunur", lambda c: fwd(
        c, line("Content-Transfer-Encoding", "quoted-printable") + rfc822(inner(c))), "Ekteki mesaj açılmalı.")
    add("İletilen mesaj yalnızca başlıklardan oluşuyor", "dusuk", "ayni", lambda c: fwd(c, leaf(
        "text/rfc822-headers", c.headers(), "7bit")), "Başlıklar metin olarak görünmeli.")
    add("İletilen mesajda gömülü resim ve ek", "yuksek", "ayni", lambda c: fwd(c, rfc822(inner(c, multi(
        "mixed", multi("related", page(c, '<img src="cid:l@mto">'), inline("l@mto", files.png())), attach("a.xlsx", files.xlsx()))))),
        "Ekteki mesajda resim ve Excel görünmeli.")
    add("Yanıtta özgün mesajın eki de duruyor", "orta", "ayni", lambda c: linked(c, multi(
        "mixed", text(c.body("> Önceki mesaj")), attach("rapor.pdf", files.pdf(), "application/pdf"))), "Ek görünmeli.")
    add("Bir listeye yanıt (Reply-To liste adresi)", "orta", "ayni", lambda c: linked(
        c, None, ("Reply-To", "<liste@ornek.test>"), ("List-Id", "Deneme listesi <liste.ornek.test>")), "Yanıtla deyince liste adresi gelmeli.")
    add("Boş yanıt: yalnızca satır sonları ve imza", "dusuk", "ayni", lambda c: linked(
        c, text(f"\n\n\n-- \nAyşe {c.marker}\n")), "Mesaj açılmalı.")
    add("İletilen mesajın gövdesi 8 bit, dış kap 7bit", "orta", "okunur", lambda c: fwd(
        c, line("Content-Type", "message/rfc822") + line("Content-Transfer-Encoding", "7bit") + CRLF
        + inner(c, text(c.body("8 bit iç mesaj"), cte="8bit"))), "Türkçe harfler doğru görünmeli.")
