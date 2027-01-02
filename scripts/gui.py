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

from PySide6.QtCore import QStandardPaths, Qt, QSize, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QIcon, QPixmap, QTextCursor
from PySide6.QtWidgets import *  # в том числе QGridLayout
import config, tools, db, engine, updater
try:
    import server  # старому exe нужна пересборка
except ImportError:
    server = None
from engine import CACHE, CODECS, THUMBS, db_lock, local, get_item, save_cache, cleanup

log = tools.get_logger("gui")
SETTINGS = os.path.join(config.DB_DIR, "gui_settings.json")
DEFAULTS = {"folder": QStandardPaths.writableLocation(QStandardPaths.DesktopLocation), "parallel": 2, "quality": 1080, "codec": "Auto", "subs": "",
            "prefix": "", "created": True, "modified": True, "newest": True, "tray": True, "autostart": True,
            "thumbs": True, "playlist": "", "cookies": "firefox", "container": "mkv", "dblclick": "Do nothing", "ext": "Download",
            "sort": "date", "hidden": [], "subs_on": False, "prefix_on": False, "lang_use": {},
            "hide_on": False, "hide_days": 30, "h_thumbs": 72, "h_plain": 44}
COLUMNS = {2: "Date", 3: "Duration", 4: "Quality", 5: "Codec", 6: "Subtitles", 7: "Status", 8: "Buttons"}
WINDOW_FILE = os.path.join(config.DB_DIR, "gui_window.json")
QUALITIES = [2160, 1440, 1080, 720, 480, 360]


def load_settings():
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            saved = json.load(f)
        saved.setdefault("prefix_on", bool(saved.get("prefix")))
        return {**DEFAULTS, **saved}
    except (OSError, ValueError):
        return dict(DEFAULTS)


def apply_settings(s):
    config.DL_DIR, config.DATE_PREFIX = s["folder"], s["prefix"] if s["prefix_on"] else ""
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
        if index.sibling(index.row(), 1).data(Qt.UserRole + 1):  # файла нет на месте
            painter.fillRect(option.rect, QColor(0, 0, 0, 55))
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
        self.s = s
        self.setWindowTitle("Settings")
        self.resize(480, 0)
        form = QFormLayout(self)

        def line(*widgets):
            box = QHBoxLayout()
            for i, w in enumerate(widgets):
                box.addWidget(w, 1 if i == 0 else 0)
            return box

        def combo(items, value):
            w = QComboBox()
            w.addItems(items)
            w.setCurrentText(value)
            return w

        self.folder = QLineEdit(s["folder"])
        browse = QPushButton("Browse...")
        browse.clicked.connect(lambda: self.folder.setText(
            QFileDialog.getExistingDirectory(self, "Download folder", self.folder.text()) or self.folder.text()))
        self.parallel = QSpinBox(minimum=1, maximum=5, value=s["parallel"])
        self.quality = combo([str(q) for q in QUALITIES], str(s["quality"]))
        self.codec = combo(["Auto", *CODECS], s["codec"])
        self.container = combo(["mkv", "mp4"], s["container"])
        self.dblclick = combo(["Do nothing", "Open video", "Open file location"], s["dblclick"])
        self.ext = combo(["Download", "Add to list only"], s["ext"])
        self.subs_on, self.subs = QCheckBox(checked=s["subs_on"]), QLineEdit(s["subs"])
        self.subs.setEnabled(s["subs_on"])
        self.subs_on.toggled.connect(self.subs.setEnabled)
        subs = QHBoxLayout()
        subs.addWidget(self.subs_on)
        subs.addWidget(QLabel("language"))
        subs.addWidget(self.subs, 1)
        self.prefix = QLineEdit(s["prefix"])
        form.addRow("Download folder", line(self.folder, browse))
        for name, w in (("Parallel downloads", self.parallel), ("Max quality (p)", self.quality),
                        ("Preferred codec", self.codec), ("Container", self.container),
                        ("Double-click on title", self.dblclick), ("Browser button", self.ext)):
            form.addRow(name, w)
        self.h_thumbs = QSpinBox(minimum=46, maximum=180, value=s["h_thumbs"], suffix=" px")
        self.h_plain = QSpinBox(minimum=40, maximum=120, value=s["h_plain"], suffix=" px")
        def hint(widget, text):
            mark = QLabel("?")
            mark.setToolTip(text)
            mark.setStyleSheet("border:1px solid gray;border-radius:8px;padding:0 5px")
            box = QHBoxLayout()
            box.addWidget(widget)
            box.addWidget(mark)
            box.addStretch()
            holder = QWidget()
            box.setContentsMargins(0, 0, 0, 0)
            holder.setLayout(box)
            return holder

        form.addRow("Row height with preview", self.h_thumbs)
        form.addRow("Row height without preview", self.h_plain)
        form.addRow(hint(QLabel("Subtitles"), "Language codes separated by commas, for example: en,ru"), subs)
        often = sorted(s["lang_use"], key=s["lang_use"].get, reverse=True)[:5]
        if often:
            row = QHBoxLayout()
            for lang in often:
                b = QPushButton(lang)
                b.setEnabled(s["subs_on"])
                self.subs_on.toggled.connect(b.setEnabled)
                b.clicked.connect(lambda _=False, x=lang: self.subs.setText(
                    ",".join(dict.fromkeys([p.strip() for p in self.subs.text().split(",") if p.strip()] + [x]))))
                row.addWidget(b)
            row.addStretch()
            form.addRow("Often chosen", row)
        self.prefix_on = QCheckBox(checked=s["prefix_on"])
        self.prefix.setEnabled(s["prefix_on"])
        self.prefix_on.toggled.connect(self.prefix.setEnabled)
        prefix = QHBoxLayout()
        prefix.addWidget(self.prefix_on)
        prefix.addWidget(self.prefix, 1)
        form.addRow(hint(QLabel("File name prefix"), "Date of upload: %y year, %m month, %d day. Example: %y%m%d_"), prefix)
        self.hide_on = QCheckBox(checked=s["hide_on"])
        self.hide_days = QSpinBox(minimum=0, maximum=3650, value=s["hide_days"], suffix=" days")
        self.hide_days.setEnabled(s["hide_on"])
        self.hide_on.toggled.connect(self.hide_days.setEnabled)
        hide = QHBoxLayout()
        hide.addWidget(self.hide_on)
        hide.addWidget(QLabel("downloaded more than"))
        hide.addWidget(self.hide_days, 1)
        form.addRow("Hide from list", hide)
        self.created = QCheckBox("Set creation date to upload date", checked=s["created"])
        self.modified = QCheckBox("Set modification date to upload date", checked=s["modified"])
        self.tray = QCheckBox("Close button minimizes to tray", checked=s["tray"])
        self.autostart = QCheckBox("Start with Windows (in tray)", checked=s["autostart"])
        for w in (self.created, self.modified, self.tray, self.autostart):
            form.addRow(w)

        for name in ("yt-dlp", "deno"):
            label, button = QLabel(), QPushButton()
            button.setEnabled(not busy)
            self.show_version(name, label, button)
            button.clicked.connect(lambda _=False, n=name, l=label, b=button: self.check(n, l, b))
            form.addRow(name, line(label, button))
        age = tools.cookies_age_days()
        for name, text, code in (("ffmpeg", f"{tools._ffmpeg_age_days():.0f} days old", 3),
                                 ("cookies", "missing" if age is None else f"{age:.1f} days old", 4)):
            button = QPushButton("Update")
            button.setEnabled(not busy)
            button.clicked.connect(lambda _=False, c=code: self.done(c))
            form.addRow(name, line(QLabel(text), button))
        self.cookies = QComboBox(editable=True)
        self.cookies.addItems(["firefox", "chrome", "edge", "brave", "opera", "vivaldi"])
        self.cookies.setCurrentText(s["cookies"])
        pick = QPushButton("File...")
        pick.clicked.connect(lambda: self.cookies.setCurrentText(
            QFileDialog.getOpenFileName(self, "cookies.txt", "", "*.txt")[0] or self.cookies.currentText()))
        form.addRow("Cookies from", line(self.cookies, pick))
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def versions(self, name):
        have = tools._normalize_version(name, tools.get_local_versions().get(name))
        last = tools._normalize_version(name, tools.get_latest_versions(log).get(name))
        return have, last

    def show_version(self, name, label, button):
        have, last = self.versions(name)
        newer = bool(have and last and have != last)
        label.setText(f'{have} -> <span style="color:#2e9d40">{last}</span>' if newer else have or "unknown")
        button.setText("Update" if newer else "Up to date" if have and last else "Check")

    def check(self, name, label, button):
        if button.text() == "Update":
            return self.done(2)
        button.setText("Checking...")
        QApplication.processEvents()
        tools.get_latest_versions(log, force=True)
        self.show_version(name, label, button)

    def values(self):
        prefix = re.sub(r'[<>:"/\\|?*]', "_", self.prefix.text())
        try:
            time.strftime(prefix)
        except ValueError:
            prefix = DEFAULTS["prefix"]
        return {**self.s, "folder": self.folder.text() or DEFAULTS["folder"], "parallel": self.parallel.value(),
                "quality": int(self.quality.currentText()), "codec": self.codec.currentText(),
                "subs": self.subs.text(), "subs_on": self.subs_on.isChecked(), "prefix_on": self.prefix_on.isChecked(), "hide_on": self.hide_on.isChecked(),
                "hide_days": self.hide_days.value(), "h_thumbs": self.h_thumbs.value(), "h_plain": self.h_plain.value(), "prefix": prefix,
                "created": self.created.isChecked(), "modified": self.modified.isChecked(),
                "tray": self.tray.isChecked(), "autostart": self.autostart.isChecked(),
                "cookies": self.cookies.currentText().strip() or "firefox", "container": self.container.currentText(),
                "dblclick": self.dblclick.currentText(), "ext": self.ext.currentText()}


def details_panel(vid):
    rec = db.load_jsonl().get(vid, {})
    path = engine.find_video(vid) or ""
    url = f"https://www.youtube.com/watch?v={vid}"

    def esc(value):
        return str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    def date(value):
        return time.strftime("%d.%m.%Y %H:%M", time.localtime(value)) if value else ""

    seconds = int(rec.get("duration") or 0)
    hours, rest = divmod(seconds, 3600)
    length = (f"{hours}:" if hours else "") + f"{rest // 60:02d}:{rest % 60:02d}" if seconds else ""
    ratio = rec.get("aspect_ratio")
    if ratio:
        name = min(("16:9", "9:16", "4:3", "3:4", "1:1", "21:9", "18:9"),
                   key=lambda x: abs(int(x.split(":")[0]) / int(x.split(":")[1]) - ratio))
        a, b = map(int, name.split(":"))
        ratio = f"{name} ({ratio})" if abs(a / b - ratio) < 0.05 else ratio
    size = rec.get("size_mb")
    if size:
        size = f"{size / 1024:.2f} GB" if size >= 1024 else f"{size} MB"
    left = (("video link", f'<a href="{url}">{url}</a>'), ("video title", esc(rec.get("title") or "")),
            ("video id", vid), ("channel name", esc(rec.get("channel_name") or "")),
            ("channel id", esc(rec.get("channel_id") or "")), ("upload date", date(rec.get("upload_date"))),
            ("duration", length), ("aspect ratio", ratio), ("live status", rec.get("live_status")))
    subs = engine.subs_of(vid) if path else rec.get("subs")
    right = (("file path", f'<a href="file">{esc(path)}</a>' if path else ""), ("size", size),
             ("quality", rec.get("quality")), ("subs", ", ".join(subs or [])),
             ("downloaded at", date(rec.get("downloaded_at"))),
             ("error", f'<span style="color:#e53935">{esc(rec["error"])}</span>' if rec.get("error") else ""))

    def activate(link):
        if os.name != "nt":
            return
        if link == "file":
            subprocess.Popen(f'explorer /select,"{os.path.normpath(path)}"')
        else:
            os.startfile(link)

    panel = QWidget()
    grid = QGridLayout(panel)
    grid.setContentsMargins(40, 8, 16, 10)
    for column, pairs in ((0, left), (2, right)):
        for n, (name, value) in enumerate(pairs):
            key, text = QLabel(name + ":"), QLabel(str(value) if value else "—")
            text.setWordWrap(True)
            text.setTextInteractionFlags(Qt.TextBrowserInteraction)
            text.linkActivated.connect(activate)
            grid.addWidget(key, n, column, Qt.AlignTop)
            grid.addWidget(text, n, column + 1, Qt.AlignTop)
        grid.setColumnStretch(column + 1, 1)
    return panel


class Cell(QTableWidgetItem):
    """Ячейка, которая сортируется по числу."""
    def __lt__(self, other):
        return (self.data(Qt.UserRole) or 0) < (other.data(Qt.UserRole) or 0)


class Window(QWidget):
    out = Signal(str)
    fetched = Signal(object)
    progress = Signal(str, int, str)
    ready = Signal(str, str)
    found = Signal(str)
    tools_found = Signal(str)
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
        self.detail, self.changed = None, set()
        self.tools_btn, self.app_btn = QPushButton("Update tools"), QPushButton("Update available")
        self.app_btn.setStyleSheet("background:#2e7d32;color:white;padding:4px 10px")
        self.tools_btn.hide()
        self.app_btn.hide()
        self.url = QLineEdit(placeholderText="Video or playlist URL")
        self.fetch_btn, settings_btn = QPushButton("Get info"), QPushButton("Settings")
        self.table = QTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels(["Preview", "Title", "Date", "Duration", "Quality", "Codec", "Subtitles", "Status", ""])
        self.table.setIconSize(QSize(120, 68))
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        for col, width in ((0, 160), (2, 90), (3, 80), (4, 95), (5, 75), (6, 90), (7, 180), (8, 235)):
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
        self.table.setShowGrid(False)
        self.table.setVerticalScrollMode(QTableWidget.ScrollPerPixel)
        header = self.table.horizontalHeader()
        header.setSortIndicatorShown(True)
        header.sectionClicked.connect(self.sort_by)
        header.setContextMenuPolicy(Qt.CustomContextMenu)
        header.customContextMenuRequested.connect(self.header_menu)
        for column, name in COLUMNS.items():
            self.table.setColumnHidden(column, name in self.s["hidden"])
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
        self.files_timer = QTimer(self)
        self.files_timer.timeout.connect(self.mark_missing)
        self.files_timer.start(15000)
        self.tools_found.connect(self.on_tools)
        self.incoming, self.auto = [], set()
        self.percent, self.errors = {}, set()  # для расширения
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

    def save_settings(self):
        with open(SETTINGS, "w", encoding="utf-8") as f:
            json.dump(self.s, f, indent=2)

    def apply_view(self):
        """Высота строк, размер превью, скрытие старых и нумерация."""
        thumbs = self.s["thumbs"]
        height = self.s["h_thumbs"] if thumbs else self.s["h_plain"]
        icon = QSize((height - 6) * 16 // 9, height - 6)
        self.table.setIconSize(icon)
        self.table.setColumnWidth(0, icon.width() + 40 if thumbs else 30)
        records = db.load_jsonl()
        limit = time.time() - self.s["hide_days"] * 86400
        for vid, row in self.rows.items():
            n = self.table.row(row[0])
            rec = records.get(vid, {})
            hide = bool(self.s["hide_on"] and vid not in self.active and rec.get("downloaded")
                        and rec.get("downloaded_at", time.time()) < limit)
            self.table.setRowHeight(n, height)
            self.table.setRowHidden(n, hide)
            if hide:
                row[0].setCheckState(Qt.Unchecked)
        number = 0
        for n in range(self.table.rowCount()):
            if not self.table.isRowHidden(n):
                number += 1
                self.table.setVerticalHeaderItem(n, QTableWidgetItem(str(number)))

    def close_details(self):
        if not self.detail:
            return
        _vid, item, button = self.detail
        self.detail = None
        button.setText("▼")
        self.table.removeRow(self.table.row(item))

    def toggle_details(self, vid, button):
        was = self.detail and self.detail[0]
        self.close_details()
        if was == vid:
            return
        row = self.table.row(self.rows[vid][0]) + 1
        self.table.insertRow(row)
        item = QTableWidgetItem()
        self.table.setItem(row, 0, item)
        self.table.setSpan(row, 0, 1, self.table.columnCount())
        panel = details_panel(vid)
        self.table.setCellWidget(row, 0, panel)
        self.table.setVerticalHeaderItem(row, QTableWidgetItem(""))
        width = self.table.viewport().width()
        self.table.setRowHeight(row, max(panel.layout().totalHeightForWidth(width), panel.sizeHint().height()))
        button.setText("▲")
        self.detail = (vid, item, button)
        QTimer.singleShot(0, lambda: self.detail and self.detail[1] is item and self.table.scrollToItem(item))

    def sort_rows(self):
        self.close_details()
        column = 3 if self.s["sort"] == "duration" else 2
        order = Qt.DescendingOrder if self.s["newest"] else Qt.AscendingOrder
        self.table.horizontalHeader().setSortIndicator(column, order)
        self.table.sortItems(column, order)
        self.apply_view()

    def sort_by(self, column):
        key = {2: "date", 3: "duration"}.get(column)
        if key:
            self.s["newest"] = not self.s["newest"] if self.s["sort"] == key else True
            self.s["sort"] = key
            self.save_settings()
            self.sort_rows()
        else:  # стрелка остаётся на отсортированном столбце
            self.sort_rows()

    def header_menu(self, _pos):
        menu = QMenu(self)
        preview = menu.addAction("Preview")
        preview.setCheckable(True)
        preview.setChecked(self.s["thumbs"])
        preview.toggled.connect(self.set_thumbs)
        for column, name in COLUMNS.items():
            action = menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(name not in self.s["hidden"])
            action.toggled.connect(lambda on, c=column, n=name: self.set_column(c, n, on))
        menu.exec(QCursor.pos())

    def set_thumbs(self, on):
        self.s["thumbs"] = on
        self.apply_thumbs()
        self.save_settings()

    def set_column(self, column, name, on):
        self.table.setColumnHidden(column, not on)
        self.s["hidden"] = [n for n in self.s["hidden"] if n != name] + ([] if on else [name])
        self.save_settings()

    def check_app(self):
        busy = bool(self.active or self.fetching)

        def job():
            self.found.emit(updater.newer())
            if not busy:
                try:
                    self.tools_found.emit(pending_updates())
                except Exception:
                    log.exception("tool check failed")
        threading.Thread(target=job, daemon=True).start()

    def on_tools(self, names):
        self.tools_btn.setVisible(bool(names))
        self.tools_btn.setToolTip(names)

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
            done = bool(db.load_jsonl().get(vid, {}).get("downloaded")) and vid not in self.errors
        self.external.emit(vid, done)
        return "downloaded" if done else "queued" if self.s["ext"] == "Download" else "added"

    def on_status(self, ids):
        """Какие из видео уже скачаны (поток сервера)."""
        with db_lock:
            records = db.load_jsonl()
        queued = set(self.active) | set(self.auto) | set(self.incoming)
        percent, errors = dict(self.percent), set(self.errors)
        failed = [v for v in ids if v not in queued and (v in errors or (
            records.get(v, {}).get("error") and not records[v].get("downloaded")))]
        done = [v for v in ids if records.get(v, {}).get("downloaded") and v not in queued and v not in failed]
        return {"done": done, "queued": [v for v in ids if v in queued], "failed": failed,
                "progress": {v: percent[v] for v in ids if v in percent}}

    def on_external(self, vid, done):
        self.errors.discard(vid)
        row = self.rows.get(vid)
        if row and vid not in self.active and row[1].currentData() is None:  # прошлый раз не было данных
            self.table.removeRow(self.table.row(self.rows.pop(vid)[0]))
            CACHE.pop(vid, None)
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
                self.auto.discard(vid)
                self.errors.add(vid)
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
        self.rows, self.detail = {}, None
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
            on = on and not self.table.isRowHidden(self.table.row(row[0]))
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
        self.apply_view()

    def apply_pending(self):
        """Применяет отложенные настройки, когда ничего не выполняется."""
        if not self.pending or self.active or self.fetching:
            return
        self.pending = False
        old, self.applied = self.applied, dict(self.s)
        apply_settings(self.s)
        self.pool = ThreadPoolExecutor(self.s["parallel"])
        if all(old[k] == self.s[k] for k in ("quality", "codec", "subs", "subs_on")):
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
        self.close_details()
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
            n = self.table.rowCount()
            self.table.insertRow(n)
            self.add_row(n, vid, info, rec, thumb)
            if info:
                CACHE[vid] = info
        self.sort_rows()
        save_cache()
        self.status.setText(f"Videos in list: {len(self.rows)}")
        self.mark_missing()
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
        self.table.setItem(n, 1, QTableWidgetItem(rec.get("title") or vid))
        for column, text, key in ((2, date, rec.get("upload_date")), (3, rec.get("duration_str") or "-", rec.get("duration"))):
            item = Cell(text)
            item.setData(Qt.UserRole, key or 0)
            item.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(n, column, item)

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
        langs = dict.fromkeys(manual + [w for w in [*wanted, *self.s["lang_use"], "en", "ru"] if w in auto])
        subs, menu = QPushButton(), QMenu(self)
        for lang in langs:
            action = menu.addAction(lang if lang in manual else f"{lang} (auto)")
            action.setData(lang); action.setCheckable(True); action.setChecked(self.s["subs_on"] and lang in wanted)

        def label(*_):
            subs.setText(",".join(a.data() for a in menu.actions() if a.isChecked()) or "none")
        menu.triggered.connect(label); label()
        menu.triggered.connect(lambda _=None, v=vid: self.subs_changed(v))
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
        more = QPushButton("▼")
        more.setFixedWidth(30)
        more.setToolTip("Details")
        more.clicked.connect(lambda _=False, v=vid, b=more: self.toggle_details(v, b))
        for w in (button, pause, cancel, again, delete, more):
            line.addWidget(w)
        pause.hide()
        cancel.hide()
        if not info or info.get("live_status") in ("is_live", "is_upcoming"):
            bar.setFormat("Live/upcoming" if info else "No info")
            button.setEnabled(False)
        for col, w in enumerate((middle(quality), middle(codec), middle(subs), bar, cell), 4):
            self.table.setCellWidget(n, col, w)
        self.table.setRowHeight(n, 72 if thumbs else 44)
        self.table.setColumnWidth(0, 160 if thumbs else 30)
        self.rows[vid] = (check, quality, codec, menu, bar, button, pause, cancel)
        self.changed.discard(vid)
        quality.currentIndexChanged.connect(lambda _=0, v=vid: self.picked(v))
        codec.currentIndexChanged.connect(lambda _=0, v=vid: self.picked(v))
        self.subs_changed(vid)

    def download_selected(self):
        for vid, row in self.rows.items():
            if row[0].checkState() == Qt.Checked and row[5].isEnabled():
                self.download(vid)

    def picked(self, vid):
        self.changed.add(vid)  # сменили качество или кодек: нужна перекачка
        self.subs_changed(vid)

    def subs_changed(self, vid):
        """Download, Re-download или Add subs."""
        if vid not in self.rows or vid in self.active:
            return
        menu, button = self.rows[vid][3], self.rows[vid][5]
        if button.text() == "Resume":
            return
        text = "Download"
        if db.load_jsonl().get(vid, {}).get("downloaded") and engine.find_video(vid):
            chosen = {a.data() for a in menu.actions() if a.isChecked()}
            new_subs = chosen and chosen - set(engine.subs_of(vid))
            text = "Add subs" if new_subs and vid not in self.changed else "Re-download"
        button.setText(text)

    def mark_missing(self):
        """Затемняет строки скачанных видео, файлов которых нет на месте."""
        if not self.rows or self.fetching:
            return
        records, ids = db.load_jsonl(), engine.existing_ids()
        for vid, row in self.rows.items():
            rec = records.get(vid, {})
            missing = bool(rec.get("downloaded") and vid not in ids and not os.path.isfile(rec.get("path") or ""))
            item = self.table.item(self.table.row(row[0]), 1)
            if bool(item.data(Qt.UserRole + 1)) != missing:
                item.setData(Qt.UserRole + 1, missing)
                item.setToolTip("File not found" if missing else "")
                self.table.viewport().update()

    def download(self, vid):
        if vid in self.active:
            return
        check, quality, codec, menu, bar, button, pause, cancel = self.rows[vid]
        if quality.currentData() is None:
            return
        if button.text() == "Add subs":
            self.active.add(vid)
            self.stopped.pop(vid, None)
            button.hide(); cancel.show()
            bar.set_active(True)
            bar.setValue(0); bar.setFormat("Queued")
            langs = [a.data() for a in menu.actions() if a.isChecked()]
            self.pool.submit(engine.add_subs, vid, langs, self.stopped, self.procs, self.progress.emit)
            return
        if button.text() == "Re-download" and QMessageBox.question(
                self, "Re-download", "The existing file will be replaced. Continue?\n"
                + (self.table.item(self.table.row(check), 1).text())) != QMessageBox.Yes:
            return
        used = self.s["lang_use"]
        for a in menu.actions():
            if a.isChecked():
                used[a.data()] = used.get(a.data(), 0) + 1
        self.save_settings()
        args = (vid, quality.currentData(), codec.currentText(),
                [a.data() for a in menu.actions() if a.isChecked()], self.s["container"])
        self.active.add(vid)
        self.stopped.pop(vid, None)
        button.hide(); pause.show(); cancel.show()
        bar.set_active(True)
        bar.setValue(0); bar.setFormat("Queued")
        self.pool.submit(engine.download, *args, self.stopped, self.procs, self.progress.emit)


    def set_progress(self, vid, value, text):
        if value >= 0 and "%" in text:
            self.percent[vid] = text.split(" · ")[0]  # без ETA
        else:
            self.percent.pop(vid, None)
        if value < 0 and text.startswith(("Failed", "Error")):
            self.errors.add(vid)
        elif value < 0:
            self.errors.discard(vid)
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
        if vid not in self.active:
            self.changed.discard(vid)
            self.subs_changed(vid)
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
