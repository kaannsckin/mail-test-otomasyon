"""pool/bildirim.py — Bildirim mesajları: teslim raporu, okundu bilgisi, otomatik yanıt, liste."""
from __future__ import annotations

import gzip

from pool import files
from pool.core import CRLF, PAST_BUG, PoolMessage, attach, crlf, leaf, line, multi, rfc822, text, word


def _fields(*rows) -> bytes:
    return b"".join(line(name, value) for name, value in rows)


def _original(c, *rows, **options) -> bytes:
    return c.msg(text("Özgün mesajın metni.\n"), ("From", f"<{c.to}>"), ("To", "<olmayan@ornek.test>"), *rows,
                 subject=b"Ozgun mesaj", **options)


def _report(c, status: str, action: str, reason: str, *, original=None, recipients=("olmayan@ornek.test",), extra=(),
            subject: str = "", mail_from="") -> PoolMessage:
    """RFC 3464 teslim raporu; boş gönderenle yollanır."""
    per_message = _fields(("Reporting-MTA", "dns; mx.ornek.test"), ("Arrival-Date", c.date))
    blocks = b"".join(CRLF + _fields(("Final-Recipient", f"rfc822; {address}"), ("Action", action), ("Status", status),
                                     ("Diagnostic-Code", f"smtp; {status.replace('.', '')} {status} {reason}"), *extra) for address in recipients)
    parts = [text(c.body(f"Mesajınız şu alıcıya iletilemedi: {', '.join(recipients)}\nNeden: {reason}")),
             leaf("message/delivery-status", per_message + blocks, None)]
    if original != b"":
        parts.append(rfc822(original if original is not None else _original(c)))
    return PoolMessage(c.msg(multi("report", *parts, params="; report-type=delivery-status"),
                             ("From", "Posta Sistemi <mailer-daemon@ornek.test>"), ("Auto-Submitted", "auto-replied"),
                             subject=c.subject(subject or "İletilemedi: Özgün mesaj")), mail_from=mail_from)


def _receipt(c, disposition: str = "manual-action/MDN-sent-manually; displayed", *, drop=(), original=True, subject="Okundu: Özgün mesaj") -> PoolMessage:
    """RFC 8098 okundu bilgisi."""
    rows = [("Reporting-UA", "ornek.test; Eski Istemci 3.2"), ("Final-Recipient", f"rfc822;{c.sender}"),
            ("Original-Message-ID", c.mid("ozgun")), ("Disposition", disposition)]
    parts = [text(c.body("Mesajınız açıldı.")), leaf("message/disposition-notification", _fields(*(r for r in rows if r[0] not in drop)), None)]
    if original:
        parts.append(leaf("text/rfc822-headers", c.headers(subject=b"Ozgun mesaj"), "7bit"))
    return PoolMessage(c.msg(multi("report", *parts, params="; report-type=disposition-notification"), subject=c.subject(subject)), mail_from="")


def register(r) -> None:
    add = r.add
    opened = "Bildirim açılmalı ve okunmalı."

    # ── Teslim raporları ───────────────────────────────────────────
    for title, status, action, reason, severity in (
            ("alıcı yok (5.1.1)", "5.1.1", "failed", "User unknown", "kritik"),
            ("alıcının kutusu dolu (5.2.2)", "5.2.2", "failed", "Mailbox full", "yuksek"),
            ("mesaj çok büyük (5.3.4)", "5.3.4", "failed", "Message too big", "yuksek"),
            ("ilke gereği reddedildi (5.7.1)", "5.7.1", "failed", "Message rejected by policy", "yuksek"),
            ("alan adı bulunamadı (5.4.4)", "5.4.4", "failed", "Host not found", "orta"),
            ("gecikti, denemeler sürüyor (4.4.7)", "4.4.7", "delayed", "Delivery time expired", "yuksek"),
            ("teslim edildi (2.1.5)", "2.1.5", "delivered", "Delivered", "orta"),
            ("başka sunucuya aktarıldı", "2.0.0", "relayed", "Relayed", "dusuk"),
            ("dağıtım listesine açıldı", "2.0.0", "expanded", "Expanded", "dusuk")):
        add(f"Teslim raporu: {title}", severity, "ayni", lambda c, s=status, a=action, x=reason: _report(c, s, a, x), opened)
    add("Teslim raporu: özgün mesajda To başlığı yok (yalnızca gizli kopya)", "kritik", "ayni", lambda c: _report(
        c, "5.1.1", "failed", "User unknown", original=c.msg(text("Gizli kopyayla gönderilmiş özgün mesaj.\n"), drop=("To",), subject=b"Gizli kopya")),
        opened, PAST_BUG)
    add("Teslim raporu: özgün mesajın yalnızca başlıkları", "yuksek", "ayni", lambda c: PoolMessage(c.msg(multi(
        "report", text(c.body("Mesajınız iletilemedi.")), leaf("message/delivery-status", _fields(("Reporting-MTA", "dns; mx.ornek.test")) + CRLF
        + _fields(("Final-Recipient", "rfc822; olmayan@ornek.test"), ("Action", "failed"), ("Status", "5.1.1")), None),
        leaf("text/rfc822-headers", c.headers(subject=b"Ozgun mesaj"), "7bit"), params="; report-type=delivery-status")), mail_from=""), opened)
    add("Teslim raporu: özgün mesaj hiç eklenmemiş", "orta", "ayni", lambda c: _report(c, "5.1.1", "failed", "User unknown", original=b""), opened)
    add("Teslim raporu: on alıcı birden", "orta", "ayni", lambda c: _report(
        c, "5.1.1", "failed", "User unknown", recipients=tuple(f"olmayan{n}@ornek.test" for n in range(10))), "On adres de görünmeli.")
    add("Teslim raporu: Türkçe açıklama", "yuksek", "ayni", lambda c: _report(
        c, "5.2.2", "failed", "Posta kutusu dolu", subject="Gönderim başarısız: Şube çağrısı"), "Türkçe harfler doğru görünmeli.")
    add("Teslim raporu: özgün mesajda PDF eki var", "orta", "ayni", lambda c: _report(c, "5.3.4", "failed", "Message too big", original=c.msg(
        multi("mixed", text("Özgün\n"), attach("rapor.pdf", files.pdf(), "application/pdf")), subject=b"Ekli ozgun")), opened)
    add("Teslim raporu: durum alanları eksik", "orta", "okunur", lambda c: PoolMessage(c.msg(multi(
        "report", text(c.body("Durum alanları eksik rapor")), leaf("message/delivery-status", b"Reporting-MTA: dns; mx\r\n\r\n", None),
        params="; report-type=delivery-status")), mail_from=""), opened)
    add("Teslim raporu: Türkçe adresli alıcı (utf-8 rapor)", "dusuk", "serbest", lambda c: PoolMessage(c.msg(multi(
        "report", text(c.body()), leaf("message/global-delivery-status", _fields(("Reporting-MTA", "dns; mx.ornek.test")) + CRLF + _fields(
            ("Final-Recipient", "utf-8; şükrü@örnek.test"), ("Action", "failed"), ("Status", "5.1.1")), "8bit"),
        params="; report-type=delivery-status")), mail_from=""), opened)
    add("Teslim raporu: düz metin (eski sunucu)", "orta", "ayni", lambda c: PoolMessage(c.msg(text(c.body(
        "Hi. This is the qmail-send program at ornek.test.\nI'm afraid I wasn't able to deliver your message.\n\n<olmayan@ornek.test>:\nUser unknown\n\n"
        "--- Below this line is a copy of the message.")), ("From", "<MAILER-DAEMON@ornek.test>")), mail_from=""), opened)
    add("Teslim raporu: Exchange biçimi, HTML açıklamalı", "yuksek", "ayni", lambda c: PoolMessage(c.msg(multi(
        "report", multi("alternative", text(c.body()), text(c.html("<h3>Teslim edilemedi: Ozgun mesaj</h3>"), subtype="html")),
        leaf("message/delivery-status", _fields(("Reporting-MTA", "dns;EX01.ornek.test")) + CRLF + _fields(
            ("Final-recipient", "RFC822;olmayan@ornek.test"), ("Action", "failed"), ("Status", "5.1.10"), ("X-Display-Name", "olmayan")), None),
        rfc822(_original(c)), params="; report-type=delivery-status")), mail_from=""), opened)
    add("Teslim raporu: iç içe üç rapor", "dusuk", "ayni", lambda c: _report(c, "5.1.1", "failed", "User unknown", original=_report(
        c, "5.1.1", "failed", "User unknown", original=_report(c, "5.1.1", "failed", "User unknown").raw).raw), opened)
    add("Kötüye kullanım bildirimi (ARF)", "dusuk", "ayni", lambda c: PoolMessage(c.msg(multi(
        "report", text(c.body()), leaf("message/feedback-report", _fields(("Feedback-Type", "abuse"), ("User-Agent", "Ornek/1.0"), ("Version", "1")), None),
        rfc822(_original(c)), params="; report-type=feedback-report")), mail_from=""), opened)

    # ── Okundu bilgileri ───────────────────────────────────────────
    for title, disposition, severity in (
            ("elle onaylanmış", "manual-action/MDN-sent-manually; displayed", "kritik"),
            ("otomatik gönderilmiş", "automatic-action/MDN-sent-automatically; displayed", "yuksek"),
            ("okunmadan silindi", "manual-action/MDN-sent-automatically; deleted", "yuksek"),
            ("reddedildi", "manual-action/MDN-sent-manually; denied", "dusuk"),
            ("bilinmeyen durum", "otomatik; belirsiz", "orta")):
        add(f"Okundu bilgisi: {title}", severity, "ayni", lambda c, d=disposition: _receipt(c, d), "Okundu bilgisi açılmalı.", PAST_BUG)
    add("Okundu bilgisi: Outlook düzeni (üçüncü bölüm yok, HTML açıklama)", "kritik", "ayni", lambda c: PoolMessage(c.msg(multi(
        "report", text(c.html("<p>Kime: Destek<br>Konu: Şube çağrısı<br>15.01.2026 10:35 tarihinde okundu.</p>"), subtype="html"),
        leaf('message/disposition-notification; name="details.txt"', _fields(
            ("Final-recipient", f"RFC822; {c.sender}"), ("Disposition", "automatic-action/MDN-sent-automatically; displayed"),
            ("X-MSExch-Correlation-Key", "YXJhbWEgYW5haHRhcmk=")), None, ("Content-Disposition", 'attachment; filename="details.txt"')),
        params="; report-type=disposition-notification"), subject=c.subject("Okundu: Şube çağrısı")), mail_from=""), "Okundu bilgisi açılmalı.", PAST_BUG)
    add("Okundu bilgisi: özgün mesaj bölümü yok", "yuksek", "ayni", lambda c: _receipt(c, original=False), "Okundu bilgisi açılmalı.", PAST_BUG)
    add("Okundu bilgisi: Disposition alanı eksik", "yuksek", "okunur", lambda c: _receipt(c, drop=("Disposition",)), "Mesaj açılmalı.", PAST_BUG)
    add("Okundu bilgisi: özgün Message-ID eksik", "orta", "ayni", lambda c: _receipt(c, drop=("Original-Message-ID",)), "Mesaj açılmalı.")
    add("Okundu bilgisi: report-type yazılmamış", "orta", "okunur", lambda c: (lambda m: PoolMessage(
        m.raw.replace(b"; report-type=disposition-notification", b""), mail_from=""))(_receipt(c)), "Mesaj açılmalı.", PAST_BUG)
    add("Okundu bilgisi: düz metin olarak", "orta", "ayni", lambda c: PoolMessage(c.msg(
        text(c.body("Mesajınız 15.01.2026 10:35 tarihinde okundu.")), subject=c.subject("Okundu: Şube çağrısı")), mail_from=""), opened)
    add("Okundu bilgisi: bölüm base64 ile kodlanmış", "orta", "okunur", lambda c: PoolMessage(c.msg(multi(
        "report", text(c.body()), leaf("message/disposition-notification", _fields(("Final-Recipient", f"rfc822;{c.sender}"),
        ("Disposition", "manual-action/MDN-sent-manually; displayed")), "base64"), params="; report-type=disposition-notification")), mail_from=""), "Mesaj açılmalı.", PAST_BUG)

    # ── Okundu bilgisi istekleri ───────────────────────────────────
    ask = "Okundu bilgisi gönderilsin mi sorusu çıkabilir."
    for title, rows, severity, rule in (
            ("Disposition-Notification-To", lambda c: (("Disposition-Notification-To", f"<{c.sender}>"),), "yuksek", "ayni"),
            ("Return-Receipt-To", lambda c: (("Return-Receipt-To", f"<{c.sender}>"),), "orta", "ayni"),
            ("X-Confirm-Reading-To", lambda c: (("X-Confirm-Reading-To", f"<{c.sender}>"),), "dusuk", "ayni"),
            ("başka bir adrese", lambda c: (("Disposition-Notification-To", "<baska@ornek.test>"),), "orta", "ayni"),
            ("Türkçe adla", lambda c: (("Disposition-Notification-To", word("Ayşe Çalışkan") + f" <{c.sender}>".encode()),), "orta", "ayni"),
            ("geçersiz adresle", lambda c: (("Disposition-Notification-To", "gecersiz"),), "orta", "okunur")):
        add(f"Okundu bilgisi isteği: {title}", severity, rule, lambda c, m=rows: c.msg(text(c.body()), *m(c)), ask)

    # ── Otomatik yanıtlar ve sistem mesajları ──────────────────────
    auto = lambda title, severity, body, *rows, subject="", null=True, look=opened: add(  # noqa: E731
        title, severity, "ayni", lambda c: PoolMessage(c.msg(text(c.body(body)), *rows, subject=c.subject(subject or title)),
                                                       mail_from="" if null else None), look)
    auto("Otomatik yanıt: izindeyim", "yuksek", "20 Ocak'a kadar izindeyim.", ("Auto-Submitted", "auto-replied"), ("X-Auto-Response-Suppress", "All"),
         ("Precedence", "bulk"), subject="Otomatik yanıt: Şube çağrısı")
    auto("Otomatik yanıt, işaret başlığı yok", "orta", "Ofis dışındayım.", subject="Ofis dışında", look="Karşı taraf otomatik yanıtla döngüye girmemeli.")
    auto("Otomatik oluşturulmuş uyarı (Auto-Submitted: auto-generated)", "orta", "Disk doluluk oranı %91", ("Auto-Submitted", "auto-generated"), null=False)
    auto("Zamanlanmış görev çıktısı (cron)", "dusuk", "/bin/sh: 1: yedekle: not found", ("Auto-Submitted", "auto-generated"), ("X-Cron-Env", "<SHELL=/bin/sh>"), null=False)
    add("Mesaj geri çağırma (Outlook)", "orta", "ayni", lambda c: c.msg(multi("mixed", text(c.body("Gönderen bu mesajı geri çağırmak istiyor.")), attach(
        "winmail.dat", files.tnef("geri-cagir.txt"), "application/ms-tnef")), subject=c.subject("Geri Çağır: Şube çağrısı")), "Mesaj açılmalı.")
    add("Sesli mesaj bildirimi", "orta", "ayni", lambda c: c.msg(multi("voice-message", text(c.body("1 yeni sesli mesaj, 12 sn")), attach(
        "sesli-mesaj.wav", files.wav(), "audio/wav"), params="; version=2.0")), "Ses dosyası dinlenebilmeli.")
    add("Faks bildirimi", "dusuk", "ayni", lambda c: c.msg(multi("mixed", text(c.body("1 sayfalık faks")), attach(
        "faks.tif", files.tiff(), "image/tiff"))), "Faks resmi görünmeli.")
    add("Toplu DMARC raporu", "dusuk", "ayni", lambda c: c.msg(attach(
        "ornek.test!deneme.test!1768435200!1768521599.xml.gz", gzip.compress(b"<feedback><version>1.0</version></feedback>", mtime=0), "application/gzip")), "Ek görünmeli.")

    # ── Posta listeleri ve toplu gönderim ──────────────────────────
    listed = lambda title, severity, rows, look="", rule="ayni", extra="": add(  # noqa: E731
        title, severity, rule, lambda c: c.msg(text(c.body(extra)), ("List-Id", "Deneme listesi <liste.ornek.test>"), *rows), look)
    listed("Liste mesajı: bütün liste başlıkları", "orta", (("List-Post", "<mailto:liste@ornek.test>"), ("List-Help", "<https://ornek.test/yardim>"),
           ("List-Archive", "<https://ornek.test/arsiv>"), ("List-Owner", "<mailto:yonetici@ornek.test>"), ("Precedence", "list")))
    listed("Listeden çıkma: e-posta adresi", "orta", (("List-Unsubscribe", "<mailto:cik@ornek.test?subject=cik>"),), "Listeden çıkma düğmesi görünebilir.")
    listed("Listeden çıkma: tek tıkla", "yuksek", (("List-Unsubscribe", "<https://ornek.test/cik?k=1>, <mailto:cik@ornek.test>"),
           ("List-Unsubscribe-Post", "List-Unsubscribe=One-Click")), "Listeden çıkma düğmesi görünebilir.")
    listed("Listeden çıkma: açılı ayraçsız adres", "dusuk", (("List-Unsubscribe", "https://ornek.test/cik"),), "Mesaj açılmalı.", "okunur")
    listed("Liste altbilgisi eklenmiş", "dusuk", (("Precedence", "list"),), "Altbilgi görünmeli.",
           extra="_______________________________________________\nDeneme listesi\nhttps://ornek.test/liste")
    add("Liste özeti: on mesaj tek mesajda", "orta", "ayni", lambda c: c.msg(multi(
        "mixed", text(c.body("Bugünkü konular: 10")), multi("digest", *(CRLF + c.msg(text(f"Liste mesajı {n}\n"), subject=b"Konu %d" % n) for n in range(10))))),
        "On mesaj da açılabilmeli.")
    add("Liste adına gönderilmiş, asıl gönderen Reply-To'da", "orta", "ayni", lambda c: c.msg(
        text(c.body()), ("From", word("Ayşe Çalışkan (Deneme listesi üzerinden)") + f" <{c.sender}>".encode()), ("Reply-To", word("Ayşe Çalışkan") + b" <ayse@ornek.test>"),
        ("List-Id", "<liste.ornek.test>")), "Yanıtla deyince ayse@ornek.test gelmeli.")
    add("Toplu gönderim başlıkları (Feedback-ID, X-CSA…)", "dusuk", "ayni", lambda c: c.msg(
        text(c.body()), ("Feedback-ID", "1:kampanya:ornek"), ("X-CSA-Complaints", "sikayet@ornek.test"), ("Precedence", "bulk")))
