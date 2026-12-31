"""
paths.py — Program dosyalarının ve kullanıcı verisinin yeri.

Kaynak koddan çalışırken ikisi de depo klasörüdür. Tek dosyalık exe'de program
dosyaları geçici bir klasöre açılır; ayarlar ve raporlar exe'nin yanında durur.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

PROGRAM_DIR = Path(__file__).parent
FROZEN = bool(getattr(sys, "frozen", False))      # PyInstaller ile paketlenmiş exe
WINDOWS = os.name == "nt"
APP_NAME, DATA_FOLDER = "MailTestOtomasyon", "mail-test-veri"
# Kullanıcıya gösterilen komutların başı.
COMMAND = f"{Path(sys.executable).name} test" if FROZEN else "python main.py"


def writable(folder: Path) -> bool:
    """Klasörü oluşturmayı ve içine gerçekten yazmayı dener."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / ".write_probe"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _candidates() -> list:
    temporary, out = Path(tempfile.gettempdir()), []
    if os.environ.get("DATA_DIR"):
        out.append(Path(os.environ["DATA_DIR"]))
    if FROZEN:
        # Zip'in içinden çalıştırılan exe geçici klasördedir: ayarlar oraya yazılırsa kaybolur.
        beside = Path(sys.executable).resolve().parent
        if temporary.resolve() not in beside.parents:
            out.append(beside / DATA_FOLDER)
        out.append(Path(os.environ.get("LOCALAPPDATA") or Path.home()) / APP_NAME)
    elif not os.environ.get("VERCEL"):
        out.append(PROGRAM_DIR)
    return [*out, temporary / "mail_otomasyon"]


def data_dir() -> Path:
    """Yazılabilir veri klasörü (config.yaml, reports/, logs/).

    Öncelik: DATA_DIR → depo klasörü ya da exe'nin yanı → kullanıcı klasörü → geçici
    klasör. Yazılamayan aday (ör. diski olmayan sunucuda DATA_DIR=/data) uygulamayı
    düşürmez; uyarı verilip sonrakine geçilir.
    """
    candidates = _candidates()
    for folder in candidates:
        if writable(folder):
            return folder
        print(f"⚠️  Veri dizini yazılamıyor, sonraki adaya geçiliyor: {folder}")
    return candidates[-1]                         # hiçbiri yazılamıyorsa hatayı ilk yazım verir


def utf8_output() -> None:
    """Türkçe Windows'ta (cp1254) dosyaya ya da boruya yazılan emoji programı düşürmesin."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass                                  # çıktı yok ya da testte başka bir nesne


def main_command() -> list:
    """main.py'yi ayrı süreçte çalıştıran komut (exe kendini "test" ile çağırır)."""
    return [sys.executable, "test"] if FROZEN else [sys.executable, str(PROGRAM_DIR / "main.py")]


def replace(source: Path, target: Path) -> None:
    """os.replace. Windows'ta hedef o anda okunuyorsa kısa süre bekleyip yeniden dener."""
    for wait in (0.02, 0.05, 0.1, 0.2, 0.4, 0.8):
        try:
            return os.replace(source, target)
        except PermissionError:
            if not WINDOWS:
                raise
            time.sleep(wait)
    os.replace(source, target)
