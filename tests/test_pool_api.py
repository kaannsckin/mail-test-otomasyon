"""test_pool_api.py — Havuz uçları: katalog, kaynak, kendi mesajları, koşu başlatma, ilerleme."""
import io
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent.parent))

import app as app_mod  # noqa: E402
import pool_api  # noqa: E402
import run_history  # noqa: E402
from pool.core import RISKY, load_cases, selection_label  # noqa: E402
from pool.runner import JOURNAL  # noqa: E402
from run_output import PROGRESS_ENV, PROGRESS_MARK, RunOutput, parse_progress  # noqa: E402

EML = b"From: a@b.test\r\nSubject: Ornek\r\n\r\ngun\r\n"


@pytest.fixture
def client(flask_client, tmp_path, monkeypatch):
    monkeypatch.setattr(app_mod, "DATA_DIR", tmp_path)
    monkeypatch.setattr(app_mod, "LOGS_DIR", tmp_path)
    return flask_client


def upload(client, *files):
    return client.post("/api/pool/own", data={"file": [(io.BytesIO(raw), name) for name, raw in files]})


class TestCatalog:

    def test_counts_match_the_messages(self, client):
        data = client.get("/api/pool").get_json()
        assert len(data["cases"]) == len(load_cases()) == sum(c["count"] for c in data["categories"]) == sum(s["count"] for s in data["severities"])
        assert all(item["name"] and item["count"] for item in data["categories"] + data["tags"])
        used = {tag for case in data["cases"] for tag in case["tags"]}
        assert used == {t["key"] for t in data["tags"]} and data["last"] == {}
        assert {"code", "title", "category", "severity", "tags", "expected"} <= set(data["cases"][0])

    def test_source(self, client):
        shown = client.get("/api/pool/source/yapi-001?preview=1").get_json()
        assert shown["ok"] and "YAPI-001" in shown["text"]
        file = client.get("/api/pool/source/YAPI-001")
        assert file.data.startswith(b"X-MTO-Case:") and 'filename="YAPI-001.eml"' in file.headers["Content-Disposition"]
        assert client.get("/api/pool/source/YOK-001").status_code == 404

    def test_virus_samples_are_never_shown(self, client):
        for case in load_cases():
            if RISKY in case.tags:
                answer = client.get(f"/api/pool/source/{case.code}")
                assert answer.status_code == 400 and "virüs" in answer.get_json()["error"]

    @pytest.mark.parametrize("selection, label", [
        ("", "bütün havuz"), ("yapi,yuksek", "Bozuk yapı, Yüksek"), ("gecmis-hata", "Sahada yaşanmış hata"),
        ("EK-001,EK-002,EK-003,EK-004,EK-005,EK-006", "EK-001, EK-002, EK-003, EK-004 ve 2 seçim daha")])
    def test_selection_label(self, selection, label):
        assert selection_label(selection) == label


class TestOwnMessages:

    def test_add_list_run_and_delete(self, client, tmp_path):
        answer = upload(client, ("Müşteri hatası.eml", EML)).get_json()
        assert answer == {"ok": True, "saved": ["Müşteri hatası.eml"], "refused": []}
        data = client.get("/api/pool").get_json()
        (mine,) = [c for c in data["cases"] if c["category"] == "kendi"]
        assert mine["title"] == "Müşteri hatası" and data["own_folder"] == str(tmp_path / "kendi_mesajlarim")
        assert pool_api.run_arguments({"selection": mine["code"]}, tmp_path / "kendi_mesajlarim") == [f"--pool={mine['code']}"]
        assert client.delete(f"/api/pool/own/{mine['code']}").get_json()["ok"]
        assert not list((tmp_path / "kendi_mesajlarim").iterdir())
        assert client.delete(f"/api/pool/own/{mine['code']}").status_code == client.delete("/api/pool/own/YAPI-001").status_code == 404

    def test_other_files_are_refused(self, client, tmp_path):
        assert upload(client, ("a.txt", EML), ("bos.eml", b" ")).status_code == 400
        assert upload(client).status_code == 400 and not (tmp_path / "kendi_mesajlarim").exists()
        assert upload(client, ("a.txt", EML), ("a.EML", EML)).get_json() == {"ok": True, "saved": ["a.eml"], "refused": ["a.txt"]}

    def test_nothing_is_overwritten(self, client):
        assert upload(client, ("a.eml", EML), ("a.eml", EML), ("a.eml", EML + b"2")).get_json()["saved"] == ["a.eml", "a.eml", "a (2).eml"]

    @pytest.mark.parametrize("name, saved", [
        ("..\\..\\x/../../gizli.eml", "gizli"), ("CON.eml", "_CON"), ("com1.x.eml", "_com1.x"), ('a<b>:"|?*\x01.eml', "a_b_______"),
        (" . .eml", "mesaj"), ("nokta. .eml", "nokta"), ("x" * 300 + ".eml", "x" * 100), ("consol.eml", "consol")])
    def test_file_names_are_valid_everywhere(self, name, saved):
        assert pool_api._file_name(name) == saved

    def test_large_message_is_accepted_but_other_requests_stay_limited(self, client):
        assert upload(client, ("buyuk.eml", EML + b"x" * 3_000_000)).get_json()["ok"]
        refused = client.post("/api/config", data=b"x" * 3_000_000, content_type="application/json")
        assert refused.status_code == 413 and "2 MB" in refused.get_json()["error"]

    def test_folder_of_the_config_is_used(self, client, tmp_path):
        (tmp_path / "config.yaml").write_text(yaml.safe_dump({"pool": {"own_folder": "ornekler"}}), encoding="utf-8")
        upload(client, ("a.eml", EML))
        assert (tmp_path / "ornekler" / "a.eml").read_bytes() == EML


def start(client, body, lines=(), code=0):
    """Koşuyu sahte süreçle başlatır; (yanıt, komut) döndürür."""
    proc = MagicMock()
    proc.stdout, proc.pid, proc.returncode = iter(lines), 4242, code
    threads = []
    real = app_mod.threading.Thread
    with patch.object(app_mod.subprocess, "Popen", return_value=proc) as popen, \
            patch.object(app_mod.threading, "Thread", side_effect=lambda **kw: threads.append(real(**kw)) or threads[-1]):
        answer = client.post("/api/run/start", json=body)
    for thread in threads:
        thread.join(timeout=10)
    return answer, popen.call_args


class TestStart:

    @pytest.mark.parametrize("pool, expected", [
        ({}, ["--pool="]),
        ({"selection": "yapi,yuksek", "risky": False}, ["--pool=yapi,yuksek", "--no-pool-risky"]),
        ({"selection": "EK-001", "route": "ems:gmail", "risky": True}, ["--pool=EK-001", "--route=ems:gmail", "--pool-risky"]),
        ({"action": "resume", "run": "20261113-100000-aaaaaa"}, ["--pool-resume=20261113-100000-aaaaaa"]),
        ({"action": "failed", "run": "20261113-100000-aaaaaa"}, ["--pool-failed=20261113-100000-aaaaaa"]),
        ({"action": "clean"}, ["--pool-clean"])])
    def test_arguments(self, client, pool, expected):
        answer, call = start(client, {"pool": pool, "labels": ["EMS 9"], "baseline": True})
        assert answer.get_json()["ok"], answer.get_json()
        assert call[0][0][-len(expected) - 2:] == ["--label=EMS 9", "--baseline", *expected]
        assert call[1]["env"][PROGRESS_ENV] == "1"
        assert answer.get_json()["kind"] == ("temizlik" if pool.get("action") == "clean" else "havuz")

    @pytest.mark.parametrize("pool, message", [
        ("hepsi", "Geçersiz havuz isteği"), ([], "Geçersiz havuz isteği"), ({"action": "sil"}, "Geçersiz havuz işlemi"),
        ({"selection": ["YAPI-001"]}, "Geçersiz havuz işlemi"), ({"selection": "yok-boyle"}, "yok-boyle"), ({"selection": "kendi"}, "uyan mesaj yok"),
        ({"action": "resume"}, "koşu kimliği"), ({"action": "failed", "run": "../x"}, "koşu kimliği"), ({"route": "ems:yahoo"}, "Geçersiz yol")])
    def test_invalid_requests(self, client, pool, message):
        answer, call = start(client, {"pool": pool})
        assert answer.status_code == 400 and message in answer.get_json()["error"] and call is None

    def test_connection_check_is_its_own_kind(self, client):
        for body in ({"dry_run": True}, {"dry_run": True, "pool": {}}):
            answer, call = start(client, body)
            assert answer.get_json()["kind"] == "baglanti" and call[0][0][-1] == "--dry-run"

    def test_progress_reaches_the_status_but_not_the_log(self, client):
        state = {"done": 3, "total": 9, "passed": 2, "failed": 1, "skipped": 0, "current": "Çalışıyor", "run_id": "r"}
        lines = ["başladı\n", PROGRESS_MARK + json.dumps({"done": 1}) + "\n", PROGRESS_MARK + json.dumps(state) + "\n",
                 PROGRESS_MARK + "{bozuk\n", "bitti\n"]
        start(client, {}, lines, code=2)
        status = client.get("/api/run/status").get_json()
        assert status["progress"] == state and status["kind"] == "senaryo" and not status["running"] and status["exit_code"] == 2
        assert client.get("/api/run/logs").get_json()["lines"] == ["başladı", PROGRESS_MARK + "{bozuk", "bitti"]
        start(client, {"pool": {}})
        assert client.get("/api/run/status").get_json()["progress"] is None       # önceki koşununki kalmaz


    def test_last_error_reaches_the_status(self, client):
        line = "2026-12-31 10:00:00,000 [{}] {}: {}\n".format
        start(client, {}, [line("ERROR", "main", "ilk"), line("ERROR", "pool.command", "Hesap: girilmemiş"), line("INFO", "main", "son")], code=1)
        assert client.get("/api/run/status").get_json()["error"] == "Hesap: girilmemiş"
        start(client, {}, ["[HATA] Config okunamadı: x\n", "devamı\n"], code=1)
        assert client.get("/api/run/status").get_json()["error"] == "Config okunamadı: x"
        start(client, {})
        assert client.get("/api/run/status").get_json()["error"] == ""           # önceki koşununki kalmaz


class TestProgressLines:

    def test_only_the_web_interface_asks_for_them(self, tmp_path, capsys, monkeypatch):
        out = RunOutput({"results_csv": str(tmp_path / "r.csv")}, "none")
        monkeypatch.delenv(PROGRESS_ENV, raising=False)
        out.report({"done": 1})
        assert capsys.readouterr().out == ""
        monkeypatch.setenv(PROGRESS_ENV, "1")
        out.report({"done": 1, "current": "ğ"})
        assert parse_progress(capsys.readouterr().out) == {"done": 1, "current": "ğ", "run_id": out.dir.name}
        assert parse_progress("Sonuç: 3/3 PASS") is None


class TestLastRun:

    @staticmethod
    def journal(name, *rows):
        path = run_history.runs_dir(app_mod.REPORTS_DIR) / name
        path.mkdir(parents=True)
        (path / JOURNAL).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return path

    def last(self, client):
        return client.get("/api/pool/last").get_json()["last"]

    def test_newest_run_and_its_state(self, client):
        assert self.last(client) == {}
        begin = {"type": "start", "codes": ["EK-001", "EK-002", "EK-003"], "selection": "ek", "trial": True}
        self.journal("20261113-100000-aaaaaa", begin, {"type": "end"})
        path = self.journal("20261114-100000-bbbbbb", begin)
        assert self.last(client) == {"run_id": path.name, "title": "Ekler", "trial": True, "unfinished": True, "left": 3,
                                     "total": 0, "passed": 0, "failed": 0, "skipped": 0}
        run_history.finalize_run(path, [{"analysis": {"passed": True}}, {"analysis": {"passed": False}}], {}, {})
        assert (self.last(client)["left"], self.last(client)["failed"]) == (1, 1)
        self.journal("20261115-100000-cccccc")                              # başlamadan kapanmış koşu atlanır
        assert self.last(client)["run_id"] == path.name
