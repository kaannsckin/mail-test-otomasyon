"""
test_transport.py — sender.py / receiver.py'de test edilmemiş yollar.

Kapsam: TOTP giriş geri düşüşleri (şifre+kod reddedilirse yalnız şifre),
SSL'siz IMAP, IMAP polling yeniden deneme/hata, bozuk part çözümleme ve
S/MIME imzalama akışı (openssl CLI ile gerçek imza).
"""

import email
import imaplib
import smtplib
import subprocess
import sys
import types
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import make_msgid
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from receiver import MailReceiver
from sender import MailSender

VALID_SECRET = "JBSWY3DPEHPK3PXP"


# ═══════════════════════════════════════════════════════════════════
#  SMTP giriş yolları
# ═══════════════════════════════════════════════════════════════════

class TestSenderLogin:

    def test_password_totp_rejected_falls_back_to_password(self, server_cfg):
        cfg = {**server_cfg, "auth_method": "totp_password", "totp_secret": VALID_SECRET}
        smtp = MagicMock()
        smtp.login.side_effect = [smtplib.SMTPAuthenticationError(535, b"reddedildi"), None]
        MailSender(cfg)._login(smtp)
        assert smtp.login.call_count == 2
        # İlk deneme şifre+kod, ikinci deneme yalnız şifre
        assert smtp.login.call_args_list[0][0][1].startswith("secret")
        assert smtp.login.call_args_list[1][0][1] == "secret"

    def test_otp_only_does_not_fall_back(self, server_cfg):
        cfg = {**server_cfg, "auth_method": "otp_only", "totp_secret": VALID_SECRET}
        smtp = MagicMock()
        MailSender(cfg)._login(smtp)
        assert smtp.login.call_count == 1
        assert smtp.login.call_args[0][1] != "secret"   # yalnızca kod

    def test_invalid_totp_secret_uses_password_only(self, server_cfg):
        cfg = {**server_cfg, "auth_method": "totp_password", "totp_secret": "GECERSIZ!!!"}
        smtp = MagicMock()
        MailSender(cfg)._login(smtp)
        smtp.login.assert_called_once_with("user@test.local", "secret")

    def test_interactive_challenge_used_when_no_secret(self, server_cfg, monkeypatch):
        monkeypatch.setenv("MFA_INTERACTIVE", "1")
        cfg = {**server_cfg, "auth_method": "totp_password", "totp_secret": "", "label": "EMS"}
        smtp = MagicMock()
        with patch("sender.mfa_manager.mfa_challenge", return_value="123456") as ch:
            MailSender(cfg)._login(smtp)
        ch.assert_called_once()
        assert smtp.login.call_args[0][1] == "secret123456"

    def test_cancelled_challenge_falls_back_to_password(self, server_cfg, monkeypatch):
        monkeypatch.setenv("MFA_INTERACTIVE", "1")
        cfg = {**server_cfg, "auth_method": "totp_password", "totp_secret": ""}
        smtp = MagicMock()
        with patch("sender.mfa_manager.mfa_challenge", return_value=None):
            MailSender(cfg)._login(smtp)
        smtp.login.assert_called_once_with("user@test.local", "secret")

    def test_connect_starts_tls_when_configured(self, server_cfg):
        cfg = {**server_cfg, "smtp_use_tls": True}
        smtp = MagicMock()
        with patch("smtplib.SMTP", return_value=smtp):
            MailSender(cfg)._connect()
        smtp.starttls.assert_called_once()
        assert smtp.ehlo.call_count == 2

    def test_connect_skips_tls_when_disabled(self, server_cfg):
        smtp = MagicMock()
        with patch("smtplib.SMTP", return_value=smtp):
            MailSender({**server_cfg, "smtp_use_tls": False})._connect()
        smtp.starttls.assert_not_called()


# ═══════════════════════════════════════════════════════════════════
#  IMAP giriş / bağlantı yolları
# ═══════════════════════════════════════════════════════════════════

class TestReceiverLogin:

    def test_password_totp_rejected_falls_back_to_password(self, server_cfg):
        cfg = {**server_cfg, "auth_method": "totp_password", "totp_secret": VALID_SECRET}
        imap = MagicMock()
        imap.login.side_effect = [imaplib.IMAP4.error("reddedildi"), None]
        MailReceiver(cfg)._login(imap)
        assert imap.login.call_count == 2
        assert imap.login.call_args_list[1][0][1] == "secret"

    def test_otp_only_sends_code_alone(self, server_cfg):
        cfg = {**server_cfg, "auth_method": "otp_only", "totp_secret": VALID_SECRET}
        imap = MagicMock()
        MailReceiver(cfg)._login(imap)
        imap.login.assert_called_once()
        assert imap.login.call_args[0][1] != "secret"

    def test_interactive_challenge_used_when_no_secret(self, server_cfg, monkeypatch):
        monkeypatch.setenv("MFA_INTERACTIVE", "1")
        cfg = {**server_cfg, "auth_method": "totp_password", "totp_secret": "", "label": "EMS"}
        imap = MagicMock()
        with patch("receiver.mfa_manager.mfa_challenge", return_value="654321"):
            MailReceiver(cfg)._login(imap)
        assert imap.login.call_args[0][1] == "secret654321"

    def test_non_ssl_uses_plain_imap4(self, server_cfg):
        cfg = {**server_cfg, "imap_use_ssl": False}
        imap = MagicMock()
        imap.select.return_value = ("OK", [b"1"])
        with patch("imaplib.IMAP4", return_value=imap) as plain, \
             patch("imaplib.IMAP4_SSL") as ssl_cls:
            MailReceiver(cfg)._connect()
        plain.assert_called_once_with("imap.test.local", 993, timeout=30)
        imap.starttls.assert_not_called()
        ssl_cls.assert_not_called()
        imap.select.assert_called_once_with("INBOX")

    def test_ssl_connection_uses_default_context(self, server_cfg):
        imap = MagicMock()
        imap.select.return_value = ("OK", [b"1"])
        with patch("imaplib.IMAP4_SSL", return_value=imap) as cls:
            MailReceiver(server_cfg)._connect()
        assert cls.call_args.kwargs["ssl_context"] is not None


# ═══════════════════════════════════════════════════════════════════
#  IMAP polling davranışı
# ═══════════════════════════════════════════════════════════════════

class TestWaitForMessage:

    def test_imap_error_retries_then_gives_up(self, server_cfg):
        with patch("imaplib.IMAP4_SSL", side_effect=OSError("bağlantı reddedildi")), \
             patch("receiver.time.sleep"):
            result = MailReceiver(server_cfg).wait_for_message(
                "<x@t>", "[TEST]", wait_seconds=0, max_retries=3, retry_interval=0)
        assert result is None

    def test_recovers_after_transient_error(self, server_cfg, mock_imap_with_message):
        inst, msg_id = mock_imap_with_message
        calls = {"n": 0}
        real_search = inst.search

        def flaky_search(*a, **k):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("geçici hata")
            return real_search(*a, **k)

        inst.search = flaky_search
        with patch("receiver.time.sleep"):
            result = MailReceiver(server_cfg).wait_for_message(
                msg_id, "[TEST]", wait_seconds=0, max_retries=3, retry_interval=0)
        assert result is not None
        assert result["headers"]["message_id"] == msg_id

    def test_non_matching_message_id_ignored(self, server_cfg, mock_imap_with_message):
        with patch("receiver.time.sleep"):
            result = MailReceiver(server_cfg).wait_for_message(
                "<baska@t>", "[TEST]", wait_seconds=0, max_retries=1, retry_interval=0)
        assert result is None

    def test_logs_out_after_finding_message(self, server_cfg, mock_imap_with_message):
        inst, msg_id = mock_imap_with_message
        with patch("receiver.time.sleep"):
            MailReceiver(server_cfg).wait_for_message(
                msg_id, "[TEST]", wait_seconds=0, max_retries=1, retry_interval=0)
        inst.logout.assert_called()

    def test_initial_wait_is_honored(self, server_cfg, mock_imap_empty):
        with patch("receiver.time.sleep") as slp:
            MailReceiver(server_cfg).wait_for_message(
                "<x@t>", "[TEST]", wait_seconds=9, max_retries=1, retry_interval=0)
        assert slp.call_args_list[0][0][0] == 9


# ═══════════════════════════════════════════════════════════════════
#  MIME part çözümleme dayanıklılığı
# ═══════════════════════════════════════════════════════════════════

class TestFoldedHeaders:
    """Regresyon: uzun header'lar RFC 5322 gereği CRLF + boşlukla katlanır.

    CI'da ortaya çıktı — GitHub runner'ının host adı çok uzun olduğu için
    make_msgid() 78 okteti aşan bir Message-ID üretiyor ve header katlanıyor.
    Ham değer saklanınca eşleştirme ve analiz promptu bozuluyordu.
    """

    LONG_DOMAIN = "runnervmvrwv9.vvnjnjz3o3bepc22aedognmqhd.ex.internal.cloudapp.net"

    LONG_ID = ("<178550483610.2324.16917307092475188587@"
               "runnervmvrwv9.vvnjnjz3o3bepc22aedognmqhd.ex.internal.cloudapp.net>")

    def _raw_folded(self, msg_id=None, extra=b"") -> bytes:
        """Message-ID'si açıkça katlanmış ham mesaj.

        Katlamayı e-posta kütüphanesine bıraktığımızda sonuç Python sürümüne
        ve id uzunluğuna göre değişiyor (CI'da 3.11 katladı, 3.12 katlamadı).
        Katlanmış yolu güvenilir biçimde sınamak için header'ı baytlardan
        kendimiz kuruyoruz — sunucudan böyle gelmesi tamamen olağandır.
        """
        return (b"Subject: [TEST] Konu\r\n"
                b"From: gonderen@test.local\r\n"
                b"Message-ID:\r\n " + (msg_id or self.LONG_ID).encode() + b"\r\n"
                + extra + b"\r\ngovde\r\n")

    def _folded_message(self, msg_id):
        msg = MIMEText("gövde", "plain", "utf-8")
        msg["Message-ID"] = msg_id
        msg["Subject"] = "[TEST] Konu"
        return email.message_from_bytes(msg.as_bytes())

    @pytest.mark.parametrize("value,expected", [
        ("\n <a@b>", "<a@b>"),
        ("<a@b>", "<a@b>"),
        ("\r\n\t<a@b>", "<a@b>"),
        ("<a@b>\r\n <c@d>", "<a@b> <c@d>"),          # References zinciri
        ("  boşluklu  değer  ", "boşluklu değer"),
        ("", ""),
    ])
    def test_unfold(self, value, expected):
        assert MailReceiver._unfold(value) == expected

    def test_raw_folded_header_is_unfolded(self, server_cfg):
        """Header baytlarda katlanmış geliyor; çıkarılan değer temiz olmalı.

        Kütüphanenin katlanmış değeri NASIL temsil ettiği sınanmaz — bu
        davranış CPython yama sürümleri arasında bile değişiyor (3.12.3
        katlamayı koruyor, daha yeni 3.12 yamaları okurken açıyor). Sınanan
        şey yalnızca _extract_details'in çıktısıdır; hangi temsille gelirse
        gelsin sonuç aynı olmalı.
        """
        parsed = email.message_from_bytes(self._raw_folded())
        details = MailReceiver(server_cfg)._extract_details(parsed, b"raw", "1")
        assert details["headers"]["message_id"] == self.LONG_ID

    @pytest.mark.parametrize("representation", [
        "\r\n {id}",     # CRLF + boşluk ile katlanmış (3.11, eski 3.12)
        "\n {id}",       # LF + boşluk
        "\r\n\t{id}",    # tab ile girintili devam satırı
        "{id}",          # parser açmış (yeni 3.12 yamaları)
        " {id}",         # yalnızca baştaki boşluk
    ])
    def test_result_independent_of_parser_representation(self, server_cfg,
                                                         representation):
        """Katlanmış header'ın parser tarafından nasıl temsil edildiği CPython
        yama sürümleri arasında bile değişiyor. Çıkarılan değer bu temsilden
        BAĞIMSIZ olmalı — testin sınadığı şey budur."""
        msg = email.message.Message()
        msg["Message-ID"] = representation.format(id=self.LONG_ID)
        details = MailReceiver(server_cfg)._extract_details(msg, b"raw", "1")
        assert details["headers"]["message_id"] == self.LONG_ID

    def test_no_header_value_contains_newline(self, server_cfg):
        raw = self._raw_folded(extra=b"References:\r\n <a@b>\r\n <c@d>\r\n")
        parsed = email.message_from_bytes(raw)
        details = MailReceiver(server_cfg)._extract_details(parsed, raw, "1")
        for name, value in details["headers"].items():
            assert "\n" not in value, f"{name} katlanmış kalmış: {value!r}"

    def test_folded_references_chain_unfolded(self, server_cfg):
        """References uzun thread'lerde ORTADAN katlanır — strip() yetmez."""
        raw = self._raw_folded(extra=b"References: <a@b>\r\n <c@d>\r\n <e@f>\r\n")
        parsed = email.message_from_bytes(raw)
        details = MailReceiver(server_cfg)._extract_details(parsed, raw, "1")
        assert details["headers"]["references"] == "<a@b> <c@d> <e@f>"

    def test_roundtrip_message_id_survives_whatever_lib_does(self, server_cfg):
        """Kütüphane katlasa da katlamasa da sonuç aynı olmalı — bu davranış
        Python sürümüne göre değişiyor, bu yüzden sonuç üzerinden sınanır."""
        msg_id = make_msgid(domain=self.LONG_DOMAIN)
        parsed = self._folded_message(msg_id)
        details = MailReceiver(server_cfg)._extract_details(parsed, b"raw", "1")
        assert details["headers"]["message_id"] == msg_id

    def test_wait_for_message_matches_folded_id(self, server_cfg):
        """Asıl etki: katlanmış id eşleşmezse mesaj 'bulunamadı' sayılırdı."""
        raw = self._raw_folded()
        inst = MagicMock()
        inst.select.return_value = ("OK", [b"1"])
        inst.search.return_value = ("OK", [b"1"])
        inst.fetch.return_value = ("OK", [(b"1 (RFC822 {500})", raw)])
        with patch("imaplib.IMAP4_SSL", return_value=inst), \
             patch("receiver.time.sleep"):
            result = MailReceiver(server_cfg).wait_for_message(
                self.LONG_ID, "[TEST]", wait_seconds=0, max_retries=1, retry_interval=0)
        assert result is not None, "Katlanmış Message-ID eşleşmedi"
        assert result["headers"]["message_id"] == self.LONG_ID

    def test_expected_id_may_also_be_folded(self, server_cfg):
        """Beklenen id de katlanmış gelebilir (config/log üzerinden taşınırsa)."""
        raw = self._raw_folded()
        inst = MagicMock()
        inst.select.return_value = ("OK", [b"1"])
        inst.search.return_value = ("OK", [b"1"])
        inst.fetch.return_value = ("OK", [(b"1 (RFC822 {500})", raw)])
        with patch("imaplib.IMAP4_SSL", return_value=inst), \
             patch("receiver.time.sleep"):
            result = MailReceiver(server_cfg).wait_for_message(
                "\n " + self.LONG_ID, "[TEST]", wait_seconds=0,
                max_retries=1, retry_interval=0)
        assert result is not None


class TestWalkPartsRobustness:

    def test_undecodable_payload_falls_back_to_raw(self, server_cfg):
        """email paketi parçayı çözemezse çökmez; metin elle çözülüp gösterilir
        (eskiden önizleme boş kalıyor, içerik kaybolmuş gibi görünüyordu)."""
        msg = MIMEText("gövde", "plain", "utf-8")
        result = {"parts": [], "attachments": [], "inline_images": []}
        with patch.object(type(msg), "get_payload", side_effect=LookupError("bilinmeyen charset")):
            MailReceiver(server_cfg)._walk_parts(msg, result)
        assert result["parts"][0]["text_preview"] == "gövde"

    def test_wrong_charset_replaced_not_raised(self, server_cfg):
        msg = MIMEText("ğüşıöç", "plain", "utf-8")
        msg.set_param("charset", "ascii")
        result = {"parts": [], "attachments": [], "inline_images": []}
        MailReceiver(server_cfg)._walk_parts(msg, result)
        assert result["parts"]          # hata atmadan bir part üretmeli

    def test_text_preview_truncated_to_500(self, server_cfg):
        msg = MIMEText("x" * 2000, "plain", "utf-8")
        result = {"parts": [], "attachments": [], "inline_images": []}
        MailReceiver(server_cfg)._walk_parts(msg, result)
        assert len(result["parts"][0]["text_preview"]) == 500

    def test_attachment_without_filename(self, server_cfg):
        msg = MIMEMultipart()
        part = MIMEText("veri", "plain", "utf-8")
        part.add_header("Content-Disposition", "attachment")
        msg.attach(part)
        result = {"parts": [], "attachments": [], "inline_images": []}
        MailReceiver(server_cfg)._walk_parts(msg, result)
        assert result["attachments"][0]["filename"] == ""


# ═══════════════════════════════════════════════════════════════════
#  S/MIME imzalama
# ═══════════════════════════════════════════════════════════════════

def _openssl_available() -> bool:
    try:
        return subprocess.run(["openssl", "version"], capture_output=True).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@pytest.fixture
def fake_pyopenssl(monkeypatch):
    """pyOpenSSL opsiyonel bağımlılık — kurulu değilse imzalama dalı hiç
    çalışmaz. Testte içe aktarmayı taklit ederek dalı ölçülebilir kılıyoruz."""
    if "OpenSSL" not in sys.modules:
        mod = types.ModuleType("OpenSSL")
        mod.crypto = types.SimpleNamespace()
        monkeypatch.setitem(sys.modules, "OpenSSL", mod)
    return True


@pytest.fixture
def self_signed_cert(tmp_path):
    cert = tmp_path / "cert.pem"
    key = tmp_path / "key.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
         "-keyout", str(key), "-out", str(cert), "-days", "1",
         "-subj", "/CN=mail-otomasyon-test"],
        capture_output=True, check=True,
    )
    return cert, key


class TestSmimeSigning:

    def test_skipped_when_openssl_cli_missing(self, server_cfg, monkeypatch):
        monkeypatch.setattr("sender.shutil.which", lambda name: None)
        result = MailSender(server_cfg).send_smime_signed(
            "to@t.com", "Konu", "Gövde", "/yok/c.pem", "/yok/k.pem")
        assert result["skipped"] is True
        assert "openssl" in result["skip_reason"]

    def test_pyopenssl_not_required(self, server_cfg, monkeypatch):
        # Eskiden pyOpenSSL yalnızca kapı olarak import ediliyordu (imzalama
        # openssl CLI ile); kurulu değilse geçerli sertifikayla bile atlanıyordu.
        monkeypatch.setitem(sys.modules, "OpenSSL", None)
        monkeypatch.setattr("sender.shutil.which", lambda name: "/usr/bin/openssl")
        with patch("subprocess.run", return_value=MagicMock(returncode=1, stderr="bad key")):
            result = MailSender(server_cfg).send_smime_signed(
                "to@t.com", "Konu", "Gövde", "/yok/c.pem", "/yok/k.pem")
        assert not result.get("skipped")
        assert result["error"] == "bad key"

    @pytest.mark.skipif(not _openssl_available(), reason="openssl CLI yok")
    def test_bad_cert_returns_error_not_raises(self, server_cfg, tmp_path, fake_pyopenssl):
        bad = tmp_path / "bozuk.pem"
        bad.write_text("BU BIR SERTIFIKA DEGIL")
        result = MailSender(server_cfg).send_smime_signed(
            "to@t.com", "Konu", "Gövde", str(bad), str(bad))
        assert "error" in result
        assert result["scenario"] == "smime"

    @pytest.mark.skipif(not _openssl_available(), reason="openssl CLI yok")
    def test_signed_message_sent_with_envelope_headers(self, server_cfg, mock_smtp,
                                                       self_signed_cert, fake_pyopenssl):
        cert, key = self_signed_cert
        sender = MailSender(server_cfg)
        result = sender.send_smime_signed(
            "to@t.com", "İmzalı Konu", "Gövde ğüşıöç", str(cert), str(key))

        assert result["signed"] is True
        assert result["msg_id"]
        raw = mock_smtp.sendmail.call_args[0][2]
        # Zarf header'ları imzalı gövdeye eklenmiş olmalı — yoksa alıcı eşleştiremez
        assert b"To: to@t.com" in raw
        assert result["msg_id"].encode() in raw
        assert b"pkcs7-signature" in raw.lower() or b"signed-data" in raw.lower()

    @pytest.mark.skipif(not _openssl_available(), reason="openssl CLI yok")
    def test_temp_files_cleaned_up(self, server_cfg, mock_smtp, self_signed_cert,
                                   fake_pyopenssl, tmp_path, monkeypatch):
        monkeypatch.setenv("TMPDIR", str(tmp_path))
        cert, key = self_signed_cert
        before = set(tmp_path.iterdir())
        MailSender(server_cfg).send_smime_signed(
            "to@t.com", "Konu", "Gövde", str(cert), str(key))
        leftovers = set(tmp_path.iterdir()) - before
        assert not [p for p in leftovers if p.suffix in (".eml", ".signed")]
