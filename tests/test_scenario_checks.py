"""
test_scenario_checks.py — Temel 11 senaryonun yapay zekâsız kararı.

Mesajlar gerçek SMTP/IMAP ile yerel deneme sunucusundan geçer; sunucu mesajı
bozduğunda senaryo FAIL olmalı, zararsız değişiklikte PASS kalmalıdır.
"""
import shutil
import subprocess
import sys
from email import message_from_bytes, policy
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

import main as main_mod  # noqa: E402
import mail_compare  # noqa: E402
from analyzer import MailAnalyzer, NullAnalyzer  # noqa: E402
from csv_parser import TestCombination as Combination  # noqa: E402
from receiver import MailReceiver  # noqa: E402
from sandbox_server import Sandbox  # noqa: E402
from sender import MailSender  # noqa: E402

BASIC = ("plain_text", "attachment", "multi_attachment", "inline_image", "smime", "reply_chain",
         "forward", "html_table", "complex_html", "i18n", "calendar_invite")
needs_openssl = pytest.mark.skipif(not shutil.which("openssl"), reason="openssl yok")


class Lab:
    """Deneme sunucusu + gerçek gönderici ve alıcı."""

    def __init__(self, sandbox, folder: Path):
        self.sandbox, config = sandbox, sandbox.config(wait_seconds=1)
        self.sender, self.receiver = MailSender(config["gmail"]), MailReceiver(config["ems"])
        self.test_config = {**config["test"], "smime_cert_path": str(folder / "c.pem"),
                            "smime_key_path": str(folder / "k.pem")}

    def run(self, scenario: str, *faults: str, analyzer=None) -> dict:
        for fault in faults:
            self.sandbox.faults.set(fault, True)
        try:
            combo = Combination("Deneme", "ems", "IMAP", "gmail", "SMTP")
            result = main_mod.run_scenario(scenario, combo, 0, self.sender, self.receiver,
                                           analyzer or NullAnalyzer(), self.test_config)
            return result["analysis"]
        finally:
            for fault in faults:
                self.sandbox.faults.set(fault, False)


@pytest.fixture(scope="module")
def lab(tmp_path_factory):
    folder = tmp_path_factory.mktemp("senaryo")
    if shutil.which("openssl"):
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj",
                        "/CN=deneme", "-keyout", str(folder / "k.pem"), "-out", str(folder / "c.pem")],
                       check=True, capture_output=True)
    patch = pytest.MonkeyPatch()
    patch.chdir(folder)
    main_mod.prepare_test_files()
    with Sandbox() as sandbox:
        yield Lab(sandbox, folder)
    patch.undo()


def failed(analysis: dict) -> list:
    return [c["name"].split("] ")[1] for c in analysis["checks"] if not c["passed"]]


def _scenarios(*names):
    return [pytest.param(n, marks=needs_openssl) if n == "smime" else n for n in names]


class TestBasicScenarios:

    @pytest.mark.parametrize("scenario", _scenarios(*BASIC))
    def test_intact_message_passes_with_content_checked(self, lab, scenario):
        analysis = lab.run(scenario)
        assert analysis["passed"] is True and analysis["confidence"] == "HIGH", analysis["issues"]
        assert analysis["verdict_source"] == "deterministic"
        names = {c["name"] for c in analysis["checks"]}
        assert {"[Kesin] Konu", "[Kesin] Gönderen", "[Kesin] Gövde metni"} <= names

    @pytest.mark.parametrize("scenario", _scenarios(*BASIC))
    def test_damaged_text_fails(self, lab, scenario):
        assert lab.run(scenario, "mojibake")["passed"] is False

    @pytest.mark.parametrize("scenario", _scenarios(*BASIC))
    def test_harmless_changes_pass(self, lab, scenario):
        analysis = lab.run(scenario, "add_trace", *(["reencode"] if scenario != "smime" else []))
        assert analysis["passed"] is True, analysis["issues"]

    @pytest.mark.parametrize("scenario, fault, area", [
        *[pytest.param(s, "strip_attachment", "Ekler", marks=needs_openssl if s == "smime" else ())
          for s in ("attachment", "multi_attachment", "calendar_invite", "smime")],
        ("forward", "strip_attachment", "İletilen mesajın başlıkları"),
        ("attachment", "corrupt_attachment", "Ekler"),
        ("calendar_invite", "corrupt_attachment", "Ekler"),
        ("inline_image", "drop_inline", "Gömülü resimler"),
        ("inline_image", "drop_html", "HTML gövde"),
        ("html_table", "drop_html", "HTML gövde"),
        ("complex_html", "truncate", "HTML gövde"),
        ("calendar_invite", "truncate", "Takvim verisi"),
        ("reply_chain", "truncate", "Gövde metni"),
        ("i18n", "double_subject", "Konu"),
        ("forward", "mojibake", "Gövde metni"),
    ])
    def test_damage_is_named(self, lab, scenario, fault, area):
        analysis = lab.run(scenario, fault)
        assert analysis["passed"] is False
        assert area in failed(analysis)

    def test_legal_notice_is_only_a_note(self, lab):
        analysis = lab.run("plain_text", "footer")
        assert analysis["passed"] is True
        note = next(c for c in analysis["checks"] if c.get("diff"))
        assert note["name"] == "[Bilgi] Gövde metni" and "ek içerik eklemiş" in note["detail"]

    @needs_openssl
    def test_legal_notice_breaks_a_signature(self, lab):
        analysis = lab.run("smime", "footer")
        assert analysis["passed"] is False and "İmzalı bölüm" in failed(analysis)

    def test_ai_only_comments(self, lab, monkeypatch):
        """Yapay zekâ sağlam mesajı bozuk, bozuk mesajı sağlam gösteremez."""
        analyzer = MailAnalyzer(api_key="k", provider="gemini")
        prompts = []

        def answer(verdict):
            monkeypatch.setattr(analyzer, "_call_gemini", lambda prompt: prompts.append(prompt) or
                                '{"passed": %s, "confidence": "HIGH", "checks": [], "summary": "s"}' % verdict)
        answer("false")
        intact = lab.run("plain_text", analyzer=analyzer)
        assert intact["passed"] is True and intact["confidence"] == "MEDIUM"
        answer("true")
        assert lab.run("plain_text", "mojibake", analyzer=analyzer)["passed"] is False
        assert "Onlarla çelişme" in prompts[0] and "[Kesin] Gövde metni" in prompts[0]


@needs_openssl
class TestSignedMessage:

    def test_signature_is_valid_and_text_is_readable(self, lab, tmp_path):
        """'openssl -text' MIME başlıklarını metne gömüyordu: açan kişi base64 yığını görüyordu."""
        lab.run("smime")
        path = tmp_path / "imzali.eml"
        path.write_bytes(lab.sender.last_raw)
        done = subprocess.run(["openssl", "smime", "-verify", "-noverify", "-in", str(path)], capture_output=True)
        assert done.returncode == 0, done.stderr
        body = message_from_bytes(lab.sender.last_raw, policy=policy.default).get_body(("plain",)).get_content()
        assert "ğüş" in body and "Content-Type" not in body


class TestMissingAttachment:

    def test_message_without_its_attachment_is_not_sent(self, lab, monkeypatch, tmp_path):
        """Eksiz giden mesaj sapasağlam ulaşır; ek senaryosu haksız yere PASS olurdu."""
        monkeypatch.chdir(tmp_path)
        before = lab.sender.last_raw
        analysis = lab.run("attachment")
        assert analysis["passed"] is False and "Ek dosyası bulunamadı" in analysis["summary"]
        assert lab.sender.last_raw is before


class TestSampleFiles:

    def test_image_is_visible_and_pdf_table_is_right(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        main_mod.prepare_test_files()
        png = Path("test_files/test_image.png").read_bytes()
        assert int.from_bytes(png[16:20], "big") >= 100 and int.from_bytes(png[20:24], "big") >= 50
        import zlib
        assert zlib.decompress(png[png.index(b"IDAT") + 4:png.index(b"IEND") - 8])
        pdf = Path("test_files/test_document.pdf").read_bytes()
        start = int(pdf.rsplit(b"startxref", 1)[1].split()[0])
        rows = pdf[start:].splitlines()[3:8]
        assert pdf[start:].startswith(b"xref")
        assert all(pdf[int(row[:10]):].startswith(b"%d 0 obj" % number) for number, row in enumerate(rows, 1))

    def test_broken_samples_of_older_versions_are_replaced(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        Path("test_files").mkdir()
        old = Path("test_files/test_image.png")
        old.write_bytes(bytes.fromhex(
            "89504e470d0a1a0a0000000d49484452000000010000000108020000009077"
            "53de0000000c4944415408d763f8cfc00000000200" "01e221bc330000000049454e44ae426082"))
        main_mod.prepare_test_files()
        assert old.stat().st_size > 69


class TestExchange:
    """Exchange iletiyi okunurken yeniden üretir: biçim farkı hata değil, içerik kaybı hatadır."""

    HTML = "<html><body><p>Sayın yetkili, <b>ğüşıöç</b></p><a href=\"https://a.test\">aç</a></body></html>"

    def _mail(self, plain: str, html: str, extra: str = "") -> bytes:
        text = (f"From: a@x.test\r\nTo: b@x.test\r\nSubject: Konu\r\n{extra}MIME-Version: 1.0\r\n"
                "Content-Type: multipart/alternative; boundary=b\r\n\r\n"
                f"--b\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Transfer-Encoding: 8bit\r\n\r\n{plain}\r\n"
                f"--b\r\nContent-Type: text/html; charset=utf-8\r\nContent-Transfer-Encoding: 8bit\r\n\r\n{html}\r\n"
                "--b--\r\n")
        return text.encode("utf-8")

    def _hard(self, received: bytes) -> list:
        checks = mail_compare.compare(self._mail("Düz metin karşılığı", self.HTML), received)
        return [c["name"] for c in checks if c["name"].startswith(mail_compare.HARD) and not c["passed"]]

    def test_rewritten_markup_is_a_note(self):
        html = self.HTML.replace("<html>", '<html><head><meta charset="utf-8"></head>').replace("ğ", "&#287;")
        header = "X-MS-Exchange-Organization-SCL: 1\r\n"
        assert self._hard(self._mail("Sayın yetkili, ğüşıöç\r\naç<https://a.test>", html, header)) == []
        # Aynı değişiklik Exchange'ten geçmeyen mesajda hatadır.
        assert self._hard(self._mail("Sayın yetkili, ğüşıöç\r\naç<https://a.test>", html)) == [
            "[Kesin] Gövde metni", "[Kesin] HTML gövde"]

    def test_lost_text_is_still_an_error(self):
        html = self.HTML.replace("ğüşıöç", "???")
        assert self._hard(self._mail("Sayın yetkili", html, "X-MS-Exchange-Organization-SCL: 1\r\n")) == [
            "[Kesin] HTML gövde"]


class TestDisplayNames:

    def _checks(self, sent: str, got: str) -> dict:
        raw = "From: {}\r\nTo: b@x.test\r\nSubject: K\r\n\r\nMetin\r\n"
        checks = mail_compare.compare(raw.format(sent).encode(), raw.format(got).encode())
        return next(c for c in checks if c["name"].endswith("Gönderen"))

    def test_name_added_by_the_server_is_a_note(self):
        check = self._checks("a@x.test", "Ayşe <a@x.test>")
        assert check["name"].startswith(mail_compare.INFO) and check["diff"]

    @pytest.mark.parametrize("got", ["Fatma <a@x.test>", "a@x.test", "Ayşe <c@x.test>"])
    def test_changed_name_or_address_is_an_error(self, got):
        assert self._checks("Ayşe <a@x.test>", got)["passed"] is False
