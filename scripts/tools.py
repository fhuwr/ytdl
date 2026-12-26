#!/usr/bin/env python3
"""
core.py — shared infrastructure:
  - logging setup with rotation
  - tools management (ensure, update, version files)
  - cookies export from Firefox
  - bgutil PO Token server lifecycle
  - common utilities (sanitize, file times, url parsing, formatting)
"""

import os
import re
import sys
import glob
import json
import time
import shutil
import ctypes
import socket
import logging
import datetime
import subprocess
import tempfile
import unicodedata
import urllib.request
import urllib.error
import zipfile
from ctypes import wintypes

import config

# ==================== LOGGING ====================

_log = logging.getLogger("ytdl")


def setup_logging():
    """Configure root logger: DEBUG to file, INFO to console.
    Log file: /ytdl/logs/{yymmdd}_log.txt, keep last N."""
    config.LOGS_DIR and os.makedirs(config.LOGS_DIR, exist_ok=True)
    os.makedirs(config.LOGS_DIR, exist_ok=True)

    # Rotate: keep last N files
    existing = sorted(glob.glob(os.path.join(config.LOGS_DIR, "*_log.txt")))
    while len(existing) >= config.LOG_KEEP_FILES:
        oldest = existing.pop(0)
        try:
            os.remove(oldest)
        except OSError:
            pass

    log_name = datetime.datetime.now().strftime("%y%m%d") + "_log.txt"
    log_path = os.path.join(config.LOGS_DIR, log_name)

    logger = logging.getLogger("ytdl")
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()
    logger.propagate = False

    fmt = logging.Formatter(
        "[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s",
        "%Y-%m-%d %H:%M:%S",
    )

    fh = logging.FileHandler(log_path, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    ch = logging.StreamHandler(sys.stdout)
    ch.setLevel(getattr(logging, config.LOG_TO_CONSOLE_LEVEL, logging.INFO))
    ch.setFormatter(fmt)
    logger.addHandler(ch)

    return logger


def get_logger(name=None):
    if name:
        return logging.getLogger(f"ytdl.{name}")
    return logging.getLogger("ytdl")


# ==================== DIRS ====================

def ensure_dirs():
    for d in (
        config.TOOLS_DIR,
        config.DB_DIR,
        config.DL_DIR,
        config.DL_TMP_DIR,
        config.DL_REJECTED_DIR,
        config.LOGS_DIR,
        config.PLUGINS_DIR,
    ):
        os.makedirs(d, exist_ok=True)


# ==================== PIP PACKAGES ====================

def _pip_installed(pkg):
    """Return True if pip package importable."""
    import importlib.util
    mod = pkg.replace("-", "_")
    try:
        return importlib.util.find_spec(mod) is not None
    except Exception:
        return False


def ensure_pip_packages(log):
    """Install missing pip packages from config.PIP_PACKAGES."""
    pkgs = getattr(config, "PIP_PACKAGES", [])
    missing = [p for p in pkgs if not _pip_installed(p)]
    if not missing:
        log.debug("pip packages OK: %s", pkgs)
        return True

    log.info("Installing missing pip packages: %s", missing)
    try:
        cmd = [sys.executable, "-m", "pip", "install", "--upgrade"] + missing
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600,
                           encoding="utf-8", errors="replace")
        if r.returncode != 0:
            log.error("pip install failed rc=%s: %s", r.returncode, (r.stderr or "")[-400:])
            return False
        log.info("pip install OK: %s", missing)
        return True
    except Exception as e:
        log.error("pip install error: %s", e)
        return False


# ==================== TOOLS ====================

def tool_paths():
    return {name: os.path.join(config.TOOLS_DIR, fn) for name, fn in config.TOOL_FILES.items()}


def _download_file(url, dest, log):
    log.info("Downloading: %s", url)
    req = urllib.request.Request(url, headers={"User-Agent": "ytdl-downloader/4.0"})
    with urllib.request.urlopen(req, timeout=120) as resp, open(dest, "wb") as out:
        shutil.copyfileobj(resp, out)
    log.info("Downloaded: %s (%d bytes)", dest, os.path.getsize(dest))


def _extract_exe_from_zip(zip_path, exe_names, dest_dir, log):
    tmp_dir = os.path.join(config.TOOLS_DIR, "_extract_tmp")
    if os.path.exists(tmp_dir):
        shutil.rmtree(tmp_dir, ignore_errors=True)
    os.makedirs(tmp_dir, exist_ok=True)
    found = {}
    try:
        with zipfile.ZipFile(zip_path, "r") as z:
            z.extractall(tmp_dir)
        for root, _, files in os.walk(tmp_dir):
            for fn in files:
                low = fn.lower()
                for target in exe_names:
                    if low == target.lower():
                        found[target] = os.path.join(root, fn)
        result = {}
        for target, src in found.items():
            dst = os.path.join(dest_dir, target)
            shutil.move(src, dst)
            result[target] = dst
            log.info("Extracted: %s -> %s", target, dst)
        return result
    finally:
        if os.path.exists(tmp_dir):
            shutil.rmtree(tmp_dir, ignore_errors=True)


def ensure_tools_exist(log):
    """Download missing tools. Returns True if all present after."""
    tools = tool_paths()
    missing = [n for n, p in tools.items() if not os.path.isfile(p)]
    if not missing:
        return True

    log.info("Missing tools: %s. Downloading...", missing)
    os.makedirs(config.TOOLS_DIR, exist_ok=True)

    if "yt-dlp" in missing:
        try:
            _download_file(config.YTDLP_RELEASE_URL, tools["yt-dlp"], log)
        except Exception as e:
            log.error("yt-dlp download failed: %s", e)

    if "ffmpeg" in missing or "ffprobe" in missing:
        tmp_zip = os.path.join(config.TOOLS_DIR, "_ffmpeg_download.zip")
        try:
            _download_file(config.FFMPEG_URL, tmp_zip, log)
            _extract_exe_from_zip(tmp_zip, ["ffmpeg.exe", "ffprobe.exe"], config.TOOLS_DIR, log)
        except Exception as e:
            log.error("ffmpeg download failed: %s", e)
        finally:
            if os.path.exists(tmp_zip):
                try:
                    os.remove(tmp_zip)
                except OSError:
                    pass

    if "deno" in missing:
        tmp_zip = os.path.join(config.TOOLS_DIR, "_deno_download.zip")
        try:
            _download_file(config.DENO_ZIP_URL, tmp_zip, log)
            _extract_exe_from_zip(tmp_zip, ["deno.exe"], config.TOOLS_DIR, log)
        except Exception as e:
            log.error("deno download failed: %s", e)
        finally:
            if os.path.exists(tmp_zip):
                try:
                    os.remove(tmp_zip)
                except OSError:
                    pass

    still = [n for n, p in tools.items() if not os.path.isfile(p)]
    if still:
        log.error("Still missing: %s", still)
        return False
    return True


def _run_version(cmd, log):
    try:
        r = subprocess.run(
            cmd, capture_output=True, text=True, timeout=20,
            encoding="utf-8", errors="replace",
        )
        out = (r.stdout or r.stderr or "").strip()
        return out.splitlines()[0] if out else ""
    except Exception as e:
        log.warning("version check failed %s: %s", cmd, e)
        return ""


def read_version_file(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def write_version_file(path, value):
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(value.strip())
    except OSError:
        pass


def _load_versions_json():
    """Return dict from tools/versions.json.
    Structure: {tool: {local_version, latest_version}, cookies: {updated},
                ffmpeg: {local_version, updated}, _fetched_at: int}"""
    try:
        with open(config.VERSIONS_JSON, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {}
        return data
    except (OSError, json.JSONDecodeError):
        return {}


def _save_versions_json(data):
    try:
        os.makedirs(os.path.dirname(config.VERSIONS_JSON), exist_ok=True)
        with open(config.VERSIONS_JSON, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except OSError as e:
        log.warning("failed to write versions.json: %s", e)


def update_versions_files(log):
    """Write local versions into tools/versions.json per-tool sections."""
    tools = tool_paths()
    data = _load_versions_json()

    def set_local(tool, value):
        sec = data.get(tool, {})
        if not isinstance(sec, dict):
            sec = {}
        sec["local_version"] = value
        data[tool] = sec

    if os.path.isfile(tools["yt-dlp"]):
        v = _run_version([tools["yt-dlp"], "--version"], log)
        if v:
            set_local("yt-dlp", v)
    if os.path.isfile(tools["deno"]):
        v = _run_version([tools["deno"], "--version"], log)
        if v:
            set_local("deno", v)
    if os.path.isfile(tools["ffmpeg"]):
        v = _run_version([tools["ffmpeg"], "-version"], log)
        if v:
            set_local("ffmpeg", v)
    set_local("bgutil", config.BGUTIL_VERSION)

    if os.path.isfile(config.COOKIES_FILE):
        sec = data.get("cookies", {})
        sec["updated"] = int(os.path.getmtime(config.COOKIES_FILE))
        data["cookies"] = sec
    if os.path.isfile(tools["ffmpeg"]):
        sec = data.get("ffmpeg", {})
        sec["updated"] = int(os.path.getmtime(tools["ffmpeg"]))
        data["ffmpeg"] = sec

    _save_versions_json(data)


def get_local_versions():
    data = _load_versions_json()
    out = {}
    for tool in ("yt-dlp", "deno", "ffmpeg", "bgutil"):
        sec = data.get(tool, {})
        out[tool] = sec.get("local_version", "") if isinstance(sec, dict) else ""
    if not out["bgutil"]:
        out["bgutil"] = config.BGUTIL_VERSION
    return out


def _github_headers():
    h = {"User-Agent": "ytdl-downloader/4.0",
         "Accept": "application/vnd.github+json"}
    tok = getattr(config, "GITHUB_TOKEN", "")
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


def _tag_from_redirect(url, log):
    """HEAD releases/latest/download/... -> parse tag from Location header."""
    try:
        req = urllib.request.Request(
            url, method="HEAD",
            headers={"User-Agent": "ytdl-downloader/4.0"},
        )

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        opener = urllib.request.build_opener(NoRedirect)
        try:
            opener.open(req, timeout=30)
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308):
                loc = e.headers.get("Location", "")
                m = re.search(r"/releases/download/([^/]+)/", loc)
                if m:
                    return m.group(1)
            log.debug("redirect parse failed for %s: %s", url, e)
        return ""
    except Exception as e:
        log.debug("redirect HEAD failed for %s: %s", url, e)
        return ""


def _api_tag(url, log):
    try:
        req = urllib.request.Request(url, headers=_github_headers())
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read().decode("utf-8"))
        return data.get("tag_name", "")
    except Exception as e:
        log.warning("GitHub API failed %s: %s", url, e)
        return ""


def get_latest_versions(log, force=False):
    """Return latest tags {yt-dlp, deno, bgutil}.
    Cache in versions.json._fetched_at with TTL."""
    data = _load_versions_json()
    now = time.time()
    ttl = getattr(config, "LATEST_CACHE_TTL_HOURS", 6)
    fetched_at = data.get("_fetched_at", 0)
    fresh = (not force) and fetched_at and (now - fetched_at) / 3600 < ttl
    if fresh:
        return {
            tool: (data.get(tool, {}) or {}).get("latest_version", "")
            for tool in ("yt-dlp", "deno", "bgutil")
        }

    versions = {"yt-dlp": "", "deno": "", "bgutil": ""}
    versions["yt-dlp"] = _tag_from_redirect(
        "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe", log)
    versions["deno"] = _tag_from_redirect(
        "https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip", log)
    versions["bgutil"] = _tag_from_redirect(
        "https://github.com/Brainicism/bgutil-ytdlp-pot-provider/releases/latest/download/bgutil-ytdlp-pot-provider.zip", log)

    if not all(versions.values()):
        api_urls = {
            "yt-dlp": "https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest",
            "deno": "https://api.github.com/repos/denoland/deno/releases/latest",
            "bgutil": "https://api.github.com/repos/Brainicism/bgutil-ytdlp-pot-provider/releases/latest",
        }
        for key, url in api_urls.items():
            if versions[key]:
                continue
            versions[key] = _api_tag(url, log)

    for tool, ver in versions.items():
        sec = data.get(tool, {})
        if not isinstance(sec, dict):
            sec = {}
        sec["latest_version"] = ver
        data[tool] = sec
    data["_fetched_at"] = int(now)
    _save_versions_json(data)
    return versions


def update_ytdlp(log):
    tools = tool_paths()
    if not os.path.isfile(tools["yt-dlp"]):
        log.warning("yt-dlp missing, cannot update")
        return False
    log.info("Updating yt-dlp (nightly)...")
    try:
        r = subprocess.run(
            [tools["yt-dlp"], "--update-to", getattr(config, "YTDLP_UPDATE_CHANNEL", "stable")],
            capture_output=True, text=True, timeout=180,
            encoding="utf-8", errors="replace",
        )
        out = (r.stdout or r.stderr or "").strip()
        if out:
            log.info("yt-dlp: %s", out.splitlines()[-1])
        update_versions_files(log)
        return r.returncode == 0
    except Exception as e:
        log.error("yt-dlp update failed: %s", e)
        return False


def update_ffmpeg(log, force=False):
    """Atomic ffmpeg/ffprobe update. Keeps previous version in ffmpeg_old/.
    Skips if both files are younger than FFMPEG_UPDATE_INTERVAL_DAYS and not force."""
    tools = tool_paths()
    if not force and _ffmpeg_age_days() < config.FFMPEG_UPDATE_INTERVAL_DAYS:
        log.info("ffmpeg/ffprobe age < %dd, skipping", config.FFMPEG_UPDATE_INTERVAL_DAYS)
        return False

    log.info("Updating ffmpeg/ffprobe...")
    tmp_zip = os.path.join(config.TOOLS_DIR, "_ffmpeg_update.zip")
    tmp_new = os.path.join(config.TOOLS_DIR, "_ffmpeg_new")
    if os.path.exists(tmp_new):
        shutil.rmtree(tmp_new, ignore_errors=True)
    os.makedirs(tmp_new, exist_ok=True)

    try:
        _download_file(config.FFMPEG_URL, tmp_zip, log)
        _extract_exe_from_zip(tmp_zip, ["ffmpeg.exe", "ffprobe.exe"], tmp_new, log)
    except Exception as e:
        log.error("ffmpeg download/extract failed: %s", e)
        _safe_rmtree(tmp_new)
        _safe_remove(tmp_zip)
        return False

    new_ffmpeg = os.path.join(tmp_new, "ffmpeg.exe")
    new_ffprobe = os.path.join(tmp_new, "ffprobe.exe")
    if not (os.path.isfile(new_ffmpeg) and os.path.isfile(new_ffprobe)):
        log.error("ffmpeg.exe/ffprobe.exe not found in archive")
        _safe_rmtree(tmp_new)
        _safe_remove(tmp_zip)
        return False

    # Validate new binaries
    for exe, flag in ((new_ffmpeg, "-version"), (new_ffprobe, "-version")):
        try:
            r = subprocess.run([exe, flag], capture_output=True, text=True, timeout=30,
                               encoding="utf-8", errors="replace")
            if r.returncode != 0:
                log.error("new %s failed validation (rc=%s)", exe, r.returncode)
                _safe_rmtree(tmp_new)
                _safe_remove(tmp_zip)
                return False
        except Exception as e:
            log.error("new %s validation error: %s", exe, e)
            _safe_rmtree(tmp_new)
            _safe_remove(tmp_zip)
            return False

    # Move old -> ffmpeg_old
    os.makedirs(config.FFMPEG_OLD_DIR, exist_ok=True)
    for name in ("ffmpeg.exe", "ffprobe.exe"):
        src = os.path.join(config.TOOLS_DIR, name)
        dst = os.path.join(config.FFMPEG_OLD_DIR, name)
        if os.path.isfile(src):
            try:
                if os.path.exists(dst):
                    os.remove(dst)
                shutil.move(src, dst)
            except OSError as e:
                log.error("failed to move old %s: %s", name, e)

    # Move new -> tools
    shutil.move(new_ffmpeg, os.path.join(config.TOOLS_DIR, "ffmpeg.exe"))
    shutil.move(new_ffprobe, os.path.join(config.TOOLS_DIR, "ffprobe.exe"))

    _safe_rmtree(tmp_new)
    _safe_remove(tmp_zip)
    update_versions_files(log)
    log.info("ffmpeg/ffprobe updated")
    return True


def update_deno(log):
    tools = tool_paths()
    if not os.path.isfile(tools["deno"]):
        log.warning("deno missing, cannot update")
        return False
    log.info("Updating deno...")
    # Stop bgutil server first (deno.exe is locked by the server on Windows)
    stop_bgutil_server(log)
    try:
        r = subprocess.run(
            [tools["deno"], "upgrade"],
            capture_output=True, text=True, timeout=300,
            encoding="utf-8", errors="replace",
        )
        out = (r.stdout or r.stderr or "").strip()
        if out:
            log.info("deno: %s", out.splitlines()[-1])
        update_versions_files(log)
        return r.returncode == 0
    except Exception as e:
        log.error("deno update failed: %s", e)
        return False


def start_bgutil_retry(log):
    for _ in range(2):
        if start_bgutil_server(log):
            return True
        stop_bgutil_server(log)
        # переустановка зависимостей: ломаются, например, после переноса папки
        shutil.rmtree(os.path.join(config.BGUTIL_UNPACKED_DIR, "server", "node_modules"), ignore_errors=True)
    return False


def ensure_fresh_cookies(log, force=False):
    """Export cookies from Firefox if missing, older than COOKIES_MAX_AGE_DAYS, or force."""
    need = force or not os.path.isfile(config.COOKIES_FILE)
    if not need:
        age = (time.time() - os.path.getmtime(config.COOKIES_FILE)) / 86400
        if age < config.COOKIES_MAX_AGE_DAYS:
            log.debug("cookies.txt age %.1fd, OK", age)
            return True
        log.info("cookies.txt age %.1fd, re-exporting", age)
    else:
        log.info("Exporting fresh cookies...")

    try:
        import browser_cookie3
        source = getattr(config, "COOKIE_SOURCE", "firefox")
        if os.path.isfile(source):
            shutil.copyfile(source, config.COOKIES_FILE)
            return True
        cj = getattr(browser_cookie3, source)(domain_name="youtube.com")
        cookies = list(cj)
        if not cookies:
            log.error("no cookies found for youtube.com")
            return False
        with open(config.COOKIES_FILE, "w", encoding="utf-8") as f:
            f.write("# Netscape HTTP Cookie File\n")
            for c in cookies:
                domain = c.domain
                if domain == "youtube.com":
                    domain = ".youtube.com"
                flag = "TRUE" if domain.startswith(".") else "FALSE"
                secure = "TRUE" if c.secure else "FALSE"
                try:
                    expires = str(int(c.expires)) if c.expires else "0"
                except (TypeError, ValueError):
                    expires = "0"
                f.write(f"{domain}\t{flag}\t{c.path}\t{secure}\t{expires}\t{c.name}\t{c.value}\n")
        log.info("exported %d cookies", len(cookies))
        return True
    except Exception as e:
        log.error("cookie export failed: %s", e)
        return False


OUTPUT_HOOK = None  # GUI получает сюда строки вывода yt-dlp


def _run(cmd, **kwargs):
    if OUTPUT_HOOK is None or kwargs.get("capture_output"):
        return subprocess.run(cmd, **kwargs)
    cmd = [cmd[0], "--newline", "--encoding", "utf-8"] + cmd[1:]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          encoding="utf-8", errors="replace", **kwargs) as p:
        for line in p.stdout:
            print(line, end="")
            OUTPUT_HOOK(line)
    return subprocess.CompletedProcess(cmd, p.returncode)


def run_ytdlp(cmd, **kwargs):
    """subprocess.run для yt-dlp с отдельной копией cookies.txt."""
    if not os.path.isfile(config.COOKIES_FILE):
        return _run(cmd, **kwargs)
    fd, tmp = tempfile.mkstemp(suffix=".txt")
    os.close(fd)
    try:
        shutil.copyfile(config.COOKIES_FILE, tmp)
        cmd = [tmp if a == config.COOKIES_FILE else a for a in cmd]
        return _run(cmd, **kwargs)
    finally:
        _safe_remove(tmp)


def cookies_age_days():
    if not os.path.isfile(config.COOKIES_FILE):
        return None
    return (time.time() - os.path.getmtime(config.COOKIES_FILE)) / 86400


# ==================== BGUTIL PO TOKEN SERVER ====================

BGUTIL_SERVER_LOG = os.path.join(config.TOOLS_DIR, "bgutil_server.log")
_BGUTIL_PROC = None
_BGUTIL_JOB = None
_BGUTIL_TAIL = []  # последние строки сервера


def _is_port_open(port, host="127.0.0.1"):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(1)
    try:
        return s.connect_ex((host, port)) == 0
    finally:
        s.close()


def _create_job_object():
    if sys.platform != "win32":
        return None
    kernel32 = ctypes.windll.kernel32
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return None

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
        kernel32.CloseHandle(job)
        return None
    return job


def _ensure_bgutil_plugin(log):
    if os.path.isfile(config.BGUTIL_PLUGIN_ZIP):
        return True
    os.makedirs(config.PLUGINS_DIR, exist_ok=True)
    log.info("Downloading bgutil yt-dlp plugin zip...")
    try:
        _download_file(config.BGUTIL_PLUGIN_ZIP_URL, config.BGUTIL_PLUGIN_ZIP, log)
        return True
    except Exception as e:
        log.error("bgutil plugin download failed: %s", e)
        return False


def _ensure_bgutil_repo(log):
    server_dir = os.path.join(config.BGUTIL_UNPACKED_DIR, "server")
    if os.path.isdir(server_dir):
        return True
    os.makedirs(config.PLUGINS_DIR, exist_ok=True)
    src_zip = os.path.join(config.PLUGINS_DIR, "_bgutil_src.zip")
    tmp_dir = os.path.join(config.PLUGINS_DIR, "_bgutil_src_tmp")
    log.info("Downloading bgutil server source (zipball)...")
    try:
        _download_file(config.BGUTIL_SRC_ZIP_URL, src_zip, log)
        if os.path.exists(tmp_dir):
            shutil.rmtree(tmp_dir, ignore_errors=True)
        os.makedirs(tmp_dir, exist_ok=True)
        with zipfile.ZipFile(src_zip, "r") as z:
            z.extractall(tmp_dir)
        root = None
        for entry in os.listdir(tmp_dir):
            full = os.path.join(tmp_dir, entry)
            if os.path.isdir(full) and os.path.isdir(os.path.join(full, "server")):
                root = full
                break
        if not root:
            log.error("bgutil source: server/ not found in archive")
            return False
        if os.path.exists(config.BGUTIL_UNPACKED_DIR):
            shutil.rmtree(config.BGUTIL_UNPACKED_DIR, ignore_errors=True)
        shutil.move(root, config.BGUTIL_UNPACKED_DIR)
        log.info("bgutil source unpacked: %s", config.BGUTIL_UNPACKED_DIR)
        # verify server/src/main.ts exists
        main_ts = os.path.join(config.BGUTIL_UNPACKED_DIR, "server", "src", "main.ts")
        if not os.path.isfile(main_ts):
            # search for src/main.ts anywhere under unpacked dir
            found = None
            for r, _, fs in os.walk(config.BGUTIL_UNPACKED_DIR):
                if "main.ts" in fs and os.path.basename(r) == "src":
                    candidate = os.path.join(r, "main.ts")
                    # ensure it is inside a server/ subtree
                    if os.sep + "server" + os.sep in candidate:
                        found = candidate
                        break
            if not found:
                log.error("server/src/main.ts not found after unpack: %s", config.BGUTIL_UNPACKED_DIR)
                return False
            # relocate: move src/main.ts into server/src/
            server_src = os.path.join(config.BGUTIL_UNPACKED_DIR, "server", "src")
            os.makedirs(server_src, exist_ok=True)
            shutil.move(found, os.path.join(server_src, "main.ts"))
            log.info("relocated main.ts -> %s", server_src)
        return True
    except Exception as e:
        log.error("bgutil source download/unpack failed: %s", e)
        return False
    finally:
        _safe_remove(src_zip)
        _safe_rmtree(tmp_dir)


class _LogStream:
    """File-like wrapper that forwards write() lines to logging."""
    def __init__(self, logger, prefix="[bgutil] "):
        self._logger = logger
        self._prefix = prefix
        self._buf = ""

    def write(self, s):
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                self._logger.debug("%s%s", self._prefix, line)

    def flush(self):
        if self._buf.strip():
            self._logger.info("%s%s", self._prefix, self._buf)
            self._buf = ""


def start_bgutil_server(log):
    global _BGUTIL_PROC, _BGUTIL_JOB
    if _is_port_open(config.BGUTIL_PORT):
        log.info("bgutil server already running on %d", config.BGUTIL_PORT)
        return True
    if not _ensure_bgutil_plugin(log):
        print("  [bgutil] plugin download failed, see log")
        return False
    if not _ensure_bgutil_repo(log):
        print("  [bgutil] server source download/unpack failed, see log")
        return False
    server_dir = os.path.join(config.BGUTIL_UNPACKED_DIR, "server")
    if not os.path.isdir(server_dir):
        log.error("bgutil server dir missing: %s", server_dir)
        print(f"  [bgutil] server dir missing: {server_dir}")
        return False

    tools = tool_paths()
    node_modules = os.path.join(server_dir, "node_modules")
    if not os.path.isdir(node_modules):
        log.info("Installing bgutil server dependencies...")
        try:
            r = subprocess.run(
                [tools["deno"], "install", "--allow-scripts=npm:canvas", "--frozen"],
                cwd=server_dir, capture_output=True, text=True, timeout=600,
                encoding="utf-8", errors="replace",
            )
            if r.returncode != 0:
                log.warning("deno install rc=%s: %s", r.returncode, (r.stderr or "")[-400:])
                log.info("Trying npm install fallback...")
                r2 = subprocess.run(
                    ["npm", "install", "--production"],
                    cwd=server_dir, capture_output=True, text=True, timeout=600,
                    encoding="utf-8", errors="replace",
                )
                if r2.returncode != 0:
                    log.error("npm install failed rc=%s: %s", r2.returncode, (r2.stderr or "")[-400:])
                    print(f"  [bgutil] npm install failed rc={r2.returncode}")
                    return False
        except Exception as e:
            log.error("bgutil dependency install failed: %s", e)
            print(f"  [bgutil] dependency install failed: {e}")
            return False

    log.info("Starting bgutil HTTP server on port %d...", config.BGUTIL_PORT)
    try:
        deno_cmd = [
            tools["deno"], "run",
            "--allow-env", "--allow-net", "--allow-ffi=.", "--allow-read=.",
            "../src/main.ts", "--port", str(config.BGUTIL_PORT),
        ]
        creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        _log_stream = _LogStream(log, "[bgutil] ")
        _BGUTIL_PROC = subprocess.Popen(
            deno_cmd, cwd=os.path.join(server_dir, "node_modules"),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            creationflags=creationflags,
        )
        import threading
        def _pump(proc, stream):
            try:
                for line in proc.stdout:
                    stream.write(line)
                    _BGUTIL_TAIL.append(line.rstrip())
                    del _BGUTIL_TAIL[:-15]
            except Exception:
                pass
            finally:
                try:
                    stream.flush()
                except Exception:
                    pass
        threading.Thread(target=_pump, args=(_BGUTIL_PROC, _log_stream),
                         daemon=True).start()
        if sys.platform == "win32":
            job = _create_job_object()
            if job:
                ctypes.windll.kernel32.AssignProcessToJobObject(job, int(_BGUTIL_PROC._handle))
                _BGUTIL_JOB = job
        for _ in range(180):  # до 90 с: после включения ПК deno стартует долго
            time.sleep(0.5)
            if _BGUTIL_PROC.poll() is not None:
                break
            if _is_port_open(config.BGUTIL_PORT):
                log.info("bgutil server ready on port %d", config.BGUTIL_PORT)
                return True
        log.warning("bgutil server did not start in time")
        print("  [bgutil] server did not start", *_BGUTIL_TAIL, sep="\n    ")
        try:
            with open(BGUTIL_SERVER_LOG, "r", encoding="utf-8", errors="replace") as _f:
                _tail = _f.read()[-1500:].strip()
            if _tail:
                print("  [bgutil] last output:")
                for _line in _tail.splitlines()[-15:]:
                    print(f"    {_line}")
        except OSError:
            pass
        return False
    except Exception as e:
        log.error("bgutil server start failed: %s", e)
        print(f"  [bgutil] server start failed: {e}")
        return False


def stop_bgutil_server(log=None):
    global _BGUTIL_PROC, _BGUTIL_JOB
    if _BGUTIL_PROC is not None:
        try:
            _BGUTIL_PROC.terminate()
            _BGUTIL_PROC.wait(timeout=5)
        except Exception:
            try:
                _BGUTIL_PROC.kill()
            except Exception:
                pass
        _BGUTIL_PROC = None
    if _BGUTIL_JOB is not None:
        try:
            ctypes.windll.kernel32.CloseHandle(_BGUTIL_JOB)
        except Exception:
            pass
        _BGUTIL_JOB = None
    if log:
        log.info("bgutil server stopped")


# ==================== UTILITIES ====================

def sanitize_filename(name):
    name = unicodedata.normalize("NFKC", name)
    cleaned = [
        (" " if unicodedata.category(c) in ("So", "Sk", "Cs", "Co") else c)
        for c in name
    ]
    name = "".join(cleaned)
    name = re.sub(r'[<>:"/\\|?*]', "_", name)
    name = re.sub(r"\s+", " ", name).strip()
    name = name.strip(" ,._-")
    return name


def extract_video_id(filename):
    found = re.findall(r"\[([a-zA-Z0-9_-]{11})\]", filename)
    return found[-1] if found else None


def format_duration(seconds):
    if seconds is None:
        return ""
    s = int(seconds)
    return f"{s // 3600:02d}:{(s % 3600) // 60:02d}:{s % 60:02d}"


def format_ts(unix_ts):
    if not unix_ts:
        return ""
    return datetime.datetime.fromtimestamp(int(unix_ts)).strftime("%d.%m.%y %H:%M:%S")


def format_size_mb(size_bytes):
    if size_bytes is None:
        return ""
    return f"{size_bytes / (1024 * 1024):.1f}"


def parse_youtube_url(url):
    """Return {'type': 'video'|'playlist'|'unknown', 'id': str|None, 'url': str}."""
    url = url.strip()
    if re.fullmatch(config.YT_ID_RE, url):
        return {"type": "video", "id": url,
                "url": f"https://www.youtube.com/watch?v={url}"}

    if "list=" in url and ("watch" in url or "playlist" in url):
        m = re.search(r"[?&]list=([\w-]+)", url)
        if m:
            return {"type": "playlist", "id": m.group(1), "url": url}

    for pat in (
        r"(?:youtube\.com/watch\?v=)([\w-]{11})",
        r"(?:youtu\.be/)([\w-]{11})",
        r"(?:youtube\.com/embed/)([\w-]{11})",
        r"(?:youtube\.com/shorts/)([\w-]{11})",
        r"(?:youtube\.com/live/)([\w-]{11})",
    ):
        m = re.search(pat, url)
        if m:
            return {"type": "video", "id": m.group(1), "url": url}

    # Bare playlist id
    if re.fullmatch(r"(PL|UU|LL|FL|OL)[\w-]+", url):
        return {"type": "playlist", "id": url,
                "url": f"https://www.youtube.com/playlist?list={url}"}

    return {"type": "unknown", "id": None, "url": url}


# ==================== WINAPI FILE TIMES ====================

WINDOWS_EPOCH_OFFSET = 116444736000000000


class FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD),
                ("dwHighDateTime", wintypes.DWORD)]


def _unix_to_filetime(unix_ts):
    ft = WINDOWS_EPOCH_OFFSET + int(unix_ts) * 10000000
    return FILETIME(ft & 0xFFFFFFFF, ft >> 32)


def _filetime_to_unix(ft):
    return (((ft.dwHighDateTime << 32) | ft.dwLowDateTime) - WINDOWS_EPOCH_OFFSET) // 10000000


def set_file_times(filepath, unix_ts):
    if sys.platform != "win32":
        return False
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateFileW(filepath, 0x40000000, 0x7, None, 3, 0x80, None)
    if handle in (-1, 0):
        return False
    try:
        ft = _unix_to_filetime(unix_ts)
        return bool(kernel32.SetFileTime(
            handle, ctypes.byref(ft) if getattr(config, "SET_CREATED", True) else None, None,
            ctypes.byref(ft) if getattr(config, "SET_MODIFIED", True) else None))
    finally:
        kernel32.CloseHandle(handle)


def get_file_times(filepath):
    if sys.platform != "win32":
        return (None, None)
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateFileW(filepath, 0x80, 0x7, None, 3, 0x80, None)
    if handle in (-1, 0):
        return (None, None)
    try:
        c, a, w = FILETIME(), FILETIME(), FILETIME()
        if not kernel32.GetFileTime(handle, ctypes.byref(c), ctypes.byref(a), ctypes.byref(w)):
            return (None, None)
        return (_filetime_to_unix(c), _filetime_to_unix(w))
    finally:
        kernel32.CloseHandle(handle)


def _safe_remove(path):
    try:
        if os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass


def _safe_rmtree(path):
    try:
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass


def _ffmpeg_age_days():
    """Max age in days of ffmpeg.exe and ffprobe.exe (9999 if missing)."""
    tools = tool_paths()
    ages = []
    for k in ("ffmpeg", "ffprobe"):
        p = tools[k]
        if os.path.isfile(p):
            ages.append((time.time() - os.path.getmtime(p)) / 86400)
        else:
            ages.append(9999)
    return max(ages)


# ==================== UPDATES ====================

log = get_logger("tools")


def _normalize_version(name, v):
    """Extract comparable version string.
    deno local: 'deno 2.9.9 (stable, ...)' -> '2.9.9'
    deno latest: 'v2.9.9' -> '2.9.9'
    yt-dlp: '2026.12.12' -> '2026.12.12'
    ffmpeg: 'ffmpeg version N-...' -> 'N-...'
    bgutil: '2.0.2' -> '2.0.2'
    """
    if not v:
        return ""
    first = v.splitlines()[0].strip()
    if name == "deno":
        parts = first.split()
        if len(parts) >= 2 and parts[0].lower() == "deno":
            ver = parts[1]
        else:
            ver = first
        return ver.lstrip("v")
    if name == "ffmpeg":
        m = re.search(r"version\s+(\S+)", first)
        return m.group(1) if m else first
    if name == "yt-dlp":
        # '2026.12.12' or '2026.12.12.234567'
        return first.lstrip("v")
    if name == "bgutil":
        return first.lstrip("v")
    return first


def _short_version(name, v):
    if not v:
        return "unknown"
    first = v.splitlines()[0].strip()
    if name == "deno":
        parts = first.split()
        if len(parts) >= 2 and parts[0].lower() == "deno":
            return parts[1]
    if name == "ffmpeg":
        mm = re.search(r"version\s+(\S+)", first)
        if mm:
            return mm.group(1)[:30]
    return first[:40]


def _up_to_date(name, local, latest):
    if not local or not latest:
        return "?"
    nl = _normalize_version(name, local)
    nr = _normalize_version(name, latest)
    if not nl or not nr:
        return "?"
    return "up to date" if nl == nr else "update available"


def action_update(force=False):
    tools = tool_paths()
    ensure_tools_exist(log)

    if force:
        log.info("Force update: yt-dlp, ffmpeg, deno, cookies")
        update_ytdlp(log)
        update_ffmpeg(log, force=True)
        update_deno(log)
        ensure_fresh_cookies(log, force=True)
        start_bgutil_server(log)
        update_versions_files(log)
        return

    latest = get_latest_versions(log, force=True)
    local = get_local_versions()

    if latest.get("yt-dlp") and local.get("yt-dlp") != latest["yt-dlp"]:
        update_ytdlp(log)
    else:
        log.info("yt-dlp up to date")

    if _ffmpeg_age_days() >= config.FFMPEG_UPDATE_INTERVAL_DAYS:
        update_ffmpeg(log)
    else:
        log.info("ffmpeg up to date (age < %dd)", config.FFMPEG_UPDATE_INTERVAL_DAYS)

    if _up_to_date("deno", local.get("deno"), latest.get("deno")) == "update available":
        update_deno(log)
    else:
        log.info("deno up to date")

    c_age = cookies_age_days()
    if c_age is None or c_age >= config.COOKIES_MAX_AGE_DAYS:
        ensure_fresh_cookies(log)
    else:
        log.info("cookies up to date (%.1fd)", c_age)

    start_bgutil_server(log)
    update_versions_files(log)
