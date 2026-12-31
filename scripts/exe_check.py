#!/usr/bin/env python3
"""
exe_check.py — Derlenmiş tek dosyalık sürümü gerçekten çalıştırıp sınar.

  pip install psutil
  python scripts/exe_check.py dist/MailTestOtomasyon.exe

Exe'yi, adında boşluk ve Türkçe harf olan boş bir klasöre kopyalar ve bir kullanıcı gibi
sürer: arayüzü açar, ayar kaydeder, deneme ortamında senaryoları ve bütün mesaj havuzunu
koşar, koşuyu durdurur, programı kapatıp yeniden açar. Tutmayan adım varsa çıkış kodu 1'dir.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psutil

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))
failures = []

# Windows: verilen sürecin komut penceresini, çarpısına basılmış gibi kapatır.
CLOSE_WINDOW = """
import ctypes, sys
kernel, user, handle = ctypes.WinDLL("kernel32"), ctypes.WinDLL("user32"), ctypes.c_void_p
kernel.GetConsoleWindow.restype = user.GetAncestor.restype = handle
kernel.FreeConsole()
if not kernel.AttachConsole(int(sys.argv[1])):
    sys.exit("pencere bulunamadi")
window = user.GetAncestor(handle(kernel.GetConsoleWindow()), 3)       # Windows Terminal'de sahip pencere
name = ctypes.create_unicode_buffer(100)
user.GetClassNameW(handle(window), name, 100)
user.PostMessageW(handle(window), 0x10, None, None)                   # WM_CLOSE
print(name.value)
"""


def check(name: str, ok, detail="") -> bool:
    print(f"{'✅' if ok else '❌'} {name}{f' — {detail}' if detail != '' else ''}")
    if not ok:
        failures.append(name)
    return bool(ok)


def until(condition, seconds: float, every: float = 0.2):
    """``condition`` doğru olana kadar bekler; son değeri döndürür."""
    end = time.time() + seconds
    while True:
        value = condition()
        if value or time.time() > end:
            return value
        time.sleep(every)


class FakeAi:
    """Claude'un ve OpenAI uyumlu yerel sunucuların yanıt biçimini veren küçük sunucu."""

    def __init__(self):
        fake = self
        self.paths = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self._answer({"object": "list", "data": [{"id": "deneme-model", "object": "model"}]})

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                if "messages" in self.path:
                    self._answer({"id": "m", "type": "message", "role": "assistant", "model": "deneme", "stop_reason": "end_turn",
                                  "content": [{"type": "text", "text": "tamam"}], "usage": {"input_tokens": 1, "output_tokens": 1}})
                else:
                    self._answer({"choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "tamam"}}]})

            def _answer(self, body):
                fake.paths.append(self.path)
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


class Program:
    def __init__(self, exe: Path, **env):
        self.exe, self.env = exe, {**{k: v for k, v in os.environ.items() if k not in ("DATA_DIR", "PORT", "HOST")}, **env}
        self.process, self.address, self.output = None, "", []

    def start(self) -> float:
        """Arayüzü açar; açılma süresini döndürür."""
        began = time.time()
        self.address, self.output = "", []
        self.process = subprocess.Popen([str(self.exe), "--no-browser"], cwd=self.exe.parent, env=self.env, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
        threading.Thread(target=self._read, args=(self.process,), daemon=True).start()
        until(lambda: self.address or self.process.poll() is not None, 60)
        return time.time() - began

    def _read(self, process) -> None:
        for line in process.stdout:
            self.output.append(line.rstrip())
            if "http://" in line:
                self.address = line[line.index("http://"):].strip()

    def cli(self, *args, timeout=120):
        return subprocess.run([str(self.exe), *args], cwd=self.exe.parent, env=self.env, stdin=subprocess.DEVNULL,
                              capture_output=True, encoding="utf-8", errors="strict", timeout=timeout)

    def processes(self) -> list:
        """Bu exe'nin çalışan bütün süreçleri, eskiden yeniye."""
        out = []
        for process in psutil.process_iter():
            try:
                if Path(process.exe()) == self.exe and process.status() != psutil.STATUS_ZOMBIE:
                    out.append(process)
            except (psutil.Error, OSError):
                pass
        return sorted(out, key=lambda p: p.create_time())

    def close(self) -> None:
        for process in reversed(self.processes()):
            try:
                process.kill()
            except psutil.Error:
                pass
        until(lambda: not self.processes(), 10)

    def api(self, path: str, body=None):
        request = urllib.request.Request(self.address + path, method="GET" if body is None else "POST",
                                         data=None if body is None else json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"})
        try:
            with DIRECT.open(request, timeout=60) as response:
                data = response.read()
        except urllib.error.HTTPError as e:
            data = e.read()
        return json.loads(data) if path.startswith("/api/") and not path.startswith("/api/reports/") else data.decode("utf-8")

    def run(self, seconds: float = 300, **body) -> dict:
        """Deneme ortamında koşu başlatır, bitmesini bekler."""
        started = self.api("/api/run/start", {"environment": "deneme", **body})
        if not started["ok"]:
            return {"exit_code": None, "error": started["error"], "seconds": 0}
        began = time.time()
        until(lambda: not self.api("/api/run/status")["running"], seconds)
        return {**self.api("/api/run/status"), "seconds": round(time.time() - began, 1)}

    def log(self) -> str:
        return "\n".join(self.api("/api/run/logs")["lines"][-15:])


def opened_in(address: str) -> str:
    """Adresi açan tarayıcının adı."""
    for process in psutil.process_iter():
        try:
            if any(address in part for part in process.cmdline()):
                return process.name()
        except (psutil.Error, OSError):
            pass
    return ""


def unpacked() -> set:
    """Tek dosyalık exe'lerin geçici klasörde açtığı dosyalar."""
    return set(Path(tempfile.gettempdir()).glob("_MEI*"))


def main(source: Path) -> None:
    folder = Path(tempfile.mkdtemp(prefix="exe deneme ığüşöç ", dir=source.resolve().parent)).resolve()
    exe = folder / source.name
    shutil.copy2(source, exe)
    data, ai = folder / "mail-test-veri", FakeAi()
    program = Program(exe, ANTHROPIC_BASE_URL=ai.url)
    try:
        drive(program, data, ai)
    finally:
        program.close()
        if failures:
            print("\nSon çıktı:\n" + "\n".join(program.output[-30:]))
    shutil.rmtree(folder, ignore_errors=True)


def drive(program: Program, data: Path, ai: FakeAi) -> None:
    exe = program.exe

    # ── Açılış ve ayarlar ────────────────────────────────────────────
    seconds = program.start()
    if not check("Program açılıyor", program.address, f"{program.address} · {seconds:.1f} sn"):
        print("\n".join(program.output))
        return
    page = program.api("/")
    check("Arayüz sayfası geliyor, komutlar exe'ye göre", f"{exe.name} test --sandbox" in page, f"{len(page) // 1024} KB")
    check("Veri klasörü exe'nin yanında", data.is_dir(), data)
    program.api("/api/config", {"config": {name: {"username": ""} for name in ("ems", "gmail", "outlook")}})
    first = program.run(30, environment="")
    check("Hesap girilmeden başlatılan koşu durup nedenini yazıyor", first["exit_code"] == 1 and "Hesap girilmemiş" in first["error"],
          f"{first['error']} · {first['seconds']} sn")
    saved = program.api("/api/config", {"config": {"ems": {"smtp_host": "ems.ornek.test", "username": "ğüş@ornek.test", "password": "gizli-ığüşöç"},
                                                   "analysis": {"provider": "none"}}})
    check("Ayar kaydediliyor", saved["ok"] and "gizli-ığüşöç" in (data / "config.yaml").read_text(encoding="utf-8"), saved.get("error", ""))
    second = program.cli("--no-browser", timeout=60)
    check("İkinci kez açınca açık olanı gösteriyor", second.returncode == 0 and "zaten açık" in second.stdout, second.stdout.strip())

    # ── Yapay zekâ kitaplıkları ──────────────────────────────────────
    claude = program.api("/api/ai/test", {"config": {"analysis": {"provider": "claude"}, "anthropic": {"api_key": "deneme"}}})
    check("Claude bağlantısı kurulabiliyor", claude["ok"] and any("messages" in p for p in ai.paths), claude.get("error", ""))
    local = {"analysis": {"provider": "local"}, "local_ai": {"base_url": f"{ai.url}/v1", "model": "deneme-model"}}
    models, answer = program.api("/api/ai/models", {"config": local}), program.api("/api/ai/test", {"config": local})
    check("Yerel yapay zekâya bağlanılabiliyor", models.get("models") and answer["ok"], models.get("error") or answer.get("error", ""))

    # ── Deneme ortamında koşular ─────────────────────────────────────
    dry = program.run(60, dry_run=True)
    check("Bağlantı denemesi", dry["exit_code"] == 0, f"çıkış {dry['exit_code']} · {dry['seconds']} sn") or print(program.log())
    scenarios = program.run(120, combo=[0])
    totals = program.api("/api/results")["totals"]
    check("Bir yolda bütün senaryolar", scenarios["exit_code"] == 0 and totals["total"] >= 33 and not totals["failed"],
          f"{totals} · {scenarios['seconds']} sn") or print(program.log())
    pool = program.run(300, pool={"action": "run", "selection": []})
    totals = program.api("/api/results")["totals"]
    check("Bütün mesaj havuzu", pool["exit_code"] == 0 and totals["total"] > 1000 and not totals["failed"],
          f"{totals} · {pool['seconds']} sn") or print(program.log())
    reports = program.api("/api/reports")
    check("Rapor açılıyor", "<html" in program.api("/api/reports/test_report.html").lower(), f"{len(reports.get('reports', reports))} dosya")
    program.api("/api/sandbox/selftest", {})
    state = until(lambda: (lambda s: s if not s["running"] else None)(program.api("/api/sandbox/selftest")), 120) or program.api("/api/sandbox/selftest")
    check("Araç, deneme sunucusunun bütün hatalarını yakalıyor", state["rows"] and len(state["rows"]) == state["total"] and all(r["ok"] for r in state["rows"]),
          f"{sum(r['ok'] for r in state['rows'])}/{state['total']} {state['error']}")

    # ── Durdurma ve çökme ────────────────────────────────────────────
    def start_pool() -> dict:
        program.api("/api/run/start", {"environment": "deneme", "pool": {"action": "run", "selection": []}})
        return until(lambda: (lambda p: p if (p or {}).get("done", 0) > 20 else None)(program.api("/api/run/status")["progress"]), 60) or {}

    progress, began = start_pool(), time.time()
    program.api("/api/run/stop", {})
    status, took = program.api("/api/run/status"), time.time() - began
    kept = program.api("/api/results")
    check("Durdurulan koşu sonuçlarıyla birlikte kapanıyor", status["exit_code"] == 130 and took < 5 and kept["totals"]["total"] >= progress.get("done", 1),
          f"çıkış {status['exit_code']} · {took:.1f} sn · {kept['totals']['total']} sonuç · {(kept['run'] or {}).get('note', '')}")

    start_pool()
    running = program.processes()
    ui = next((p for p in running if p.pid != program.process.pid and p.parent() and p.parent().pid == program.process.pid), running[0])
    ui.kill()                                    # arayüz çöktü: koşu kendiliğinden bitmeli
    left = until(lambda: not program.processes(), 20)
    check("Arayüz çökünce koşu sahipsiz kalmıyor", left, f"{len(running)} süreçten kalan {len(program.processes())}")
    program.close()

    # ── Yeniden açılış ───────────────────────────────────────────────
    seconds = program.start()
    config = (program.api("/api/config").get("config") or {}).get("ems") or {}
    runs = program.api("/api/runs")["runs"]
    check("Yeniden açılınca ayarlar ve geçmiş duruyor", config.get("smtp_host") == "ems.ornek.test" and config.get("password") and len(runs) >= 3,
          f"{len(runs)} koşu · {seconds:.1f} sn")
    program.close()

    # ── Çift tıklama ve pencerenin çarpısı ───────────────────────────
    if os.name == "nt":
        before = unpacked()
        window = subprocess.Popen([str(exe)], cwd=exe.parent, env=program.env, creationflags=subprocess.CREATE_NEW_CONSOLE)
        program.address = "http://127.0.0.1:5000"
        browser = until(lambda: opened_in(program.address), 30)
        check("Çift tıklayınca tarayıcı açılıyor", browser, browser)
        start_pool()
        running = program.processes()
        closed = subprocess.run([sys.executable, "-c", CLOSE_WINDOW, str(window.pid)], capture_output=True, text=True)
        left = until(lambda: not program.processes(), 15)
        until(lambda: not unpacked() - before, 15)
        check("Pencere kapatılınca geride bir şey kalmıyor", closed.returncode == 0 and left and not unpacked() - before,
              f"{closed.stdout.strip()}{closed.stderr.strip()} · {len(running)} süreçten kalan {len(program.processes())} · "
              f"geçici klasör: {[p.name for p in unpacked() - before]}")
        program.close()

    # ── Komut satırı ─────────────────────────────────────────────────
    cli = program.cli("test", "--sandbox", "--scenario", "plain_text")
    check("Komut satırından koşu", cli.returncode == 0 and "Gönderildi" in cli.stdout and "TEST TAMAMLANDI" in cli.stdout,
          f"çıkış {cli.returncode}") or print(cli.stdout[-2000:], cli.stderr[-2000:])
    usage = program.cli("test", "--help").stdout
    check("Yardım metni", f"{exe.name} test" in usage and "yerel deneme ortamını kullan" in " ".join(usage.split()),
          usage.splitlines()[0][:90] if usage else "boş")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    start = time.time()
    main(Path(sys.argv[1]))
    print(f"\n{'Hepsi tamam' if not failures else 'TUTMAYAN: ' + ', '.join(failures)} · {time.time() - start:.0f} sn")
    sys.exit(1 if failures else 0)
