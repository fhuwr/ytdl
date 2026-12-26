import json, os, re, subprocess, sys, threading, time, urllib.request
from concurrent.futures import ThreadPoolExecutor

sys.dont_write_bytecode = True
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE, "scripts"))

import importlib.util
missing = [p for p in ("PySide6", "browser_cookie3") if not importlib.util.find_spec(p)]
if missing and not getattr(sys, "frozen", False):  # первый запуск на новой машине
    def popup(text):
        if os.name == "nt":
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, text, "ytdl", 0)
    popup("Installing: " + ", ".join(missing) + ". Press OK and wait, the window will open itself.")
    if subprocess.run([sys.executable, "-m", "pip", "install", *missing]).returncode:
        popup("Installation failed. Check the internet connection.")
        sys.exit(1)

from PySide6.QtCore import Qt, QSize, Signal
from PySide6.QtGui import QIcon, QPixmap, QTextCursor
from PySide6.QtWidgets import *
import config, tools, db, engine
from engine import CACHE, CODECS, THUMBS, db_lock, local, get_item, save_cache, cleanup

log = tools.get_logger("gui")
SETTINGS = os.path.join(config.DB_DIR, "gui_settings.json")
DEFAULTS = {"folder": config.DL_DIR, "parallel": 2, "quality": 1080, "codec": "Auto", "subs": "en,ru",
            "prefix": "%y%m%d_", "created": True, "modified": True, "newest": True, "tray": True, "autostart": False}
QUALITIES = [2160, 1440, 1080, 720, 480, 360]


def load_settings():
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            return {**DEFAULTS, **json.load(f)}
    except (OSError, ValueError):
        return dict(DEFAULTS)


def apply_settings(s):
    config.DL_DIR, config.DATE_PREFIX = s["folder"], s["prefix"]
    config.SET_CREATED, config.SET_MODIFIED = s["created"], s["modified"]
    config.MAX_HEIGHT, config.MAX_FPS = 4320, 120  # выбор делается в строке видео


def pending_updates():
    tools.update_versions_files(log)
    local_v, latest = tools.get_local_versions(), tools.get_latest_versions(log)
    names = [n for n in ("yt-dlp", "deno") if tools._up_to_date(n, local_v.get(n), latest.get(n)) == "update available"]
    if tools._ffmpeg_age_days() >= config.FFMPEG_UPDATE_INTERVAL_DAYS:
        names.append("ffmpeg")
    return ", ".join(names)


def tools_report():
    v, latest = tools.get_local_versions(), tools.get_latest_versions(log)
    lines = [f"{n}: {tools._short_version(n, v.get(n))}  (latest: {latest.get(n) or '?'})" for n in ("yt-dlp", "deno")]
    age = tools.cookies_age_days()
    lines.append(f"ffmpeg: {tools._ffmpeg_age_days():.0f} days old")
    lines.append("cookies: missing" if age is None else f"cookies: {age:.1f} days old")
    return "\n".join(lines)


class Stream:
    def __init__(self, signal): self.signal = signal
    def write(self, text): self.signal.emit(text)
    def flush(self): pass


class Settings(QDialog):
    def __init__(self, parent, s):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.resize(460, 0)
        form = QFormLayout(self)
        self.folder = QLineEdit(s["folder"])
        browse = QPushButton("Browse...")
        browse.clicked.connect(lambda: self.folder.setText(
            QFileDialog.getExistingDirectory(self, "Download folder", self.folder.text()) or self.folder.text()))
        row = QHBoxLayout(); row.addWidget(self.folder); row.addWidget(browse)
        self.parallel = QSpinBox(minimum=1, maximum=5, value=s["parallel"])
        self.quality = QComboBox(); self.quality.addItems([str(q) for q in QUALITIES])
        self.quality.setCurrentText(str(s["quality"]))
        self.codec = QComboBox(); self.codec.addItems(["Auto", *CODECS]); self.codec.setCurrentText(s["codec"])
        self.subs, self.prefix = QLineEdit(s["subs"]), QLineEdit(s["prefix"])
        self.created = QCheckBox("Set creation date to upload date", checked=s["created"])
        self.modified = QCheckBox("Set modification date to upload date", checked=s["modified"])
        self.newest = QCheckBox("Newest videos first", checked=s["newest"])
        form.addRow("Download folder", row)
        for name, w in (("Parallel downloads", self.parallel), ("Max quality (p)", self.quality),
                        ("Preferred codec", self.codec), ("Subtitle languages", self.subs),
                        ("File name prefix", self.prefix)):
            form.addRow(name, w)
        form.addRow(QLabel("Prefix: %y year, %m month, %d day; empty = no prefix"))
        self.tray = QCheckBox("Close button minimizes to tray", checked=s["tray"])
        self.autostart = QCheckBox("Start with Windows (in tray)", checked=s["autostart"])
        for w in (self.created, self.modified, self.newest, self.tray, self.autostart):
            form.addRow(w)
        form.addRow(QLabel(tools_report()))
        update = QPushButton("Save and update tools")
        update.clicked.connect(lambda: self.done(2))
        form.addRow(update)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept); buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def values(self):
        prefix = re.sub(r'[<>:"/\\|?*]', "_", self.prefix.text())
        try:
            time.strftime(prefix)
        except ValueError:
            prefix = DEFAULTS["prefix"]
        return {"folder": self.folder.text() or DEFAULTS["folder"], "parallel": self.parallel.value(),
                "quality": int(self.quality.currentText()), "codec": self.codec.currentText(),
                "subs": self.subs.text(), "prefix": prefix, "created": self.created.isChecked(),
                "modified": self.modified.isChecked(), "newest": self.newest.isChecked(),
                "tray": self.tray.isChecked(), "autostart": self.autostart.isChecked()}


class Window(QWidget):
    out = Signal(str)
    fetched = Signal(object)
    progress = Signal(str, int, str)
    ready = Signal(str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("ytdl")
        self.resize(1150, 560)
        self.s = load_settings(); apply_settings(self.s)
        self.rows, self.active, self.fetching = {}, set(), False
        self.pool = ThreadPoolExecutor(self.s["parallel"])
        self.stopped, self.procs = {}, {}
        self.quitting = False
        self.updates = QLabel()
        self.url = QLineEdit(placeholderText="Video or playlist URL")
        self.fetch_btn, settings_btn = QPushButton("Get info"), QPushButton("Settings")
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["Preview", "Title", "Quality", "Codec", "Subtitles", "Status", ""])
        self.table.setIconSize(QSize(120, 68))
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        for col, width in ((0, 160), (2, 100), (3, 80), (4, 100), (5, 190), (6, 200)):
            self.table.setColumnWidth(col, width)
        self.container = QComboBox(); self.container.addItems(["mkv", "mp4"])
        all_btn = QPushButton("Download selected")
        self.toggle = QPushButton("Console ▼", checkable=True)
        self.console = QPlainTextEdit(readOnly=True); self.console.setMaximumBlockCount(2000)
        self.console.setFixedHeight(200); self.console.hide()
        self.status = QLabel("Ready")

        box, top, bottom = QVBoxLayout(self), QHBoxLayout(), QHBoxLayout()
        for w in (self.url, self.fetch_btn, settings_btn):
            top.addWidget(w)
        for w in (self.toggle, self.status):
            bottom.addWidget(w)
        bottom.addWidget(self.updates)
        bottom.addStretch()
        remove = QPushButton("Remove selected")
        remove.clicked.connect(self.remove_selected)
        bottom.addWidget(remove)
        for w in (QLabel("Container"), self.container, all_btn):
            bottom.addWidget(w)
        box.addLayout(top); box.addWidget(self.table); box.addLayout(bottom); box.addWidget(self.console)

        self.fetch_btn.clicked.connect(self.fetch); self.url.returnPressed.connect(self.fetch)
        settings_btn.clicked.connect(self.edit_settings)
        all_btn.clicked.connect(self.download_selected)
        self.toggle.toggled.connect(self.show_console)
        self.out.connect(self.write); self.fetched.connect(self.fill); self.progress.connect(self.set_progress)
        sys.stdout = sys.stderr = Stream(self.out)
        tools.setup_logging()
        self.ready.connect(self.on_ready)
        self.show_cached()
        self.startup()

    def write(self, text):
        self.console.moveCursor(QTextCursor.End)
        self.console.insertPlainText(text)
        self.console.ensureCursorVisible()

    def show_console(self, on):
        self.toggle.setText("Console ▲" if on else "Console ▼")
        self.console.setVisible(on)
        if not self.isMaximized():
            self.resize(self.width(), self.height() + (200 if on else -200))

    def edit_settings(self):
        if self.active or self.fetching:
            self.status.setText("Wait until current tasks finish"); return
        dialog = Settings(self, self.s)
        code = dialog.exec()
        if code:
            self.s = dialog.values(); apply_settings(self.s)
            set_autostart(self.s["autostart"])
            self.pool = ThreadPoolExecutor(self.s["parallel"])
            with open(SETTINGS, "w", encoding="utf-8") as f:
                json.dump(self.s, f, indent=2)
            self.show_cached()
            if code == 2:
                self.startup(update=True)

    def prepare(self):
        if not tools.ensure_tools_exist(log):
            raise RuntimeError("tools missing, see console")
        tools.ensure_fresh_cookies(log, force=True)
        tools.start_bgutil_server(log)

    def fetch(self):
        url = self.url.text().strip()
        parsed = tools.parse_youtube_url(url)
        if self.fetching or parsed["type"] == "unknown":
            self.status.setText("Busy or unrecognized URL"); return
        self.fetching = True
        self.fetch_btn.setEnabled(False)
        self.status.setText("Getting info...")

        def job():
            try:
                self.prepare()
                ids = [parsed["id"]] if parsed["type"] == "video" else engine._run_flat_playlist(parsed["url"])
                with ThreadPoolExecutor(4) as ex:
                    self.fetched.emit(list(ex.map(get_item, dict.fromkeys(ids))))
            except Exception as e:
                log.exception("get info failed")
                self.fetched.emit(e)
        threading.Thread(target=job, daemon=True).start()

    def startup(self, update=False):
        self.fetching = True
        self.fetch_btn.setEnabled(False)
        self.status.setText("Updating tools..." if update else "Starting...")

        def job():
            text = ""
            try:
                tools.ensure_tools_exist(log)
                if update:
                    tools.action_update(force=False)
                tools.ensure_fresh_cookies(log, force=True)
                tools.start_bgutil_server(log)
                text = pending_updates()
            except Exception:
                log.exception("startup failed")
            self.ready.emit(text)
        threading.Thread(target=job, daemon=True).start()

    def on_ready(self, updates):
        self.fetching = False
        self.fetch_btn.setEnabled(True)
        self.updates.setText(f"Updates available: {updates} (Settings)" if updates else "")
        self.status.setText("Ready")

    def show_cached(self):
        self.table.setRowCount(0)
        self.rows = {}
        if CACHE:
            self.fill([get_item(v) for v in list(CACHE)])

    def refresh(self, vid):
        if vid in self.active or self.fetching:
            return
        self.fetching = True
        self.status.setText("Refreshing...")

        def job():
            try:
                self.prepare()
                self.fetched.emit([get_item(vid, True)])
            except Exception as e:
                log.exception("refresh failed")
                self.fetched.emit(e)
        threading.Thread(target=job, daemon=True).start()

    def ask_remove(self, count):
        box = QMessageBox(QMessageBox.Question, "Remove", f"Remove {count} video(s)?\n"
                          "Deleting from the database also removes the duplicate protection. Video files stay.",
                          parent=self)
        both = box.addButton("List and database", QMessageBox.DestructiveRole)
        only = box.addButton("List only", QMessageBox.AcceptRole)
        box.addButton(QMessageBox.Cancel)
        box.exec()
        return "db" if box.clickedButton() == both else "list" if box.clickedButton() == only else None

    def remove(self, vids):
        vids = [v for v in vids if v in self.rows and v not in self.active]
        mode = vids and not self.fetching and self.ask_remove(len(vids))
        if not mode:
            return
        for vid in vids:
            self.table.removeRow(self.table.row(self.rows.pop(vid)[0]))
            CACHE.pop(vid, None)
            cleanup(vid)
            tools._safe_remove(os.path.join(THUMBS, vid + ".jpg"))
        if mode == "db":
            with db_lock:
                records = db.load_jsonl()
                for vid in vids:
                    records.pop(vid, None)
                db.save_jsonl(records)
        save_cache()
        self.status.setText(f"Removed: {len(vids)}")

    def remove_selected(self):
        self.remove([v for v, row in self.rows.items() if row[0].checkState() == Qt.Checked])

    def fill(self, items):
        self.fetching = False
        self.fetch_btn.setEnabled(True)
        if isinstance(items, Exception) or not items:
            self.status.setText("Nothing received, open the console")
            return
        for vid, info, rec, thumb in items:
            if vid in self.rows:
                if vid in self.active:
                    continue
                self.table.removeRow(self.table.row(self.rows.pop(vid)[0]))
            date = rec.get("upload_date") or 0
            newest = self.s["newest"]
            n = 0
            while n < self.table.rowCount():
                other = self.table.item(n, 0).data(Qt.UserRole)
                if (date > other) if newest else (date < other):
                    break
                n += 1
            self.table.insertRow(n)
            self.add_row(n, vid, info, rec, thumb)
            if info:
                CACHE[vid] = info
        save_cache()
        self.status.setText(f"Videos in list: {len(self.rows)}")

    def stop(self, vid, mode):
        self.stopped[vid] = mode
        row = self.rows[vid]
        if vid not in self.active:  # отмена после паузы
            cleanup(vid)
            self.set_progress(vid, -1, "Cancelled")
            return
        row[4].setFormat("Stopping...")
        proc = self.procs.get(vid)
        if proc and proc.poll() is None:
            if os.name == "nt":
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
            else:
                proc.kill()


    def add_row(self, n, vid, info, rec, thumb):
        check = QTableWidgetItem()
        check.setData(Qt.UserRole, rec.get("upload_date") or 0)
        check.setCheckState(Qt.Unchecked if rec.get("downloaded") else Qt.Checked)
        pix = QPixmap()
        if thumb and pix.loadFromData(thumb):
            check.setIcon(QIcon(pix))
        date = time.strftime("%d.%m.%Y", time.localtime(rec["upload_date"])) if rec.get("upload_date") else "?"
        self.table.setItem(n, 0, check)
        self.table.setItem(n, 1, QTableWidgetItem(
            f"{rec.get('title') or vid}\n{date} · {rec.get('duration_str') or '-'}"))

        quality = QComboBox()
        found = {(min(f["height"], f.get("width") or f["height"]), round(f.get("fps") or 30))
                 for f in info.get("formats", []) if f.get("height") and f.get("vcodec") not in (None, "none")}
        for res, fps in sorted((q for q in found if q[0] >= 144), reverse=True):
            quality.addItem(f"{res}p{fps}", (res, fps))
        best = next((i for i in range(quality.count()) if quality.itemData(i)[0] <= self.s["quality"]), 0)
        quality.setCurrentIndex(best)
        codec = QComboBox()
        names = [f.get("vcodec") or "" for f in info.get("formats", [])]
        codec.addItems(["Auto"] + [k for k, rx in CODECS.items() if any(re.match(rx, v) for v in names)])
        codec.setCurrentText(self.s["codec"])

        wanted = [x.strip() for x in self.s["subs"].split(",") if x.strip()]
        manual = [k for k in info.get("subtitles") or {} if k != "live_chat"]
        auto = info.get("automatic_captions") or {}
        langs = dict.fromkeys(manual + [w for w in wanted if w in auto])
        subs, menu = QPushButton(), QMenu(self)
        for lang in langs:
            action = menu.addAction(lang if lang in manual else f"{lang} (auto)")
            action.setData(lang); action.setCheckable(True); action.setChecked(lang in wanted)

        def label(*_):
            subs.setText(",".join(a.data() for a in menu.actions() if a.isChecked()) or "none")
        menu.triggered.connect(label); label()
        subs.setMenu(menu)

        bar = QProgressBar(value=0)
        bar.setAlignment(Qt.AlignCenter)
        bar.setFormat(f"Downloaded {rec.get('quality') or ''}" if rec.get("downloaded") else
                      f"Error: {rec['error']}" if rec.get("error") else "New")
        button = QPushButton("Download")
        button.clicked.connect(lambda _=False, v=vid: self.download(v))
        pause, cancel, again = QPushButton("Pause"), QPushButton("Cancel"), QPushButton("⟳")
        again.setToolTip("Refresh info")
        again.setFixedWidth(30)
        pause.clicked.connect(lambda _=False, v=vid: self.stop(v, "pause"))
        cancel.clicked.connect(lambda _=False, v=vid: self.stop(v, "cancel"))
        again.clicked.connect(lambda _=False, v=vid: self.refresh(v))
        delete = QPushButton("✕")
        delete.setToolTip("Remove")
        delete.setFixedWidth(30)
        delete.clicked.connect(lambda _=False, v=vid: self.remove([v]))
        cell = QWidget()
        line = QHBoxLayout(cell)
        line.setContentsMargins(2, 0, 2, 0)
        for w in (button, pause, cancel, again, delete):
            line.addWidget(w)
        pause.hide()
        cancel.hide()
        if not info or info.get("live_status") in ("is_live", "is_upcoming"):
            bar.setFormat("Live/upcoming" if info else "No info")
            button.setEnabled(False)
        for col, w in enumerate((quality, codec, subs, bar, cell), 2):
            self.table.setCellWidget(n, col, w)
        self.table.setRowHeight(n, 72)
        self.rows[vid] = (check, quality, codec, menu, bar, button, pause, cancel)

    def download_selected(self):
        for vid, row in self.rows.items():
            if row[0].checkState() == Qt.Checked and row[5].isEnabled():
                self.download(vid)

    def download(self, vid):
        if vid in self.active:
            return
        check, quality, codec, menu, bar, button, pause, cancel = self.rows[vid]
        if quality.currentData() is None:
            return
        args = (vid, quality.currentData(), codec.currentText(),
                [a.data() for a in menu.actions() if a.isChecked()], self.container.currentText())
        self.active.add(vid)
        self.stopped.pop(vid, None)
        button.hide(); pause.show(); cancel.show()
        bar.setValue(0); bar.setFormat("Queued")
        self.pool.submit(engine.download, *args, self.stopped, self.procs, self.progress.emit)


    def set_progress(self, vid, value, text):
        bar, button, pause, cancel = self.rows[vid][4:8]
        if value < 0:
            self.active.discard(vid)
            paused = text == "Paused"
            button.show(); pause.hide()
            button.setText("Resume" if paused else "Download")
            cancel.setVisible(paused)
            value = 100 if text.startswith("Done") else bar.value() if paused else 0
            if text.startswith("Done"):
                self.rows[vid][0].setCheckState(Qt.Unchecked)
        bar.setValue(value)
        bar.setFormat(text)
        self.status.setText(f"Active / queued: {len(self.active)}")

    def show_window(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def quit_app(self):
        if self.active or self.fetching:
            self.show_window()
            self.status.setText("Pause or cancel downloads before exit")
            return
        self.quitting = True
        tools.stop_bgutil_server()
        QApplication.quit()

    def closeEvent(self, event):
        if self.quitting:
            return
        event.ignore()
        if self.s["tray"] and QSystemTrayIcon.isSystemTrayAvailable():
            self.hide()
        else:
            self.quit_app()


def set_autostart(on):
    if os.name != "nt":
        return
    import winreg
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run",
                        0, winreg.KEY_SET_VALUE) as key:
        if on:
            winreg.SetValueEx(key, "ytdl-gui", 0, winreg.REG_SZ,
                              (f'"{sys.executable}" --tray' if getattr(sys, "frozen", False)
                               else f'"{pythonw}" "{os.path.join(BASE, "launcher.pyw")}" --tray'))
        else:
            try:
                winreg.DeleteValue(key, "ytdl-gui")
            except FileNotFoundError:
                pass


if __name__ == "__main__":
    from PySide6.QtNetwork import QLocalServer, QLocalSocket
    app = QApplication(sys.argv)
    socket = QLocalSocket()
    socket.connectToServer("ytdl-gui")
    if socket.waitForConnected(500):  # уже запущено: та копия покажет окно
        sys.exit(0)
    tools.ensure_dirs()
    app.setQuitOnLastWindowClosed(False)
    window = Window()
    set_autostart(window.s["autostart"])  # путь мог измениться
    server = QLocalServer()
    QLocalServer.removeServer("ytdl-gui")
    server.listen("ytdl-gui")
    server.newConnection.connect(window.show_window)

    icon = app.style().standardIcon(QStyle.SP_ArrowDown)
    window.setWindowIcon(icon)
    tray, menu = QSystemTrayIcon(icon), QMenu()
    menu.addAction("Open", window.show_window)
    menu.addAction("Exit", window.quit_app)
    tray.setContextMenu(menu)
    tray.setToolTip("ytdl")
    tray.activated.connect(lambda why: why != QSystemTrayIcon.Context and window.show_window())
    tray.show()
    app.commitDataRequest.connect(lambda *_: setattr(window, "quitting", True))  # выключение Windows
    if not ("--tray" in sys.argv and QSystemTrayIcon.isSystemTrayAvailable()):
        window.show()
    sys.exit(app.exec())
