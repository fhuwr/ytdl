#!/usr/bin/env python3
"""
config.py — all constants for the yt-dlp downloader suite.
"""

import os

# ==================== PATHS ====================

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
TOOLS_DIR = os.path.join(ROOT_DIR, "tools")
DB_DIR = os.path.join(ROOT_DIR, "db")
DL_DIR = ROOT_DIR
DL_TMP_DIR = os.path.join(ROOT_DIR, ".tmp")
DL_REJECTED_DIR = os.path.join(DL_TMP_DIR, "rejected")
LOGS_DIR = os.path.join(ROOT_DIR, "logs")

VIDEOS_JSONL = os.path.join(DB_DIR, "videos.jsonl")
FORMATS_JSON = os.path.join(DB_DIR, "formats.json")

COOKIES_FILE = os.path.join(TOOLS_DIR, "cookies.txt")
FFMPEG_OLD_DIR = os.path.join(TOOLS_DIR, "ffmpeg_old")

PLUGINS_DIR = os.path.join(TOOLS_DIR, "yt-dlp-plugins")
BGUTIL_PLUGIN_ZIP = os.path.join(PLUGINS_DIR, "bgutil-ytdlp-pot-provider.zip")
BGUTIL_UNPACKED_DIR = os.path.join(PLUGINS_DIR, "bgutil-ytdlp-pot-provider")

# ==================== TOOLS ====================

TOOL_FILES = {
    "yt-dlp": "yt-dlp.exe",
    "ffmpeg": "ffmpeg.exe",
    "ffprobe": "ffprobe.exe",
    "deno": "deno.exe",
}

YTDLP_RELEASE_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe"
FFMPEG_URL = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip"
DENO_ZIP_URL = "https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip"

YTDLP_VERSION_FILE = os.path.join(TOOLS_DIR, "yt-dlp.version.txt")
FFMPEG_VERSION_FILE = os.path.join(TOOLS_DIR, "ffmpeg.version.txt")
DENO_VERSION_FILE = os.path.join(TOOLS_DIR, "deno.version.txt")
BGUTIL_VERSION_FILE = os.path.join(TOOLS_DIR, "bgutil.version.txt")
VERSIONS_JSON = os.path.join(TOOLS_DIR, "versions.json")

# ==================== UPDATE INTERVALS ====================

FFMPEG_UPDATE_INTERVAL_DAYS = 30
COOKIES_MAX_AGE_DAYS = 7
FORMATS_CACHE_MAX_AGE_DAYS = 7

# ==================== BGUTIL ====================

BGUTIL_VERSION = "2.0.2"
BGUTIL_PORT = 4416
BGUTIL_SRC_ZIP_URL = (
    f"https://api.github.com/repos/Brainicism/bgutil-ytdlp-pot-provider/zipball/{BGUTIL_VERSION}"
)
BGUTIL_PLUGIN_ZIP_URL = (
    f"https://github.com/Brainicism/bgutil-ytdlp-pot-provider/releases/download/"
    f"{BGUTIL_VERSION}/bgutil-ytdlp-pot-provider.zip"
)

# ==================== UPDATE CHANNEL ====================

YTDLP_UPDATE_CHANNEL = "stable"  # "stable" or "nightly"

# ==================== GITHUB ====================

GITHUB_TOKEN = ""
LATEST_CACHE_TTL_HOURS = 6

# ==================== DOWNLOAD SETTINGS ====================

MERGE_FORMAT = "mkv"
HTTP_CHUNK_SIZE = "10M"
MAX_HEIGHT = 1080
MAX_FPS = 60

# Preferred player clients, most stable first.
# When several clients offer the same best quality, the one earlier in this list wins.
CLIENT_PRIORITY = [
    # Working download clients first (verified: tv_samsung, tv_downgraded)
    "tv_samsung",
    "tv_downgraded",
    "tv",
    "tv_simply",
    "web",
    "web_safari",
    "mweb",
    "ios",
    "android",
    # Probe-only / often 403 on download: keep at end as fallback
    "web_creator",
    "web_embedded",
    "web_music",
    "ios_music",
    "android_vr",
]  # patch12: reordered


# Clients that require a PO Token (served by bgutil).
CLIENTS_NEED_POTOKEN = {"web", "web_creator", "web_safari", "mweb"}

# ==================== PIP DEPENDENCIES ====================

PIP_PACKAGES = ["browser_cookie3"]

# ==================== LOGGING ====================

LOG_LEVEL = "DEBUG"
LOG_TO_CONSOLE_LEVEL = "INFO"
LOG_KEEP_FILES = 10

# ==================== VIDEO ====================

VIDEO_EXTENSIONS = {
    ".mp4", ".mkv", ".avi", ".ts", ".flv",
    ".webm", ".m4v", ".mov", ".mpg", ".mpeg",
}

# ==================== URL PARSING ====================

YT_ID_RE = r"^[a-zA-Z0-9_-]{11}$"

# плейлист для пустого ввода в консоли (виден в репозитории)
DEFAULT_PLAYLIST_URL = ""
