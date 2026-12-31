"""pool/takvim.py — Takvim: davet, yanıt, iptal, yineleme, saat dilimi, bozuk iCalendar."""
from __future__ import annotations

import re
from datetime import timedelta
from email.utils import parsedate_to_datetime

from pool import files
from pool.core import PAST_BUG, attach, b64, crlf, leaf, multi, text

ISTANBUL = ["BEGIN:VTIMEZONE", "TZID:Europe/Istanbul", "BEGIN:STANDARD", "DTSTART:19700101T000000",
            "TZOFFSETFROM:+0300", "TZOFFSETTO:+0300", "TZNAME:+03", "END:STANDARD", "END:VTIMEZONE"]
OLD_ISTANBUL = ["BEGIN:VTIMEZONE", "TZID:Eski Türkiye", "BEGIN:STANDARD", "DTSTART:19701025T040000",
                "RRULE:FREQ=YEARLY;BYDAY=-1SU;BYMONTH=10", "TZOFFSETFROM:+0300", "TZOFFSETTO:+0200", "END:STANDARD",
                "BEGIN:DAYLIGHT", "DTSTART:19700329T030000", "RRULE:FREQ=YEARLY;BYDAY=-1SU;BYMONTH=3",
                "TZOFFSETFROM:+0200", "TZOFFSETTO:+0300", "END:DAYLIGHT", "END:VTIMEZONE"]
LONDON = ["BEGIN:VTIMEZONE", "TZID:Europe/London", "BEGIN:STANDARD", "DTSTART:19701025T020000",
          "RRULE:FREQ=YEARLY;BYDAY=-1SU;BYMONTH=10", "TZOFFSETFROM:+0100", "TZOFFSETTO:+0000", "END:STANDARD",
          "BEGIN:DAYLIGHT", "DTSTART:19700329T010000", "RRULE:FREQ=YEARLY;BYDAY=-1SU;BYMONTH=3",
          "TZOFFSETFROM:+0000", "TZOFFSETTO:+0100", "END:DAYLIGHT", "END:VTIMEZONE"]


def fold(row: str) -> bytes:
    """iCalendar satırı: en çok 75 bayt, devamı boşlukla (UTF-8 harfi bölünmez)."""
    out, current = [], b""
    for char in row:
        data = char.encode("utf-8")
        if len(current) + len(data) > 75:
            out.append(current)
            current = b" "
        current += data
    return b"\r\n".join([*out, current]) + b"\r\n"


class Meeting:
    """Bir davetin parçaları; tarih, gönderim gününden 7 gün sonradır."""

    def __init__(self, c):
        self.c = c
        self.now = parsedate_to_datetime(c.date)
        self.day = self.now + timedelta(days=7)

    def at(self, hour: int = 10, minute: int = 0, days: int = 0) -> str:
        return (self.day + timedelta(days=days)).strftime("%Y%m%d") + f"T{hour:02d}{minute:02d}00"

    def date(self, days: int = 0) -> str:
        return (self.day + timedelta(days=days)).strftime("%Y%m%d")

    def event(self, *extra, when=None, drop=(), uid: str = "", summary: str = "Deneme toplantısı", sequence: int = 0,
              status: str = "CONFIRMED", kind: str = "VEVENT", organizer: str = "", attendee: str = "") -> list:
        c = self.c
        rows = [
            f"UID:{uid or c.mid().strip('<>')}", f"DTSTAMP:{self.now.strftime('%Y%m%d')}T080000Z",
            *(when or [f"DTSTART;TZID=Europe/Istanbul:{self.at(10)}", f"DTEND;TZID=Europe/Istanbul:{self.at(11)}"]),
            f"SUMMARY:{summary} {c.marker}", organizer or f"ORGANIZER;CN=Mail Test Havuzu:mailto:{c.sender}",
            attendee or f"ATTENDEE;ROLE=REQ-PARTICIPANT;PARTSTAT=NEEDS-ACTION;RSVP=TRUE;CN=Alıcı:mailto:{c.to}",
            f"SEQUENCE:{sequence}", f"STATUS:{status}", "LOCATION:Toplantı odası 3", *extra]
        return [f"BEGIN:{kind}", *(row for row in rows if row and row.split(":")[0].split(";")[0] not in drop), f"END:{kind}"]

    def calendar(self, method: str, *components, zone=ISTANBUL, head=None) -> bytes:
        rows = ["BEGIN:VCALENDAR", *(head if head is not None else ["PRODID:-//Mail Otomasyon//Havuz//TR", "VERSION:2.0"]),
                *([f"METHOD:{method}"] if method else []), *zone, *(r for part in components for r in part), "END:VCALENDAR"]
        return b"".join(fold(row) for row in rows)


def register(r) -> None:
    add = r.add

    def wrap(c, ics: bytes, method: str = "REQUEST", params: str = "", cte: str = "base64", extra: str = "") -> bytes:
        """Outlook/Gmail düzeni: düz metin + HTML + text/calendar."""
        content_type = "text/calendar; charset=utf-8" + (f"; method={method}" if method else "") + params
        return c.msg(multi("alternative", text(c.body(extra)), text(c.html(f"<p>{extra}</p>"), subtype="html"),
                           leaf(content_type, ics, cte)))

    def invite(title, severity, look, make, *tags, rule="ayni", method="REQUEST"):
        """``make(m)`` takvim bölümünün olay satırlarını döndürür."""
        add(title, severity, rule, lambda c: (lambda m: wrap(c, m.calendar(method, make(m)), method))(Meeting(c)), look, *tags)

    buttons = "Kabul/Ret düğmeleri ve doğru saat görünmeli."
    ten = "Toplantı saati 10:00 (Türkiye) görünmeli."

    # ── Yöntemler ──────────────────────────────────────────────────
    invite("Toplantı daveti", "kritik", buttons + " " + ten, lambda m: m.event(), PAST_BUG)

    def answer(title, partstat, severity, look, *extra, method="REPLY"):
        add(title, severity, "ayni", lambda c: (lambda m: wrap(c, m.calendar(method, m.event(
            *extra, uid=c.mid("davet").strip("<>"), organizer=f"ORGANIZER:mailto:{c.to}",
            attendee=f"ATTENDEE;PARTSTAT={partstat};CN=Mail Test Havuzu:mailto:{c.sender}")), method))(Meeting(c)), look, PAST_BUG)

    answer("Davet yanıtı: kabul edildi", "ACCEPTED", "kritik", "\"Kabul etti\" bilgisi görünmeli; mesaj açılmalı.")
    answer("Davet yanıtı: reddedildi", "DECLINED", "kritik", "\"Reddetti\" bilgisi görünmeli; mesaj açılmalı.")
    answer("Davet yanıtı: belirsiz", "TENTATIVE", "yuksek", "\"Belirsiz\" bilgisi görünmeli; mesaj açılmalı.")
    answer("Davet yanıtı: notla birlikte kabul", "ACCEPTED", "orta", "Not görünmeli.", "COMMENT:Geç katılacağım\\, şimdiden özür dilerim")
    answer("Davet yanıtı: başkasına devredildi", "DELEGATED;DELEGATED-TO=\"mailto:vekil@ornek.test\"", "dusuk", "Mesaj açılmalı.")
    answer("Yeni saat önerisi (COUNTER)", "TENTATIVE", "yuksek", "Önerilen saat görünmeli.", "COMMENT:Bir saat sonra olabilir mi?", method="COUNTER")
    invite("Yeni saat önerisi reddedildi (DECLINECOUNTER)", "dusuk", "Mesaj açılmalı.", lambda m: m.event(), method="DECLINECOUNTER")
    invite("Toplantı iptali", "kritik", "\"İptal edildi\" bilgisi görünmeli.",
           lambda m: m.event(uid=m.c.mid("davet").strip("<>"), sequence=1, status="CANCELLED", summary="İptal: Deneme toplantısı"), PAST_BUG, method="CANCEL")
    invite("Toplantı güncellemesi (saat değişti)", "yuksek", "Yeni saat 14:00 görünmeli, ikinci kayıt oluşmamalı.", lambda m: m.event(
        uid=m.c.mid("davet").strip("<>"), sequence=2,
        when=[f"DTSTART;TZID=Europe/Istanbul:{m.at(14)}", f"DTEND;TZID=Europe/Istanbul:{m.at(15)}"]))
    invite("Eski sıra numaralı güncelleme (geç gelmiş)", "orta", "Eski bilgi yenisinin üzerine yazılmamalı.",
           lambda m: m.event(uid=m.c.mid("davet").strip("<>"), sequence=0, summary="Eski sürüm"))
    invite("Yayımlanan etkinlik (PUBLISH, katılımcısız)", "orta", "Takvime ekleme seçeneği görünmeli.",
           lambda m: m.event(drop=("ATTENDEE",)), method="PUBLISH")
    invite("Seriye tarih ekleme (ADD)", "dusuk", "Mesaj açılmalı.", lambda m: m.event(uid=m.c.mid("seri").strip("<>"), sequence=1), method="ADD")
    invite("Güncel bilgi isteği (REFRESH)", "dusuk", "Mesaj açılmalı.",
           lambda m: m.event(drop=("DTSTART", "DTEND", "STATUS", "SUMMARY", "LOCATION")), method="REFRESH")

    # ── Mesaj düzeni ───────────────────────────────────────────────
    ics = lambda c, method="REQUEST": Meeting(c).calendar(method, Meeting(c).event())  # noqa: E731
    calendar_type = "text/calendar; charset=utf-8; method=REQUEST"
    add("Davet yalnızca .ics eki olarak", "yuksek", "ayni", lambda c: c.msg(multi(
        "mixed", text(c.body()), attach("davet.ics", ics(c), calendar_type))), "Ek açılınca toplantı görünmeli.")
    add("Davet hem bölüm hem .ics eki olarak (Google düzeni)", "yuksek", "ayni", lambda c: c.msg(multi(
        "mixed", multi("alternative", text(c.body()), text(c.html(), subtype="html"), leaf(calendar_type, ics(c))),
        attach("invite.ics", ics(c), "application/ics"))), "Davet bir kez görünmeli.")
    add("Mesajın tamamı takvim verisi", "yuksek", "ayni", lambda c: c.msg(leaf(calendar_type, ics(c))), buttons)
    add("Davet, application/octet-stream türünde", "orta", "ayni", lambda c: c.msg(multi(
        "mixed", text(c.body()), attach("davet.ics", ics(c)))), "Ek açılınca toplantı görünmeli.")
    for cte in ("quoted-printable", "8bit"):
        add(f"Davet {cte} ile kodlanmış", "yuksek", "ayni", lambda c, e=cte: wrap(c, ics(c), cte=e), buttons)
    add("Davette method parametresi yok", "yuksek", "ayni", lambda c: wrap(c, ics(c), method=""), buttons)
    add("Davette method iki yerde farklı", "orta", "ayni", lambda c: wrap(c, ics(c, "CANCEL"), method="REQUEST"), "Mesaj açılmalı.")
    add("Davette karakter seti yazılmamış", "orta", "okunur", lambda c: c.msg(multi(
        "alternative", text(c.body()), leaf("text/calendar; method=REQUEST", ics(c)))), "Türkçe başlık doğru görünmeli.")
    add("Davet ve toplantı belgesi eki", "yuksek", "ayni", lambda c: c.msg(multi(
        "mixed", multi("alternative", text(c.body()), leaf(calendar_type, ics(c))),
        attach("gundem.pdf", files.pdf("Toplanti gundemi"), "application/pdf"))), "Davet düğmeleri ve PDF görünmeli.")
    add("Davet metni ile takvim verisi farklı saat söylüyor", "orta", "ayni", lambda c: wrap(c, ics(c), extra="Toplantı saati: 16:00"), ten)

    # ── Saat dilimi ────────────────────────────────────────────────
    def zoned(title, severity, look, start, end, zone=(), *tags, rule="ayni"):
        add(title, severity, rule, lambda c: (lambda m: wrap(c, m.calendar("REQUEST", m.event(when=[start(m), end(m)]), zone=zone)))(Meeting(c)),
            look, *tags)

    zoned("Saat UTC olarak yazılmış", "kritik", ten, lambda m: f"DTSTART:{m.at(7)}Z", lambda m: f"DTEND:{m.at(8)}Z", (), PAST_BUG)
    zoned("Saat dilimi adı var, tanımı yok", "yuksek", ten, lambda m: f"DTSTART;TZID=Europe/Istanbul:{m.at(10)}",
          lambda m: f"DTEND;TZID=Europe/Istanbul:{m.at(11)}", (), PAST_BUG)
    zoned("Windows saat dilimi adı (Turkey Standard Time)", "yuksek", ten, lambda m: f"DTSTART;TZID=Turkey Standard Time:{m.at(10)}",
          lambda m: f"DTEND;TZID=Turkey Standard Time:{m.at(11)}",
          [row.replace("Europe/Istanbul", "Turkey Standard Time") for row in ISTANBUL], PAST_BUG)
    zoned("Yaz saati uygulayan eski Türkiye tanımı", "yuksek", "Kışın bir saat kayma görülebilir; kayıyorsa not edin.",
          lambda m: f"DTSTART;TZID=Eski Türkiye:{m.at(10)}", lambda m: f"DTEND;TZID=Eski Türkiye:{m.at(11)}", OLD_ISTANBUL, PAST_BUG)
    zoned("Londra saatiyle davet", "yuksek", "Saat Türkiye'ye göre 13:00 (yazın 12:00) görünmeli.",
          lambda m: f"DTSTART;TZID=Europe/London:{m.at(10)}", lambda m: f"DTEND;TZID=Europe/London:{m.at(11)}", LONDON)
    zoned("Saat dilimsiz (yerel) saat", "orta", "Saat 10:00 görünmeli.", lambda m: f"DTSTART:{m.at(10)}", lambda m: f"DTEND:{m.at(11)}")
    zoned("Bilinmeyen saat dilimi adı", "orta", "Mesaj açılmalı.", lambda m: f"DTSTART;TZID=Mars/Olympus:{m.at(10)}",
          lambda m: f"DTEND;TZID=Mars/Olympus:{m.at(11)}")
    zoned("Başlangıç ve bitiş farklı saat dilimlerinde", "orta", "Süre 1 saat değil, 4 saat (yazın 3) görünmeli.",
          lambda m: f"DTSTART;TZID=Europe/Istanbul:{m.at(10)}", lambda m: f"DTEND;TZID=Europe/London:{m.at(11)}", ISTANBUL + LONDON)
    zoned("Tüm gün süren etkinlik", "yuksek", "Tek gün, saat bilgisi olmadan görünmeli.", lambda m: f"DTSTART;VALUE=DATE:{m.date()}",
          lambda m: f"DTEND;VALUE=DATE:{m.date(1)}")
    zoned("Üç gün süren etkinlik", "orta", "Üç gün boyunca görünmeli.", lambda m: f"DTSTART;VALUE=DATE:{m.date()}",
          lambda m: f"DTEND;VALUE=DATE:{m.date(3)}")
    zoned("Gece yarısını geçen toplantı", "orta", "23:00 - 01:00 görünmeli.", lambda m: f"DTSTART;TZID=Europe/Istanbul:{m.at(23)}",
          lambda m: f"DTEND;TZID=Europe/Istanbul:{m.at(1, days=1)}", ISTANBUL)
    zoned("Bitiş yerine süre yazılmış (DURATION)", "orta", "10:00 - 11:30 görünmeli.", lambda m: f"DTSTART;TZID=Europe/Istanbul:{m.at(10)}",
          lambda m: "DURATION:PT1H30M", ISTANBUL)
    zoned("Bitiş saati yok", "orta", "Mesaj açılmalı.", lambda m: f"DTSTART;TZID=Europe/Istanbul:{m.at(10)}", lambda m: "", ISTANBUL)
    zoned("Bitiş başlangıçtan önce", "orta", "Mesaj açılmalı.", lambda m: f"DTSTART;TZID=Europe/Istanbul:{m.at(10)}",
          lambda m: f"DTEND;TZID=Europe/Istanbul:{m.at(9)}", ISTANBUL)
    zoned("Geçmişte kalmış toplantı", "dusuk", "Mesaj açılmalı.", lambda m: f"DTSTART;TZID=Europe/Istanbul:{m.at(10, days=-400)}",
          lambda m: f"DTEND;TZID=Europe/Istanbul:{m.at(11, days=-400)}", ISTANBUL)

    # ── Yinelenen toplantılar ──────────────────────────────────────
    for title, rule_line, severity, look in (
            ("Her gün, 5 kez", "RRULE:FREQ=DAILY;COUNT=5", "yuksek", "5 gün görünmeli."),
            ("Her pazartesi ve perşembe", "RRULE:FREQ=WEEKLY;BYDAY=MO,TH;COUNT=8", "yuksek", ""),
            ("Ayın son cuma günü", "RRULE:FREQ=MONTHLY;BYDAY=-1FR;COUNT=6", "orta", ""),
            ("Her yıl", "RRULE:FREQ=YEARLY", "orta", ""),
            ("Bitiş tarihi olan seri (UNTIL)", "RRULE:FREQ=WEEKLY;UNTIL=20991231T070000Z", "orta", ""),
            ("Haftada bir, bitişsiz", "RRULE:FREQ=WEEKLY", "orta", "Program donmamalı."),
            ("Geçersiz yineleme kuralı", "RRULE:FREQ=SOMETIMES;COUNT=-3", "orta", "Mesaj açılmalı.")):
        invite(f"Yinelenen toplantı: {title}", severity, look or "Yineleme bilgisi görünmeli.", lambda m, x=rule_line: m.event(x))
    invite("Yinelenen toplantı: bir günü atlanmış (EXDATE)", "yuksek", "İkinci gün takvimde olmamalı.", lambda m: m.event(
        "RRULE:FREQ=DAILY;COUNT=4", f"EXDATE;TZID=Europe/Istanbul:{m.at(10, days=1)}"))
    invite("Yinelenen toplantı: tek günün saati değişmiş", "yuksek", "Yalnızca o gün 15:00 görünmeli.", lambda m: m.event(
        f"RECURRENCE-ID;TZID=Europe/Istanbul:{m.at(10, days=1)}", uid=m.c.mid("seri").strip("<>"), sequence=1,
        when=[f"DTSTART;TZID=Europe/Istanbul:{m.at(15, days=1)}", f"DTEND;TZID=Europe/Istanbul:{m.at(16, days=1)}"]))
    invite("Yinelenen toplantı: tek gün iptal", "yuksek", "Yalnızca o gün iptal olmalı.", lambda m: m.event(
        f"RECURRENCE-ID;TZID=Europe/Istanbul:{m.at(10, days=1)}", uid=m.c.mid("seri").strip("<>"), sequence=1, status="CANCELLED"), method="CANCEL")
    invite("Yinelenen toplantı: elle verilmiş tarihler (RDATE)", "dusuk", "Üç tarih görünmeli.", lambda m: m.event(
        f"RDATE;TZID=Europe/Istanbul:{m.at(10, days=3)},{m.at(10, days=10)}"))
    add("Yinelenen toplantı: seri ve istisna aynı davette", "orta", "ayni", lambda c: (lambda m: wrap(c, m.calendar(
        "REQUEST", m.event("RRULE:FREQ=DAILY;COUNT=5"), m.event(f"RECURRENCE-ID;TZID=Europe/Istanbul:{m.at(10, days=2)}", summary="Değişen gün",
        when=[f"DTSTART;TZID=Europe/Istanbul:{m.at(16, days=2)}", f"DTEND;TZID=Europe/Istanbul:{m.at(17, days=2)}"]))))(Meeting(c)), "Üçüncü gün 16:00 olmalı.")

    # ── İçerik ─────────────────────────────────────────────────────
    invite("Türkçe başlık, yer ve açıklama", "yuksek", "Türkçe harfler doğru görünmeli.", lambda m: m.event(
        "DESCRIPTION:Gündem:\\n1. Öğrenci işleri\\n2. Şube açılışı\\n3. İçişleri yazısı", summary="Şube müdürleri çalışma toplantısı ığüşöç", drop=("LOCATION",)))
    invite("Kaçışlı virgül, noktalı virgül ve satır sonu", "orta", "Başlık: Bütçe; plan, takvim", lambda m: m.event(
        "DESCRIPTION:Satır 1\\nSatır 2\\, virgül\\; noktalı virgül \\\\ ters çizgi", summary="Bütçe\\; plan\\, takvim"))
    invite("2.000 karakterlik açıklama", "orta", "Açıklama kesilmemeli.", lambda m: m.event("DESCRIPTION:" + "Uzun açıklama ğüşıöç " * 96 + "SON"))
    invite("HTML açıklama (X-ALT-DESC)", "orta", "Açıklama okunmalı.", lambda m: m.event(
        "DESCRIPTION:Düz açıklama", "X-ALT-DESC;FMTTYPE=text/html:<html><body><b>HTML açıklama</b></body></html>"))
    invite("50 katılımcı", "orta", "Katılımcı listesi görünmeli.", lambda m: m.event(*(
        f"ATTENDEE;CN=Kişi {n};PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:kisi{n}@ornek.test" for n in range(1, 50))))
    invite("İsteğe bağlı katılımcı ve toplantı odası", "dusuk", "", lambda m: m.event(
        "ATTENDEE;ROLE=OPT-PARTICIPANT;CN=İsteğe bağlı:mailto:istege@ornek.test", "ATTENDEE;CUTYPE=ROOM;PARTSTAT=ACCEPTED;CN=Oda 3:mailto:oda3@ornek.test"))
    invite("Düzenleyen, gönderenden farklı", "yuksek", "Düzenleyen adı görünmeli.", lambda m: m.event(
        organizer="ORGANIZER;CN=Genel Müdür;SENT-BY=\"mailto:asistan@ornek.test\":mailto:mudur@ornek.test"))
    invite("Düzenleyen yazılmamış", "orta", "Mesaj açılmalı.", lambda m: m.event(drop=("ORGANIZER",)))
    invite("Hatırlatmalı davet (VALARM)", "orta", "15 dakika önce hatırlatmalı.", lambda m: m.event(
        "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:Hatırlatma", "TRIGGER:-PT15M", "END:VALARM"))
    invite("Çevrim içi toplantı bağlantısı", "yuksek", "Bağlantı tıklanabilir olmalı.", lambda m: m.event(
        "URL:https://toplanti.ornek.test/oda/123?parola=a1&x=2", "DESCRIPTION:Katıl: https://toplanti.ornek.test/oda/123?parola=a1&x=2",
        "X-MICROSOFT-ONLINEMEETINGCONFLINK:https://toplanti.ornek.test/oda/123"))
    invite("Takvim verisinin içinde gömülü ek", "dusuk", "Mesaj açılmalı.", lambda m: m.event(
        "ATTACH;FMTTYPE=text/plain;ENCODING=BASE64;VALUE=BINARY:" + b64(b"Gomulu ek", 10_000, b"").decode()))
    invite("Outlook'a özgü alanlar (X-MICROSOFT-*)", "orta", buttons, lambda m: m.event(
        "X-MICROSOFT-CDO-BUSYSTATUS:TENTATIVE", "X-MICROSOFT-CDO-IMPORTANCE:2", "X-MICROSOFT-DISALLOW-COUNTER:TRUE", "PRIORITY:1", "CLASS:PRIVATE", "TRANSP:OPAQUE"))
    add("Yapılacak iş (VTODO)", "dusuk", "ayni", lambda c: (lambda m: wrap(c, m.calendar("REQUEST", m.event(
        when=[f"DUE;TZID=Europe/Istanbul:{m.at(17)}"], kind="VTODO", status="NEEDS-ACTION"))))(Meeting(c)), "Mesaj açılmalı.")
    add("Müsaitlik bilgisi (VFREEBUSY)", "dusuk", "ayni", lambda c: (lambda m: wrap(c, m.calendar("REPLY", m.event(
        f"FREEBUSY:{m.at(7)}Z/PT1H", kind="VFREEBUSY", drop=("SUMMARY", "STATUS", "LOCATION", "SEQUENCE"))), "REPLY"))(Meeting(c)), "Mesaj açılmalı.")
    add("Tek davette iki ayrı toplantı", "orta", "ayni", lambda c: (lambda m: wrap(c, m.calendar(
        "PUBLISH", m.event(uid="birinci@mto"), m.event(uid="ikinci@mto", summary="İkinci toplantı")), "PUBLISH"))(Meeting(c)), "İki toplantı da görünmeli.")

    # ── Bozuk iCalendar ────────────────────────────────────────────
    def broken(title, severity, change, look="Mesaj açılmalı; davet okunamazsa metni görünmeli.", *tags):
        add(title, severity, "okunur", lambda c: wrap(c, change(ics(c))), look, *tags)

    broken("Takvim verisi yalnızca LF satır sonlu", "yuksek", lambda d: d.replace(b"\r\n", b"\n"), buttons)
    broken("Takvim verisi yarıda kesilmiş", "orta", lambda d: d[:len(d) // 2])
    broken("Takvim verisi boş", "orta", lambda d: b"")
    broken("Takvim verisinde END:VEVENT yok", "orta", lambda d: d.replace(b"END:VEVENT\r\n", b""))
    broken("Takvim verisinde VERSION ve PRODID yok", "orta", lambda d: d.replace(b"VERSION:2.0\r\n", b"").replace(b"PRODID:-//Mail Otomasyon//Havuz//TR\r\n", b""))
    broken("Takvim verisinde UID yok", "orta", lambda d: b"\r\n".join(row for row in d.split(b"\r\n") if not row.startswith(b"UID:")))
    broken("Takvim verisinde DTSTART yok", "orta", lambda d: b"\r\n".join(row for row in d.split(b"\r\n") if not row.startswith(b"DTSTART;TZID")))
    broken("Takvim verisinde geçersiz tarih (13. ay)", "orta", lambda d: re.sub(
        rb"(DTSTART;TZID=Europe/Istanbul:)\d{8}", rb"\g<1>20261345", d))
    broken("Takvim satırları Türkçe harfin ortasından katlanmış", "orta", lambda d: d.replace(
        "Deneme toplantısı".encode(), "Deneme toplant\u0131".encode()[:-1] + b"\r\n " + "\u0131".encode()[1:] + "s\u0131".encode()), "Başlıkta \"toplantısı\" okunmalı.")
    broken("Takvim satırları hiç katlanmamış", "dusuk", lambda d: d.replace(b"\r\n ", b""), buttons)
    broken("Takvim verisinde düz metin satır", "dusuk", lambda d: d.replace(b"SEQUENCE:0", b"bu satir gecersiz\r\nSEQUENCE:0"))
