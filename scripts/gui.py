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

from PySide6.QtCore import Qt, QSize, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QIcon, QPixmap, QTextCursor
from PySide6.QtWidgets import *
import config, tools, db, engine, updater
try:
    import server  # старому exe нужна пересборка
except ImportError:
    server = None
from engine import CACHE, CODECS, THUMBS, db_lock, local, get_item, save_cache, cleanup

log = tools.get_logger("gui")
SETTINGS = os.path.join(config.DB_DIR, "gui_settings.json")
DEFAULTS = {"folder": config.DL_DIR, "parallel": 2, "quality": 1080, "codec": "Auto", "subs": "en,ru",
            "prefix": "%y%m%d_", "created": True, "modified": True, "newest": True, "tray": True, "autostart": False,
            "thumbs": True, "playlist": "", "cookies": "firefox", "container": "mkv", "dblclick": "Do nothing", "ext": "Download"}
WINDOW_FILE = os.path.join(config.DB_DIR, "gui_window.json")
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
    config.COOKIE_SOURCE = s["cookies"]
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


class Status(QStackedWidget):
    """Текст, а во время загрузки полоса прогресса."""
    def __init__(self):
        super().__init__()
        self.label = QLabel(alignment=Qt.AlignCenter)
        self.stage, self.bar = QLabel(alignment=Qt.AlignCenter), QProgressBar(alignment=Qt.AlignCenter)
        self.bar.setFixedHeight(15)
        self.bar.setTextVisible(False)  # проценты пишутся в верхней строке
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(4, 0, 4, 0)
        box.setSpacing(2)
        box.addStretch()
        box.addWidget(self.stage)
        box.addWidget(self.bar)
        box.addStretch()
        self.addWidget(self.label)
        self.addWidget(page)

    def setFormat(self, text):
        text = text.replace(" %p%", "")
        self.label.setText(text)
        self.stage.setText(text)

    def format(self): return self.label.text()
    def setValue(self, value): self.bar.setValue(value)
    def value(self): return self.bar.value()
    def set_active(self, on): self.setCurrentIndex(int(on))


def middle(widget):
    """Виджет обычной высоты по центру ячейки."""
    widget.setFixedHeight(QPushButton("x").sizeHint().height())
    cell = QWidget()
    box = QHBoxLayout(cell)
    box.setContentsMargins(2, 0, 2, 0)
    box.addWidget(widget, alignment=Qt.AlignVCenter)
    return cell


def version_line(name):
    have = tools._normalize_version(name, tools.get_local_versions().get(name))
    last = tools._normalize_version(name, tools.get_latest_versions(log).get(name))
    if have and last and have != last:
        return f'{have} -> <span style="color:#2e9d40">{last}</span>'
    return f"{have or 'unknown'}  {'up to date' if have and last else ''}"


class Rows(QStyledItemDelegate):
    """Подсветка всей строки и тонкая линия между строками."""
    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        option.state &= ~(QStyle.State_MouseOver | QStyle.State_Selected | QStyle.State_HasFocus)

    def paint(self, painter, option, index):
        if index.row() == getattr(self.parent(), "hover_row", -1):
            painter.fillRect(option.rect, QColor(128, 128, 128, 45))
        super().paint(painter, option, index)
        painter.save()
        painter.setPen(QColor(128, 128, 128, 70))
        painter.drawLine(option.rect.bottomLeft(), option.rect.bottomRight())
        painter.restore()


class Stream:
    def __init__(self, signal): self.signal = signal
    def write(self, text): self.signal.emit(text)
    def flush(self): pass


class Settings(QDialog):
    def __init__(self, parent, s, busy=False):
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
        self.container = QComboBox()
        self.container.addItems(["mkv", "mp4"])
        self.container.setCurrentText(s["container"])
        self.dblclick = QComboBox()
        self.dblclick.addItems(["Do nothing", "Open video", "Open file location"])
        self.dblclick.setCurrentText(s["dblclick"])
        self.ext = QComboBox()
        self.ext.addItems(["Download", "Add to list only"])
        self.ext.setCurrentText(s["ext"])
        self.subs, self.prefix = QLineEdit(s["subs"]), QLineEdit(s["prefix"])
        self.created = QCheckBox("Set creation date to upload date", checked=s["created"])
        self.modified = QCheckBox("Set modification date to upload date", checked=s["modified"])
        self.newest = QCheckBox("Newest videos first", checked=s["newest"])
        form.addRow("Download folder", row)
        for name, w in (("Parallel downloads", self.parallel), ("Max quality (p)", self.quality),
                        ("Preferred codec", self.codec), ("Container", self.container), ("Double-click on title", self.dblclick), ("Browser button", self.ext), ("Subtitle languages", self.subs),
                        ("File name prefix", self.prefix)):
            form.addRow(name, w)
        form.addRow(QLabel("Prefix: %y year, %m month, %d day; empty = no prefix"))
        self.tray = QCheckBox("Close button minimizes to tray", checked=s["tray"])
        self.autostart = QCheckBox("Start with Windows (in tray)", checked=s["autostart"])
        self.thumbs = QCheckBox("Show thumbnails", checked=s["thumbs"])
        for w in (self.created, self.modified, self.newest, self.tray, self.autostart, self.thumbs):
            form.addRow(w)
        self.playlist = QLineEdit(s["playlist"])
        self.cookies = QComboBox(editable=True)
        self.cookies.addItems(["firefox", "chrome", "edge", "brave", "opera", "vivaldi"])
        self.cookies.setCurrentText(s["cookies"])
        pick = QPushButton("File...")
        pick.clicked.connect(lambda: self.cookies.setCurrentText(
            QFileDialog.getOpenFileName(self, "cookies.txt", "", "*.txt")[0] or self.cookies.currentText()))
        source = QHBoxLayout()
        source.addWidget(self.cookies, 1)
        source.addWidget(pick)
        form.addRow("Default playlist", self.playlist)
        form.addRow("Cookies from", source)
        for name in ("yt-dlp", "deno"):
            form.addRow(name, QLabel(version_line(name)))
        age = tools.cookies_age_days()
        for name, text, code in (("ffmpeg", f"{tools._ffmpeg_age_days():.0f} days old", 3),
                                 ("cookies", "missing" if age is None else f"{age:.1f} days old", 4)):
            line, button = QHBoxLayout(), QPushButton("Update")
            button.clicked.connect(lambda _=False, c=code: self.done(c))
            line.addWidget(QLabel(text), 1)
            line.addWidget(button)
            form.addRow(name, line)
        update = QPushButton("Save and update tools")
        update.clicked.connect(lambda: self.done(2))
        form.addRow(update)
        for b in self.findChildren(QPushButton):
            if b.text() in ("Update", "Save and update tools"):
                b.setEnabled(not busy)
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
                "tray": self.tray.isChecked(), "autostart": self.autostart.isChecked(), "thumbs": self.thumbs.isChecked(),
                "playlist": self.playlist.text().strip(), "cookies": self.cookies.currentText().strip() or "firefox",
                "container": self.container.currentText(), "dblclick": self.dblclick.currentText(), "ext": self.ext.currentText()}


class Window(QWidget):
    out = Signal(str)
    fetched = Signal(object)
    progress = Signal(str, int, str)
    ready = Signal(str, str)
    found = Signal(str)
    external = Signal(str, bool)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("ytdl")
        self.resize(1150, 560)
        self.load_size()
        self.s = load_settings(); apply_settings(self.s)
        self.rows, self.active, self.fetching = {}, set(), False
        self.pool = ThreadPoolExecutor(self.s["parallel"])
        self.stopped, self.procs = {}, {}
        self.quitting = False
        self.restart = False
        self.tools_btn, self.app_btn = QPushButton("Update tools"), QPushButton("Update available")
        self.app_btn.setStyleSheet("background:#2e7d32;color:white;padding:4px 10px")
        self.tools_btn.hide()
        self.app_btn.hide()
        self.url = QLineEdit(placeholderText="Video or playlist URL")
        self.fetch_btn, settings_btn = QPushButton("Get info"), QPushButton("Settings")
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["Preview", "Title", "Quality", "Codec", "Subtitles", "Status", ""])
        self.table.setIconSize(QSize(120, 68))
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        for col, width in ((0, 160), (2, 100), (3, 80), (4, 100), (5, 190), (6, 200)):
            self.table.setColumnWidth(col, width)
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
        for w in (self.tools_btn, self.app_btn, QLabel("v" + updater.current())):
            bottom.addWidget(w)
        self.tools_btn.clicked.connect(lambda: self.startup("tools"))
        self.app_btn.clicked.connect(self.update_app)
        bottom.addStretch()
        remove = QPushButton("Remove selected")
        remove.clicked.connect(self.remove_selected)
        bottom.addWidget(remove)
        again_btn = QPushButton("Refresh selected")
        again_btn.clicked.connect(self.refresh_selected)
        for w in (again_btn, all_btn):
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
        self.url.setText(self.s["playlist"])
        self.table.setShowGrid(False)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self.table.setWordWrap(False)
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.table.cellDoubleClicked.connect(self.open_cover)
        self.table.setItemDelegate(Rows(self.table))
        self.table.setSelectionMode(QTableWidget.NoSelection)
        self.table.setFocusPolicy(Qt.NoFocus)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.context_menu)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.hover)
        self.timer.start(15)
        self.pending, self.applied, self.cycle = False, dict(self.s), 2
        header = self.table.horizontalHeader()
        self.master = QCheckBox(header, tristate=True)
        self.master.setToolTip("New / all / none")
        self.master.move(3, (header.sizeHint().height() - self.master.sizeHint().height()) // 2)
        self.master.clicked.connect(lambda _=False: self.check_all())
        self.show_cached()
        self.startup()
        self.found.connect(self.on_found)
        self.incoming, self.auto = [], set()
        self.external.connect(self.on_external)
        self.fetched.connect(lambda *_: self.next_external())
        self.ready.connect(lambda *_: self.next_external())
        try:
            if server:
                server.start(self.on_request, self.on_status)
            else:
                log.warning("browser button needs a rebuilt downloader.exe")
        except OSError as e:
            log.warning("browser button server not started: %s", e)
        self.app_timer = QTimer(self)
        self.app_timer.timeout.connect(self.check_app)
        self.app_timer.start(3600_000)  # раз в час

    def write(self, text):
        if re.match(r"\[download\]\s+[\d.]+%", text):
            return  # прогресс виден в таблице
        self.console.moveCursor(QTextCursor.End)
        self.console.insertPlainText(text)
        self.console.ensureCursorVisible()

    def show_console(self, on):
        self.toggle.setText("Console ▲" if on else "Console ▼")
        self.console.setVisible(on)
        if not self.isMaximized():
            self.resize(self.width(), self.height() + (200 if on else -200))

    def edit_settings(self):
        dialog = Settings(self, self.s, busy=bool(self.active or self.fetching))
        code = dialog.exec()
        if not code:
            return
        self.s = dialog.values()
        with open(SETTINGS, "w", encoding="utf-8") as f:
            json.dump(self.s, f, indent=2)
        config.COOKIE_SOURCE = self.s["cookies"]
        set_autostart(self.s["autostart"])
        self.apply_thumbs()
        if not self.url.text():
            self.url.setText(self.s["playlist"])
        self.pending = True
        if self.active or self.fetching:
            self.status.setText("Saved. Some settings apply when current tasks finish")
        self.apply_pending()
        if code in (2, 3, 4):
            self.startup({2: "tools", 3: "ffmpeg", 4: "cookies"}[code])

    def prepare(self):
        if not tools.ensure_tools_exist(log):
            raise RuntimeError("tools missing, see console")
        tools.ensure_fresh_cookies(log)
        tools.start_bgutil_retry(log)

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

    def save_size(self):
        size = self.normalGeometry() if self.isMaximized() else self.geometry()
        height = size.height() - (200 if self.toggle.isChecked() else 0)
        with open(WINDOW_FILE, "w", encoding="utf-8") as f:
            json.dump([size.width(), height, self.isMaximized()], f)

    def load_size(self):
        try:
            with open(WINDOW_FILE, encoding="utf-8") as f:
                width, height, maximized = json.load(f)
        except (OSError, ValueError):
            return
        self.resize(width, height)
        if maximized:
            self.setWindowState(Qt.WindowMaximized)

    def hover(self):
        if QApplication.activePopupWidget():
            return
        view = self.table.viewport()
        pos = view.mapFromGlobal(QCursor.pos())
        row = self.table.rowAt(pos.y()) if view.rect().contains(pos) and self.isActiveWindow() else -1
        if row != getattr(self.table, "hover_row", -1):
            self.table.hover_row = row
            view.update()

    def open_cover(self, row, column):
        if column == 1:  # двойной клик по названию
            vid = next((v for v, r in self.rows.items() if self.table.row(r[0]) == row), None)
            action = self.s["dblclick"]
            if not vid or action == "Do nothing":
                return
            path = engine.find_video(vid)
            if not path:
                self.status.setText("File not found: not downloaded or moved")
            elif os.name == "nt" and action == "Open video":
                os.startfile(path)
            elif os.name == "nt":
                subprocess.Popen(f'explorer /select,"{os.path.normpath(path)}"')
            return
        view = self.table.viewport()
        x = view.mapFromGlobal(QCursor.pos()).x() - self.table.columnViewportPosition(0)
        vid = next((v for v, r in self.rows.items() if self.table.row(r[0]) == row), None)
        if column != 0 or x < 30 or not vid or not self.s["thumbs"]:  # x < 30 это чекбокс
            return

        def job():
            path = os.path.join(config.DL_TMP_DIR, "covers", vid + ".jpg")
            try:  # для просмотра берём большую обложку, в таблице лежит маленькая
                with urllib.request.urlopen(f"https://i.ytimg.com/vi/{vid}/maxresdefault.jpg", timeout=15) as r:
                    data = r.read()
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as f:
                    f.write(data)
            except OSError:
                path = os.path.join(THUMBS, vid + ".jpg")
            if os.name == "nt" and os.path.isfile(path):
                os.startfile(path)
        threading.Thread(target=job, daemon=True).start()

    def context_menu(self, _pos):
        row = self.table.rowAt(self.table.viewport().mapFromGlobal(QCursor.pos()).y())
        vid = next((v for v, r in self.rows.items() if self.table.row(r[0]) == row), None)
        if not vid:
            return
        path = engine.find_video(vid)
        menu = QMenu(self)
        play = menu.addAction("Open video", lambda: os.startfile(path))
        folder = menu.addAction("Open file location",
                                lambda: subprocess.Popen(f'explorer /select,"{os.path.normpath(path)}"'))
        play.setEnabled(bool(path))
        folder.setEnabled(bool(path))
        if not path:
            menu.addAction("Locate file...", lambda: self.locate(vid))
        menu.exec(QCursor.pos())

    def locate(self, vid):
        path = QFileDialog.getOpenFileName(self, "Locate video", config.DL_DIR)[0]
        if path:
            engine.save_path(vid, path)

    def check_app(self):
        threading.Thread(target=lambda: self.found.emit(updater.newer()), daemon=True).start()

    def on_found(self, version):
        if version:
            self.app_btn.setToolTip(f"Version {version}")
            self.app_btn.show()

    def update_app(self):
        if self.active or self.fetching:
            self.status.setText("Wait until current tasks finish")
            return
        try:
            updater.install()
        except Exception as e:
            log.exception("update failed")
            self.status.setText(f"Update failed: {e}")
            return
        self.restart = True
        self.quit_app()

    def on_request(self, vid):
        """Вызывается из потока сервера."""
        with db_lock:
            done = bool(db.load_jsonl().get(vid, {}).get("downloaded"))
        self.external.emit(vid, done)
        return "downloaded" if done else "queued" if self.s["ext"] == "Download" else "added"

    def on_status(self, ids):
        """Какие из видео уже скачаны (поток сервера)."""
        with db_lock:
            records = db.load_jsonl()
        return [v for v in ids if records.get(v, {}).get("downloaded")]

    def on_external(self, vid, done):
        if not done and self.s["ext"] == "Download":
            self.auto.add(vid)
        if vid not in self.rows and vid not in self.incoming:
            self.incoming.append(vid)
        self.next_external()

    def next_external(self):
        for vid in list(self.auto):
            if vid in self.rows:
                self.auto.discard(vid)
                if self.rows[vid][5].isEnabled():
                    self.download(vid)
        while self.incoming and self.incoming[0] in self.rows:
            self.incoming.pop(0)
        if self.fetching or not self.incoming:
            return
        vid = self.incoming.pop(0)
        self.fetching = True
        self.status.setText("Getting info from browser...")

        def job():
            try:
                self.prepare()
                self.fetched.emit([get_item(vid)])
            except Exception as e:
                log.exception("request from browser failed")
                self.fetched.emit(e)
        threading.Thread(target=job, daemon=True).start()

    def startup(self, update=None):
        self.fetching = True
        self.fetch_btn.setEnabled(False)
        self.status.setText(f"Updating {update}..." if update else "Starting...")

        def job():
            text, app = "", ""
            try:
                tools.ensure_tools_exist(log)
                if update == "tools":
                    tools.action_update(force=False)
                elif update == "ffmpeg":
                    tools.update_ffmpeg(log, force=True)
                tools.ensure_fresh_cookies(log, force=True)
                tools.start_bgutil_retry(log)
                app = updater.newer()  # не зависит от проверки инструментов
                text = pending_updates()
            except Exception:
                log.exception("startup failed")
            self.ready.emit(text, app)
        threading.Thread(target=job, daemon=True).start()

    def on_ready(self, updates, app):
        self.fetching = False
        self.fetch_btn.setEnabled(True)
        self.tools_btn.setVisible(bool(updates))
        self.tools_btn.setToolTip(updates)
        self.app_btn.setVisible(bool(app))
        self.app_btn.setToolTip(f"Version {app}")
        self.status.setText("Ready")
        self.apply_pending()

    def show_cached(self):
        self.table.setRowCount(0)
        self.rows = {}
        self.table.horizontalHeaderItem(0).setText("Preview" if self.s["thumbs"] else "")
        self.table.setColumnWidth(0, 160 if self.s["thumbs"] else 30)
        if CACHE:
            self.fill([get_item(v) for v in list(CACHE)])

    def check_all(self):
        """По кругу: нескачанные, все, ничего."""
        self.cycle = (self.cycle + 1) % 3
        records = db.load_jsonl()
        for vid, row in self.rows.items():
            on = self.cycle == 1 or (self.cycle == 0 and not records.get(vid, {}).get("downloaded"))
            row[0].setCheckState(Qt.Checked if on else Qt.Unchecked)
        self.master.setCheckState((Qt.PartiallyChecked, Qt.Checked, Qt.Unchecked)[self.cycle])

    def refresh_selected(self):
        self.refresh(*[v for v, row in self.rows.items() if row[0].checkState() == Qt.Checked])

    def apply_thumbs(self):
        on = self.s["thumbs"]
        self.table.horizontalHeaderItem(0).setText("Preview" if on else "")
        self.table.setColumnWidth(0, 160 if on else 30)
        for vid, row in self.rows.items():
            pix = QPixmap(os.path.join(THUMBS, vid + ".jpg")) if on else QPixmap()
            row[0].setIcon(QIcon() if pix.isNull() else QIcon(pix))
            self.table.setRowHeight(self.table.row(row[0]), 72 if on else 44)

    def apply_pending(self):
        """Применяет отложенные настройки, когда ничего не выполняется."""
        if not self.pending or self.active or self.fetching:
            return
        self.pending = False
        old, self.applied = self.applied, dict(self.s)
        apply_settings(self.s)
        self.pool = ThreadPoolExecutor(self.s["parallel"])
        if all(old[k] == self.s[k] for k in ("newest", "quality", "codec", "subs")):
            return
        saved = {v: (r[0].checkState(), r[5].text(), r[4].format(), r[4].value(), r[1].currentText(),
                     r[2].currentText()) for v, r in self.rows.items()}
        self.show_cached()
        for vid, (check, button, text, value, quality, codec) in saved.items():
            if vid not in self.rows:
                continue
            row = self.rows[vid]
            row[0].setCheckState(check)
            if old["quality"] == self.s["quality"]:
                row[1].setCurrentText(quality)
            if old["codec"] == self.s["codec"]:
                row[2].setCurrentText(codec)
            if button == "Resume":  # пауза переживает перестроение таблицы
                row[5].setText(button)
                row[7].show()
                row[4].setValue(value)
                row[4].setFormat(text)

    def refresh(self, *vids):
        vids = [v for v in vids if v not in self.active]
        if not vids or self.fetching:
            return
        self.fetching = True
        self.status.setText("Refreshing...")

        def job():
            try:
                self.prepare()
                with ThreadPoolExecutor(4) as ex:
                    self.fetched.emit(list(ex.map(lambda v: get_item(v, True), vids)))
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
        self.apply_pending()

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
        thumbs = self.s["thumbs"]
        if thumbs and thumb and pix.loadFromData(thumb):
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

        bar = Status()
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
        for col, w in enumerate((middle(quality), middle(codec), middle(subs), bar, cell), 2):
            self.table.setCellWidget(n, col, w)
        self.table.setRowHeight(n, 72 if thumbs else 44)
        self.table.setColumnWidth(0, 160 if thumbs else 30)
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
                [a.data() for a in menu.actions() if a.isChecked()], self.s["container"])
        self.active.add(vid)
        self.stopped.pop(vid, None)
        button.hide(); pause.show(); cancel.show()
        bar.set_active(True)
        bar.setValue(0); bar.setFormat("Queued")
        self.pool.submit(engine.download, *args, self.stopped, self.procs, self.progress.emit)


    def set_progress(self, vid, value, text):
        bar, button, pause, cancel = self.rows[vid][4:8]
        if value < 0:
            self.active.discard(vid)
            bar.set_active(False)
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
        self.apply_pending()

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
        self.save_size()
        tools.stop_bgutil_server()
        QApplication.quit()

    def closeEvent(self, event):
        if self.quitting:
            return
        event.ignore()
        self.save_size()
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
                               else f'"{pythonw}" "{os.path.join(BASE, "scripts", "gui.py")}" --tray'))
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
    if os.name == "nt":  # скрываем папку недокачанного
        import ctypes
        ctypes.windll.kernel32.SetFileAttributesW(config.DL_TMP_DIR, 2)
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
    code = app.exec()
    if window.restart:
        server.close()
        again = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, os.path.join(BASE, "scripts", "gui.py")]
        subprocess.Popen(again, env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})
    sys.exit(code)
