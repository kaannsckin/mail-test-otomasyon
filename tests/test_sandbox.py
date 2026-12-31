"""
test_sandbox.py — Hesapsız deneme ortamı: sunucu, hata düğmeleri, öz sınama, uçlar.
"""
from __future__ import annotations

import imaplib
import json
import poplib
import smtplib
import socket
import subprocess
import sys
import time
from email.message import EmailMessage
from pathlib import Path

import pytest

import app as app_mod
import mime_safe
import sandbox_selftest
import sandbox_server
import verifier
from imap_folders import utf7_encode
from mail_transport import imap_connect, imap_login, smtp_connect, smtp_login
from receiver import MailReceiver, Pop3Receiver
from sandbox_faults import FAULTS, FaultSet, catalog, parse_fault_arg
from sandbox_server import JUNK, PASSWORD, Sandbox, parse_ports, sandbox_config
from sender import MailSender, error_text
from tests.test_malformed import SAMPLES

ROOT = Path(__file__).parent.parent
EMS, GMAIL, IKINCI = "ems@deneme.test", "gmail@deneme.test", "ikinci@deneme.test"


def _message(subject="Şubat – konu", to=EMS, body="Merhaba ğüşıöç\r\n") -> bytes:
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = GMAIL, to, subject
    msg["Message-ID"] = "<ornek-1@deneme.test>"
    msg["Reply-To"] = IKINCI
    msg.set_content(body, cte="base64")
    msg.add_alternative("<p>Merhaba <img src='cid:logo'></p>", subtype="html")
    msg.get_payload()[1].add_related(b"\x89PNG-resim" * 9, "image", "png", cid="<logo>")
    msg.add_attachment(b"%PDF-1.4 icerik" * 50, maintype="application", subtype="pdf",
                       filename="Toplantı Notları.pdf")
    return msg.as_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")


@pytest.fixture
def sandbox():
    with Sandbox() as box:
        yield box


def _send(sandbox, raw: bytes, recipients=(EMS,), user=GMAIL) -> dict:
    return MailSender(sandbox.config()["gmail"]).send_raw(raw, list(recipients), mail_from=user)


def _imap(sandbox, user=EMS) -> imaplib.IMAP4:
    imap = imaplib.IMAP4("127.0.0.1", sandbox.ports["imap"])
    imap.login(user, PASSWORD)
    return imap


def _pop(sandbox, user=EMS) -> poplib.POP3:
    pop = poplib.POP3("127.0.0.1", sandbox.ports["pop3"])
    pop.user(user)
    pop.pass_(PASSWORD)
    return pop


# ═══════════════════════════════════════════════════════════════════
#  Sunucu
# ═══════════════════════════════════════════════════════════════════
class TestServers:

    @pytest.mark.parametrize("name", sorted(SAMPLES))
    def test_malformed_bytes_arrive_unchanged_on_both_protocols(self, sandbox, name):
        raw = SAMPLES[name]
        assert _send(sandbox, raw)["accepted"]
        imap = _imap(sandbox)
        imap.select("INBOX")
        got = imap.fetch("1", "(BODY.PEEK[])")[1][0][1]
        assert got.endswith(raw if raw.endswith(b"\r\n") else raw + b"\r\n") or got.endswith(raw)
        imap.fetch("1", "(ENVELOPE BODYSTRUCTURE FLAGS INTERNALDATE RFC822.SIZE)")   # düşmemeli
        imap.logout()
        pop = _pop(sandbox)
        assert pop.stat() == (1, len(got))

    def test_wrong_password_and_unknown_recipient(self, sandbox):
        cfg = {**sandbox.config()["gmail"], "password": "yanlış"}
        with pytest.raises(smtplib.SMTPAuthenticationError):
            MailSender(cfg).send_raw(b"x", [EMS])
        out = _send(sandbox, _message(), ["yok@deneme.test"])
        assert (out["accepted"], out["code"]) == (False, 550)
        with pytest.raises(imaplib.IMAP4.error):
            MailReceiver({**cfg, "password": "yanlış"})._connect()

    @pytest.mark.parametrize("capabilities", [None, ("IMAP4REV1",)])
    def test_turkish_letters_in_password(self, sandbox, monkeypatch, capabilities):
        """smtplib ve imaplib ASCII dışı şifrede exception atar; giriş hiç denenmezdi."""
        monkeypatch.setattr(sandbox_server, "PASSWORD", "Şifre-ığ1")
        cfg = sandbox.config()["ems"]
        assert cfg["password"] == "Şifre-ığ1"
        assert MailSender(cfg).send_raw(_message(), [EMS])["accepted"]
        smtp = smtp_connect(cfg)
        smtp_login(smtp, cfg["username"], cfg["password"], cfg, mechanism="LOGIN")
        smtp.quit()
        imap = imap_connect(cfg)
        if capabilities:
            imap.capabilities = capabilities             # AUTH=PLAIN sunmayan sunucu
        imap_login(imap, cfg["username"], cfg["password"])
        assert imap.select("INBOX")[1] == [b"1"]
        imap.logout()
        assert Pop3Receiver(cfg).wait_for_message(
            expected_msg_id="<ornek-1@deneme.test>", subject_prefix="", wait_seconds=0,
            max_retries=1, retry_interval=0)

    def test_partial_recipient_refusal_still_delivers(self, sandbox):
        out = _send(sandbox, _message(), [EMS, "yok@deneme.test", IKINCI])
        assert out["accepted"] and list(out["refused"]) == ["yok@deneme.test"]
        assert len(sandbox.messages(EMS)) == len(sandbox.messages(IKINCI)) == 1

    def test_imap_folder_operations_persist(self, sandbox):
        for n in range(3):
            _send(sandbox, _message(f"İleti {n} ğüş"))
        imap = _imap(sandbox)
        folder = utf7_encode("Proje Çalışması")
        assert imap.create(f'"{folder}"')[0] == "OK"
        imap.select("INBOX")
        assert imap.search("UTF-8", "SUBJECT", '"İleti 1"'.encode())[1] == [b"2"]
        imap.store("2", "+FLAGS", r"(\Flagged)")
        assert imap.uid("MOVE", "2", f'"{folder}"')[0] == "OK"
        imap.logout()

        imap = _imap(sandbox)                          # yeni oturum: durum kalıcı
        assert imap.select("INBOX")[1] == [b"2"]
        assert imap.select(f'"{folder}"')[1] == [b"1"]
        assert b"Flagged" in imap.fetch("1", "(FLAGS)")[1][0]
        imap.store("1", "+FLAGS", r"(\Deleted)")
        imap.expunge()
        assert imap.select(f'"{folder}"')[1] == [b"0"]
        imap.logout()

    def test_uid_never_reused_after_delete(self, sandbox):
        _send(sandbox, _message())
        imap = _imap(sandbox)
        imap.select("INBOX")
        imap.store("1", "+FLAGS", r"(\Deleted)")
        imap.expunge()
        _send(sandbox, _message())
        imap.noop()
        assert imap.uid("SEARCH", "ALL")[1] == [b"2"]
        imap.logout()

    def test_pop3_delete_commits_on_quit_only(self, sandbox):
        _send(sandbox, _message())
        pop = _pop(sandbox)
        pop.dele(1)
        pop.rset()
        pop.quit()
        assert len(sandbox.messages(EMS)) == 1
        pop = _pop(sandbox)
        pop.dele(1)
        pop.quit()
        assert sandbox.messages(EMS) == []

    def test_stop_closes_connections_and_restart_works(self):
        sandbox = Sandbox().start()
        imap = _imap(sandbox)
        ports = sandbox.ports
        sandbox.stop()
        assert not sandbox.running
        with pytest.raises((imaplib.IMAP4.abort, OSError)):
            imap.noop()
        with pytest.raises(OSError):
            socket.create_connection(("127.0.0.1", ports["smtp"]), timeout=1)
        with sandbox:
            assert _send(sandbox, _message())["accepted"]

    def test_busy_port_falls_back(self):
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            port = busy.getsockname()[1]
            with Sandbox({"smtp": port}) as sandbox:
                assert sandbox.ports["smtp"] != port
                assert _send(sandbox, _message())["accepted"]

    def test_only_loopback(self):
        assert Sandbox().host == "127.0.0.1"


# ═══════════════════════════════════════════════════════════════════
#  Hatalar
# ═══════════════════════════════════════════════════════════════════
class TestFaults:

    @pytest.mark.parametrize("key", [k for k, f in FAULTS.items() if f.transform])
    def test_transform_survives_malformed_messages(self, key):
        for raw in [*SAMPLES.values(), b"", b"\r\n", b"yalnizca metin", _message()]:
            assert isinstance(FAULTS[key].transform(raw, {}), bytes)

    @pytest.mark.parametrize("key", ["reencode", "add_trace"])
    def test_harmless_changes_keep_content(self, key):
        raw = _message()
        changed = FAULTS[key].transform(raw, {})
        assert changed != raw
        assert verifier.fingerprint(changed) == verifier.fingerprint(raw)

    def test_harmful_changes_do_what_they_say(self):
        raw = _message()

        def after(key, source=raw):
            return mime_safe.parse(FAULTS[key].transform(source, {}))

        def names(msg):
            return [mime_safe.filename(p) for p in mime_safe.walk(msg) if mime_safe.filename(p)]

        def types(msg):
            return [mime_safe.content_type(p) for p in mime_safe.walk(msg)]

        assert names(after("strip_attachment")) == []
        assert names(after("rename_attachment")) == ["Toplant_ Notlar_.pdf"]
        assert names(after("corrupt_attachment")) == ["Toplantı Notları.pdf"]
        assert verifier.fingerprint(FAULTS["corrupt_attachment"].transform(raw, {})) \
            != verifier.fingerprint(raw)
        assert "image/png" not in types(after("drop_inline"))
        assert "text/html" not in types(after("drop_html"))
        text = [p for p in mime_safe.walk(after("mojibake")) if mime_safe.content_type(p) == "text/plain"]
        assert "Merhaba ÄŸ" in mime_safe.part_text(text[0])
        assert mime_safe.header(after("double_subject"), "Subject").startswith("=?utf-8?")
        assert mime_safe.header(after("drop_headers"), "Reply-To") == ""
        assert mime_safe.header(after("rewrite_id"), "Message-ID") != "<ornek-1@deneme.test>"
        dotted = b"Subject: s\r\n\r\n.bir\r\niki\r\n"
        assert FAULTS["keep_dots"].transform(dotted, {}).endswith(b"\r\n\r\n..bir\r\niki\r\n")
        long = b"Subject: s\r\n\r\n" + b"a" * 2500 + b"\r\n"
        assert max(map(len, FAULTS["break_lines"].transform(long, {}).split(b"\r\n"))) <= 998

    def test_every_nth(self, sandbox):
        sandbox.faults.set("drop", every=3)
        for _ in range(6):
            assert _send(sandbox, _message())["accepted"]
        assert len(sandbox.messages(EMS)) == 4
        assert [e["result"] for e in sandbox.events].count("kayıp") == 2

    def test_junk_duplicate_and_recipient(self, sandbox):
        sandbox.faults.set("junk")
        sandbox.faults.set("duplicate")
        sandbox.faults.set("drop_recipient")
        _send(sandbox, _message(), [EMS, IKINCI])
        assert sandbox.messages(EMS) == [] and len(sandbox.messages(EMS, JUNK)) == 2
        assert sandbox.messages(IKINCI, JUNK) == []
        assert sandbox.events[-1]["faults"] == ["drop_recipient", "junk", "duplicate"]

    def test_delay_is_pending_first(self, sandbox):
        sandbox.faults.set("delay", value=1)
        _send(sandbox, _message())
        box = next(b for b in sandbox.summary()["boxes"] if b["address"] == EMS)
        assert box["waiting"] == 1 and sandbox.messages(EMS) == []
        time.sleep(1.1)
        assert len(sandbox.messages(EMS)) == 1

    def test_connection_limit_replies_421(self, sandbox):
        sandbox.faults.set("conn_limit", value=2)
        sender = MailSender(sandbox.config()["gmail"])
        smtp = sender._connect()
        codes = [sender.send_raw(_message(), [EMS], smtp=smtp)["code"] for _ in range(3)]
        assert codes == [250, 250, 421]

    def test_arguments(self):
        assert parse_fault_arg("delay=30%5") == ("delay", "30", "5")
        assert parse_fault_arg("drop") == ("drop", None, 1)
        for bad in ("yok", "drop=x", "", "drop%"):
            with pytest.raises(ValueError):
                parse_fault_arg(bad)
        faults = FaultSet()
        for bad in ({"value": "abc"}, {"value": 0}, {"every": 0}, {"every": "x"}):
            with pytest.raises(ValueError):
                faults.set("delay", True, **bad)
        assert faults.active() == {}

    def test_catalog_is_complete(self):
        data = catalog()
        groups = {g["key"] for g in data["groups"]}
        assert {f["key"] for f in data["faults"]} == set(FAULTS)
        assert all(f["group"] in groups and f["description"] and f["expected"] for f in data["faults"])


# ═══════════════════════════════════════════════════════════════════
#  Araç açılan hatayı yakalıyor mu?
# ═══════════════════════════════════════════════════════════════════
@pytest.fixture(scope="module")
def workdir(tmp_path_factory):
    return tmp_path_factory.mktemp("deneme")


@pytest.mark.parametrize("case", sandbox_selftest.CASES, ids=lambda c: c[0] or "hatasiz")
def test_tool_catches_fault(case, workdir, monkeypatch):
    monkeypatch.chdir(workdir)
    monkeypatch.setattr("sender.LOGIN_RETRY_DELAY", 0)
    import main
    main.prepare_test_files()
    row = sandbox_selftest.run_case(case)
    assert row["ok"], row


def test_selftest_covers_every_fault():
    # Uzun satırlı mesaj senaryolarda yok; mesaj havuzunda sınanır.
    assert set(FAULTS) - {case[0] for case in sandbox_selftest.CASES} == {"break_lines"}


class TestDeliveryChecks:

    def test_single_copy_adds_nothing(self):
        assert verifier.delivery_checks(1) == [] == verifier.delivery_checks(None)
        assert verifier.delivery_checks(2)[0]["passed"] is False

    def test_unreadable_extra_box_is_not_a_failure(self):
        check = verifier.extra_recipient_check(IKINCI, False, OSError("kapalı"))
        assert check["passed"] and check["name"].startswith(verifier.INFO)
        assert not verifier.extra_recipient_check(IKINCI, False)["passed"]

    def test_server_reply_is_readable(self):
        assert error_text(smtplib.SMTPDataError(554, b"5.7.1 Rejected")) == "554 5.7.1 Rejected"
        assert error_text(smtplib.SMTPRecipientsRefused({"a@b": (550, b"yok")})) == "a@b: 550 yok"
        assert error_text(imaplib.IMAP4.error(b"[AUTH] olmaz")) == "[AUTH] olmaz"
        assert error_text(ValueError("düz")) == "düz"


# ═══════════════════════════════════════════════════════════════════
#  Komut satırı
# ═══════════════════════════════════════════════════════════════════
class TestCommandLine:

    def _run(self, tmp_path, *args):
        return subprocess.run([sys.executable, str(ROOT / "main.py"), *args], cwd=tmp_path,
                              capture_output=True, text=True, encoding="utf-8", timeout=90,
                              env={**__import__("os").environ, "PYTHONUTF8": "1"})

    def test_run_without_config(self, tmp_path):
        out = self._run(tmp_path, "--sandbox", "--fault", "strip_attachment", "--combo", "0",
                        "--scenario", "nested_multipart,enc_base64", "--label", "deneme-1")
        assert out.returncode == 2, out.stdout + out.stderr
        run = next((tmp_path / "reports" / "runs").glob("*/manifest.json"))
        info = json.loads(run.read_text(encoding="utf-8"))
        assert info["labels"] == ["Deneme ortamı", "Hata: Ek silme", "deneme-1"]
        assert info["scope"]["environment"] == "deneme"

    def test_connects_to_a_running_sandbox(self, tmp_path, sandbox):
        ports = ",".join(str(sandbox.ports[k]) for k in ("smtp", "imap", "pop3"))
        out = self._run(tmp_path, f"--sandbox={ports}", "--combo", "0", "--scenario", "enc_base64")
        assert out.returncode == 0, out.stdout + out.stderr
        assert len(sandbox.events) == 1 and sandbox.events[0]["result"] == "teslim"

    @pytest.mark.parametrize("args,text", [
        (["--fault", "drop"], "Config dosyası bulunamadı"),
        (["--sandbox", "--fault", "yok"], "Bilinmeyen hata"),
        (["--sandbox=1,2"], "SMTP,IMAP,POP3"),
        (["--sandbox=2525,2143,2110", "--fault", "drop"], "--fault yalnızca"),
    ])
    def test_bad_arguments(self, tmp_path, monkeypatch, capsys, args, text):
        import main
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(sys, "argv", ["main.py", *args])
        with pytest.raises(SystemExit) as stop:
            main.main()
        assert stop.value.code == 1 and text in capsys.readouterr().out


def test_config_keeps_ai_settings_and_never_real_servers():
    base = {"ems": {"smtp_host": "ems.sirket.local", "password": "gizli"},
            "gemini": {"api_key": "k", "model": "m"}, "analysis": {"provider": "gemini"},
            "test": {"csv_input": "x.csv", "wait_seconds": 60}}
    cfg = sandbox_config({"smtp": 1, "imap": 2, "pop3": 3}, base)
    assert {cfg[s][k] for s in ("ems", "gmail", "outlook")
            for k in ("smtp_host", "imap_host", "pop_host")} == {"127.0.0.1"}
    assert "gizli" not in json.dumps(cfg)
    assert cfg["analysis"]["provider"] == "gemini" and cfg["test"]["csv_input"] == "x.csv"
    assert cfg["test"]["wait_seconds"] == 0
    assert sandbox_config({"smtp": 1, "imap": 2, "pop3": 3})["analysis"]["provider"] == "none"
    assert parse_ports("1,2,3") == {"smtp": 1, "imap": 2, "pop3": 3}


# ═══════════════════════════════════════════════════════════════════
#  Uçlar
# ═══════════════════════════════════════════════════════════════════
class TestEndpoints:

    @pytest.fixture(autouse=True)
    def _clean(self, monkeypatch):
        monkeypatch.setattr(app_mod.sandbox_manager.sandbox, "wanted", {})   # testler paralel koşar
        yield
        app_mod.sandbox_manager.stop()
        app_mod.sandbox_manager.sandbox.reset()
        app_mod.sandbox_manager.sandbox.faults.clear()

    def test_start_fault_send_inspect_stop(self, flask_client):
        assert flask_client.get("/api/sandbox").get_json()["running"] is False
        started = flask_client.post("/api/sandbox/start").get_json()
        assert started["running"] and set(started["ports"]) == {"smtp", "imap", "pop3"}
        out = flask_client.post("/api/sandbox/faults", json={
            "key": "rename_attachment", "enabled": True, "every": 1}).get_json()
        assert list(out["faults"]) == ["rename_attachment"]

        sandbox = app_mod.sandbox_manager.sandbox
        assert _send(sandbox, _message())["accepted"]
        state = flask_client.get("/api/sandbox").get_json()
        assert state["totals"] == {"messages": 1, "faulted": 1}
        rows = flask_client.get(f"/api/sandbox/messages?address={EMS}").get_json()["messages"]
        assert rows[0]["subject"] == "Şubat – konu" and rows[0]["faults"] == ["rename_attachment"]
        raw = flask_client.get(f"/api/sandbox/raw?address={EMS}&uid={rows[0]['uid']}")
        assert raw.mimetype == "application/octet-stream" and b"Toplant_" in raw.data
        assert "attachment" in raw.headers["Content-Disposition"]

        assert flask_client.post("/api/sandbox/faults", json={"clear": True}).get_json()["faults"] == {}
        assert flask_client.post("/api/sandbox/reset").get_json()["totals"]["messages"] == 0
        assert flask_client.post("/api/sandbox/stop").get_json()["running"] is False

    def test_bad_requests(self, flask_client):
        assert flask_client.post("/api/sandbox/faults", json={"key": "yok", "enabled": True}).status_code == 400
        assert flask_client.post("/api/sandbox/faults", json={
            "key": "delay", "enabled": True, "value": "abc"}).status_code == 400
        assert flask_client.get("/api/sandbox/messages?address=x@y").status_code == 404
        assert flask_client.get(f"/api/sandbox/raw?address={EMS}&uid=abc").status_code == 404
        assert flask_client.post("/api/run/start", json={"environment": "uzay"}).status_code == 400

    def test_serverless_is_refused(self, flask_client, monkeypatch):
        monkeypatch.setenv("VERCEL", "1")
        assert flask_client.get("/api/sandbox").status_code == 400
        assert flask_client.post("/api/sandbox/start").status_code == 400

    def test_run_start_uses_the_sandbox(self, flask_client, monkeypatch, tmp_path):
        monkeypatch.setattr(app_mod, "DATA_DIR", tmp_path)
        monkeypatch.setattr(app_mod, "LOGS_DIR", tmp_path)
        app_mod.sandbox_manager.sandbox.faults.set("reject")
        res = flask_client.post("/api/run/start", json={
            "environment": "deneme", "combo": 0, "scenario": "plain_text"}).get_json()
        assert res["ok"], res
        assert "--sandbox=" in res["cmd"] and "--label=Hata: Kalıcı ret" in res["cmd"]
        for _ in range(300):
            status = flask_client.get("/api/run/status").get_json()
            if not status["running"]:
                break
            time.sleep(0.1)
        assert status["exit_code"] == 2                 # reddedilen mesaj FAIL olmalı
        assert app_mod.sandbox_manager.sandbox.events[-1]["result"] == "ret"

    def test_selftest_job(self, flask_client, monkeypatch, tmp_path):
        monkeypatch.setattr(app_mod, "DATA_DIR", tmp_path)
        rows = [{"ok": True, "label": f"h{i}"} for i in range(len(sandbox_selftest.CASES))]
        script = tmp_path / "sahte.py"
        script.write_text("print('gürültü')\n" + "\n".join(
            f"print({json.dumps(json.dumps(r))})" for r in rows), encoding="utf-8")
        monkeypatch.setattr(app_mod.sandbox_manager, "_command", lambda: [sys.executable, str(script)])
        assert flask_client.post("/api/sandbox/selftest").get_json()["ok"]
        for _ in range(100):
            state = flask_client.get("/api/sandbox/selftest").get_json()
            if not state["running"]:
                break
            time.sleep(0.05)
        assert len(state["rows"]) == state["total"] and state["error"] == ""

        script.write_text("raise SystemExit('patladı')", encoding="utf-8")
        flask_client.post("/api/sandbox/selftest")
        for _ in range(100):
            state = flask_client.get("/api/sandbox/selftest").get_json()
            if not state["running"]:
                break
            time.sleep(0.05)
        assert "patladı" in state["error"]
