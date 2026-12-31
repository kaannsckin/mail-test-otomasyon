# Tek dosyalık sürüm:  pyinstaller --noconfirm scripts/exe.spec   →  dist/MailTestOtomasyon.exe
# (PyInstaller hangi sistemde çalışırsa onun dosyasını üretir; Windows sürümü .github/workflows/exe.yml'de.)
import os
from pathlib import Path

ROOT = Path(SPECPATH).parent
analysis = Analysis(
    [str(ROOT / "exe.py")],
    pathex=[str(ROOT)],
    datas=[(str(ROOT / "templates"), "templates"),
           (str(ROOT / "mail_test_checklist.csv"), "."),
           (str(ROOT / "test_plan.yaml"), ".")],
    excludes=["tkinter", "PIL", "numpy", "pytest", "setuptools", "pip"],
)
EXE(
    PYZ(analysis.pure), analysis.scripts, analysis.binaries, analysis.datas,
    # Ortam değişkenleri exe'de okunmaz: UTF-8 ve tamponsuz çıktı burada açılır.
    [("X utf8", None, "OPTION"), ("u", None, "OPTION")],
    name="MailTestOtomasyon",
    icon=str(ROOT / "scripts" / "exe.ico") if os.name == "nt" else None,
    console=True,
    upx=False,                     # sıkıştırılmış exe'yi virüs programları şüpheli bulur
)
