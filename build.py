"""Сборка downloader.exe и архива для переноса. Запуск: py build.py"""
import ast, os, shutil, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCRIPTS = ROOT / "scripts"
WORK = ROOT / ".tmp" / "build"
OUT = ROOT / "release" / "ytdl"
VERSION = (SCRIPTS / "version.txt").read_text().strip()

LAUNCHER = 'import os\nimport runpy\nimport sys\n\nsys.dont_write_bytecode = True\nbase = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))\nscripts = os.path.join(base, "scripts")\nsys.path.insert(0, scripts)\nrunpy.run_path(os.path.join(scripts, "gui.py"), run_name="__main__")\n'
WORK.mkdir(parents=True, exist_ok=True)
(WORK / "launcher.pyw").write_text(LAUNCHER, encoding="utf-8")

subprocess.run([sys.executable, "-m", "pip", "install", "pyinstaller", "PySide6", "browser_cookie3"], check=True)

# скрипты лежат снаружи exe, поэтому их библиотеки перечисляем для PyInstaller сами
local = {p.stem for p in SCRIPTS.glob("*.py")}
modules = set()
for path in SCRIPTS.glob("*.py"):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
hidden = [x for m in sorted(modules) if m.split(".")[0] not in local for x in ("--hidden-import", m)]

subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--windowed",
                "--name", "downloader", "--distpath", str(WORK / "dist"), "--workpath", str(WORK / "work"),
                "--specpath", str(WORK), *hidden, str(WORK / "launcher.pyw")], check=True)

exe = WORK / "dist" / ("downloader.exe" if os.name == "nt" else "downloader")
shutil.rmtree(OUT, ignore_errors=True)
shutil.copytree(SCRIPTS, OUT / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
shutil.copy2(exe, OUT / exe.name)
shutil.copy2(exe, ROOT / exe.name)
archive = shutil.make_archive(str(ROOT / "release" / f"ytdl-v{VERSION}"), "zip", OUT.parent, OUT.name)
print(f"Готово: {ROOT / exe.name}\nАрхив для переноса: {archive}")
