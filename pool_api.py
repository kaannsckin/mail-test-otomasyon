"""
pool_api.py — Mesaj havuzunun arayüz uçları (/api/pool/*).

Katalog, mesajların kaynağı ve kullanıcının kendi .eml dosyaları buradan gelir.
Havuz, senaryolar gibi ayrı süreçte koşar: /api/run/start → ``main.py --pool …``.
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Callable

from flask import Blueprint, Response, jsonify, request

import run_history
from pool.command import parse_route
from pool.core import (CATEGORIES, RISKY, SEVERITIES, TAGS, Ctx, build, load_cases, select_cases, selection_label,
                       user_cases, user_files)
from pool.runner import JOURNAL, Journal, pool_runs
from results_api import source_preview

UPLOAD_LIMIT = 50 * 1024 * 1024
_RESERVED = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)(\.|$)", re.I)      # Windows'ta dosya adı olamaz


def run_arguments(options, own_folder: Path) -> list:
    """Havuz isteğinin ``main.py`` seçenekleri. Geçersiz istekte ValueError."""
    if not isinstance(options, dict):
        raise ValueError("Geçersiz havuz isteği")
    action, run, selection = options.get("action") or "run", options.get("run") or "", options.get("selection") or ""
    if action == "clean":
        out = ["--pool-clean"]
    elif action in ("resume", "failed"):
        if not run_history.RUN_ID_RE.match(str(run)):
            raise ValueError("Geçersiz koşu kimliği")
        out = [f"--pool-{action}={run}"]
    elif action == "run" and isinstance(selection, str):
        if not select_cases(load_cases() + user_cases(own_folder), selection):
            raise ValueError("Seçime uyan mesaj yok")
        out = [f"--pool={selection}"]
    else:
        raise ValueError("Geçersiz havuz işlemi")
    if options.get("route"):
        out.append("--route=" + ":".join(parse_route(options["route"])))
    if isinstance(options.get("risky"), bool):
        out.append("--pool-risky" if options["risky"] else "--no-pool-risky")
    return out


def last_run(reports_dir) -> dict:
    """Son havuz koşusu: yarıda mı kaldı, kalan mesajı var mı?"""
    for name in pool_runs(reports_dir):
        path = run_history.runs_dir(reports_dir) / name
        journal, saved = Journal.load(path / JOURNAL), run_history.load_run(reports_dir, name) or {}
        start = journal["start"]
        if start:
            totals = run_history.totals(saved.get("results"))
            return {"run_id": name, "title": selection_label(start.get("selection")), "trial": bool(start.get("trial")),
                    "unfinished": journal["end"] is None, "left": len(start.get("codes") or []) - totals["total"], **totals}
    return {}


def _file_name(name: str) -> str:
    """Yüklenen dosyanın her işletim sisteminde geçerli adı (uzantısız)."""
    stem = re.sub(r"\.eml$", "", re.split(r"[\\/]", name)[-1], flags=re.I)
    stem = re.sub(r'[<>:"|?*\x00-\x1f]', "_", stem).strip(" .")[:100].strip(" .") or "mesaj"
    return f"_{stem}" if _RESERVED.match(stem) else stem


def _save_own(folder: Path, name: str, raw: bytes) -> str:
    """Mesajı klasöre yazar; aynı adlı başka bir dosyanın üzerine yazmaz."""
    folder.mkdir(parents=True, exist_ok=True)
    stem, number = _file_name(name), 1
    while True:
        path = folder / f"{stem}{f' ({number})' if number > 1 else ''}.eml"
        if not path.exists():
            path.write_bytes(raw)
            return path.name
        if path.read_bytes() == raw:
            return path.name
        number += 1


def create_blueprint(own_folder: Callable[[], Path], reports_dir: Callable[[], Path]) -> Blueprint:
    bp = Blueprint("pool", __name__, url_prefix="/api/pool")

    def failure(message: str, code: int = 400):
        return jsonify({"ok": False, "error": message}), code

    @bp.get("")
    def catalog():
        cases = load_cases() + user_cases(own_folder())
        counts = Counter(c.category for c in cases) + Counter(c.severity for c in cases) + Counter(t for c in cases for t in c.tags)
        return jsonify({
            "ok": True, "own_folder": str(own_folder()), "last": last_run(reports_dir()),
            "categories": [{"key": key, "name": name, "about": about, "count": counts[key]}
                           for key, (_, name, about) in CATEGORIES.items() if counts[key]],
            "severities": [{"key": key, "name": name, "count": counts[key]} for key, name in SEVERITIES.items()],
            "tags": [{"key": key, "name": name, "count": counts[key]} for key, name in TAGS.items() if counts[key]],
            "cases": [case.as_dict() for case in cases]})

    @bp.get("/last")
    def last():
        return jsonify({"ok": True, "last": last_run(reports_dir())})

    @bp.get("/source/<code>")
    def source(code):
        """Mesajın örnek hâli (adresler koşuda sizinkilerle değişir)."""
        case = next((c for c in load_cases() + user_cases(own_folder()) if c.code == code.upper()), None)
        if case is None:
            return failure("Havuzda böyle bir mesaj yok", 404)
        if RISKY in case.tags:
            return failure("Bu mesaj virüs/spam deneme dizgisi taşır; bilgisayarınızın virüs programı alarm "
                           "vermesin diye kaynağı gösterilmez.")
        raw = build(case, Ctx(case)).raw
        if request.args.get("preview"):
            return jsonify(source_preview(raw))
        return Response(raw, mimetype="application/octet-stream", headers={
            "Content-Disposition": f'attachment; filename="{case.code}.eml"', "X-Content-Type-Options": "nosniff"})

    @bp.post("/own")
    def own_add():
        request.max_content_length = UPLOAD_LIMIT
        saved, refused = [], []
        for file in request.files.getlist("file"):
            name, raw = file.filename or "", file.read()
            if name.lower().endswith(".eml") and raw.strip():
                saved.append(_save_own(own_folder(), name, raw))
            else:
                refused.append(name)
        if not saved:
            return failure("Yalnızca dolu .eml dosyaları eklenebilir" + (f": {', '.join(refused)}" if refused else ""))
        return jsonify({"ok": True, "saved": saved, "refused": refused})

    @bp.delete("/own/<code>")
    def own_delete(code):
        path = user_files(own_folder()).get(code.upper())
        if path is None:
            return failure("Böyle bir mesajınız yok", 404)
        path.unlink(missing_ok=True)
        return jsonify({"ok": True})

    return bp
