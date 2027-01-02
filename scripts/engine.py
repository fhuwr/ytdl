"""Получение информации, скачивание и проверка. Без интерфейса."""
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.request

import config
import tools
import db

log = tools.get_logger("engine")
db_lock = threading.Lock()
local = threading.local()  # свой обработчик вывода и процесс у каждой загрузки


def _output(line):
    if line.strip() and "[download]" not in line:
        log.debug("yt-dlp: %s", line.rstrip())  # в файл лога
    local.hook(line)


tools.OUTPUT_HOOK = _output


class _Popen(subprocess.Popen):
    """Без окон консоли и с запоминанием процесса для паузы."""
    def __init__(self, *a, **k):
        if os.name == "nt":
            k["creationflags"] = k.get("creationflags", 0) | 0x08000000
        super().__init__(*a, **k)
        local.proc = self
        getattr(local, "on_proc", lambda p: None)(self)


subprocess.Popen = _Popen

CODECS = {"H.264": "avc1", "VP9": "vp0?9", "AV1": "av01"}
CACHE_FILE = os.path.join(config.DB_DIR, "gui_cache.json")
THUMBS = os.path.join(config.DB_DIR, "thumbs")
try:
    with open(CACHE_FILE, encoding="utf-8") as f:
        CACHE = json.load(f)
except (OSError, ValueError):
    CACHE = {}



def _ytdlp_env():
    paths = tools.tool_paths()
    env = os.environ.copy()
    env["PATH"] = (
        os.path.dirname(paths["ffmpeg"]) + os.pathsep
        + os.path.dirname(paths["deno"]) + os.pathsep
        + env.get("PATH", "")
    )
    return env


def _run_flat_playlist(url, timeout=180):
    """Return list of video IDs from a playlist URL."""
    paths = tools.tool_paths()
    cmd = [
        paths["yt-dlp"],
        "--flat-playlist",
        "--print", "%(id)s",
        "--no-warnings",
        "--cookies", config.COOKIES_FILE,
        "--js-runtimes", f"deno:{paths['deno']}",
        "--remote-components", "ejs:github",
        "--extractor-args", "youtube:player_client=web_creator,web",
        "--extractor-args",
        f"youtubepot-bgutilhttp:base_url=http://127.0.0.1:{config.BGUTIL_PORT}",
        url,
    ]
    try:
        r = tools.run_ytdlp(
            cmd, capture_output=True, text=True, timeout=timeout,
            encoding="utf-8", errors="replace", env=_ytdlp_env(),
        )
        if r.returncode != 0:
            log.warning("flat-playlist rc=%s: %s", r.returncode, (r.stderr or "")[-300:])
            return []
        ids = []
        for line in (r.stdout or "").splitlines():
            vid = line.strip()
            if re.fullmatch(r"[a-zA-Z0-9_-]{11}", vid):
                ids.append(vid)
        return ids
    except Exception as e:
        log.error("flat-playlist failed: %s", e)
        return []


def _pick(d, *keys, default=""):
    for k in keys:
        v = d.get(k)
        if v not in (None, "", "NA"):
            return v
    return default


def _record_from_ytdlp(info):
    """Build our jsonl record from a yt-dlp info dict.
    Field order: technical fields first, channel_name/title last for readability."""
    vid = info.get("id") or ""
    if not vid:
        return None

    upload_ts = info.get("timestamp")
    if not upload_ts:
        ud = info.get("upload_date")
        if ud and len(ud) == 8:
            try:
                import datetime
                upload_ts = int(datetime.datetime.strptime(ud, "%Y%m%d").timestamp())
            except ValueError:
                upload_ts = None

    duration = info.get("duration")
    try:
        duration = int(duration) if duration is not None else None
    except (TypeError, ValueError):
        duration = None

    rec = {
        "video_id": vid,
        "channel_id": _pick(info, "channel_id", default=""),
        "upload_date": upload_ts,
        "upload_date_str": tools.format_ts(upload_ts),
        "aspect_ratio": info.get("aspect_ratio"),
        "live_status": info.get("live_status") or "",
        "duration": duration,
        "duration_str": tools.format_duration(duration),
        "size_mb": None,
        "quality": None,
        "downloaded": False,
        "error": None,
        "channel_name": _pick(info, "channel", default=""),
        "title": _pick(info, "title", default=""),
    }
    return rec


def _find_file_in_dl(video_id):
    """Find file by video_id in DL_DIR (final folder)."""
    if not os.path.isdir(config.DL_DIR):
        return None
    for fn in os.listdir(config.DL_DIR):
        full = os.path.join(config.DL_DIR, fn)
        if not os.path.isfile(full):
            continue
        low = fn.lower()
        if low.endswith(".part") or ".part-frag" in low or low.endswith(".ytdl"):
            continue
        if (tools.extract_video_id(fn) == video_id
                and os.path.splitext(low)[1] in config.VIDEO_EXTENSIONS):
            return full
    return None


def _find_file_anywhere(video_id):
    """Search tmp/ then dl/."""
    p = _find_file_in_tmp(video_id)
    if p:
        return p, "tmp"
    p = _find_file_in_dl(video_id)
    if p:
        return p, "dl"
    return None, None


def _find_file_in_tmp(video_id):
    if not os.path.isdir(config.DL_TMP_DIR):
        return None
    for fn in os.listdir(config.DL_TMP_DIR):
        if re.search(r"\]\.(f[\w-]+|temp)\.\w+$", fn):
            continue
        full = os.path.join(config.DL_TMP_DIR, fn)
        if not os.path.isfile(full):
            continue
        low = fn.lower()
        if low.endswith(".part") or ".part-frag" in low or low.endswith(".ytdl"):
            continue
        if (tools.extract_video_id(fn) == video_id
                and os.path.splitext(low)[1] in config.VIDEO_EXTENSIONS):
            return full
    return None


def _wait_stable(path, checks=2, interval=1.0):
    """Wait until file size stops changing."""
    last = -1
    stable = 0
    for _ in range(30):
        try:
            cur = os.path.getsize(path)
        except OSError:
            return False
        if cur == last and cur > 0:
            stable += 1
            if stable >= checks:
                return True
        else:
            stable = 0
        last = cur
        time.sleep(interval)
    return False


def _probe(path):
    paths = tools.tool_paths()
    try:
        r = subprocess.run(
            [paths["ffprobe"], "-v", "quiet", "-print_format", "json",
             "-show_streams", "-show_format", path],
            capture_output=True, text=True, timeout=60,
            encoding="utf-8", errors="replace",
        )
        if r.returncode != 0:
            return None
        data = json.loads(r.stdout)
        has_video = has_audio = False
        height = fps = None
        for s in data.get("streams", []):
            ct = s.get("codec_type")
            disp = s.get("disposition", {})
            if ct == "video" and disp.get("attached_pic", 0) == 0:
                has_video = True
                try:
                    height = int(s.get("height")) if s.get("height") else None
                    if height and s.get("width"):
                        height = min(height, int(s["width"]))
                except (TypeError, ValueError):
                    height = None
                fps_str = s.get("r_frame_rate", "0/0")
                if "/" in fps_str:
                    p = fps_str.split("/")
                    if len(p) == 2 and int(p[1]) != 0:
                        try:
                            fps = int(round(int(p[0]) / int(p[1])))
                        except (ValueError, ZeroDivisionError):
                            fps = None
            elif ct == "audio":
                has_audio = True
        return {"has_video": has_video, "has_audio": has_audio,
                "height": height, "fps": fps}
    except Exception as e:
        log.error("ffprobe failed for %s: %s", path, e)
        return None


def _reject(video_id, filepath, reason, record):
    os.makedirs(config.DL_REJECTED_DIR, exist_ok=True)
    base = os.path.basename(filepath)
    dst = os.path.join(config.DL_REJECTED_DIR, base)
    if os.path.exists(dst):
        stem, ext = os.path.splitext(base)
        dst = os.path.join(config.DL_REJECTED_DIR, f"{stem}.{video_id}{ext}")
    try:
        shutil.move(filepath, dst)
    except OSError as e:
        log.error("[%s] failed to move rejected file: %s", video_id, e)
        dst = filepath
    log.warning("[%s] REJECTED: %s -> %s", video_id, reason, os.path.basename(dst))
    record["downloaded"] = False
    record["error"] = reason
    db.upsert_record(record)
    return dst


def verify_one(video_id):
    """Verify one video. Returns record (updated) or None if no file found."""
    records = db.load_jsonl()
    record = records.get(video_id)
    if not record:
        log.warning("[%s] not in videos.jsonl, cannot verify", video_id)
        return None

    filepath, location = _find_file_anywhere(video_id)
    if not filepath:
        log.warning("[%s] no file found in tmp/ or dl/", video_id)
        return None
    log.info("[%s] found file in %s/", video_id, location)

    log.info("[%s] verifying %s", video_id, os.path.basename(filepath))

    if not _wait_stable(filepath):
        log.warning("[%s] file size not stable, ffmpeg may still be working", video_id)
        return _reject(video_id, filepath, "file_not_stable", record)

    info = _probe(filepath)
    if not info:
        return _reject(video_id, filepath, "ffprobe_failed", record)
    if not info["has_video"]:
        return _reject(video_id, filepath, "no_video_stream", record)
    if not info["has_audio"]:
        return _reject(video_id, filepath, "no_audio_stream", record)

    h = info["height"]
    fps = info["fps"]
    if h is None or h > config.MAX_HEIGHT:
        return _reject(video_id, filepath, f"height_mismatch actual={h}", record)
    if fps is None:
        return _reject(video_id, filepath, "fps_unknown", record)
    if fps > config.MAX_FPS:
        return _reject(video_id, filepath, f"fps_mismatch actual={fps}", record)

    quality = f"{h}p{fps}" if fps else f"{h}p"

    # Rename with date prefix
    dir_name = os.path.dirname(filepath)
    base = os.path.basename(filepath)
    stem, ext = os.path.splitext(base)
    new_stem = tools.sanitize_filename(stem)
    if not new_stem:
        new_stem = video_id
    ts = record.get("upload_date")
    if ts:
        prefix = time.strftime(getattr(config, "DATE_PREFIX", "%y%m%d_"), time.localtime(ts))
        if not new_stem.startswith(prefix):
            new_stem = prefix + new_stem
    new_path = os.path.join(dir_name, new_stem + ext)
    if os.path.exists(new_path) and new_path != filepath:
        new_path = os.path.join(dir_name, f"{new_stem} ({video_id}){ext}")

    try:
        if new_path != filepath:
            os.rename(filepath, new_path)
        filepath = new_path
    except OSError as e:
        return _reject(video_id, filepath, f"rename_failed: {e}", record)

    if ts:
        tools.set_file_times(filepath, ts)

    # Move to dl/
    os.makedirs(config.DL_DIR, exist_ok=True)
    final_path = os.path.join(config.DL_DIR, os.path.basename(filepath))
    if os.path.abspath(filepath) == os.path.abspath(final_path):
        # already in dl/ (same path), nothing to move
        log.debug("[%s] already in dl/, skipping move", video_id)
    else:
        if os.path.exists(final_path):
            log.warning("[%s] destination exists, overwriting: %s", video_id, final_path)
        try:
            shutil.move(filepath, final_path)
        except OSError as e:
            return _reject(video_id, filepath, f"move_failed: {e}", record)

    if ts:
        tools.set_file_times(final_path, ts)
    size_mb = round(os.path.getsize(final_path) / (1024 * 1024), 2)
    record["downloaded"] = True
    record["path"] = final_path
    record["size_mb"] = size_mb
    record["quality"] = quality
    record["error"] = None
    db.upsert_record(record)
    log.info("[%s] OK %s -> %s", video_id, quality, os.path.basename(final_path))
    return record


def pot_args():
    return ["--extractor-args", f"youtubepot-bgutilhttp:base_url=http://127.0.0.1:{config.BGUTIL_PORT}",
            "--cookies", config.COOKIES_FILE, "--js-runtimes", f"deno:{tools.tool_paths()['deno']}",
            "--remote-components", "ejs:github"]


def fetch_one(vid):
    url = f"https://www.youtube.com/watch?v={vid}"
    # клиенты по очереди: для части видео (например 18+) стандартные не отдают форматы
    for client in (None, "tv_samsung", "tv_downgraded", "web_safari"):
        extra = ["--extractor-args", f"youtube:player_client={client}"] if client else []
        r = tools.run_ytdlp([tools.tool_paths()["yt-dlp"], "--dump-json", "--no-warnings", "--no-playlist",
                             *pot_args(), *extra, url], capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=180)
        info, thumb = {}, b""
        if r.returncode == 0 and r.stdout.strip():
            info = json.loads(r.stdout.splitlines()[0])
            break
        log.warning(f"{vid}: no info via {client or 'default'}: {r.stderr.strip()[-300:]}")
    with db_lock:
        rec = db.load_jsonl().get(vid, {})
        if info and not rec.get("downloaded"):
            rec = db.upsert_record(_record_from_ytdlp(info))
    try:
        with urllib.request.urlopen(f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg", timeout=15) as resp:
            thumb = resp.read()
    except OSError:
        pass
    return vid, info, rec, thumb


def build_cmd(vid, quality, codec, subs, container, client):
    res, fps = quality
    video = f"bv[vcodec~='^{CODECS[codec]}']+ba/bv+ba/b" if codec in CODECS else "bv+ba/b"
    sort = f"res:{res},fps:{fps}" + (",aext:m4a" if container == "mp4" else "")
    paths = tools.tool_paths()
    cmd = [paths["yt-dlp"], "--no-warnings", "--no-playlist", "-f", video, "-S", sort,
           "--ffmpeg-location", os.path.dirname(paths["ffmpeg"]), "--merge-output-format", container,
           "--remux-video", container, "--http-chunk-size", config.HTTP_CHUNK_SIZE,
           "--fragment-retries", "20", "--abort-on-unavailable-fragments", *pot_args(),
           "-o", os.path.join(config.DL_TMP_DIR, "%(title).150B [%(id)s].%(ext)s")]
    if subs:
        cmd += ["--write-subs", "--write-auto-subs", "--sub-langs", ",".join(subs), "--embed-subs", "--compat-options", "no-keep-subs"]
    if client:
        cmd += ["--extractor-args", f"youtube:player_client={client}"]
    return cmd + [f"https://www.youtube.com/watch?v={vid}"]


def save_cache():
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(CACHE, f)


def get_item(vid, force=False):
    path = os.path.join(THUMBS, vid + ".jpg")
    if vid in CACHE and not force:
        with db_lock:
            rec = db.load_jsonl().get(vid, {})
        thumb = b""
        if os.path.isfile(path):
            with open(path, "rb") as f:
                thumb = f.read()
        return vid, CACHE[vid], rec, thumb
    vid, info, rec, thumb = fetch_one(vid)
    if thumb:
        os.makedirs(THUMBS, exist_ok=True)
        with open(path, "wb") as f:
            f.write(thumb)
    if info:  # храним только то, что нужно окну
        info = {"formats": [{k: f.get(k) for k in ("height", "width", "fps", "vcodec")} for f in info.get("formats", [])],
                "subtitles": dict.fromkeys(info.get("subtitles") or {}, 0),
                "automatic_captions": dict.fromkeys(info.get("automatic_captions") or {}, 0),
                "live_status": info.get("live_status")}
    return vid, info, rec, thumb


def cleanup(vid):
    for name in os.listdir(config.DL_TMP_DIR):
        path = os.path.join(config.DL_TMP_DIR, name)
        if os.path.isfile(path) and tools.extract_video_id(name) == vid:
            tools._safe_remove(path)


def save_path(vid, path):
    with db_lock:
        rec = db.load_jsonl().get(vid)
        if rec:
            rec["path"] = path
            db.upsert_record(rec)


def find_video(vid):
    """Сохранённый путь, иначе поиск по [id] в папке загрузок и подпапках."""
    with db_lock:
        rec = db.load_jsonl().get(vid) or {}
    if os.path.isfile(rec.get("path") or ""):
        return rec["path"]
    if not rec.get("downloaded"):
        return None
    for folder, dirs, names in os.walk(config.DL_DIR):
        dirs[:] = [d for d in dirs if not d.startswith((".", "_backup")) and d not in ("tools", "scripts")]
        for name in names:
            if os.path.splitext(name)[1].lower() in config.VIDEO_EXTENSIONS and tools.extract_video_id(name) == vid:
                path = os.path.join(folder, name)
                save_path(vid, path)
                return path
    return None


def subs_of(vid):
    """Языки субтитров скачанного видео; у старых записей читаются из файла."""
    with db_lock:
        rec = db.load_jsonl().get(vid, {})
    if "subs" in rec:
        return rec["subs"]
    path = find_video(vid)
    if not path:
        return []
    try:
        r = subprocess.run([tools.tool_paths()["ffprobe"], "-v", "quiet", "-print_format", "json", "-show_streams", path],
                           capture_output=True, text=True, encoding="utf-8", timeout=30)
        short = {"eng": "en", "rus": "ru", "ukr": "uk", "deu": "de", "ger": "de", "fra": "fr", "fre": "fr",
                 "spa": "es", "jpn": "ja", "kor": "ko", "zho": "zh", "chi": "zh", "pol": "pl"}
        rec["subs"] = [short.get(s.get("tags", {}).get("language"), s.get("tags", {}).get("language", "?"))
                       for s in json.loads(r.stdout)["streams"] if s.get("codec_type") == "subtitle"]
    except Exception:
        log.exception("cannot read subtitles")
        return []
    with db_lock:
        db.upsert_record(rec)
    return rec["subs"]


def download(vid, quality, codec, subs, container, stopped, procs, report):
    stage = ["Starting"]
    clock = [None, 0.0]  # начало этапа и процент на тот момент

    def hook(line):
        if "Destination:" in line:
            clock[0] = None
            stage[0] = ("Subtitles" if re.search(r"\.(vtt|srt|ttml)\s*$", line) else
                        "Audio" if re.search(r"\.(f(139|140|249|250|251)[-\w]*\.\w+|m4a)\s*$", line) else "Video")
        m = re.search(r"\[download\]\s+([\d.]+)%", line)
        if m:
            done = float(m.group(1))
            if clock[0] is None:  # после паузы отсчёт начинается заново
                clock[:] = time.monotonic(), done
            passed = time.monotonic() - clock[0]
            text = f"{stage[0]} {int(done)}%"
            if passed > 3 and done > clock[1]:  # по средней скорости с начала этапа
                hours, rest = divmod(int(passed * (100 - done) / (done - clock[1])), 3600)
                text += " · ETA " + (f"{hours}:" if hours else "") + f"{rest // 60:02d}:{rest % 60:02d}"
            report(vid, int(done), text)
        elif "[Merger]" in line or "[EmbedSubtitle]" in line:
            report(vid, 100, "Processing")
    old_file = find_video(vid)
    local.hook = hook
    local.on_proc = lambda p: procs.__setitem__(vid, p)
    result = "Failed, see console"
    try:
        report(vid, 0, "Starting")
        tries = [(subs, c) for c in (None, "tv_samsung", "tv_downgraded", "tv", "web_safari")]
        if subs:
            tries.append(([], None))  # субтитры могут не отдаваться, видео важнее
        for wanted, client in tries:
            if vid in stopped:
                break
            if tools.run_ytdlp(build_cmd(vid, quality, codec, wanted, container, client),
                              env=dict(os.environ)).returncode == 0:
                with db_lock:
                    verify_one(vid)
                    rec = db.load_jsonl().get(vid, {})
                if rec.get("downloaded"):
                    rec["subs"], rec["downloaded_at"] = list(wanted), int(time.time())
                    with db_lock:
                        db.upsert_record(rec)
                    new_file = rec.get("path")  # при перекачке старый файл больше не нужен
                    if old_file and new_file and os.path.isfile(new_file) and os.path.isfile(old_file) \
                            and not os.path.samefile(old_file, new_file):
                        tools._safe_remove(old_file)
                    result = f"Done {rec.get('quality')}" + (" (no subs)" if subs and not wanted else "")
                else:
                    result = f"Error: {rec.get('error')}"
                break
        else:
            with db_lock:
                rec = db.load_jsonl().get(vid)
                if vid not in stopped and rec and not rec.get("downloaded"):
                    rec["error"] = "download_failed"
                    db.upsert_record(rec)
    except Exception:
        log.exception("download failed")
    local.on_proc = lambda p: None
    mode = stopped.get(vid)
    if mode and not result.startswith("Done"):
        result = "Paused" if mode == "pause" else "Cancelled"
        if mode == "cancel":
            cleanup(vid)
    report(vid, -1, result)


def existing_ids():
    """ID всех видео, лежащих в папке загрузок."""
    found = set()
    for _folder, dirs, names in os.walk(config.DL_DIR):
        dirs[:] = [d for d in dirs if not d.startswith((".", "_backup")) and d not in ("tools", "scripts")]
        found.update(tools.extract_video_id(n) for n in names
                     if os.path.splitext(n)[1].lower() in config.VIDEO_EXTENSIONS)
    return found


def add_subs(vid, langs, stopped, procs, report):
    """Скачивает только субтитры и вклеивает их в готовый файл."""
    local.hook = lambda line: None
    local.on_proc = lambda p: procs.__setitem__(vid, p)
    result = "Subtitles not added, see console"
    work = os.path.join(config.DL_TMP_DIR, "subs_" + vid)
    temp = None
    try:
        report(vid, 0, "Subtitles")
        path = find_video(vid)
        with db_lock:
            rec = db.load_jsonl().get(vid, {})
        new = [x for x in langs if x not in rec.get("subs", [])]
        if not path or not new:
            raise RuntimeError("video file not found or nothing to add")
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work)
        tools.run_ytdlp([tools.tool_paths()["yt-dlp"], "--skip-download", "--no-warnings", "--no-playlist",
                         "--write-subs", "--write-auto-subs", "--sub-langs", ",".join(new), *pot_args(),
                         "-o", os.path.join(work, "sub.%(ext)s"), f"https://www.youtube.com/watch?v={vid}"],
                        env=dict(os.environ))
        files = {x: os.path.join(work, n) for x in new for n in os.listdir(work) if n.startswith(f"sub.{x}.")}
        if not files or vid in stopped:
            raise RuntimeError("no subtitles downloaded")
        probe = subprocess.run([tools.tool_paths()["ffprobe"], "-v", "quiet", "-print_format", "json",
                                "-show_streams", path], capture_output=True, text=True, encoding="utf-8")
        have = sum(s.get("codec_type") == "subtitle" for s in json.loads(probe.stdout)["streams"])
        base, ext = os.path.splitext(path)
        temp = base + ".temp" + ext
        cmd = [tools.tool_paths()["ffmpeg"], "-y", "-v", "error", "-i", path]
        for sub in files.values():
            cmd += ["-i", sub]
        cmd += ["-map", "0"]
        for i in range(len(files)):
            cmd += ["-map", str(i + 1)]
        cmd += ["-c", "copy", "-c:s", "mov_text" if ext.lower() == ".mp4" else "srt"]
        for i, lang in enumerate(files):
            cmd += [f"-metadata:s:s:{have + i}", "language=" + lang.split("-")[0]]
        subprocess.run(cmd + [temp], check=True)
        os.replace(temp, path)
        if rec.get("upload_date"):
            tools.set_file_times(path, rec["upload_date"])
        rec["subs"] = rec.get("subs", []) + list(files)
        with db_lock:
            db.upsert_record(rec)
        result = "Done, subtitles added: " + ",".join(files)
    except Exception:
        log.exception("adding subtitles failed")
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if temp and os.path.isfile(temp):
            tools._safe_remove(temp)
    local.on_proc = lambda p: None
    report(vid, -1, result)
