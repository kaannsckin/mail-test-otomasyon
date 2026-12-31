"""
test_exe.py — Tek dosyalık sürüm: dosyaların yeri, ikinci kopya, koşuyu durdurma.

Derlenmiş exe'nin kendisini scripts/exe_check.py sınar; buradakiler kaynak koddan koşar.
"""
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import app as app_mod  # noqa: E402
import exe  # noqa: E402
import paths  # noqa: E402
import run_history  # noqa: E402
from run_output import EXIT_INTERRUPTED, PROGRESS_ENV, STOP_ENV, parse_progress  # noqa: E402


# ═══════════════════════════════════════════════════════════════════
#  Dosyaların yeri
# ═══════════════════════════════════════════════════════════════════

@pytest.fixture
def frozen(monkeypatch, tmp_path):
    """Exe gibi davranan ortam: program klasörü, geçici klasör ve kullanıcı klasörü ayrı."""
    for name in ("program", "gecici", "kullanici"):
        (tmp_path / name).mkdir()
    monkeypatch.delenv("DATA_DIR", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "kullanici"))
    monkeypatch.setattr(paths, "FROZEN", True)
    monkeypatch.setattr(paths.tempfile, "gettempdir", lambda: str(tmp_path / "gecici"))
    monkeypatch.setattr(sys, "executable", str(tmp_path / "program" / "MailTestOtomasyon.exe"))
    return tmp_path


class TestPaths:

    def test_settings_live_next_to_the_exe(self, frozen):
        assert paths.data_dir() == frozen / "program" / "mail-test-veri"

    def test_run_from_inside_a_zip_keeps_settings(self, frozen, monkeypatch):
        """Gezgin, zip'in içindeki exe'yi geçici klasöre açıp çalıştırır; orası sonra silinir."""
        monkeypatch.setattr(sys, "executable", str(frozen / "gecici" / "Temp1_paket.zip" / "MailTestOtomasyon.exe"))
        assert paths.data_dir() == frozen / "kullanici" / "MailTestOtomasyon"

    def test_read_only_program_folder(self, frozen, monkeypatch, capsys):
        writable = paths.writable
        monkeypatch.setattr(paths, "writable", lambda folder: "program" not in folder.parts and writable(folder))
        assert paths.data_dir() == frozen / "kullanici" / "MailTestOtomasyon"
        assert "yazılamıyor" in capsys.readouterr().out

    def test_exe_calls_itself_for_the_tests(self, frozen):
        assert paths.main_command() == [sys.executable, "test"]

    def test_source_uses_main_py(self):
        assert paths.main_command() == [sys.executable, str(ROOT / "main.py")]

    def test_replace_waits_for_a_reader_on_windows(self, tmp_path, monkeypatch):
        source, target, tries, real = tmp_path / "yeni", tmp_path / "eski", [], os.replace
        source.write_text("yeni", encoding="utf-8")

        def busy(a, b):
            tries.append(1)
            if len(tries) < 3:
                raise PermissionError("dosya kullanımda")
            real(a, b)
        monkeypatch.setattr(paths.os, "replace", busy)
        monkeypatch.setattr(paths.time, "sleep", lambda _s: None)
        if os.name != "nt":
            with pytest.raises(PermissionError):         # başka sistemlerde gerçek yetki hatasıdır
                paths.replace(source, target)
            tries.clear()
            monkeypatch.setattr(paths, "WINDOWS", True)
        paths.replace(source, target)
        assert target.read_text(encoding="utf-8") == "yeni" and len(tries) == 3

    def test_evidence_blocked_by_antivirus_does_not_stop_the_run(self, tmp_path):
        (tmp_path / "evidence").write_text("klasör değil", encoding="utf-8")
        saved = run_history.save_evidence(tmp_path, "abcd1234", {"sent": b"mesaj"})
        assert saved["sent"]["size"] == 5 and "file" not in saved["sent"]


# ═══════════════════════════════════════════════════════════════════
#  Arayüzü açma
# ═══════════════════════════════════════════════════════════════════

def _get(address: str) -> dict:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(address + "/api/health", timeout=10) as response:
        return json.loads(response.read())


class Ui:
    """``exe.py`` süreci; adresini yazana kadar bekler."""

    def __init__(self, data: Path, port: int):
        env = {**os.environ, "DATA_DIR": str(data), "PORT": str(port), "PYTHONUTF8": "1"}
        env.pop("HOST", None)
        self.process = subprocess.Popen([sys.executable, str(ROOT / "exe.py"), "--no-browser"], env=env, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8")
        self.lines, self.address = [], ""
        for line in self.process.stdout:
            self.lines.append(line)
            if "http://" in line:
                self.address = line[line.index("http://"):].strip()
                break

    def close(self):
        self.process.kill()
        self.process.wait(10)
        self.process.stdout.close()


@pytest.fixture
def ui(tmp_path):
    opened = []

    def start(folder: str, port: int) -> Ui:
        opened.append(Ui(tmp_path / folder, port))
        return opened[-1]
    yield start
    for one in opened:
        one.close()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class TestServe:

    def test_second_copy_shows_the_open_one(self, ui):
        port = _free_port()
        first = ui("veri", port)
        assert first.address == f"http://127.0.0.1:{port}" and _get(first.address)["ok"]
        second = ui("veri", port)
        assert second.process.wait(20) == 0
        assert second.address == first.address and "zaten açık" in second.lines[-1]

    def test_copy_with_other_data_gets_its_own_port(self, ui):
        port = _free_port()
        first, second = ui("bir", port), ui("iki", port)
        assert second.address != first.address
        assert _get(first.address)["instance"] != _get(second.address)["instance"]

    def test_other_program_on_the_port_is_not_mistaken(self):
        class Other(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"[]")

            def log_message(self, *_args):
                pass
        server = HTTPServer(("127.0.0.1", 0), Other)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        try:
            assert not app_mod.port_is_free("127.0.0.1", server.server_port)
            assert exe._open_copy(server.server_port, app_mod.INSTANCE) is False
        finally:
            server.shutdown()
            server.server_close()
        assert app_mod.port_is_free("127.0.0.1", server.server_port)

    def test_test_word_runs_main_in_the_data_folder(self, monkeypatch, tmp_path):
        import main as main_mod
        seen = {}
        monkeypatch.setenv("DATA_DIR", str(tmp_path / "veri"))
        monkeypatch.setattr(sys, "argv", ["MailTestOtomasyon.exe", "test", "--sandbox"])
        monkeypatch.setattr(main_mod, "main", lambda: seen.update(argv=sys.argv[1:], cwd=Path.cwd()))
        before = Path.cwd()
        try:
            exe.main()
        finally:
            os.chdir(before)
        assert seen == {"argv": ["--sandbox"], "cwd": tmp_path / "veri"}

    def test_error_is_shown_before_the_window_closes(self, monkeypatch, capsys):
        monkeypatch.setattr(sys, "argv", ["MailTestOtomasyon.exe"])
        monkeypatch.setattr(exe, "serve", lambda browser: (_ for _ in ()).throw(OSError("port yok")))
        monkeypatch.setattr(sys, "stdin", None)
        with pytest.raises(SystemExit) as stopped:
            exe.main()
        assert stopped.value.code == 1 and "Program açılamadı: port yok" in capsys.readouterr().out


# ═══════════════════════════════════════════════════════════════════
#  Koşuyu durdurma
# ═══════════════════════════════════════════════════════════════════

class TestStop:

    def test_run_stops_with_its_results_when_stdin_closes(self, tmp_path):
        """Arayüzdeki "Durdur" ve arayüzün çökmesi aynı yoldan geçer (Windows'ta SIGTERM yoktur)."""
        process = subprocess.Popen(
            [sys.executable, str(ROOT / "main.py"), "--sandbox", "--pool"], cwd=tmp_path, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8",
            env={**os.environ, STOP_ENV: "1", PROGRESS_ENV: "1", "PYTHONUNBUFFERED": "1"})
        output, stopped = [], 0.0
        for line in process.stdout:
            output.append(line)
            if not stopped and (parse_progress(line) or {}).get("done", 0) > 5:
                process.stdin.close()
                stopped = time.time()
        assert process.wait(10) == EXIT_INTERRUPTED, "".join(output[-20:])
        assert time.time() - stopped < 5
        data = json.loads((tmp_path / "reports" / "test_results.json").read_text(encoding="utf-8"))
        assert data["results"] and "DURDURULDU" in data["run"]["note"]

    def test_process_that_ignores_the_request_is_closed(self):
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdin=subprocess.PIPE)
        app_mod._stop_process(process, grace=0.3)
        assert process.returncode not in (None, 0)


# ═══════════════════════════════════════════════════════════════════
#  Sürüm
# ═══════════════════════════════════════════════════════════════════

class TestRelease:

    def test_version_has_release_notes(self):
        """Yayımlama adımı notları bu bölümden alır; bölüm yoksa sürüm çıkmaz."""
        text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        notes = re.search(rf"^## v{re.escape(run_history.TOOL_VERSION)}\n(.+?)(?=^## |\Z)", text, re.M | re.S)
        assert notes and len(notes[1].strip()) > 50

    def test_readme_in_the_package_names_the_real_folder(self):
        text = (ROOT / "scripts" / "exe-BENIOKU.txt").read_text(encoding="utf-8")
        assert paths.DATA_FOLDER in text and f"{paths.APP_NAME}.exe" in text and "{SURUM}" in text

    @pytest.mark.parametrize("command", ["python main.py", "MailTestOtomasyon.exe test"])
    def test_guide_shows_the_command_of_this_edition(self, monkeypatch, command):
        monkeypatch.setattr(paths, "COMMAND", command)
        page = app_mod.app.test_client().get("/").get_data(as_text=True)
        other = {"python main.py", "MailTestOtomasyon.exe test"} - {command}
        assert f"{command} --sandbox" in page and not any(o in page for o in other)
