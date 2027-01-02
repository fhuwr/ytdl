"""Обновление самой программы из GitHub."""
import io
import os
import shutil
import urllib.request
import zipfile

import config

REPO = "fhuwr/ytdl"
SCRIPTS = os.path.dirname(os.path.abspath(__file__))


def _get(url):
    with urllib.request.urlopen(url, timeout=30) as r:
        return r.read()


def current():
    with open(os.path.join(SCRIPTS, "version.txt"), encoding="utf-8") as f:
        return f.read().strip()


def newer():
    """Номер новой версии или пустая строка."""
    try:
        latest = _get(f"https://raw.githubusercontent.com/{REPO}/main/scripts/version.txt").decode().strip()
        key = lambda v: [int(x) for x in v.split(".")]
        return latest if key(latest) > key(current()) else ""
    except (OSError, ValueError):
        return ""


def install():
    data = _get(f"https://codeload.github.com/{REPO}/zip/refs/heads/main")
    files = {}
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for name in z.namelist():
            parts = name.split("/")
            if len(parts) == 3 and parts[1] == "scripts" and parts[2].endswith((".py", ".txt")):
                files[parts[2]] = z.read(name)
            elif len(parts) == 4 and parts[1:3] == ["scripts", "extension"] and parts[3]:
                files["extension/" + parts[3]] = z.read(name)
    if "gui.py" not in files or "version.txt" not in files:
        raise RuntimeError("unexpected archive")
    for name, body in files.items():
        if name.endswith(".py"):
            compile(body, name, "exec")  # битое обновление не ставим
    shutil.copytree(SCRIPTS, os.path.join(config.DL_TMP_DIR, "app_backup"), dirs_exist_ok=True)
    os.makedirs(os.path.join(SCRIPTS, "extension"), exist_ok=True)
    for name, body in files.items():
        with open(os.path.join(SCRIPTS, name), "wb") as f:
            f.write(body)
