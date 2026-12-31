"""test_results_api.py — Sonuç uçları: satırlar, ayrıntı, kanıt önizleme."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import app as app_mod  # noqa: E402
import results_api  # noqa: E402
import run_history  # noqa: E402

RUN = "20261113-100000-aaaaaa"


def check(name, passed=True, detail="", **extra):
    return {"name": name, "passed": passed, "detail": detail, **extra}


def scenario(rid, passed, checks=(), **extra):
    return {"combination": "EMS → EMS", "scenario_type": "plain_text", "scenario_key": "plain_text", "result_id": rid,
            "test_time": "2026-11-13 10:00:00", "combo_index": 3, "send_meta": {"smtp": "250 OK"}, **extra,
            "analysis": {"passed": passed, "summary": "özet", "confidence": "HIGH", "checks": list(checks),
                         "recommendations": ["öneri"], **extra.pop("analysis", {})}}


def pool_result(rid, passed, checks=()):
    return {**scenario(rid, passed, checks), "combination": "Mesaj havuzu · Ekler", "scenario_type": "EK-007 Türkçe adlı ek",
            "scenario_key": "EK-007", "category": "ek", "severity": "Kritik", "expected": "Aynı kalmalı",
            "tags": ["gecmis-hata", "tanimsiz"], "manual_scope": "none", "send_meta": {"smtp": "250 2.0.0 OK"},
            "evidence": {"sent": {"file": f"{rid}.sent.eml", "size": 10}, "imap": {"file": f"{rid}.imap.eml", "size": 9}}}


@pytest.fixture
def client(flask_client):
    """save(sonuçlar, **koşu bilgisi) → son koşu dosyasını yazar."""
    def save(results, **info):
        (app_mod.REPORTS_DIR / "test_results.json").write_text(
            json.dumps({"run": {"run_id": RUN, "finished": True, **info}, "results": results}), encoding="utf-8")
        return flask_client.get("/api/results").get_json()
    flask_client.save = save
    return flask_client


class TestList:

    def test_no_run_yet(self, client):
        data = client.get("/api/results").get_json()
        assert data["ok"] and data["run"] is None and data["rows"] == [] and data["totals"]["total"] == 0

    def test_skipped_is_not_failed(self, client):
        skipped = {**scenario("c", None), "skipped": True}
        data = client.save([scenario("a", True), scenario("b", False, [check("[Kesin] Konu", False)]), skipped])
        assert [r["status"] for r in data["rows"]] == ["PASS", "FAIL", "SKIP"]
        assert data["totals"] == {"total": 3, "passed": 1, "failed": 1, "skipped": 1}

    def test_reason_is_the_first_exact_check_that_failed(self, client):
        checks = [check("[Yapay zekâ] Görünüm", False), check("[Kesin] Gövde"), check("[Kesin] Ek bütünlüğü: rapor.pdf", False), check("[Kesin] Konu", False)]
        rows = client.save([scenario("a", False, checks), scenario("b", False, [check("Çalıştırma", False)]), scenario("c", True, checks)])["rows"]
        assert [r["reason"] for r in rows] == ["Ek bütünlüğü", "Çalıştırma", ""]

    def test_titles_of_scenarios_and_pool_messages(self, client):
        one, two = client.save([scenario("a", True), pool_result("b", True)])["rows"]
        assert one["title"] == "Plain Text" and one["group"] == "EMS → EMS" and one["severity"] == ""
        assert two["title"] == "EK-007 Türkçe adlı ek" and two["group"] == "Ekler" and two["severity"] == "Kritik"

    def test_run_summary(self, client):
        run = client.save([pool_result("a", True)], labels=["EMS 9"], pool={"title": "Ekler", "route": "ems:gmail", "resumable": True})["run"]
        assert (run["title"], run["kind"], run["labels"], run["resumable"]) == ("Mesaj havuzu · Ekler · EMS → Gmail", "havuz", ["EMS 9"], True)

    def test_ai_disagreement_and_manual_result_are_shown(self, client):
        (app_mod.REPORTS_DIR / "manual_verification.json").write_text(json.dumps(
            {"a": {"overall": "fail", "steps": [], "note": "ek açılmadı"}}), encoding="utf-8")
        row = client.save([{**scenario("a", True), "analysis": {"passed": True, "confidence": "MEDIUM", "summary": ""}}])["rows"][0]
        assert row["doubt"] and row["manual"] == "fail" and row["agreement"] not in ("", "UYUMLU")
        assert "ek açılmadı" in client.get("/api/results/a").get_json()["result"]["manual_note"]

    def test_older_run_is_read_from_history(self, client):
        client.save([scenario("a", True)])
        run_history.finalize_run(run_history.runs_dir(app_mod.REPORTS_DIR) / RUN, [scenario("z", False)], {"run_id": RUN}, {})
        assert [r["id"] for r in client.get(f"/api/results?run={RUN}").get_json()["rows"]] == ["z"]
        assert client.get(f"/api/results/z?run={RUN}").get_json()["result"]["status"] == "FAIL"
        assert client.get("/api/results/z").status_code == 404
        for bad in ("20260101-000000-ffffff", "../../etc"):
            assert client.get("/api/results", query_string={"run": bad}).status_code == 404

    def test_damaged_results_do_not_break_the_page(self, client):
        rows = client.save([{}, {"analysis": None}, {"analysis": {"checks": ["x", None, {}]}, "send_meta": "x", "evidence": []}, "x"])["rows"]
        assert len(rows) == 3 and not {r["status"] for r in rows} & {"PASS"}
        (app_mod.REPORTS_DIR / "test_results.json").write_text("{yarım", encoding="utf-8")
        assert client.get("/api/results").get_json()["rows"] == []


class TestDetail:

    def test_checks_are_grouped(self, client):
        client.save([scenario("a", False, [check("[Kesin] Konu", False, "gelmedi"), check("[Bilgi] İz başlığı", diff=True),
                                           check("[Yapay zekâ] Görünüm", False), check("Çalıştırma")], analysis={"ai_summary": "yorum"})])
        got = client.get("/api/results/a").get_json()["result"]
        assert [(c["kind"], c["name"], c["passed"], c["diff"]) for c in got["checks"]] == [
            ("kesin", "Konu", False, False), ("bilgi", "İz başlığı", True, True),
            ("yorum", "Görünüm", False, False), ("kesin", "Çalıştırma", True, False)]
        assert got["checks"][0]["detail"] == "gelmedi" and got["ai_summary"] == "yorum" and got["recommendations"] == ["öneri"]
        assert got["smtp"] == "250 OK" and got["search"] == "#a" and got["manual_slot"] == "a"

    def test_pool_message(self, client):
        client.save([pool_result("a", False)], environment="deneme", pool={"route": "ems:gmail"})
        got = client.get("/api/results/a").get_json()["result"]
        assert got["expected"] == "Aynı kalmalı" and got["tags"] == ["Sahada yaşanmış hata", "tanimsiz"]
        assert [(e["label"], e["file"], e["size"]) for e in got["evidence"]] == [("Gönderilen", "a.sent.eml", 10), ("IMAP'ten okunan", "a.imap.eml", 9)]
        assert got["manual_slot"] == ""                                    # havuz mesajına istemcide bakılmaz
        assert got["retry"] == {"pool": {"selection": "EK-007", "route": "ems:gmail"}, "environment": "deneme"}

    def test_scenario_is_retried_with_the_same_combination(self, client):
        client.save([scenario("a", False)], scope={"tier": "duman", "impact": "zpush"})
        assert client.get("/api/results/a").get_json()["result"]["retry"] == {
            "combo": [3], "scenario": "plain_text", "tier": "duman", "impact": "zpush", "environment": ""}
        old = scenario("b", False)
        del old["combo_index"]                                             # önceki sürümün sonucu
        client.save([old])
        assert client.get("/api/results/b").get_json()["result"]["retry"] is None


class TestSourcePreview:

    def test_evidence_is_shown_as_text(self, client):
        folder = run_history.runs_dir(app_mod.REPORTS_DIR) / RUN / "evidence"
        folder.mkdir(parents=True)
        (folder / "aaaa0000.imap.eml").write_bytes("Konu: ğüş\r\n".encode() + b"\xfe\x00")
        got = client.get(f"/api/runs/{RUN}/files/evidence/aaaa0000.imap.eml?preview=1").get_json()
        assert got["text"] == "Konu: ğüş\r\n\\xfe\x00" and got["size"] == 16 and not got["cut"]
        assert client.get(f"/api/runs/{RUN}/files/evidence/yok00000.imap.eml?preview=1").status_code == 404

    def test_long_message_is_cut(self):
        got = results_api.source_preview(b"x" * 70_000)
        assert got["cut"] and got["size"] == 70_000 and len(got["text"]) == results_api.PREVIEW_LIMIT


class TestDescribe:

    @pytest.mark.parametrize("info, text", [
        ({"pool": {"title": "Ekler, Yüksek", "route": "ems:ems"}}, "Mesaj havuzu · Ekler, Yüksek · EMS → EMS"),
        ({"pool": {"title": "bütün havuz", "failed_of": RUN, "route": "ems:outlook"}}, f"Mesaj havuzu · {RUN} koşusunda kalanlar · EMS → Outlook"),
        ({"plan": "p.yaml", "tier": "duman", "impact": "zpush", "scope": {"scenario": "plain_text"}}, "Test planı: duman · etki: zpush · plain_text"),
        ({"scope": {"combo": [0, 2]}}, "Senaryolar · 2 kombinasyon"),
        ({}, "Senaryolar"), (None, "Senaryolar"),
    ])
    def test_one_line(self, info, text):
        assert run_history.describe(info) == text
