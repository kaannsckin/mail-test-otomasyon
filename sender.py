"""
sender.py — SMTP üzerinden test mesajlarını gönderir.
Her senaryo tipi için ayrı metot: plain, attachment, inline_image, smime, reply.
"""
from __future__ import annotations

import smtplib
import ssl
import uuid
import time
import os
import logging
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.base import MIMEBase
from email.mime.image import MIMEImage
from email.mime.message import MIMEMessage
from email import encoders
from email.utils import formatdate, getaddresses, make_msgid
from email.policy import SMTPUTF8, compat32
import shutil
from typing import Optional

from auth_manager import generate_totp, mfa_manager
from mail_transport import SMTPLoginDisconnected, smtp_connect, smtp_login

# Kablo üzerinde CRLF — compat32 davranışı aynen korunur, yalnız satır sonu değişir.
SMTP_POLICY = compat32.clone(linesep="\r\n")
# ASCII dışı adresler (EAI, RFC 6531): header'lar ham UTF-8 gider, sunucu SMTPUTF8 ister.
SMTPUTF8_POLICY = SMTPUTF8.clone(linesep="\r\n")

logger = logging.getLogger(__name__)


def _interactive_mfa_enabled() -> bool:
    """Web arayüzü subprocess'i MFA_INTERACTIVE=1 ile başlatır; modal akışı
    yalnızca bu durumda devreye girer (yalın CLI'da 5 dk bloklamamak için)."""
    return os.environ.get("MFA_INTERACTIVE", "") == "1"


# ---------------------------------------------------------------------- #
#  iCalendar (RFC 5545) yardımcıları
# ---------------------------------------------------------------------- #
def _ics_escape(value: str) -> str:
    """RFC 5545 §3.3.11 — TEXT değerlerinde \\ ; , ve satır sonu kaçışlanır."""
    return (value.replace("\\", "\\\\")
                 .replace(";", "\\;")
                 .replace(",", "\\,")
                 .replace("\r\n", "\\n")
                 .replace("\n", "\\n")
                 .replace("\r", "\\n"))


def _ics_fold(line: str) -> str:
    """RFC 5545 §3.1 — satırlar 75 oktetten uzun olamaz; devam satırları
    tek boşlukla girintilenir. Katlama okteti bazında yapılır ki çok baytlı
    UTF-8 karakterler (ğ, 漢, emoji) ortadan bölünmesin."""
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return line
    chunks, current = [], b""
    for char in line:
        encoded = char.encode("utf-8")
        limit = 75 if not chunks else 74      # devam satırlarında baştaki boşluk
        if len(current) + len(encoded) > limit:
            chunks.append(current)
            current = b""
        current += encoded
    if current:
        chunks.append(current)
    return "\r\n ".join(c.decode("utf-8") for c in chunks)


def _build_ics(uid: str, summary: str, description: str, location: str,
               start, end, organizer: str, attendee: str) -> str:
    """METHOD:REQUEST içeren minimal ama standart uyumlu VEVENT üretir."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Mail Otomasyon//Test Suite//TR",
        "CALSCALE:GREGORIAN",
        "METHOD:REQUEST",
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"DTSTAMP:{stamp}",
        f"DTSTART:{start.strftime('%Y%m%dT%H%M%S')}",
        f"DTEND:{end.strftime('%Y%m%dT%H%M%S')}",
        f"SUMMARY:{_ics_escape(summary)}",
        f"DESCRIPTION:{_ics_escape(description)}",
        f"LOCATION:{_ics_escape(location)}",
        f"ORGANIZER;CN={_ics_escape(organizer)}:mailto:{organizer}",
        f"ATTENDEE;CN={_ics_escape(attendee)};ROLE=REQ-PARTICIPANT;"
        f"PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:{attendee}",
        "SEQUENCE:0",
        "STATUS:CONFIRMED",
        "TRANSP:OPAQUE",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    # RFC 5545 satır sonu CRLF'tir
    return "\r\n".join(_ics_fold(line) for line in lines) + "\r\n"


# Unicode blokları — i18n senaryosunda hangi alfabelerin taşındığını raporlar.
# Bir alfabe birden fazla blokta yaşayabilir (ör. ﷽ U+FDFD Arapça Sunum
# Formları-A içindedir, temel Arapça bloğunda değil).
_SCRIPT_RANGES: dict[str, tuple[tuple[int, int], ...]] = {
    "latin_extended": ((0x0100, 0x017F),),                     # ğ ş İ ...
    "arabic":         ((0x0600, 0x06FF), (0x0750, 0x077F),
                       (0x08A0, 0x08FF), (0xFB50, 0xFDFF),
                       (0xFE70, 0xFEFF)),
    "cyrillic":       ((0x0400, 0x04FF),),
    "greek":          ((0x0370, 0x03FF),),
    "cjk":            ((0x4E00, 0x9FFF), (0x3040, 0x30FF)),    # Han + kana
    "emoji":          ((0x1F300, 0x1FAFF), (0x2600, 0x27BF)),
}


def _detect_scripts(text: str) -> list[str]:
    """Metinde geçen alfabe/simge gruplarını döndürür (analiz raporu için)."""
    code_points = {ord(ch) for ch in text}
    return [
        name for name, ranges in _SCRIPT_RANGES.items()
        if any(low <= cp <= high for cp in code_points for low, high in ranges)
    ]


def _mime_filename(name: str):
    """ASCII ad olduğu gibi; ASCII dışı ad RFC 2231 üçlüsü olarak döner."""
    try:
        name.encode("ascii")
        return name
    except UnicodeEncodeError:
        return ("utf-8", "", name)


LOGIN_RETRY_DELAY = 2.0     # girişte kopan bağlantıyı yeniden denemeden önce (sn)


def dot_stuff(raw: bytes) -> bytes:
    """RFC 5321 §4.5.2 — CRLF'den sonra gelen baştaki nokta ikilenir; sona CRLF eklenir.

    smtplib'in kendi işlevi yalın LF'den sonraki noktayı da ikiler. Bozuk satır
    sonu denenirken bu, içeriği bir bayt değiştirir; burada yalnızca standardın
    zorunlu kıldığı dönüşüm yapılır.
    """
    data = raw if raw.endswith(b"\r\n") else raw + b"\r\n"
    data = data.replace(b"\r\n.", b"\r\n..")
    return b"." + data if data.startswith(b".") else data


def _smtp_text(resp) -> str:
    text = resp.decode("utf-8", "replace") if isinstance(resp, bytes) else str(resp)
    return " ".join(text.split())[:300]


def error_text(exc) -> str:
    """Hatanın okunur metni: sunucu yanıtı "(554, b'5.7.1 …')" yerine "554 5.7.1 …"."""
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return "; ".join(f"{address}: {code} {_smtp_text(resp)}"
                         for address, (code, resp) in exc.recipients.items())
    if isinstance(exc, smtplib.SMTPResponseException):
        return f"{exc.smtp_code} {_smtp_text(exc.smtp_error)}"
    args = getattr(exc, "args", ())
    return _smtp_text(args[0]) if len(args) == 1 and isinstance(args[0], bytes) else str(exc)


def _close_quietly(smtp) -> None:
    try:
        smtp.close()
    except Exception:
        pass


class MailSender:
    def __init__(self, server_config: dict):
        self.config = server_config
        self.host = server_config["smtp_host"]
        self.port = server_config["smtp_port"]
        self.use_tls = server_config.get("smtp_use_tls", True)
        # YAML'da 'password: 123456' int olarak okunur; smtplib str ister.
        self.username = str(server_config.get("username") or "")
        self.password = str(server_config.get("password") or "")
        self.from_address = server_config["test_address"]
        self.auth_method = server_config.get("auth_method", "password")
        self.totp_secret = str(server_config.get("totp_secret") or "")
        self._omit_size = False   # sunucu SIZE'ı reddettiyse sonraki gönderimlerde hiç ekleme

    def _auth(self, smtp: smtplib.SMTP, username: str, secret: str,
              mechanism: Optional[str]) -> None:
        smtp_login(smtp, username, secret, self.config, mechanism)

    def _login(self, smtp: smtplib.SMTP, mechanism: Optional[str] = None):
        """auth_method'a göre giriş yapar; TOTP secret varsa kodu otomatik üretir.

        Secret yoksa ve web arayüzünden başlatıldıysa (MFA_INTERACTIVE=1),
        kod kullanıcıdan modal üzerinden istenir (süreçler arası köprü).
        """
        if self.auth_method in ("totp_password", "otp_only"):
            code = generate_totp(self.totp_secret) if self.totp_secret else ""
            if not code and _interactive_mfa_enabled():
                label = self.config.get("label", self.host)
                code = mfa_manager.mfa_challenge(
                    server_key=label, server_label=label,
                    method=self.config.get("mfa_method", "totp"),
                ) or ""
            if code:
                if self.auth_method == "otp_only":
                    self._auth(smtp, self.username, code, mechanism)
                    return
                try:
                    self._auth(smtp, self.username, self.password + code, mechanism)
                    return
                except SMTPLoginDisconnected:
                    raise                     # ölü bağlantıda ikinci deneme anlamsız
                except smtplib.SMTPException:
                    logger.warning("Şifre+TOTP girişi reddedildi, yalnızca şifre deneniyor.")
        self._auth(smtp, self.username, self.password, mechanism)

    def _connect(self) -> smtplib.SMTP:
        # TLS modu (465 SSL / STARTTLS / düz), iç CA ve doğrulama ayarları
        # mail_transport'ta — web arayüzünün bağlantı testi de aynı kodu kullanır.
        smtp = smtp_connect(self.config, timeout=30)
        try:
            self._login(smtp)
        except SMTPLoginDisconnected as first:
            # Girişte kopan bağlantı: geçici bir aksaklık olabilir. Yeni bağlantıyla
            # bir kez, sunucu sunuyorsa farklı yöntemle (AUTH LOGIN) yeniden dene;
            # ikinci kopma kalıcı sayılır ve devre kesiciyi tetikler (main.py).
            _close_quietly(smtp)
            retry = "LOGIN" if "LOGIN" in first.mechanisms and first.tried != ("LOGIN",) else None
            logger.warning(f"{self.host}:{self.port} girişte bağlantıyı kesti; "
                           f"{LOGIN_RETRY_DELAY:g} sn sonra "
                           + (f"AUTH {retry} ile " if retry else "") + "bir kez yeniden deneniyor.")
            time.sleep(LOGIN_RETRY_DELAY)
            smtp = smtp_connect(self.config, timeout=30)
            try:
                self._login(smtp, mechanism=retry)
            except SMTPLoginDisconnected as second:
                _close_quietly(smtp)
                raise SMTPLoginDisconnected(self.host, self.port, first.mechanisms, 2,
                                            first.tried + second.tried) from second
            except Exception:
                _close_quietly(smtp)
                raise
        except Exception:
            _close_quietly(smtp)
            raise
        logger.debug(f"SMTP bağlantısı kuruldu: {self.host}:{self.port}")
        features = getattr(smtp, "esmtp_features", None)
        if isinstance(features, dict):
            # Sunucunun bildirdiği yetenekler (SIZE sınırı, 8BITMIME, SMTPUTF8...)
            # manifest'e girer: sürümler arasında değişirse görülür.
            self.server_info = {"smtp_features": {str(k): str(v) for k, v in features.items()}}
        return smtp

    def _base_headers(self, subject: str, to_address: str, msg_id: Optional[str] = None) -> dict:
        return {
            "Message-ID": msg_id or make_msgid(),
            "Date": formatdate(localtime=True),
            "Subject": subject,
            "From": self.from_address,
            "To": to_address,
            "X-Test-Automation": "mail-otomasyon-v1",
        }

    # ------------------------------------------------------------------ #
    #  Senaryo 1: Plain Text
    # ------------------------------------------------------------------ #
    def send_plain_text(self, to_address: str, subject: str, body: str) -> dict:
        """UTF-8 plain-text mesaj gönderir."""
        msg = MIMEText(body, "plain", "utf-8")
        msg_id = make_msgid()
        for k, v in self._base_headers(subject, to_address, msg_id).items():
            msg[k] = v

        sent_at = self._send(msg, to_address)
        logger.info(f"[PLAIN] Gönderildi → {to_address} | msg_id={msg_id}")
        return {"msg_id": msg_id, "sent_at": sent_at, "scenario": "plain_text"}

    # ------------------------------------------------------------------ #
    #  Senaryo 2: Attachment (tek veya çoklu)
    # ------------------------------------------------------------------ #
    def send_with_attachment(self, to_address: str, subject: str, body: str,
                             attachment_path: str | list[str]) -> dict:
        """Tek veya birden fazla dosya ekli mesaj gönderir."""
        paths = [attachment_path] if isinstance(attachment_path, str) else list(attachment_path)

        msg = MIMEMultipart("mixed")
        msg_id = make_msgid()
        for k, v in self._base_headers(subject, to_address, msg_id).items():
            msg[k] = v

        msg.attach(MIMEText(body, "plain", "utf-8"))

        attached_files: list[dict] = []
        for p in paths:
            if not os.path.exists(p):
                logger.warning(f"Ek dosya bulunamadı, atlanıyor: {p}")
                continue
            filename = os.path.basename(p)
            with open(p, "rb") as f:
                part = MIMEBase("application", "octet-stream")
                part.set_payload(f.read())
            encoders.encode_base64(part)
            part.replace_header("Content-Type", self._guess_mime(filename))
            # Türkçe/ASCII dışı dosya adı RFC 2231 (filename*=utf-8'') ile
            # kodlanır; eskiden tüm başlık tek bir encoded-word'e dönüşüyor ve
            # istemciler eki göremiyordu.
            part.set_param("name", _mime_filename(filename))
            part.add_header("Content-Disposition", "attachment", filename=_mime_filename(filename))
            msg.attach(part)
            attached_files.append({"name": filename, "size": os.path.getsize(p)})

        if not attached_files:
            # Eksiz giden mesaj sapasağlam ulaşır ve ek senaryosu haksız yere PASS olurdu.
            return {"msg_id": msg_id, "sent_at": None, "scenario": "attachment",
                    "error": f"Ek dosyası bulunamadı: {', '.join(map(str, paths))}"}

        sent_at = self._send(msg, to_address)
        names = ", ".join(a["name"] for a in attached_files)
        logger.info(f"[ATTACH] Gönderildi → {to_address} | dosyalar={names}")
        return {
            "msg_id": msg_id,
            "sent_at": sent_at,
            "scenario": "attachment",
            "attachment_name": names,
            "attachment_count": len(attached_files),
            "attachments": attached_files,
        }

    # ------------------------------------------------------------------ #
    #  Senaryo 3: Inline Image (Embedded HTML)
    # ------------------------------------------------------------------ #
    def send_inline_image(self, to_address: str, subject: str,
                          image_path: str, html_body: str | None = None) -> dict:
        """CID referanslı inline resim içeren HTML mesaj gönderir.

        html_body verilirse {{CID}} yer tutucusu otomatik doldurulur.
        Verilmezse varsayılan basit HTML kullanılır.
        """
        msg = MIMEMultipart("related")
        msg_id = make_msgid()
        for k, v in self._base_headers(subject, to_address, msg_id).items():
            msg[k] = v

        cid = f"inline_image_{uuid.uuid4().hex[:8]}@test"

        if html_body and "{{CID}}" in html_body:
            html_content = html_body.replace("{{CID}}", cid)
        else:
            html_content = (
                "<html><body>"
                "<p>Bu bir inline resim testidir.</p>"
                f'<img src="cid:{cid}" alt="Test Resmi" style="max-width:400px"/>'
                "<p>Resim yukarıda görünüyorsa CID referansı doğru çözümlenmiştir.</p>"
                "<p>Türkçe karakter: ğüşıöçĞÜŞİÖÇ</p>"
                "</body></html>"
            )

        alt_part = MIMEMultipart("alternative")
        alt_part.attach(MIMEText(
            "Inline resim testi — bu mesajı görüntülemek için HTML destekli istemci gereklidir. "
            "Türkçe: ğüşıöçĞÜŞİÖÇ",
            "plain", "utf-8",
        ))
        alt_part.attach(MIMEText(html_content, "html", "utf-8"))
        msg.attach(alt_part)

        with open(image_path, "rb") as f:
            img = MIMEImage(f.read())
        img.add_header("Content-ID", f"<{cid}>")
        img.add_header("Content-Disposition", "inline", filename=os.path.basename(image_path))
        msg.attach(img)

        sent_at = self._send(msg, to_address)
        logger.info(f"[INLINE] Gönderildi → {to_address} | cid={cid}")
        return {"msg_id": msg_id, "sent_at": sent_at, "scenario": "inline_image", "cid": cid}

    # ------------------------------------------------------------------ #
    #  Senaryo 4: S/MIME İmzalı Mesaj
    # ------------------------------------------------------------------ #
    def send_smime_signed(self, to_address: str, subject: str, body: str,
                          cert_path: str, key_path: str) -> dict:
        """
        S/MIME imzalı mesaj gönderir.
        Gereksinim: openssl kütüphanesi ve test sertifikası.
        cert_path: PEM formatında sertifika
        key_path: PEM formatında özel anahtar
        """
        from email import message_from_bytes

        # İmzalama openssl CLI ile yapılır; eskiden yalnızca kapı olarak
        # pyOpenSSL import ediliyordu (hiç kullanılmadan) ve kurulu değilse
        # geçerli sertifikayla bile S/MIME testi atlanıyordu.
        if not shutil.which("openssl"):
            logger.warning("openssl komutu bulunamadı. S/MIME testi atlanıyor.")
            return {"msg_id": None, "sent_at": None, "scenario": "smime", "skipped": True,
                    "skip_reason": "openssl komutu bulunamadı (PATH)"}

        # İmzalı MIME oluştur
        msg_id = make_msgid()
        inner = MIMEText(body, "plain", "utf-8")

        # openssl smime ile imzala
        import subprocess
        import tempfile

        with tempfile.NamedTemporaryFile(suffix=".eml", delete=False, mode="w") as tmp:
            tmp.write(inner.as_string())
            tmp_path = tmp.name

        signed_path = tmp_path + ".signed"
        cmd = [
            "openssl", "smime", "-sign",
            "-in", tmp_path,
            "-signer", cert_path,
            "-inkey", key_path,
            "-out", signed_path,
        ]
        try:
            result = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        except OSError as e:   # openssl CLI yok vb. — eskiden imzasız .eml /tmp'de kalıyordu
            return {"msg_id": msg_id, "sent_at": None, "scenario": "smime",
                    "error": f"openssl çalıştırılamadı: {e}"}
        finally:
            os.unlink(tmp_path)

        if result.returncode != 0:
            logger.error(f"S/MIME imzalama hatası: {result.stderr}")
            return {"msg_id": msg_id, "sent_at": None, "scenario": "smime",
                    "error": result.stderr}

        with open(signed_path, "rb") as f:
            signed_content = f.read()
        os.unlink(signed_path)

        # openssl çıktısı yalnızca MIME gövdesini içerir; zarf header'ları
        # (From/To/Subject/Message-ID) eklenmezse alıcı mesajı eşleştiremez.
        signed_msg = message_from_bytes(signed_content)
        for k, v in self._base_headers(subject, to_address, msg_id).items():
            if signed_msg.get(k) is None:
                signed_msg[k] = v

        sent_at = self._send(signed_msg, to_address)
        logger.info(f"[SMIME] İmzalı mesaj gönderildi → {to_address}")
        return {"msg_id": msg_id, "sent_at": sent_at, "scenario": "smime", "signed": True}

    # ------------------------------------------------------------------ #
    #  Senaryo 6: Zengin HTML (html_table / complex_html)
    # ------------------------------------------------------------------ #
    def send_html_message(self, to_address: str, subject: str, html_body: str,
                          plain_body: str, scenario: str = "complex_html") -> dict:
        """Resimsiz zengin HTML mesaj gönderir (multipart/alternative).

        HTML'i render edemeyen ya da engelleyen istemcide mesajın okunabilir
        kalması için text/plain bacağı zorunludur; bu yüzden ``plain_body``
        parametresi opsiyonel değildir.
        """
        msg = MIMEMultipart("alternative")
        msg_id = make_msgid()
        for k, v in self._base_headers(subject, to_address, msg_id).items():
            msg[k] = v

        # Sıra önemli: istemci en sondaki desteklenen bacağı gösterir (RFC 2046)
        msg.attach(MIMEText(plain_body, "plain", "utf-8"))
        msg.attach(MIMEText(html_body, "html", "utf-8"))

        sent_at = self._send(msg, to_address)
        logger.info(f"[HTML] Gönderildi → {to_address} | senaryo={scenario}")
        return {
            "msg_id": msg_id,
            "sent_at": sent_at,
            "scenario": scenario,
            "html_length": len(html_body),
            "has_plain_fallback": bool(plain_body.strip()),
        }

    # ------------------------------------------------------------------ #
    #  Senaryo 7: Uluslararası alfabe / emoji (i18n)
    # ------------------------------------------------------------------ #
    def send_i18n(self, to_address: str, subject: str, body: str) -> dict:
        """Çok alfabeli + emoji içerikli UTF-8 mesaj gönderir.

        Gövde kadar BAŞLIK da sınanır: ASCII dışı subject RFC 2047
        encoded-word olarak kodlanmalıdır (Python bunu otomatik yapar).
        """
        msg = MIMEText(body, "plain", "utf-8")
        msg_id = make_msgid()
        for k, v in self._base_headers(subject, to_address, msg_id).items():
            msg[k] = v

        sent_at = self._send(msg, to_address)
        logger.info(f"[I18N] Gönderildi → {to_address} | msg_id={msg_id}")
        return {
            "msg_id": msg_id,
            "sent_at": sent_at,
            "scenario": "i18n",
            "subject_is_ascii": subject.isascii(),
            "body_charsets": _detect_scripts(body),
        }

    # ------------------------------------------------------------------ #
    #  Senaryo 8: Takvim daveti (iTIP / ICS)
    # ------------------------------------------------------------------ #
    def send_calendar_invite(self, to_address: str, subject: str, body: str,
                             summary: str, start: Optional[datetime] = None,
                             duration_minutes: int = 30,
                             location: str = "Çevrimiçi Toplantı") -> dict:
        """RFC 5546 (iTIP) uyumlu toplantı daveti gönderir.

        Yapı — istemci uyumluluğu için hem gövdede hem ek olarak takvim verisi:
          multipart/mixed
            multipart/alternative
              text/plain                          (açıklama)
              text/calendar; method=REQUEST       (daveti gösteren bacak)
            application/ics                       (invite.ics eki)
        """
        start = start or (datetime.now() + timedelta(days=1)).replace(
            minute=0, second=0, microsecond=0)
        end = start + timedelta(minutes=duration_minutes)
        uid = f"{uuid.uuid4().hex}@mail-otomasyon"

        ics = _build_ics(
            uid=uid, summary=summary, description=body, location=location,
            start=start, end=end,
            organizer=self.from_address, attendee=to_address,
        )

        msg = MIMEMultipart("mixed")
        msg_id = make_msgid()
        for k, v in self._base_headers(subject, to_address, msg_id).items():
            msg[k] = v

        alt = MIMEMultipart("alternative")
        alt.attach(MIMEText(body, "plain", "utf-8"))

        cal_part = MIMEText(ics, "calendar", "utf-8")
        cal_part.set_param("method", "REQUEST")
        cal_part.set_param("component", "VEVENT")
        alt.attach(cal_part)
        msg.attach(alt)

        ics_attachment = MIMEBase("application", "ics")
        ics_attachment.set_payload(ics.encode("utf-8"))
        encoders.encode_base64(ics_attachment)
        ics_attachment.add_header("Content-Disposition",
                                  'attachment; filename="invite.ics"')
        msg.attach(ics_attachment)

        sent_at = self._send(msg, to_address)
        logger.info(f"[CALENDAR] Davet gönderildi → {to_address} | uid={uid}")
        return {
            "msg_id": msg_id,
            "sent_at": sent_at,
            "scenario": "calendar_invite",
            "ics_uid": uid,
            "ics_method": "REQUEST",
            "event_summary": summary,
            "event_start": start.strftime("%Y-%m-%d %H:%M"),
            "ics_size": len(ics.encode("utf-8")),
        }

    # ------------------------------------------------------------------ #
    #  Senaryo 9: Mesaj iletme (Forward)
    # ------------------------------------------------------------------ #
    def send_forward(self, to_address: str, subject: str, intro_body: str,
                     original: dict) -> dict:
        """Orijinal mesajı message/rfc822 olarak kapsülleyip iletir.

        ``original`` sözlüğü: subject, from, to, date, msg_id, body.
        Gövdeye ayrıca klasik '--- İletilen Mesaj ---' başlık bloğu eklenir;
        message/rfc822 ekini açamayan istemcilerde bilgi kaybolmasın.
        """
        fwd_subject = subject if subject.lower().startswith("fwd:") else f"Fwd: {subject}"

        msg = MIMEMultipart("mixed")
        msg_id = make_msgid()
        for k, v in self._base_headers(fwd_subject, to_address, msg_id).items():
            msg[k] = v

        header_block = (
            "\n\n---------- İletilen Mesaj ----------\n"
            f"Kimden: {original.get('from', '')}\n"
            f"Tarih: {original.get('date', '')}\n"
            f"Konu: {original.get('subject', '')}\n"
            f"Kime: {original.get('to', '')}\n"
            f"Message-ID: {original.get('msg_id', '')}\n\n"
            f"{original.get('body', '')}\n"
        )
        msg.attach(MIMEText(intro_body + header_block, "plain", "utf-8"))

        inner = MIMEText(original.get("body", ""), "plain", "utf-8")
        for header, key in (("Subject", "subject"), ("From", "from"),
                            ("To", "to"), ("Date", "date"), ("Message-ID", "msg_id")):
            value = original.get(key)
            if value:
                inner[header] = value

        rfc822 = MIMEMessage(inner)
        rfc822.add_header("Content-Disposition", "attachment",
                          filename="iletilen_mesaj.eml")
        msg.attach(rfc822)

        sent_at = self._send(msg, to_address)
        logger.info(f"[FORWARD] Gönderildi → {to_address} | "
                    f"orijinal={original.get('msg_id', '?')}")
        return {
            "msg_id": msg_id,
            "sent_at": sent_at,
            "scenario": "forward",
            "original_msg_id": original.get("msg_id", ""),
            "original_subject": original.get("subject", ""),
        }

    # ------------------------------------------------------------------ #
    #  Senaryo 5: Reply Chain
    # ------------------------------------------------------------------ #
    def send_reply(self, to_address: str, original_subject: str,
                   original_msg_id: str, original_references: str,
                   reply_body: str) -> dict:
        """Orijinal mesaja thread zinciri korunarak cevap verir."""
        subject = f"Re: {original_subject}" if not original_subject.startswith("Re:") else original_subject
        msg = MIMEMultipart("alternative")
        msg_id = make_msgid()
        for k, v in self._base_headers(subject, to_address, msg_id).items():
            msg[k] = v

        # Thread headers
        msg["In-Reply-To"] = original_msg_id
        refs = f"{original_references} {original_msg_id}".strip() if original_references else original_msg_id
        msg["References"] = refs

        # Alıntılı gövde
        quoted_body = "\n".join([f"> {line}" for line in "Orijinal mesaj içeriği.".split("\n")])
        full_body = f"{reply_body}\n\n{quoted_body}"
        msg.attach(MIMEText(full_body, "plain", "utf-8"))

        sent_at = self._send(msg, to_address)
        logger.info(f"[REPLY] Gönderildi → {to_address} | in-reply-to={original_msg_id}")
        return {
            "msg_id": msg_id,
            "sent_at": sent_at,
            "scenario": "reply_chain",
            "in_reply_to": original_msg_id,
            "references": refs,
        }

    # ------------------------------------------------------------------ #
    #  Spec tabanlı senaryolar (scenario_catalog.py)
    # ------------------------------------------------------------------ #
    def send_built(self, built, to_address: str, scenario: str) -> dict:
        """Katalogdaki bir senaryonun hazır kurduğu mesajı gönderir.

        Mesajın gövdesi/başlıkları senaryoya aittir; burada yalnızca zarf
        başlıkları (Message-ID, Date) eklenir. Dönen ``expect`` sözlüğü
        verifier.py'nin deterministik karşılaştırması içindir.
        """
        msg = built.msg
        msg_id = make_msgid()
        msg["Message-ID"] = msg_id
        msg["Date"] = formatdate(localtime=True)
        msg["X-Test-Automation"] = "mail-otomasyon-v1"
        if "From" not in msg:
            msg["From"] = self.from_address
        if "To" not in msg:
            msg["To"] = to_address

        recipients = ", ".join([to_address, *built.extra_recipients])
        sent_at = self._send(msg, recipients)
        logger.info(f"[{scenario.upper()}] Gönderildi → {to_address} | msg_id={msg_id}")
        return {"msg_id": msg_id, "sent_at": sent_at, "scenario": scenario,
                **built.meta, "expect": built.expect,
                "extra_recipients": list(built.extra_recipients)}

    # ------------------------------------------------------------------ #
    #  Ham gönderim (mesaj havuzu): baytlar olduğu gibi çıkar
    # ------------------------------------------------------------------ #
    def send_raw(self, raw: bytes, recipients: list, mail_from: Optional[str] = None,
                 smtp: Optional[smtplib.SMTP] = None, smtputf8: bool = False) -> dict:
        """Ham mesajı DEĞİŞTİRMEDEN gönderir ve sunucunun yanıtını döndürür.

        ``_send`` mesajı ``email`` paketiyle yeniden yazar; bozuk bir iletinin
        bozukluğu daha yola çıkmadan düzelirdi. Burada yalnızca SMTP'nin zorunlu
        nokta ikilemesi uygulanır.

        SMTP reddi exception DEĞİL sonuçtur (``accepted=False``): bozuk iletiyi
        açık bir hata koduyla reddetmek geçerli bir sunucu davranışıdır. Bağlantı
        koparsa ``connection_lost=True`` döner; çağıran yeni bağlantı açmalıdır.
        ``smtp`` verilirse o bağlantı kullanılır ve açık bırakılır.
        """
        own = smtp is None
        conn = self._connect() if own else smtp
        self.last_raw = raw
        sender = self.from_address if mail_from is None else mail_from
        started = time.time()

        def outcome(accepted: bool, stage: str, code, resp, lost: bool = False) -> dict:
            return {"accepted": accepted, "stage": stage, "code": code,
                    "response": _smtp_text(resp), "connection_lost": lost,
                    "sent_at": time.time(), "seconds": round(time.time() - started, 3)}

        def reject(stage: str, code: int, resp) -> dict:
            # 421: sunucu oturumu kapatıyor; aynı bağlantıyla devam edilemez.
            if code != 421:
                try:
                    conn.rset()
                except (OSError, smtplib.SMTPException):
                    return outcome(False, stage, code, resp, lost=True)
            return outcome(False, stage, code, resp, lost=code == 421)

        stage = "MAIL FROM"
        try:
            for attempt in (1, 2):
                options = []
                if conn.has_extn("size") and not self._omit_size:
                    options.append(f"size={len(raw)}")
                if not raw.isascii() and conn.has_extn("8bitmime"):
                    options.append("BODY=8BITMIME")
                if smtputf8 and conn.has_extn("smtputf8"):
                    options.append("SMTPUTF8")
                code, resp = conn.mail(sender, options)
                if (attempt == 1 and not self._omit_size and code in (501, 555)
                        and "size" in _smtp_text(resp).lower()):
                    self._omit_size = True      # bkz. _sendmail: SIZE'ı ilan edip reddeden sunucu
                    conn.rset()
                    continue
                break
            if code != 250:
                return reject(stage, code, resp)
            stage = "RCPT TO"
            refused = {}
            for rcpt in recipients:
                code, resp = conn.rcpt(rcpt)
                if code == 421:
                    return reject(stage, code, resp)
                if code not in (250, 251):
                    refused[rcpt] = (code, resp)
            if len(refused) == len(recipients):
                code, resp = next(iter(refused.values()), (0, b"alici yok"))
                return reject(stage, code, resp)
            stage = "DATA"
            conn.putcmd("data")
            code, resp = conn.getreply()
            if code != 354:
                return reject(stage, code, resp)
            conn.send(dot_stuff(raw) + b".\r\n")
            code, resp = conn.getreply()
            if code != 250:
                return reject(stage, code, resp)
            result = outcome(True, stage, code, resp)
            if refused:
                result["refused"] = {r: f"{c} {_smtp_text(t)}" for r, (c, t) in refused.items()}
            return result
        except UnicodeEncodeError:
            # Türkçe karakterli adres (RFC 6531) SMTPUTF8 bildirmeyen sunucuya
            # yazılamaz; komut hiç gönderilmediği için bağlantı sağlamdır.
            result = reject(stage, None, "Adres ASCII dışı karakter içeriyor, sunucu SMTPUTF8 desteklemiyor")
            result["unsupported"] = "smtputf8"
            return result
        except (OSError, smtplib.SMTPException) as e:
            return outcome(False, stage, None, f"{type(e).__name__}: {e}", lost=True)
        finally:
            if own:
                _close_quietly(conn)

    # ------------------------------------------------------------------ #
    #  İç yardımcılar
    # ------------------------------------------------------------------ #
    def _send(self, msg, to_address: str) -> float:
        # "a@x, b@y" tek alıcı sayılıp sunucuya tek RCPT olarak gidiyordu (501).
        recipients = [addr for _, addr in getaddresses([to_address]) if addr] or [to_address]
        needs_utf8 = not (str(self.from_address) + "".join(recipients)).isascii()
        # Kanıt paketi için: kabloya çıkan baytların kopyası.
        self.last_raw = msg.as_bytes(policy=SMTPUTF8_POLICY if needs_utf8 else SMTP_POLICY)
        with self._connect() as smtp:
            if needs_utf8:
                # Eskiden smtplib'in 'ascii' codec hatası (UnicodeEncodeError) ham dönüyordu.
                if not smtp.has_extn("smtputf8"):
                    raise smtplib.SMTPNotSupportedError(
                        "ASCII olmayan e-posta adresi (ör. ğüş@örnek.com) için sunucunun "
                        "SMTPUTF8 desteği gerekli; bu sunucu SMTPUTF8 bildirmiyor.")
                self._sendmail(smtp, recipients, msg.as_bytes(policy=SMTPUTF8_POLICY),
                               ["SMTPUTF8"])
                return time.time()
            # policy=SMTP: satır sonları CRLF olur. Varsayılan (compat32) yalın LF
            # üretir; smtplib bytes'ı normalize etmediği için katı RFC 5321
            # sunucuları (aiosmtpd, Exim >= 4.97) mesajı reddeder.
            self._sendmail(smtp, recipients, msg.as_bytes(policy=SMTP_POLICY))
        return time.time()

    def _sendmail(self, smtp, recipients, data: bytes, mail_options=()) -> None:
        """sendmail; sunucu ilan ettiği SIZE parametresini reddederse SIZE'sız bir kez daha.

        smtplib, EHLO'da SIZE gören her sunucuya MAIL FROM'da ``size=N`` ekler.
        Bazı sunucular SIZE'ı ilan edip parametreyi tanımıyor (555 5.5.2 Unknown
        Mail command argument : size=…) ve her gönderim düşüyordu.
        """
        if self._omit_size:
            smtp.esmtp_features.pop("size", None)
        def attempt():
            if mail_options:
                smtp.sendmail(self.from_address, recipients, data, mail_options=list(mail_options))
            else:
                smtp.sendmail(self.from_address, recipients, data)

        try:
            attempt()
        except smtplib.SMTPSenderRefused as e:
            resp = e.smtp_error.decode("utf-8", "replace") if isinstance(e.smtp_error, bytes) \
                else str(e.smtp_error)
            if self._omit_size or e.smtp_code not in (501, 555) or "size" not in resp.lower():
                raise
            logger.warning(f"{self.host}:{self.port} ilan ettiği SIZE parametresini reddetti "
                           f"({e.smtp_code}); bu sunucuya SIZE'sız gönderiliyor.")
            self._omit_size = True
            smtp.rset()
            smtp.esmtp_features.pop("size", None)
            attempt()

    @staticmethod
    def _guess_mime(filename: str) -> str:
        ext = filename.lower().rsplit(".", 1)[-1]
        mapping = {
            "pdf": "application/pdf",
            "png": "image/png",
            "jpg": "image/jpeg",
            "jpeg": "image/jpeg",
            "gif": "image/gif",
            "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "txt": "text/plain",
            "csv": "text/csv",
            "ics": "text/calendar",
            "eml": "message/rfc822",
            "zip": "application/zip",
        }
        return mapping.get(ext, "application/octet-stream")
