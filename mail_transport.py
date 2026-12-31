"""
mail_transport.py — SMTP/IMAP bağlantısı kurma ve TLS ayarları (tek kaynak).

sender.py, receiver.py ve web arayüzünün bağlantı testi aynı kodu kullanır;
böylece "bağlantı testi geçti ama koşu düştü" tutarsızlığı oluşmaz.

Sunucu bölümü başına desteklenen anahtarlar (config.yaml):

  smtp_use_tls: true        # STARTTLS (587). 465 için gerekmez.
  smtp_use_ssl: true        # Doğrudan SSL/TLS (465). Port 465 ise belirtilmese
                            # de otomatik açılır; kapatmak için false yazın.
  imap_use_ssl: true        # IMAPS (993)
  imap_use_starttls: false  # Düz IMAP (143) üzerinde STARTTLS
  tls_verify: true          # Sertifika doğrulaması. Kurum içi self-signed
                            # sunucuda geçici çözüm olarak false (güvensiz).
  tls_ca_file: ""           # Kurum iç CA sertifikası (PEM). Doğrulamayı
                            # kapatmak yerine önerilen yöntem.
"""
from __future__ import annotations

import imaplib
import logging
import poplib
import os
import smtplib
import socket
import ssl
import threading
import time
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 30


def _as_bool(value, default: bool) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "evet")
    return bool(value)


def resolve_path(raw: str) -> Optional[Path]:
    """Göreli yolu sırayla çalışma dizini, DATA_DIR ve repo köküne göre çözer."""
    if not raw:
        return None
    p = Path(os.path.expanduser(str(raw)))
    if p.is_absolute():
        return p
    roots = [Path.cwd()]
    if os.environ.get("DATA_DIR"):
        roots.append(Path(os.environ["DATA_DIR"]))
    roots.append(Path(__file__).parent)
    for root in roots:
        candidate = root / p
        if candidate.exists():
            return candidate
    return roots[0] / p


def ssl_context_for(server_config: dict) -> ssl.SSLContext:
    """Sunucu ayarlarına göre TLS bağlamı üretir."""
    ca_raw = (server_config.get("tls_ca_file") or "").strip()
    cafile = None
    if ca_raw:
        path = resolve_path(ca_raw)
        if not path or not path.is_file():
            raise FileNotFoundError(
                f"tls_ca_file bulunamadı: {ca_raw} — kurum CA sertifikasını (PEM) "
                "veri dizinine koyup yolunu doğru yazın.")
        cafile = str(path)
    ctx = ssl.create_default_context(cafile=cafile)
    if not _as_bool(server_config.get("tls_verify"), True):
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def smtp_mode(server_config: dict) -> str:
    """'ssl' (465, doğrudan TLS) | 'starttls' | 'plain'"""
    try:
        port = int(server_config.get("smtp_port") or 0)
    except (TypeError, ValueError, OverflowError):
        port = 0   # geçersiz port: bağlantı kurulurken anlaşılır hata verir, burada 500 değil
    if _as_bool(server_config.get("smtp_use_ssl"), port == 465):
        return "ssl"
    if _as_bool(server_config.get("smtp_use_tls"), True):
        return "starttls"
    return "plain"


def connection_fingerprint(server_config: dict) -> tuple:
    """Kayıtlı bir şifrenin gönderileceği hedefi tanımlayan etkin bağlantı
    parametreleri: host, port, TLS modu, doğrulama ve CA dahil. Formda bunlardan
    biri değişirse kayıtlı şifre kullanılmaz (aynı host'ta şifresiz bir porta
    yönlendirip şifreyi düz metin yakalama dahil)."""
    sc = server_config or {}

    def norm(v):
        return str(v if v is not None else "").strip().lower()

    def port(v):
        try:
            return int(v)
        except (TypeError, ValueError, OverflowError):
            return norm(v)

    imap_ssl = _as_bool(sc.get("imap_use_ssl"), True)
    return (
        norm(sc.get("username")),
        norm(sc.get("smtp_host")), port(sc.get("smtp_port")),
        smtp_mode(sc) if sc.get("smtp_port") not in (None, "") else "",
        norm(sc.get("imap_host")), port(sc.get("imap_port")),
        imap_ssl, (not imap_ssl) and _as_bool(sc.get("imap_use_starttls"), False),
        _as_bool(sc.get("tls_verify"), True),
        norm(sc.get("tls_ca_file")),
    )


class Deadline:
    """Bağlantı işleminin TOPLAM süre sınırı.

    Soket ``timeout`` değeri yalnızca tek bir okumayı sınırlar: her 5 sn'de bir
    satır damlatan (``220-...``) bir sunucu isteği süresiz meşgul edebiliyordu.
    Süre dolunca soket shutdown edilir; bekleyen okuma hemen hata ile döner.
    """

    def __init__(self, seconds: float):
        self.seconds = seconds
        self.expires = time.monotonic() + seconds
        self.expired = False
        self._lock = threading.Lock()
        self._socks = []
        self._timer = threading.Timer(seconds, self._fire)
        self._timer.daemon = True
        self._timer.start()

    def arm(self, sock) -> None:
        # Kendi kopyamız: asıl soket STARTTLS ile sarmalansa/kapansa da aynı bağlantıyı
        # gösterir, fd numarası başka bir sokete geçemez. (os.dup Windows'ta soket kopyalamaz.)
        try:
            dup = socket.fromfd(sock.fileno(), sock.family, sock.type)
        except OSError:
            return
        with self._lock:
            if self.expired:
                self._shutdown(dup)
            self._socks.append(dup)

    @staticmethod
    def _shutdown(sock) -> None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _fire(self) -> None:
        with self._lock:
            self.expired = True
            for s in self._socks:
                self._shutdown(s)

    def close(self) -> None:
        self._timer.cancel()
        with self._lock:
            for s in self._socks:
                try:
                    s.close()
                except OSError:
                    pass
            self._socks.clear()


_deadline_classes: dict = {}


def _deadline_class(base, hook_name: str):
    """``base``in soket oluşturan metoduna (SMTP._get_socket / IMAP4._create_socket)
    Deadline bağlayan alt sınıf. ``base`` sınıf değilse (sarmalayıcı/test çifti)
    None döner ve çağıran normal yoldan bağlanır."""
    if not isinstance(base, type):
        return None
    key = (base, hook_name)
    if key not in _deadline_classes:
        def __init__(self, *args, deadline=None, **kwargs):
            self._deadline = deadline
            base.__init__(self, *args, **kwargs)

        def hook(self, *args, **kwargs):
            sock = getattr(base, hook_name)(self, *args, **kwargs)
            if self._deadline:
                self._deadline.arm(sock)
            return sock

        _deadline_classes[key] = type(f"Deadline{base.__name__}", (base,),
                                      {"__init__": __init__, hook_name: hook})
    return _deadline_classes[key]


def _open(base, hook_name: str, deadline, *args, **kwargs):
    cls = _deadline_class(base, hook_name) if deadline else None
    if cls is None:
        return base(*args, **kwargs)
    return cls(*args, deadline=deadline, **kwargs)


def smtp_connect(server_config: dict, timeout: float = DEFAULT_TIMEOUT,
                 deadline: Optional[Deadline] = None) -> smtplib.SMTP:
    """Bağlanır, gerekiyorsa TLS'e geçer; giriş YAPMAZ."""
    host = server_config["smtp_host"]
    port = int(server_config["smtp_port"])
    mode = smtp_mode(server_config)
    if mode == "ssl":
        smtp = _open(smtplib.SMTP_SSL, "_get_socket", deadline, host, port, timeout=timeout,
                     context=ssl_context_for(server_config))
        smtp.ehlo()
        return smtp
    smtp = _open(smtplib.SMTP, "_get_socket", deadline, host, port, timeout=timeout)
    try:
        smtp.ehlo()
        if mode == "starttls":
            if not smtp.has_extn("starttls"):
                raise smtplib.SMTPNotSupportedError(
                    f"{host}:{port} STARTTLS desteklemiyor. Port 465 ise smtp_use_ssl: true, "
                    "şifresiz bağlantı bilinçli tercihse smtp_use_tls: false kullanın.")
            smtp.starttls(context=ssl_context_for(server_config))
            smtp.ehlo()
    except Exception:
        try:
            smtp.close()
        except Exception:
            pass
        raise
    return smtp


class SMTPLoginDisconnected(smtplib.SMTPServerDisconnected):
    """Sunucu, kimlik bilgileri gönderildiği anda yanıt vermeden bağlantıyı kesti.

    Bağlantı ve TLS kurulmuştur; sorun giriştedir. smtplib bunu genel
    ``SMTPServerDisconnected`` olarak verir: açık bir ret (535) olmadığı için
    hesabı koruyan devre kesici çalışmıyor, her senaryo aynı hesaba yeniden
    giriş deniyordu (bir koşuda yüzlerce başarısız giriş).
    """

    def __init__(self, host: str = "", port=0, mechanisms=(), attempts: int = 1, tried=()):
        self.host, self.port = host, port
        self.mechanisms = tuple(mechanisms)
        self.attempts = attempts
        self.tried = tuple(tried)
        detail = f"{attempts} deneme" + (f"; AUTH {', '.join(self.tried)}" if self.tried else "")
        super().__init__(f"{host}:{port} sunucusu girişte bağlantıyı kesti ({detail})")


def smtp_auth_mechanisms(smtp) -> list:
    """EHLO'da ilan edilen AUTH yöntemleri (büyük harf)."""
    feats = getattr(smtp, "esmtp_features", None) or {}
    return [m.upper() for m in str(feats.get("auth", "")).split()]


def _auto_mechanism(smtp) -> str:
    """smtplib.login'in seçeceği yöntem (tercih sırası: CRAM-MD5, PLAIN, LOGIN)."""
    offered = smtp_auth_mechanisms(smtp)
    return next((m for m in ("CRAM-MD5", "PLAIN", "LOGIN") if m in offered), "?")


class _Utf8Text(str):
    """smtplib giriş yanıtını ``.encode("ascii")`` ile kodlar; Türkçe harfli şifre
    bu yüzden hiç gönderilemiyordu. SASL metni UTF-8'dir (RFC 4616)."""

    def encode(self, *_args, **_kwargs) -> bytes:
        return str.encode(self, "utf-8")


def _utf8_credentials(smtp, username: str, password: str) -> tuple:
    if (username + password).isascii():
        return username, password
    username, password = _Utf8Text(username), _Utf8Text(password)
    smtp.auth_plain = lambda _challenge=None: _Utf8Text(f"\0{username}\0{password}")
    return username, password


def smtp_login(smtp, username: str, password: str, server_config: Optional[dict] = None,
               mechanism: Optional[str] = None) -> None:
    """Giriş yapar; giriş sırasında kopan bağlantıyı ``SMTPLoginDisconnected`` yapar.

    ``mechanism`` verilirse (ör. "LOGIN") smtplib'in otomatik seçimi yerine o
    yöntem kullanılır — PLAIN'de kopan bağlantının yöntemden mi kaynaklandığını
    ayırt etmek için.
    """
    sc = server_config or {}
    tried = mechanism or _auto_mechanism(smtp)
    username, password = _utf8_credentials(smtp, str(username), str(password))
    try:
        if mechanism:
            smtp.user, smtp.password = username, password
            auth_obj = getattr(smtp, "auth_" + mechanism.lower().replace("-", "_"))
            smtp.auth(mechanism, auth_obj, initial_response_ok=False)
        else:
            smtp.login(username, password)
    except SMTPLoginDisconnected:
        raise
    except smtplib.SMTPServerDisconnected as e:
        raise SMTPLoginDisconnected(str(sc.get("smtp_host") or ""), sc.get("smtp_port") or 0,
                                    smtp_auth_mechanisms(smtp), 1, (tried,)) from e


def imap_login(imap, username: str, password: str) -> None:
    """Giriş yapar. imaplib şifreyi ASCII sayar; Türkçe harf varsa AUTHENTICATE
    PLAIN (UTF-8) kullanılır, sunucu sunmuyorsa LOGIN UTF-8 olarak gönderilir."""
    username, password = str(username), str(password)
    if (username + password).isascii():
        imap.login(username, password)
    elif "AUTH=PLAIN" in (getattr(imap, "capabilities", None) or ()):
        imap.authenticate("PLAIN", lambda _challenge: f"\0{username}\0{password}".encode("utf-8"))
    else:
        imap._encoding = "utf-8"
        try:
            imap.login(username, password)
        finally:
            imap._encoding = "ascii"


def _explain_login_disconnect(e: "SMTPLoginDisconnected", sc: dict) -> str:
    host = str(sc.get("smtp_host") or e.host or "").lower()
    tried = f" ({e.attempts} deneme: AUTH {', '.join(e.tried)})" if e.tried else ""
    parts = [f"Sunucu, kullanıcı adı ve şifre gönderildiği anda yanıt vermeden bağlantıyı "
             f"kesti{tried}. Bağlantı ve TLS kuruldu; sorun girişte."]
    if "gmail" in host or "google" in host:
        parts.append("Gmail normal Google şifresini kabul etmez: 2 Adımlı Doğrulama açık "
                     "olmalı ve myaccount.google.com/apppasswords adresinden alınan 16 haneli "
                     "Uygulama Şifresi kullanılmalı; kullanıcı adı tam Gmail adresi olmalı.")
        parts.append("Kısa sürede çok sayıda başarısız giriş Google'ın girişleri geçici olarak "
                     "kısıtlamasına yol açabilir; şifreyi düzelttikten sonra hâlâ kesiliyorsa "
                     "bir süre bekleyip yeniden deneyin.")
    else:
        parts.append("Kullanıcı adı/şifreyi ve hesabın SMTP girişine izinli olduğunu kontrol edin.")
    if not _as_bool(sc.get("tls_verify"), True):
        parts.append("TLS doğrulaması kapalı (tls_verify: false): araya giren bir güvenlik "
                     "cihazı ya da antivirüs bağlantıyı kesiyor olabilir.")
    parts.append("Ağdan kaynaklanıp kaynaklanmadığını ayırt etmek için aynı ayarlarla başka bir "
                 "ağdan (ör. telefon hotspot) deneyin: kurum ağları ve e-posta tarayan güvenlik "
                 "yazılımları giden SMTP girişini engelleyebilir.")
    return " ".join(parts)


def imap_connect(server_config: dict, timeout: float = DEFAULT_TIMEOUT,
                 deadline: Optional[Deadline] = None) -> imaplib.IMAP4:
    """Bağlanır, gerekiyorsa TLS'e geçer; giriş YAPMAZ."""
    host = server_config["imap_host"]
    port = int(server_config["imap_port"])
    if _as_bool(server_config.get("imap_use_ssl"), True):
        return _open(imaplib.IMAP4_SSL, "_create_socket", deadline, host, port,
                     ssl_context=ssl_context_for(server_config), timeout=timeout)
    imap = _open(imaplib.IMAP4, "_create_socket", deadline, host, port, timeout=timeout)
    if _as_bool(server_config.get("imap_use_starttls"), False):
        imap.starttls(ssl_context=ssl_context_for(server_config))
    return imap


def pop3_connect(server_config: dict, timeout: float = DEFAULT_TIMEOUT) -> poplib.POP3:
    """POP3 bağlantısı kurar; giriş YAPMAZ.

    Anahtarlar (hepsi opsiyonel): pop_host (varsayılan imap_host), pop_port
    (995; SSL kapalıysa 110), pop_use_ssl (true), pop_use_starttls (false).
    """
    host = server_config.get("pop_host") or server_config["imap_host"]
    use_ssl = _as_bool(server_config.get("pop_use_ssl"), True)
    port = int(server_config.get("pop_port") or (995 if use_ssl else 110))
    if use_ssl:
        return poplib.POP3_SSL(host, port, timeout=timeout,
                               context=ssl_context_for(server_config))
    pop = poplib.POP3(host, port, timeout=timeout)
    if _as_bool(server_config.get("pop_use_starttls"), False):
        pop.stls(context=ssl_context_for(server_config))
    return pop


def explain_connection_error(exc: BaseException, server_config: Optional[dict] = None) -> Optional[str]:
    """Sık görülen bağlantı hatalarına kullanıcıya yönelik açıklama üretir."""
    sc = server_config or {}
    text = str(exc).lower()
    chain, err = [], exc
    while err is not None and len(chain) < 5:
        chain.append(err)
        err = err.__cause__ or err.__context__

    for e in chain:
        if isinstance(e, SMTPLoginDisconnected):
            return _explain_login_disconnect(e, sc)
        if isinstance(e, ssl.SSLCertVerificationError) or "certificate verify failed" in str(e).lower():
            return ("Sunucunun TLS sertifikası doğrulanamadı (kendinden imzalı ya da kurum içi "
                    "CA). Önerilen: kurum CA sertifikasını tls_ca_file ile verin. Yalnızca test "
                    "ortamında: tls_verify: false.")
        if isinstance(e, ssl.SSLError) and ("wrong version number" in str(e).lower()
                                            or "unknown protocol" in str(e).lower()
                                            or "record layer failure" in str(e).lower()):
            return ("TLS modu ile port uyuşmuyor: 465/993 doğrudan SSL ister (smtp_use_ssl / "
                    "imap_use_ssl: true); 587/143 önce düz bağlanıp STARTTLS kullanır "
                    "(smtp_use_tls: true, smtp_use_ssl: false).")
        if isinstance(e, socket.gaierror):
            return ("Sunucu adı çözümlenemedi (DNS). Host adını kontrol edin; kurum içi bir "
                    "sunucuysa uygulamanın kurum ağına/VPN'e erişimi olmalı.")
        auth_failed = isinstance(e, smtplib.SMTPAuthenticationError) or (
            isinstance(e, imaplib.IMAP4.error)
            and any(w in str(e).lower() for w in ("auth", "login", "credential")))
        if isinstance(e, smtplib.SMTPNotSupportedError) and "auth" in str(e).lower():
            return ("Sunucu şifresiz bağlantıda kimlik doğrulamaya izin vermiyor — "
                    "smtp_use_tls: true (587 STARTTLS) ya da smtp_use_ssl: true (465) kullanın.")
        if auth_failed:
            if (sc.get("auth_method") in ("totp_password", "otp_only")
                    and not sc.get("totp_secret")
                    and os.environ.get("MFA_INTERACTIVE", "") != "1"):
                return ("2FA kodu alınamadı: totp_secret boş ve komut satırından (CLI) "
                        "çalıştırmada kod sorulamaz. totp_secret girin ya da testi web "
                        "arayüzünden başlatın (kod ekranda sorulur).")
            hint = "Kullanıcı adı/şifre reddedildi."
            if "gmail" in str(sc.get("smtp_host", "")) + str(sc.get("imap_host", "")):
                hint += " Gmail için 2FA açık hesapta Uygulama Şifresi (App Password) gerekir."
            if sc.get("auth_method") in ("totp_password", "otp_only"):
                hint += " 2FA kodunun süresi dolmuş ya da yanlış olabilir."
            return hint
        if isinstance(e, smtplib.SMTPServerDisconnected) and int(sc.get("smtp_port") or 0) == 465:
            return "Port 465 doğrudan SSL ister — smtp_use_ssl: true olmalı."
        if isinstance(e, (socket.timeout, TimeoutError)):
            return ("Bağlantı zaman aşımına uğradı. Port doğrudan SSL bekliyor olabilir "
                    "(465 → smtp_use_ssl: true, 993 → imap_use_ssl: true) ya da bir güvenlik "
                    "duvarınca sessizce engelleniyor (kurum ağı ya da giden SMTP'yi kapatan "
                    "bulut sağlayıcısı).")
        if isinstance(e, ConnectionRefusedError):
            return "Bağlantı reddedildi — port kapalı ya da sunucu bu portu dinlemiyor."
    if "network is unreachable" in text or "no route to host" in text:
        return ("Sunucuya ağ yolu yok (Network is unreachable). Platform giden mail "
                "portlarını engelliyor olabilir — /api/diagnostics/network ile kontrol edin.")
    return None


# ────────────────────────────────────────────────────────────────────
#  Kimlik bilgisi ve adres doğrulama
# ────────────────────────────────────────────────────────────────────
def control_chars(value) -> list:
    """Metindeki görünmez kontrol karakterleri (ör. ok tuşunun ürettiği ESC).

    Gizli şifre girişinde ok tuşuna basmak ya da terminalden yapıştırmak
    şifreye '\\x1b[D' gibi diziler ekler; sunucu bunu yanlış şifre sayar.
    """
    return sorted({f"\\x{ord(c):02x}" for c in str(value or "") if ord(c) < 32 or ord(c) == 127})


ACCOUNT_HINT = ("Konfigürasyon sayfasında (config.yaml) hesabı girin ya da hesapsız denemek için deneme ortamını "
                "seçin (--sandbox).")


class NoAccount(ValueError):
    """Sunucunun hesabı boş bırakılmış."""


def complete_account(server_config: Optional[dict], name: str = "Sunucu") -> dict:
    """Boş alanları varsayılanlarıyla doldurulmuş sunucu ayarları; hesap hiç girilmemişse NoAccount.

    Arayüz boş alanları da kaydeder: portlar formda silik yazıyla görünür (587, 993), test
    adresi de çoğunlukla kullanıcı adıyla aynı olduğu için boş bırakılır.
    """
    sc = dict(server_config or {})
    username, address = (str(sc.get(key) or "").strip() for key in ("username", "test_address"))
    if not username and not address:
        raise NoAccount(f"{name} hesabı girilmemiş")
    sc["label"] = sc.get("label") or name
    sc["test_address"] = address or (username if "@" in username else "")
    sc["smtp_port"] = sc.get("smtp_port") or (465 if _as_bool(sc.get("smtp_use_ssl"), False) else 587)
    sc["imap_port"] = sc.get("imap_port") or (993 if _as_bool(sc.get("imap_use_ssl"), True) else 143)
    return sc


def host_of(server_config: dict, key: str, protocol: str) -> str:
    """Sunucu adı. Boş ad anlaşılmaz bir DNS hatası verir, Windows'ta ise bu bilgisayar sayılır."""
    host = str(server_config[key] or "").strip()
    if not host:
        raise ValueError(f"{server_config.get('label') or 'Sunucu'}: {protocol} sunucusunun adresi girilmemiş")
    return host


def credential_problem(server_config: dict) -> Optional[str]:
    """Bağlanmadan önce yakalanabilen kimlik bilgisi hatası (yoksa None)."""
    for key, label in (("password", "Şifre"), ("username", "Kullanıcı adı")):
        bad = control_chars(server_config.get(key))
        if bad:
            return (f"{label} görünmez kontrol karakteri içeriyor ({', '.join(bad)}) — büyük "
                    "olasılıkla şifre yazılırken ok tuşuna basıldı ya da yapıştırma sırasında "
                    "eklendi. Şifreyi yeniden girin: python scripts/saha_kurulum.py --sifre")
    return None


def normalize_eas_url(raw: str) -> str:
    """'posta.kurum.gov.tr' → 'https://posta.kurum.gov.tr/Microsoft-Server-ActiveSync'."""
    url = str(raw or "").strip()
    if not url:
        return ""
    if "://" not in url:
        url = "https://" + url
    scheme, rest = url.split("://", 1)
    host, _, path = rest.partition("/")
    if not path.strip("/"):
        path = "Microsoft-Server-ActiveSync"
    return f"{scheme.lower()}://{host}/{path.lstrip('/')}"
