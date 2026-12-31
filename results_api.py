"""
results_api.py — Sonuç uçları: bir koşunun satırları ve tek sonucun ayrıntısı.

  GET /api/results[?run=KOŞU]             özet ve satırlar (varsayılan: son koşu)
  GET /api/results/<kimlik>[?run=KOŞU]    kontroller, notlar, yapay zekâ yorumu, kanıt dosyaları

Koşu sürerken de çalışır: main.py biten sonuçları aralıklarla dosyaya yazar.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from flask import Blueprint, jsonify, request

import manual_verify
import run_history
from pool.core import TAGS
from reporter import agreement_label, manual_entry, manual_note
from scenario_catalog import scenario_label
from verifier import AI, HARD, INFO

KINDS = {HARD: "kesin", INFO: "bilgi", AI: "yorum"}
CHANNELS = {"sent": "Gönderilen", "imap": "IMAP'ten okunan", "pop3": "POP3'ten okunan",
            "activesync": "ActiveSync'ten okunan", "second": "İkinci kutuya gelen", "third": "Üçüncü kutuya gelen",
            "twin": "İkiz kutuya gelen", "geridonus": "Geri dönüş mesajı"}
PREVIEW_LIMIT = 60_000


def source_preview(raw: bytes) -> dict:
    """Ham mesajın okunur hâli; metin olmayan baytlar ``\\xNN`` görünür."""
    return {"ok": True, "text": raw[:PREVIEW_LIMIT].decode("utf-8", "backslashreplace"),
            "size": len(raw), "cut": len(raw) > PREVIEW_LIMIT}


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _check(check: dict) -> dict:
    name = str(check.get("name") or "")
    prefix = next((p for p in KINDS if name.startswith(p)), "")
    return {"kind": KINDS.get(prefix, "kesin"), "name": name.removeprefix(prefix), "passed": bool(check.get("passed")),
            "diff": bool(check.get("diff")), "detail": str(check.get("detail") or "")}


def _checks(result: dict) -> list:
    return [_check(c) for c in _dict(result.get("analysis")).get("checks") or [] if isinstance(c, dict)]


def row(result: dict, manual: dict) -> dict:
    """Listedeki satır. ``reason``: kararı bozan ilk kontrolün türü (kalanları gruplamak için)."""
    analysis, status = _dict(result.get("analysis")), run_history.status_of(result)
    entry, key = manual_entry(manual, result), str(result.get("scenario_key") or "")
    failed = [c["name"] for c in _checks(result) if not c["passed"] and c["kind"] != "yorum"] if status == "FAIL" else []
    return {
        "id": str(result.get("result_id") or ""), "status": status, "key": key,
        "title": str(result.get("scenario_type") or key) if result.get("category") else scenario_label(key),
        "group": str(result.get("combination") or "").removeprefix("Mesaj havuzu · "),
        "severity": str(result.get("severity") or ""), "summary": str(analysis.get("summary") or ""),
        "reason": failed[0].split(": ")[0] if failed else "", "time": str(result.get("test_time") or ""),
        # Kesin kontroller geçti ama yapay zekâ farklı düşünüyor: elle bakmaya değer.
        "doubt": analysis.get("confidence") == "MEDIUM",
        "manual": entry.get("overall") or "", "agreement": agreement_label(status, entry)}


def retry_request(result: dict, info: dict) -> Optional[dict]:
    """Yalnızca bu sonucu yeniden koşacak /api/run/start isteği."""
    key, scope = result.get("scenario_key"), _dict(info.get("scope"))
    if result.get("category"):
        what = {"pool": {"selection": key, "route": _dict(info.get("pool")).get("route", "")}}
    elif isinstance(result.get("combo_index"), int):
        what = {"combo": [result["combo_index"]], "scenario": key, "tier": scope.get("tier"), "impact": scope.get("impact")}
    else:
        return None
    return {**what, "environment": info.get("environment") or ""}


def detail(result: dict, manual: dict, info: dict) -> dict:
    analysis, meta = _dict(result.get("analysis")), _dict(result.get("send_meta"))
    eligible = manual_verify.is_eligible(result)
    return {
        **row(result, manual), "retry": retry_request(result, info), "checks": _checks(result), "ai_summary": str(analysis.get("ai_summary") or ""),
        "recommendations": [str(r) for r in analysis.get("recommendations") or []],
        "expected": str(result.get("expected") or ""), "tags": [TAGS.get(t, str(t)) for t in result.get("tags") or []],
        "subject": str(result.get("subject") or ""), "search": manual_verify.search_code(result) if eligible else "",
        "manual_slot": manual_verify.slots(result)[0][0] if eligible else "", "manual_note": manual_note(manual_entry(manual, result)),
        "smtp": str(meta.get("smtp") or ""),
        "evidence": [{"label": CHANNELS.get(channel, channel), "file": e["file"], "size": e.get("size") or 0}
                     for channel, e in _dict(result.get("evidence")).items() if isinstance(e, dict) and e.get("file")]}


def create_blueprint(reports_dir: Callable[[], Path], last_files: Callable[[], tuple]) -> Blueprint:
    """``last_files``: son koşunun (sonuç dosyası, manuel kayıt dosyası) yolları."""
    bp = Blueprint("results", __name__, url_prefix="/api/results")

    def load() -> Optional[tuple]:
        """(koşu bilgisi, sonuçlar, manuel kayıtlar); koşu yoksa None."""
        results_file, manual_file = last_files()
        run_id = request.args.get("run") or ""
        if run_id:
            run = run_history.load_run(reports_dir(), run_id)
            if run is None:
                return None
            info, results = run["manifest"], run["results"]
        else:
            data = manual_verify.load_results_json(results_file)
            info, results = data["run"], data["results"]
        return info, results, manual_verify.for_results(manual_verify.load_store(manual_file), results)

    @bp.get("")
    def listing():
        data = load()
        if data is None:
            return jsonify({"ok": False, "error": "Koşu bulunamadı"}), 404
        info, results, manual = data
        return jsonify({
            "ok": True, "rows": [row(r, manual) for r in results], "totals": run_history.totals(results),
            "run": {**{key: info.get(key) for key in ("run_id", "started_at", "finished_at", "finished", "note", "environment")},
                    "title": run_history.describe(info), "kind": run_history.kind_of(info), "labels": info.get("labels") or [],
                    "resumable": bool(_dict(info.get("pool")).get("resumable"))} if info else None})

    @bp.get("/<result_id>")
    def one(result_id):
        data = load()
        found = next((r for r in data[1] if str(r.get("result_id")) == result_id), None) if data else None
        if found is None:
            return jsonify({"ok": False, "error": "Sonuç bulunamadı"}), 404
        return jsonify({"ok": True, "run_id": data[0].get("run_id"), "result": detail(found, data[2], data[0])})

    return bp
