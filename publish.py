"""Пересборка exe, если нужна, затем commit и push. Запуск: py publish.py"""
import ast
import glob
import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCRIPTS = ROOT / "scripts"
STAMP = ROOT / ".tmp" / "build_stamp.txt"


def stamp():
    """Меняется, когда exe надо пересобрать: новые библиотеки, build.py или версия Python."""
    modules = set()
    for path in SCRIPTS.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                modules.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules.add(node.module)
    local = {p.stem for p in SCRIPTS.glob("*.py")}
    data = repr((sorted(modules - local), (ROOT / "build.py").read_text(encoding="utf-8"), sys.version))
    return hashlib.sha256(data.encode()).hexdigest()


def find_git():
    bundled = glob.glob(os.path.expandvars(r"%LOCALAPPDATA%\GitHubDesktop\app-*\resources\app\git\cmd\git.exe"))
    return shutil.which("git") or (sorted(bundled)[-1] if bundled else None)


def main():
    version = (SCRIPTS / "version.txt").read_text().strip()
    current = stamp()
    STAMP.parent.mkdir(exist_ok=True)
    if not STAMP.is_file() and (ROOT / "downloader.exe").is_file():
        STAMP.write_text(current)  # первый запуск: считаем, что exe актуален
    if not STAMP.is_file() or STAMP.read_text() != current:
        input("Нужна пересборка exe. Выйдите из программы (трей, Exit) и нажмите Enter...")
        if subprocess.run([sys.executable, str(ROOT / "build.py")]).returncode:
            sys.exit("Сборка не удалась, ничего не публикую.")
        STAMP.write_text(current)
        print("Пересобрано. Не забудьте новый релиз на GitHub.")

    git_exe = find_git()
    if not git_exe:
        sys.exit("git не найден: сделайте Commit и Push в GitHub Desktop.")

    def git(*args, **kwargs):
        return subprocess.run([git_exe, "-C", str(ROOT), *args], **kwargs)

    git("add", "-A", check=True)
    changes = git("diff", "--cached", "--stat", capture_output=True, text=True, encoding="utf-8").stdout
    if changes:
        diff = git("diff", "--cached", capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
        if re.search(r"gh[pousr]_[A-Za-z0-9]{30}|github_pat_[A-Za-z0-9_]{40}", diff):
            git("reset", "-q")
            sys.exit("В изменениях найден токен GitHub. Уберите его, ничего не опубликовано.")
        print(changes)
    else:
        print("Новых изменений нет.")
    print(f"Push отправит версию {version} всем копиям программы (кнопка Update available).")
    if input("Сначала проверьте, что всё работает. Опубликовать? [y/N] ").strip().lower() not in ("y", "д"):
        git("reset", "-q")
        sys.exit("Не опубликовано. Позже: py publish.py")
    if changes:
        git("commit", "-m", f"version {version}", check=True)
    git("push", "origin", "HEAD", check=True)
    print("Опубликовано.")


if __name__ == "__main__":
    main()
