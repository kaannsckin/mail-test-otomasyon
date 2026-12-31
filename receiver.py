"""
receiver.py — IMAP üzerinden mesajı polling ile bekler ve ham içeriği döndürür.
"""

import imaplib
import io
import os
import poplib
import time
import logging
from datetime import datetime, timedelta
from email.message import Message
from email.parser import BytesHeaderParser
from typing import Optional

import mime_safe
from auth_manager import generate_totp, mfa_manager
from imap_folders import find_in_junk
from mail_transport import host_of, imap_connect, imap_login, pop3_connect

logger = logging.getLogger(__name__)


def _interactive_mfa_enabled() -> bool:
    """Web arayüzü subprocess'i MFA_INTERACTIVE=1 ile başlatır; modal akışı
    yalnızca bu durumda devreye girer (yalın CLI'da 5 dk bloklamamak için)."""
    return os.environ.get("MFA_INTERACTIVE", "") == "1"


class MailReceiver:
    def __init__(self, server_config: dict):
        self.config = server_config
        self.host = host_of(server_config, "imap_host", "IMAP")
        self.port = server_config["imap_port"]
        self.use_ssl = server_config.get("imap_use_ssl", True)
        # YAML'da 'password: 123456' int olarak okunur; imaplib str ister.
        self.username = str(server_config.get("username") or "")
        self.password = str(server_config.get("password") or "")
        self.auth_method = server_config.get("auth_method", "password")
        self.totp_secret = str(server_config.get("totp_secret") or "")
        # Son bekleme turundaki hata (bulunamadı ≠ bağlanılamadı ayrımı için)
        self.last_error: Optional[BaseException] = None

    def _login(self, imap):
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
                    imap_login(imap, self.username, code)
                    return
                try:
                    imap_login(imap, self.username, self.password + code)
                    return
                except imaplib.IMAP4.error:
                    logger.warning("Şifre+TOTP girişi reddedildi, yalnızca şifre deneniyor.")
        imap_login(imap, self.username, self.password)

    def _connect(self) -> imaplib.IMAP4:
        imap = imap_connect(self.config, timeout=30)
        try:
            self._login(imap)
            status, _ = imap.select("INBOX")
            if status != "OK":
                raise imaplib.IMAP4.error("INBOX seçilemedi")
            welcome, caps = getattr(imap, "welcome", None), getattr(imap, "capabilities", None)
            if isinstance(welcome, bytes) and isinstance(caps, tuple):
                self.server_info = {"imap_greeting": welcome.decode("utf-8", "replace")[:300],
                                    "imap_capabilities": " ".join(str(c) for c in caps)}
        except Exception:
            try:
                imap.logout()
            except Exception:
                pass
            raise
        return imap

    # IMAP SEARCH SINCE tarihi yerel ayardan bağımsız İngilizce ay adı ister.
    _MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
               "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
    # Message-ID araması başarısız olursa taranacak en fazla yeni mesaj
    FALLBACK_SCAN_LIMIT = 500

    @staticmethod
    def is_auth_error(exc: Optional[BaseException]) -> bool:
        if exc is None:
            return False
        text = str(exc).lower()
        return isinstance(exc, imaplib.IMAP4.error) and any(
            w in text for w in ("authenticationfailed", "authentication failed",
                                "invalid credentials", "login failed", "auth"))

    def _fetch_full(self, imap, mail_id: bytes) -> Optional[bytes]:
        # BODY.PEEK[]: RFC822'den farklı olarak mesajı \Seen işaretlemez.
        typ, msg_data = imap.fetch(mail_id, "(BODY.PEEK[])")
        if typ != "OK" or not msg_data:
            return None
        for item in msg_data:
            if isinstance(item, tuple) and len(item) >= 2:
                return item[1]
        return None

    def _candidates_by_header(self, imap, core_id: str) -> list:
        """Sunucu tarafında Message-ID araması (hızlı, posta kutusu boyutundan bağımsız)."""
        try:
            typ, data = imap.search(None, "HEADER", "Message-ID", f'"{core_id}"')
        except imaplib.IMAP4.error as e:
            logger.debug(f"HEADER araması desteklenmiyor: {e}")
            return []
        if typ != "OK" or not data or not data[0]:
            return []
        return list(reversed(data[0].split()))

    def _copies(self, imap, candidates: list, expected: str) -> int:
        """Gelen kutusunda bu Message-ID'yi taşıyan mesaj sayısı (çift teslim denetimi)."""
        if len(candidates) < 2:
            return len(candidates)
        typ, fetched = imap.fetch(b",".join(candidates[:50]),
                                  "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
        if typ != "OK":
            return 1
        parser = BytesHeaderParser()
        return max(1, sum(
            self._unfold(parser.parsebytes(item[1] or b"").get("Message-ID", "")) == expected
            for item in fetched or [] if isinstance(item, tuple) and len(item) >= 2))

    def _candidates_recent(self, imap, expected: str) -> list:
        """Yedek yol: son 2 günün mesajlarının yalnızca Message-ID başlığını tarar."""
        since = datetime.now() - timedelta(days=2)
        since_str = f"{since.day:02d}-{self._MONTHS[since.month - 1]}-{since.year}"
        typ, data = imap.search(None, "SINCE", since_str)
        if typ != "OK" or not data or not data[0]:
            return []
        ids = data[0].split()[-self.FALLBACK_SCAN_LIMIT:]
        typ, fetched = imap.fetch(b",".join(ids), "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
        if typ != "OK":
            return []
        parser = BytesHeaderParser()
        matches = []
        for item in fetched or []:
            if not (isinstance(item, tuple) and len(item) >= 2):
                continue
            seq = item[0].split()[0]
            header = parser.parsebytes(item[1] or b"")
            if self._unfold(header.get("Message-ID", "")) == expected:
                matches.append(seq)
        return list(reversed(matches))

    def wait_for_message(self, expected_msg_id: str, subject_prefix: str,
                         wait_seconds: int = 20, max_retries: int = 5,
                         retry_interval: int = 5) -> Optional[dict]:
        """
        Gelen kutusunu polling ile tarar. Beklenen Message-ID'li mesajı bulunca döndürür.
        Returns: Mesaj detayları içeren dict veya None (bulunamazsa).
        None döndüğünde ``self.last_error`` doluysa sebep bir bağlantı/kimlik
        hatasıdır (mesaj gelmemiş olmayabilir); boşsa mesaj gerçekten bulunamadı.

        ``subject_prefix`` geriye uyumluluk için tutulur; eşleştirme Message-ID ile
        yapılır (konu ön eki Türkçe karakter içerse de IMAP araması bozulmaz).
        """
        expected = self._unfold(expected_msg_id)
        core_id = expected.strip("<>")
        self.last_error = None
        self.junk_folder = None
        logger.info(f"Mesaj bekleniyor | msg_id={expected} | max_wait={wait_seconds}s")
        time.sleep(wait_seconds)  # İlk bekleme — mesajın gelmesi için

        for attempt in range(1, max_retries + 1):
            imap = None
            try:
                imap = self._connect()
                candidates = self._candidates_by_header(imap, core_id)
                if not candidates:
                    candidates = self._candidates_recent(imap, expected)

                for mail_id in candidates:
                    raw = self._fetch_full(imap, mail_id)
                    if not raw:
                        continue
                    parsed = mime_safe.parse(raw)
                    if self._unfold(parsed.get("Message-ID", "")) == expected:
                        logger.info(f"✅ Mesaj bulundu (deneme {attempt}/{max_retries})")
                        self.last_error = None
                        mid = mail_id.decode() if isinstance(mail_id, bytes) else str(mail_id)
                        details = self._extract_details(parsed, raw, mid)
                        details["copies"] = self._copies(imap, candidates, expected)
                        return details

                self.last_error = None
                logger.debug(f"Mesaj bulunamadı (deneme {attempt}/{max_retries}), {retry_interval}s bekleniyor...")
            except Exception as e:  # noqa: BLE001 — her deneme bağımsız
                self.last_error = e
                logger.error(f"IMAP hatası (deneme {attempt}): {e}")
                if self.is_auth_error(e):
                    # Yanlış şifreyle tekrar tekrar denemek kurumsal hesabı kilitler.
                    logger.error("IMAP kimlik doğrulaması reddedildi — yeniden denenmeyecek.")
                    return None
            finally:
                if imap is not None:
                    try:
                        imap.logout()
                    except Exception:
                        pass
            if attempt < max_retries:
                time.sleep(retry_interval)

        if self.last_error is not None:
            logger.warning(f"❌ Mesaj kontrol edilemedi (IMAP hatası: {self.last_error}) | msg_id={expected}")
        else:
            logger.warning(f"❌ Mesaj {max_retries} denemede bulunamadı | msg_id={expected}")
            self.junk_folder = self._look_in_junk(expected)
        return None

    def _look_in_junk(self, expected: str) -> Optional[str]:
        """Gelen kutusunda olmayan mesaj gereksiz (Junk/Spam) klasörüne mi düştü?

        Eskiden bu durum "teslim edilemedi — timeout" diye raporlanıyordu; oysa
        mesaj teslim edilmiş, yalnızca kullanıcının göremeyeceği yere gitmişti.
        """
        imap = None
        try:
            imap = self._connect()
            folder = find_in_junk(imap, expected)
        except Exception as e:  # noqa: BLE001 — yalnızca teşhis; asıl sonucu bozmasın
            logger.debug(f"Gereksiz klasörü taranamadı: {e}")
            return None
        finally:
            if imap is not None:
                try:
                    imap.logout()
                except Exception:
                    pass
        if folder:
            logger.warning(f"⚠️ Mesaj gelen kutusunda değil, '{folder}' klasöründe bulundu (spam filtresi)")
        return folder

    def _extract_details(self, msg: Message, raw: bytes, imap_id: str) -> dict:
        """Mesajdan tüm test için gerekli bilgileri çıkarır.

        Bozuk iletide de çökmez: mesaj teslim edilmiştir; okunamayan alan boş
        kalır ve ``parse_warning`` nedeni taşır.
        """
        get = lambda name: self._unfold(msg.get(name, ""))  # noqa: E731
        result = {
            "imap_id": imap_id,
            "raw_size": len(raw),
            "raw_bytes": raw,  # Claude API analizi için ham içerik
            "headers": {
                "message_id": get("Message-ID"),
                "from": get("From"),
                "to": get("To"),
                "subject": self._unfold(self._decode_header(msg.get("Subject", ""))),
                "date": get("Date"),
                "content_type": get("Content-Type"),
                "in_reply_to": get("In-Reply-To"),
                "references": get("References"),
                "mime_version": get("MIME-Version"),
                "x_mailer": get("X-Mailer"),
                "content_transfer_encoding": get("Content-Transfer-Encoding"),
            },
            "parts": [],
            "attachments": [],
            "inline_images": [],
            "is_multipart": msg.is_multipart(),
        }
        reason = getattr(msg, "unreadable_reason", "")
        if reason:
            result["parse_warning"] = reason
            logger.warning(f"Mesaj teslim edildi ama yapısı okunamadı: {reason}")

        self._walk_parts(msg, result)
        return result

    def _walk_parts(self, msg, result: dict):
        """MIME ağacını dolaşarak part'ları kategorize eder."""
        for part in mime_safe.walk(msg):
            content_type = mime_safe.content_type(part)
            # Ham 8-bit değerlerde .get() Header nesnesi döndürebilir — metne çevir.
            disposition = self._unfold(part.get("Content-Disposition", ""))
            content_id = self._unfold(part.get("Content-ID", ""))
            # RFC 2183: disposition tipi büyük/küçük harfe duyarsızdır ve yalnızca
            # ilk token'dır. Eskiden "Attachment" ek sayılmıyor, "inline;
            # filename=attachment.png" ise ek sayılıyordu (yanlış FAIL'ler).
            disp_type = disposition.split(";", 1)[0].strip().lower()

            part_info = {
                "content_type": content_type,
                "charset": mime_safe.charset(part),
                "content_id": content_id,
                "disposition": disposition,
                "transfer_encoding": self._unfold(part.get("Content-Transfer-Encoding", "")),
            }

            if content_type == "message/rfc822":
                # İletilen mesaj (forward): iç başlıklar analize taşınır; eskiden
                # boyutu 0 ve başlıksız görünüyordu.
                inner = part.get_payload()
                inner_msg = inner[0] if isinstance(inner, list) and inner else None
                inner_headers = {}
                if inner_msg is not None:
                    inner_headers = {k: self._unfold(self._decode_header(inner_msg.get(k, "")))
                                     for k in ("From", "To", "Subject", "Date", "Message-ID")}
                result["attachments"].append({
                    **part_info,
                    "filename": mime_safe.filename(part),
                    "size": mime_safe.serialized_size(inner_msg) if inner_msg is not None else 0,
                    "encapsulated_headers": inner_headers,
                })
                continue

            if disp_type == "attachment":
                payload = mime_safe.payload(part)
                result["attachments"].append({
                    **part_info,
                    "filename": mime_safe.filename(part),
                    "size": len(payload),
                    # İlk baytlar (dosya imzası, ör. %PDF) — JSON'a uygun hex metin
                    "payload_head_hex": payload[:16].hex(),
                })
            elif content_id and disp_type == "inline":
                result["inline_images"].append({
                    **part_info,
                    "cid": content_id.strip("<>"),
                    "size": len(mime_safe.payload(part)),
                })
            else:
                result["parts"].append({**part_info,
                                        "text_preview": mime_safe.part_text(part)[:500]})

    # Başlık yardımcıları ortak modülde (bozuk değerlerde exception atmaz):
    #  _unfold        katlanmış başlığı tek satıra indirger (RFC 5322 §2.2.3) —
    #                 uzun Message-ID/References eşleştirmeyi bozmasın;
    #  _decode_header RFC 2047 değerini metne çevirir (ham 8-bit, bilinmeyen ya da
    #                 bozuk charset dahil).
    _unfold = staticmethod(mime_safe.unfold)
    _decode_header = staticmethod(mime_safe.decode_header_value)


def pop3_message(pop, number: int) -> bytes:
    """Mesajın tamamı, sunucunun gönderdiği baytlarla.

    ``poplib.retr`` 2048 karakteri aşan satırda hata verir ve yalın LF'yi CRLF ile
    karıştırır; bozuk mesajda sunucunun değil kütüphanenin sınırına takılırdık.
    """
    if not isinstance(getattr(pop, "file", None), io.IOBase):
        return b"\r\n".join(pop.retr(number)[1]) + b"\r\n"
    pop._putcmd(f"RETR {number}")
    pop._getresp()
    out, line_start = [], True
    while True:
        line = pop.file.readline()
        if not line:
            raise poplib.error_proto("-ERR EOF")
        if line_start and line == b".\r\n":
            return b"".join(out)
        if line_start and line.startswith(b"."):
            line = line[1:]
        out.append(line)
        line_start = line.endswith(b"\r\n")


class Pop3Receiver(MailReceiver):
    """Aynı posta kutusunu POP3 ile okur (Outlook masaüstünün yaygın erişim yolu).

    POP3'te sunucu tarafı arama yoktur: en yeni mesajların yalnızca başlıkları
    (TOP) taranır, Message-ID eşleşince mesajın tamamı (RETR) indirilir.
    Mesaj SİLİNMEZ (DELE gönderilmez) — IMAP kanalı aynı mesajı okuyabilsin.

    Not: Bu posta kutusunu "sunucudan sil" ayarlı gerçek bir POP istemcisi de
    kullanıyorsa mesajı testten önce indirip silebilir; test hesabını ayırın.
    """
    SCAN_LIMIT = 200

    def __init__(self, server_config: dict):
        self.config = server_config
        self.host = server_config.get("pop_host") or server_config["imap_host"]
        self.port = server_config.get("pop_port") or 995
        self.username = str(server_config.get("pop_username")
                            or server_config.get("username") or "")
        self.password = str(server_config.get("password") or "")
        self.auth_method = server_config.get("auth_method", "password")
        self.totp_secret = str(server_config.get("totp_secret") or "")
        self.last_error: Optional[BaseException] = None

    @staticmethod
    def is_auth_error(exc: Optional[BaseException]) -> bool:
        if not isinstance(exc, poplib.error_proto):
            return False
        text = str(exc).lower()
        return any(w in text for w in ("auth", "password", "login", "credential", "permission"))

    def _connect(self) -> poplib.POP3:
        pop = pop3_connect(self.config, timeout=30)
        try:
            secret = self.password
            if self.auth_method in ("totp_password", "otp_only") and self.totp_secret:
                code = generate_totp(self.totp_secret)
                secret = code if self.auth_method == "otp_only" else self.password + code
            pop.user(self.username)
            pop.pass_(secret)
        except Exception:
            try:
                pop.close()
            except Exception:
                pass
            raise
        return pop

    def _find(self, pop, expected: str) -> Optional[bytes]:
        count = pop.stat()[0]
        parser = BytesHeaderParser()
        for number in range(count, max(count - self.SCAN_LIMIT, 0), -1):
            header = parser.parsebytes(b"\r\n".join(pop.top(number, 0)[1]))
            if self._unfold(header.get("Message-ID", "")) == expected:
                return pop3_message(pop, number)
        return None

    def wait_for_message(self, expected_msg_id: str, subject_prefix: str = "",
                         wait_seconds: int = 20, max_retries: int = 5,
                         retry_interval: int = 5) -> Optional[dict]:
        expected = self._unfold(expected_msg_id)
        self.last_error = None
        time.sleep(wait_seconds)
        for attempt in range(1, max_retries + 1):
            pop = None
            try:
                pop = self._connect()
                raw = self._find(pop, expected)
                self.last_error = None
                if raw is not None:
                    logger.info(f"✅ Mesaj POP3'te bulundu (deneme {attempt}/{max_retries})")
                    return self._extract_details(mime_safe.parse(raw), raw, "pop3")
            except Exception as e:  # noqa: BLE001 — her deneme bağımsız
                self.last_error = e
                logger.error(f"POP3 hatası (deneme {attempt}): {e}")
                if self.is_auth_error(e):
                    return None
            finally:
                if pop is not None:
                    try:
                        pop.quit()
                    except Exception:
                        pass
            if attempt < max_retries:
                time.sleep(retry_interval)
        return None


def receiver_for(server_config: dict, channel: str = "imap") -> MailReceiver:
    """Erişim kanalına göre alıcı üretir (imap | pop3 | activesync)."""
    if channel == "pop3":
        return Pop3Receiver(server_config)
    if channel == "imap":
        return MailReceiver(server_config)
    if channel == "activesync":
        from activesync import EasReceiver   # döngüsel içe aktarmayı önlemek için burada
        return EasReceiver(server_config)
    raise ValueError(f"Otomatik okunamayan kanal: {channel}")
