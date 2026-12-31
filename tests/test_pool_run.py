"""
test_pool_run.py — Havuz koşucusu: toplu gönderme/okuma, karar, sürdürme, temizlik.

Koşular yerel deneme sunucusuna karşı yapılır; gerçek ağ kullanılmaz.
"""
from __future__ import annotations

import imaplib
import io
import json
import logging
import poplib
import re
import sys
from pathlib import Path

import pytest

import main as main_mod
import run_history
from pool import Ctx, build, load_cases, select_cases, user_cases
from pool.boxes import Box, BoxError, PopBox
from pool.command import PoolError, make_boxes, make_options, parse_route
from pool.core import LARGE, OWN_CONNECTION, RISKY, SECOND_BOX, TWIN_BOX, PoolMessage
from pool.runner import JOURNAL, Item, Journal, Options, PoolRun, bounce_reason, decide, identify
from receiver import MailReceiver, Pop3Receiver, pop3_message
from run_output import PROGRESS_ENV, parse_progress
from sandbox_faults import FAULTS
from sandbox_selftest import score_pool
from sandbox_server import JUNK, POOL_BOXES, Sandbox
from sender import MailSender

CASES = [c for c in load_cases() if LARGE not in c.tags]
BY_CODE = {c.code: c for c in CASES}
SPECIAL = [c for c in CASES if {SECOND_BOX, TWIN_BOX, RISKY, OWN_CONNECTION} & set(c.tags)]
DOTS = next(c for c in CASES if c.category == "boyut" and re.search(rb"\r\n\.", build(c, Ctx(c)).raw))
SAMPLE = [c for c in CASES if c in CASES[::16] or c in SPECIAL or c in (DOTS, BY_CODE["EK-057"])]
FEW = select_cases(CASES, "takvim,yuksek")[:12]
TO, FROM = "gmail@deneme.test", "ems@deneme.test"


@pytest.fixture(autouse=True)
def _quiet():
    """Beklenen hatalar test çıktısını doldurmasın."""
    before = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    yield
    logging.disable(before)


@pytest.fixture
def sandbox():
    with Sandbox() as box:
        yield box


def make_run(sandbox, run_dir, cases=FEW, extra=True, pop3=False, update=None, waits=(), **options) -> PoolRun:
    config = sandbox.config()
    box = lambda role, address: Box(role, address, MailReceiver({**config["gmail"], "username": address}), waits=waits)  # noqa: E731
    boxes = {"to": box("to", TO), **({role: box(role, a) for role, a in POOL_BOXES.items()} if extra else {}), "from": box("from", FROM)}
    settings = {"wait_seconds": 3, "pause_seconds": 0, "poll_seconds": 0.05, "settle_seconds": 0, "retry_waits": (),
                "max_refusals": 0, "trial": True, **options}
    return PoolRun(cases, Options(**settings), MailSender(config["ems"]), boxes, run_dir,
                   PopBox(Pop3Receiver(config["gmail"])) if pop3 else None, update)


def statuses(run) -> dict:
    return {r["scenario_key"]: run_history.status_of(r) for r in run.results}


def inbox(sandbox, address=TO, folder="INBOX") -> list:
    return sandbox.mailbox(address).folders[folder].messages


# ────────────────────────────────────────────────────────────────────
#  Bütün havuz ve hatalar
# ────────────────────────────────────────────────────────────────────
class TestAgainstServer:

    def test_whole_pool_passes_on_a_healthy_server(self, sandbox, tmp_path):
        run = make_run(sandbox, tmp_path, CASES, pop3=True, wait_seconds=30)
        run.run()
        assert not run.stopped and not run.warnings
        assert {c: s for c, s in statuses(run).items() if s != "PASS"} == {} and len(run.results) == len(CASES)
        assert all(not inbox(sandbox, a) for a in (TO, *POOL_BOXES.values()))        # test mesajları silindi
        assert len(sandbox.events) == len(CASES)                                     # her mesaj bir kez gönderildi
        ids = [r["result_id"] for r in run.results]
        assert len(set(ids)) == len(ids) and all(r["delivery_seconds"] is not None for r in run.results if r["received"])

    @pytest.mark.parametrize("fault", [k for k in FAULTS if k not in ("flags_lost", "search_tr", "auth_fail", "login_drop", "slow")])
    def test_every_fault_is_caught_without_false_alarms(self, sandbox, tmp_path, fault):
        value = {"delay": 30, "size_limit": 20, "conn_limit": 7}.get(fault)
        sandbox.faults.set(fault, True, value)
        run = make_run(sandbox, tmp_path, SAMPLE, pop3=fault in ("pop3_hide", "reencode"),
                       wait_seconds=1 if fault in ("drop", "drop_recipient", "delay") else 10)
        run.run()
        score = score_pool(list(sandbox.events), run.results)
        assert len(run.results) == len(SAMPLE) and not run.stopped
        assert score["missed"] == [] and (score["alarms"] == [] or fault == "size_limit")
        assert score["faulted"] or fault in ("reencode", "add_trace", "conn_limit", "size_limit")

    def test_size_limit_is_reported_with_the_server_answer(self, sandbox, tmp_path):
        sandbox.faults.set("size_limit", True, 20)
        big = [c for c in CASES if c.rule == "ayni" and 40_000 < len(build(c, Ctx(c)).raw) < 400_000][:2]
        run = make_run(sandbox, tmp_path, big)
        run.run()
        for result in run.results:
            assert "552" in result["analysis"]["summary"] and result["analysis"]["passed"] is False

    def test_large_messages_go_last(self, sandbox, tmp_path, monkeypatch):
        sent = []
        run = make_run(sandbox, tmp_path, [c for c in load_cases() if LARGE in c.tags][:1] + FEW[:2])
        monkeypatch.setattr(run, "_send", lambda item, message: sent.append(item.case.code) or {
            "accepted": False, "code": 554, "response": "x", "stage": "DATA", "sent_at": 1.0})
        run.run()
        assert sent[:2] == [c.code for c in FEW[:2]] and len(sent) == 3


# ────────────────────────────────────────────────────────────────────
#  Sürdürme
# ────────────────────────────────────────────────────────────────────
class TestResume:

    @staticmethod
    def interrupted(sandbox, run_dir, count) -> PoolRun:
        """``count`` mesaj gönderildikten sonra durdurulmuş koşu."""
        def update(run):
            if run.progress["sent"] >= count and not run.interrupted:
                raise KeyboardInterrupt
        run = make_run(sandbox, run_dir, update=update, poll_seconds=0)
        run.run()
        assert run.interrupted and len(sandbox.events) == count
        return run

    def test_continues_without_sending_twice(self, sandbox, tmp_path):
        self.interrupted(sandbox, tmp_path, 5)
        journal = Journal.load(tmp_path / JOURNAL)
        assert len(journal["sent"]) == 5 and journal["end"] is None
        second = make_run(sandbox, tmp_path)
        second.run(journal)
        assert set(statuses(second).values()) == {"PASS"} and len(second.results) == len(FEW)
        assert len(sandbox.events) == len(FEW) and not inbox(sandbox)
        assert Journal.load(tmp_path / JOURNAL)["end"] is not None

    def test_message_sent_but_not_recorded_is_found_in_the_mailbox(self, sandbox, tmp_path):
        self.interrupted(sandbox, tmp_path, 4)
        path = tmp_path / JOURNAL
        rows = path.read_text(encoding="utf-8").splitlines()
        path.write_text("\n".join(rows[:-1]) + "\n" + rows[-1][:30], encoding="utf-8")       # yarım yazılmış son satır
        journal = Journal.load(path)
        assert len(journal["sent"]) == 3
        second = make_run(sandbox, tmp_path)
        second.run(journal)
        assert set(statuses(second).values()) == {"PASS"} and len(sandbox.events) == len(FEW)

    def test_emptied_mailbox_means_sending_again(self, tmp_path):
        with Sandbox() as old:
            self.interrupted(old, tmp_path, 4)
        journal = Journal.load(tmp_path / JOURNAL)
        journal["start"]["marks"] = {role: {name: [1, uid] for name, (_v, uid) in marks.items()}
                                     for role, marks in journal["start"]["marks"].items()}
        with Sandbox() as new:
            second = make_run(new, tmp_path)
            second.run(journal)
            assert set(statuses(second).values()) == {"PASS"} and len(new.events) == len(FEW)
            assert any("değişmiş" in w for w in second.warnings)

    def test_other_accounts_cannot_resume(self, sandbox, tmp_path):
        self.interrupted(sandbox, tmp_path, 2)
        second = make_run(sandbox, tmp_path, extra=False)
        second.run(Journal.load(tmp_path / JOURNAL))
        assert "Hesaplar" in second.stopped and len(sandbox.events) == 2


# ────────────────────────────────────────────────────────────────────
#  Geçici ret, bağlantı ve giriş sorunları
# ────────────────────────────────────────────────────────────────────
class TestServerTrouble:

    def test_temporary_refusals_stop_the_run_and_can_be_resumed(self, sandbox, tmp_path):
        sandbox.faults.set("tempfail", True)
        run = make_run(sandbox, tmp_path, retry_waits=(0.01, 0.01), max_refusals=3, trial=False)
        run.run()
        assert "451" in run.stopped and len(sandbox.events) == 9          # 3 mesaj × 3 deneme
        sandbox.faults.set("tempfail", False)
        sandbox.events.clear()
        again = make_run(sandbox, tmp_path, retry_waits=(0.01,), max_refusals=3, trial=False)
        again.run(Journal.load(tmp_path / JOURNAL))
        assert not again.stopped and set(statuses(again).values()) == {"PASS"} and len(again.results) == len(FEW)

    def test_single_temporary_refusal_is_retried(self, sandbox, tmp_path):
        sandbox.faults.set("tempfail", True, every=3)
        run = make_run(sandbox, tmp_path, retry_waits=(0.01,), max_refusals=3, trial=False)
        run.run()
        assert set(statuses(run).values()) == {"PASS"} and not run.stopped

    def test_refused_login_is_tried_once(self, sandbox, tmp_path, monkeypatch):
        """Yinelenen yanlış giriş kurumsal hesabı kilitler."""
        tries = []
        real = MailReceiver._connect
        monkeypatch.setattr(MailReceiver, "_connect", lambda self: tries.append(1) or real(self))
        sandbox.faults.set("auth_fail", True)
        run = make_run(sandbox, tmp_path, waits=(0.01, 0.01))
        run.run()
        assert "giriş reddedildi" in run.stopped and len(tries) == 1 and run.results == []

    def test_dropped_imap_connection_is_reopened(self, sandbox, tmp_path):
        run = make_run(sandbox, tmp_path, waits=(0.01, 0.01, 0.01), poll_seconds=0)
        dropped = []

        def drop(current):
            if current.progress["sent"] >= 6 and not dropped:
                dropped.append(1)
                current.boxes["to"].imap.shutdown()
        run.update = drop
        run.run()
        assert dropped and set(statuses(run).values()) == {"PASS"}

    def test_unreadable_message_does_not_hide_the_others(self, sandbox, tmp_path, monkeypatch):
        """Sunucunun okuyamadığı tek mesaj grubun kalanını da başarısız yapmamalı."""
        run = make_run(sandbox, tmp_path)
        real = imaplib.IMAP4.uid

        def uid(imap, command, *args):
            if command == "FETCH" and "BODY.PEEK[]" in args[1] and "3" in args[0].split(","):
                return "NO", [b"internal error"]
            return real(imap, command, *args)
        monkeypatch.setattr(imaplib.IMAP4, "uid", uid)
        run.run()
        failed = [r for r in run.results if not r["analysis"]["passed"]]
        assert len(failed) == 1 and len(run.results) == len(FEW)
        assert "Mesaj açılabiliyor" in failed[0]["analysis"]["summary"] and "internal error" in failed[0]["analysis"]["summary"]


# ────────────────────────────────────────────────────────────────────
#  Atlama kuralları ve temizlik
# ────────────────────────────────────────────────────────────────────
class TestSafety:

    def test_missing_boxes_are_skipped_with_the_reason(self, sandbox, tmp_path):
        cases = [c for c in CASES if {SECOND_BOX, TWIN_BOX} & set(c.tags)]
        run = make_run(sandbox, tmp_path, cases, extra=False)
        run.run()
        assert set(statuses(run).values()) == {"SKIP"} and not sandbox.events
        assert all("tanımlı değil" in r["analysis"]["summary"] for r in run.results)

    def test_virus_and_spam_strings_need_permission_on_real_servers(self, sandbox, tmp_path):
        risky = [c for c in CASES if RISKY in c.tags]
        run = make_run(sandbox, tmp_path / "a", risky, trial=False)
        run.run()
        assert set(statuses(run).values()) == {"SKIP"} and not sandbox.events
        allowed = make_run(sandbox, tmp_path / "b", risky, trial=False, risky=True, keep="all")
        allowed.run()
        assert len(sandbox.events) == len(risky) and set(statuses(allowed).values()) == {"PASS"}
        assert not list((tmp_path / "b").glob("evidence/*"))              # diske yazılmaz
        assert all(any("süzgeci" in c["name"] for c in r["analysis"]["checks"]) for r in allowed.results)

    @staticmethod
    def add_foreign_messages(sandbox) -> bytes:
        raw = b"From: patron@ornek.test\r\nTo: gmail@deneme.test\r\nSubject: Maas\r\nMessage-ID: <gercek@ornek.test>\r\n\r\nGizli\r\n"
        sender = MailSender(sandbox.config()["ems"])
        for _ in range(2):
            assert sender.send_raw(raw, [TO])["accepted"]
        inbox(sandbox)[0].flags.add("\\Deleted")                          # kullanıcının sildiği ama boşaltmadığı mesaj
        return raw

    def test_only_test_messages_are_deleted(self, sandbox, tmp_path):
        self.add_foreign_messages(sandbox)
        run = make_run(sandbox, tmp_path, keep="none")
        run.run()
        assert [m.header("Subject") for m in inbox(sandbox)] == ["Maas", "Maas"]

    def test_failed_messages_stay_for_inspection(self, sandbox, tmp_path):
        sandbox.faults.set("double_subject", True, every=4)
        run = make_run(sandbox, tmp_path)
        run.run()
        failed = {c for c, s in statuses(run).items() if s == "FAIL"}
        assert failed and {m.header("X-MTO-Case")[-len(c):] for m in inbox(sandbox) for c in failed if c in m.header("X-MTO-Case")} == failed
        assert len(inbox(sandbox)) == len(failed)
        for result in run.results:
            wanted = result["scenario_key"] in failed
            assert (result["manual_scope"] != "none") <= wanted            # silinen mesaj istemcide aranmaz
            assert bool(result.get("evidence")) == wanted

    def test_server_without_uidplus_only_marks(self, sandbox, tmp_path, monkeypatch):
        """Düz EXPUNGE kutudaki başka silinmiş mesajları da yok ederdi."""
        self.add_foreign_messages(sandbox)
        monkeypatch.setattr("sandbox_server.CAPABILITIES", "IMAP4rev1 LITERAL+ SPECIAL-USE")
        run = make_run(sandbox, tmp_path)
        run.run()
        assert any("UIDPLUS" in w for w in run.warnings)
        assert len(inbox(sandbox)) == 2 + len(FEW) and all("\\Deleted" in m.flags for m in inbox(sandbox)[2:])

    def test_gmail_messages_are_moved_to_the_bin(self, sandbox, tmp_path, monkeypatch):
        monkeypatch.setattr("sandbox_server.CAPABILITIES", "IMAP4rev1 LITERAL+ UIDPLUS MOVE SPECIAL-USE X-GM-EXT-1")
        run = make_run(sandbox, tmp_path)
        run.run()
        assert not inbox(sandbox)
        bins = [f for f in sandbox.mailbox(TO).folders.values() if f.name not in ("INBOX", JUNK) and f.messages]
        assert len(bins) == 1 and len(bins[0].messages) == len(FEW)

    def test_clean_finds_messages_of_every_run_and_nothing_else(self, sandbox, tmp_path):
        self.add_foreign_messages(sandbox)
        for name in ("a", "b"):
            make_run(sandbox, tmp_path / name, FEW[:3], keep="all").run()
        box = Box("to", TO, MailReceiver(sandbox.config()["gmail"]), waits=())
        box.open()
        found = box.pool_messages()
        assert {k: len(v) for k, v in found.items()} == {"INBOX": 6}
        box.delete(found)
        box.close()
        assert [m.header("Subject") for m in inbox(sandbox)] == ["Maas", "Maas"]


# ────────────────────────────────────────────────────────────────────
#  Karar
# ────────────────────────────────────────────────────────────────────
class TestDecision:

    REFUSED = {"accepted": False, "stage": "DATA", "code": 554, "response": "5.7.1 no", "sent_at": 1.0}

    @staticmethod
    def item(rule, sent, copies=(), refuse=(), targets=None) -> Item:
        case = next(c for c in CASES if c.rule == rule and RISKY not in c.tags)
        return Item(case, "0" * 8, {"to": TO} if targets is None else targets, tuple(refuse), sent, list(copies))

    @pytest.mark.parametrize("rule,code,passed", [
        ("serbest", 554, True), ("ayni", 554, False), ("okunur", 554, False),
        ("serbest", 451, False), ("serbest", None, False)])
    def test_only_a_clear_permanent_refusal_is_acceptable(self, rule, code, passed):
        assert decide(self.item(rule, {**self.REFUSED, "code": code}), Options())["passed"] is passed

    def test_silent_loss_always_fails(self):
        for rule in ("ayni", "okunur", "serbest"):
            analysis = decide(self.item(rule, {"accepted": True, "code": 250, "response": "ok", "sent_at": 1.0}), Options())
            assert analysis["passed"] is False and "teslim edilemedi" in analysis["summary"]

    def test_unknown_recipient_must_be_refused(self):
        accepted = {"accepted": True, "code": 250, "response": "ok", "sent_at": 1.0}
        bad = "yok@deneme.test"
        assert decide(self.item("ayni", self.REFUSED, refuse=[bad], targets={}), Options())["passed"]
        assert decide(self.item("ayni", {**accepted, "refused": {bad: "550 no"}}, refuse=[bad], targets={}), Options())["passed"]
        assert not decide(self.item("ayni", accepted, refuse=[bad], targets={}), Options())["passed"]


class TestIdentify:

    RUN = "a1b2c3d4"

    def raw(self, code="TAKVIM-001") -> bytes:
        case = BY_CODE[code]
        return build(case, Ctx(case, run=self.RUN)).raw

    @pytest.mark.parametrize("damage", [
        lambda raw: raw, lambda raw: raw.split(b"\r\n", 1)[1],
        lambda raw: raw.split(b"\r\n", 1)[1].replace(b"Message-ID: <mto.", b"Message-ID: <x."),
    ])
    def test_code_is_found_even_if_headers_are_changed(self, damage):
        assert identify(damage(self.raw()), self.RUN, {}) == ("TAKVIM-001", False)

    def test_other_runs_and_foreign_messages_are_ignored(self):
        assert identify(self.raw(), "ffffffff", {}) == ("", False)
        assert identify(b"Subject: x\r\n\r\nmerhaba\r\n", self.RUN, {}) == ("", False)

    def test_returned_message_is_a_bounce(self):
        report = (b"From: MAILER-DAEMON@ems.test\r\nSubject: Undelivered Mail\r\nMIME-Version: 1.0\r\n"
                  b'Content-Type: multipart/report; report-type=delivery-status; boundary="b"\r\n\r\n--b\r\nContent-Type: text/plain\r\n\r\n'
                  b"hata\r\n--b\r\nContent-Type: message/delivery-status\r\n\r\nReporting-MTA: dns; x\r\n\r\nFinal-Recipient: rfc822; y@z\r\n"
                  b"Status: 5.1.1\r\nDiagnostic-Code: smtp; 550 yok\r\n\r\n--b\r\nContent-Type: message/rfc822\r\n\r\n" + self.raw() + b"\r\n--b--\r\n")
        assert identify(report, self.RUN, {}) == ("TAKVIM-001", True)
        assert bounce_reason(report) == "5.1.1 smtp; 550 yok"
        assert bounce_reason(self.raw()) == ""

    def test_own_message_is_known_by_its_message_id(self):
        assert identify(b"Message-ID: <abc@x>\r\nSubject: y\r\n\r\nz", self.RUN, {"<abc@x>": "KENDI-1000"}) == ("KENDI-1000", False)


# ────────────────────────────────────────────────────────────────────
#  POP3
# ────────────────────────────────────────────────────────────────────
class TestPop3:

    class Fake:
        def __init__(self, data: bytes):
            self.file = io.BytesIO(data)

        _putcmd = lambda self, _line: None      # noqa: E731
        _getresp = lambda self: b"+OK"          # noqa: E731

    @pytest.mark.parametrize("wire,raw", [
        (b"Subject: x\r\n\r\n..nokta\r\n.\r\n", b"Subject: x\r\n\r\n.nokta\r\n"),
        (b"a\r\n" + b"x" * 5000 + b"\r\n.\r\n", b"a\r\n" + b"x" * 5000 + b"\r\n"),       # poplib burada hata verir
        (b"a\n.\nb\r\n.\r\n", b"a\n.\nb\r\n"),                                        # yalın LF'den sonraki nokta son değildir
    ])
    def test_reads_the_exact_bytes(self, wire, raw):
        assert pop3_message(self.Fake(wire), 1) == raw

    def test_cut_connection_is_an_error(self):
        with pytest.raises(poplib.error_proto):
            pop3_message(self.Fake(b"yarim\r\n"), 1)

    def test_message_missing_from_pop3_fails(self, sandbox, tmp_path):
        sandbox.faults.set("pop3_hide", True, every=4)
        run = make_run(sandbox, tmp_path, pop3=True)
        run.run()
        failed = [r for r in run.results if not r["analysis"]["passed"]]
        assert len(failed) == len(FEW) // 4
        assert all(r["analysis"]["issues"][0].startswith("POP3 kanalı") for r in failed)


# ────────────────────────────────────────────────────────────────────
#  Seçim, ayarlar ve komut satırı
# ────────────────────────────────────────────────────────────────────
class TestSelection:

    def test_same_kind_is_or_and_different_kinds_are_and(self):
        both = select_cases(CASES, "yapi, EK,yüksek")
        assert both and all(c.category in ("yapi", "ek") and c.severity == "yuksek" for c in both)
        assert {c.category for c in both} == {"yapi", "ek"}

    def test_codes_are_added_to_the_selection(self):
        chosen = [c.code for c in select_cases(CASES, "imza,kritik,takvim-003")]
        assert "TAKVIM-003" in chosen and any(code.startswith("IMZA") for code in chosen)
        assert [c.code for c in select_cases(CASES, "YANIT-002,YAPI-001")] == ["YAPI-001", "YANIT-002"]

    def test_empty_is_everything_and_unknown_is_explained(self):
        assert select_cases(CASES, " ") == CASES
        with pytest.raises(ValueError, match="bozukluk.*Kategoriler: yapi"):
            select_cases(CASES, "bozukluk")

    def test_tag(self):
        assert select_cases(CASES, "gecmis-hata") == [c for c in CASES if "gecmis-hata" in c.tags]


class TestSettings:

    SERVER = {"imap_host": "h", "imap_port": 993, "smtp_host": "h", "smtp_port": 587, "username": "ali@a.test", "test_address": "ali@a.test", "password": "p",
              "auth_method": "totp_password", "totp_secret": "ABC"}

    def test_route(self):
        assert parse_route("EMS → outlook") == ("ems", "outlook")
        for bad in ("ems", "ems:yahoo", "a:b:c"):
            with pytest.raises(PoolError):
                parse_route(bad)

    def test_extra_boxes_use_the_receiver_settings(self):
        pool = {"second_address": "veli@a.test", "second_password": "q", "twin_address": "ali@b.test", "twin_password": "r"}
        boxes = make_boxes(("ems", "ems"), lambda name: self.SERVER, pool, False)
        assert set(boxes) == {"to", "second", "twin"}                    # aynı hesapta gönderen kutusu ayrıca izlenmez
        config = boxes["second"].receiver.config
        assert (config["imap_host"], config["username"], config["password"], config["totp_secret"]) == ("h", "veli@a.test", "q", "")

    def test_wrong_twin_and_repeated_address_are_not_used(self):
        pool = {"second_address": "ALI@a.test", "twin_address": "baska@b.test"}
        assert set(make_boxes(("ems", "ems"), lambda name: self.SERVER, pool, False)) == {"to"}

    def test_options(self):
        args = type("Args", (), {"pool_keep": None, "pool_wait": 7.0, "pool_risky": None})()
        options = make_options(args, {"keep": "all", "risky": "false", "wait_seconds": 60}, False)
        assert (options.keep, options.wait_seconds, options.risky, options.max_refusals) == ("all", 7.0, False, 3)
        with pytest.raises(PoolError, match="pool.keep"):
            make_options(args, {"keep": "hepsi"}, False)


class TestCommandLine:

    @pytest.fixture
    def cli(self, tmp_path, monkeypatch, sandbox):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(main_mod, "setup_logging", lambda config: None)
        ports = ",".join(str(sandbox.ports[k]) for k in ("smtp", "imap", "pop3"))

        def call(*argv) -> int:
            monkeypatch.setattr(sys, "argv", ["main.py", f"--sandbox={ports}", *argv])
            with pytest.raises(SystemExit) as stop:
                main_mod.main()
            return stop.value.code
        return call

    @staticmethod
    def saved() -> dict:
        return json.loads(Path("reports/test_results.json").read_text(encoding="utf-8"))

    def test_run_writes_reports_history_and_progress(self, cli, capsys, monkeypatch):
        monkeypatch.setenv(PROGRESS_ENV, "1")
        assert cli("--pool", "imza,yuksek", "--label", "EMS 9") == 0
        data = self.saved()
        states = list(filter(None, map(parse_progress, capsys.readouterr().out.splitlines())))
        assert states[0]["done"] == 0 and states[-1]["done"] == states[-1]["total"] == len(data["results"]) > 3
        assert states[-1]["run_id"] == data["run"]["run_id"] and [s["done"] for s in states] == sorted(s["done"] for s in states)
        assert data["run"]["pool"]["selection"] == "imza,yuksek" and data["run"]["pool"]["route"] == "ems:gmail"
        assert data["run"]["analysis_provider"] == "none" and "EMS 9" in data["run"]["labels"]
        report = Path("reports/test_report.html").read_text(encoding="utf-8")
        assert "Claude" not in report and "Yapay zekâsız" in report and "Beklenen" not in report[:200]
        first = data["results"][0]
        assert first["combination"] == "Mesaj havuzu · İmza ve şifreleme" and first["severity"] == "Yüksek" and first["expected"] in report
        saved = run_history.load_run("reports", data["run"]["run_id"])["manifest"]
        assert saved["pool"]["count"] == len(data["results"]) and saved["pool"]["title"] == "İmza ve şifreleme, Yüksek"
        assert run_history.list_runs("reports")[0]["title"] == "Mesaj havuzu · İmza ve şifreleme, Yüksek · EMS → Gmail"

    def test_retry_only_the_failed_ones(self, cli, sandbox):
        sandbox.faults.set("double_subject", True, every=5)
        assert cli("--pool", "takvim,yuksek") == 2
        failed = {r["scenario_key"] for r in self.saved()["results"] if r["analysis"]["passed"] is False}
        sandbox.faults.set("double_subject", False)
        assert cli("--pool-failed") == 0
        data = self.saved()
        assert {r["scenario_key"] for r in data["results"]} == failed and data["run"]["scope"]["failed_of"]
        assert cli("--pool-clean") == 0 and not inbox(sandbox)

    def test_nothing_to_resume_and_wrong_choices(self, cli):
        assert cli("--pool-resume") == cli("--pool-failed") == cli("--pool", "yok-boyle") == cli("--pool", "kendi") == 1
        assert cli("--pool", "imza", "--combo", "1") == 1 and not Path("reports/test_results.json").exists()

    @pytest.mark.parametrize("command", [["--pool", "imza"], ["--pool", "imza", "--dry-run"], ["--pool-clean"]])
    def test_missing_account_is_said_once(self, tmp_path, monkeypatch, caplog, command):
        logging.disable(logging.NOTSET)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(main_mod, "setup_logging", lambda config: None)
        Path("config.yaml").write_text("ems: {smtp_host: '', imap_host: '', username: '', test_address: ''}\n", encoding="utf-8")
        monkeypatch.setattr(sys, "argv", ["main.py", *command])
        with pytest.raises(SystemExit) as stop:
            main_mod.main()
        errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
        assert stop.value.code == 1 and len(errors) == 1 and errors[0].startswith("EMS hesabı girilmemiş. Konfigürasyon")
        assert not Path("reports/test_results.json").exists()

    def test_dry_run_sends_nothing(self, cli, sandbox):
        assert cli("--pool", "imza", "--dry-run") == 0 and not sandbox.events

    def test_own_messages(self, cli, sandbox):
        folder = Path("kendi_mesajlarim")
        folder.mkdir()
        (folder / "müşteri.eml").write_bytes(b"From: a@b.test\nSubject: Ornek\nMessage-ID: <x@b.test>\n\ng\xc3\xbcn\n")
        assert cli("--pool", "kendi", "--pool-keep", "all") == 0
        result = self.saved()["results"][0]
        assert result["scenario_key"] == user_cases(folder)[0].code and result["scenario_type"].endswith("müşteri")
        assert len(inbox(sandbox)) == 1


class TestBaseline:

    def test_pool_and_scenario_runs_have_separate_references(self, tmp_path):
        for name, info in (("20260101-000000-aaaaaa", {}), ("20260101-000001-bbbbbb", {"pool": {"selection": ""}})):
            run_history.finalize_run(run_history.runs_dir(tmp_path) / name, [{"analysis": {"passed": True}}], info, {})
            assert run_history.set_baseline(tmp_path, name)
        assert run_history.get_baseline(tmp_path) == "20260101-000000-aaaaaa"
        assert run_history.get_baseline(tmp_path, "havuz") == "20260101-000001-bbbbbb"
        assert all(r["baseline"] for r in run_history.list_runs(tmp_path))


def test_box_error_names_the_account(sandbox):
    config = {**sandbox.config()["gmail"], "password": "yanlis"}
    with pytest.raises(BoxError, match="gmail@deneme.test kutusuna giriş reddedildi"):
        Box("to", TO, MailReceiver(config)).open()


def test_pool_message_defaults():
    assert PoolMessage(b"x").recipients == ("to",)
