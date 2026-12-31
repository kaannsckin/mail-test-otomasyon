#!/usr/bin/env python3
"""
build_exe.py — Kurulum gerektirmeyen tek dosyalık sürümü üretir.

  pip install -r requirements.txt pyinstaller
  python scripts/build_exe.py            # dist/MailTestOtomasyon.exe ve dağıtılacak zip

PyInstaller hangi işletim sisteminde çalışırsa onun dosyasını üretir; Windows sürümünü
.github/workflows/exe.yml derler, dener (scripts/exe_check.py) ve yayımlar.
"""
import os
import sys
import zipfile
from pathlib import Path

import PyInstaller.__main__

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from paths import APP_NAME  # noqa: E402
from run_history import TOOL_VERSION  # noqa: E402

DIST, WORK = ROOT / "dist", ROOT / "build"
DATA = {"templates": "templates", "mail_test_checklist.csv": ".", "test_plan.yaml": "."}
UNUSED = ("tkinter", "PIL", "numpy", "pytest", "setuptools", "pip")

# Windows'ta dosyanın Özellikler → Ayrıntılar sekmesinde görünür.
VERSION_INFO = """VSVersionInfo(
  ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}),
  kids=[StringFileInfo([StringTable('041F04B0', [
          StringStruct('FileDescription', 'Mail Test Otomasyon'), StringStruct('ProductName', 'Mail Test Otomasyon'),
          StringStruct('FileVersion', '{text}'), StringStruct('ProductVersion', '{text}')])]),
        VarFileInfo([VarStruct('Translation', [0x041F, 1200])])])
"""


def build() -> Path:
    WORK.mkdir(exist_ok=True)
    version = WORK / "surum.txt"
    numbers = (*map(int, TOOL_VERSION.split(".")), 0)
    version.write_text(VERSION_INFO.format(numbers=numbers, text=TOOL_VERSION), encoding="utf-8")
    windows = ["--icon", str(ROOT / "scripts" / "exe.ico"), "--version-file", str(version)] if os.name == "nt" else []
    PyInstaller.__main__.run([
        str(ROOT / "exe.py"), "--name", APP_NAME, "--onefile", "--console", "--noconfirm", "--log-level", "WARN",
        "--noupx",                                        # sıkıştırılmış exe'yi virüs programları şüpheli bulur
        "--python-option", "X utf8", "--python-option", "u",   # PYTHON* ortam değişkenleri exe'de okunmaz
        "--distpath", str(DIST), "--workpath", str(WORK), "--specpath", str(WORK),
        *(arg for source, target in DATA.items() for arg in ("--add-data", f"{ROOT / source}{os.pathsep}{target}")),
        *(arg for name in UNUSED for arg in ("--exclude-module", name)), *windows])
    return DIST / (APP_NAME + (".exe" if os.name == "nt" else ""))


def pack(exe: Path) -> Path:
    """Exe ile BENIOKU.txt'yi, içinde tek klasör olan bir zip'e koyar."""
    readme = (ROOT / "scripts" / "exe-BENIOKU.txt").read_text(encoding="utf-8").replace("{SURUM}", TOOL_VERSION)
    target = DIST / f"{APP_NAME}-{'win' if os.name == 'nt' else sys.platform}-x64.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as out:
        out.write(exe, f"{APP_NAME}/{exe.name}")
        out.writestr(f"{APP_NAME}/BENIOKU.txt", readme.replace("\n", "\r\n").encode("utf-8-sig"))    # Not Defteri için
    return target


if __name__ == "__main__":
    package = pack(build())
    print(f"{package} · {package.stat().st_size / 1e6:.0f} MB")
