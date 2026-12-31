"""
sandbox_api.py — Deneme ortamının arayüz uçları (/api/sandbox/*).

Sunucu Flask sürecinin içinde, iş parçacıklarında çalışır; testler her zamanki
gibi ayrı süreçte (``main.py --sandbox=PORTLAR``) koşar ve ona bağlanır.
"""
from __future__ import annotations

import json
import subprocess
import threading
from typing import Callable, Optional

from flask import Blueprint, Response, jsonify, request

import sandbox_faults
from sandbox_server import DEFAULT_PORTS, INBOX, Sandbox

SELFTEST_TIMEOUT = 180


class SandboxManager:
    """Tek deneme ortamı + tek "aracı sına" işi."""

    def __init__(self, command: Callable[[], list], popen_options: Callable[[], dict]):
        self.sandbox = Sandbox(DEFAULT_PORTS)
        self._command, self._popen_options = command, popen_options
        self._lock = threading.Lock()
        self.selftest = {"running": False, "rows": [], "total": 0, "error": ""}

    def ensure_started(self) -> Sandbox:
        with self._lock:
            return self.sandbox.start()

    def stop(self) -> None:
        with self._lock:
            self.sandbox.stop()

    def run_arguments(self) -> list:
        """``main.py`` için ek seçenekler: çalışan ortamın portları ve açık hatalar."""
        ports = self.ensure_started().ports
        labels = [sandbox_faults.FAULTS[key].label for key in self.sandbox.faults.active()]
        return [f"--sandbox={ports['smtp']},{ports['imap']},{ports['pop3']}",
                *([f"--label=Hata: {', '.join(labels)}"] if labels else [])]

    def start_selftest(self) -> bool:
        from sandbox_selftest import CASES
        with self._lock:
            if self.selftest["running"]:
                return False
            self.selftest = state = {"running": True, "rows": [], "total": len(CASES), "error": ""}
        threading.Thread(target=self._selftest, args=(state,), daemon=True).start()
        return True

    def _selftest(self, state: dict) -> None:
        other = []
        try:
            process = subprocess.Popen(
                [*self._command(), "--self-test=json"], stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                **self._popen_options())
            timer = threading.Timer(SELFTEST_TIMEOUT, process.kill)
            timer.start()
            try:
                for line in process.stdout:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        row = None
                    if isinstance(row, dict) and "ok" in row:
                        state["rows"].append(row)
                    elif line.strip():
                        other.append(line.strip())
                process.wait()
            finally:
                timer.cancel()
            if len(state["rows"]) < state["total"]:
                state["error"] = "Sınama yarıda kaldı: " + (" ".join(other[-3:]) or "ayrıntı yok")[:500]
        except OSError as e:
            state["error"] = f"Sınama başlatılamadı: {e}"
        finally:
            state["running"] = False


def create_blueprint(manager: SandboxManager, json_body: Callable[[], dict],
                     unavailable: Callable[[], bool]) -> Blueprint:
    bp = Blueprint("sandbox", __name__, url_prefix="/api/sandbox")
    sandbox = manager.sandbox

    def failure(message: str, code: int = 400):
        return jsonify({"ok": False, "error": message}), code

    @bp.before_request
    def _serverless_guard() -> Optional[tuple]:
        if unavailable():
            return failure("Deneme ortamı bu platformda (Vercel/serverless) çalışmaz; "
                           "aracı kendi bilgisayarınızda ya da bir sunucuda çalıştırın.")
        return None

    @bp.get("")
    def status():
        return jsonify({"ok": True, **sandbox.summary(), "catalog": sandbox_faults.catalog()})

    @bp.post("/start")
    def start():
        try:
            manager.ensure_started()
        except OSError as e:
            return failure(f"Deneme ortamı açılamadı: {e}", 500)
        return jsonify({"ok": True, **sandbox.summary()})

    @bp.post("/stop")
    def stop():
        manager.stop()
        return jsonify({"ok": True, **sandbox.summary()})

    @bp.post("/reset")
    def reset():
        sandbox.reset()
        return jsonify({"ok": True, **sandbox.summary()})

    @bp.post("/faults")
    def faults():
        body = json_body()
        if body.get("clear") is True:
            sandbox.faults.clear()
        else:
            try:
                sandbox.faults.set(str(body.get("key") or ""), body.get("enabled") is True,
                                   body.get("value"), body.get("every") or 1)
            except ValueError as e:
                return failure(str(e))
        return jsonify({"ok": True, "faults": sandbox.faults.active()})

    @bp.get("/messages")
    def messages():
        address = request.args.get("address", "")
        if sandbox.mailbox(address) is None:
            return failure("Böyle bir deneme kutusu yok", 404)
        return jsonify({"ok": True, "messages": sandbox.messages(
            address, request.args.get("folder", INBOX))})

    @bp.get("/raw")
    def raw():
        uid = request.args.get("uid", type=int) or 0
        data = sandbox.raw(request.args.get("address", ""), request.args.get("folder", INBOX), uid)
        if data is None:
            return failure("Mesaj bulunamadı", 404)
        # Düz metin olarak ve indirilerek: mesajdaki HTML tarayıcıda çalışmasın.
        return Response(data, mimetype="application/octet-stream", headers={
            "Content-Disposition": f'attachment; filename="deneme-{uid}.eml"',
            "X-Content-Type-Options": "nosniff"})

    @bp.post("/selftest")
    def selftest_start():
        if not manager.start_selftest():
            return failure("Sınama zaten sürüyor")
        return jsonify({"ok": True, **manager.selftest})

    @bp.get("/selftest")
    def selftest_status():
        return jsonify({"ok": True, **manager.selftest})

    return bp
