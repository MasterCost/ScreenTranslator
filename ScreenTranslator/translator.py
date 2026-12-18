"""โปรแกรมแปลภาษาจากภาพหน้าจอ  กดปุ่มลัด (ค่าเริ่มต้น Ctrl+Alt+Shift+A) แล้วลากกรอบข้อความ (Windows)"""
import ctypes
import json
import os
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from pathlib import Path

from PySide6.QtCore import QAbstractNativeEventFilter, QBuffer, QIODevice, QObject, QRect, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QPainter, QPen
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QSizeGrip, QSlider, QVBoxLayout, QWidget,
)

import engines
import hotkey
import watcher

# เก็บค่าตั้งค่าไว้ในโฟลเดอร์ของผู้ใช้ (เขียนได้เสมอ และไม่หายเมื่อย้ายหรือแตกไฟล์โปรแกรมใหม่)
APP_DIR = Path(os.environ.get("APPDATA") or Path.home() / ".config") / "ScreenTranslator"
CONFIG_FILE = APP_DIR / "config.json"
LEGACY_CONFIG = Path(__file__).with_name("config.json")  # ที่เก็บเดิม อ่านมาใช้ต่อให้
DEFAULTS = {
    "mode": "google", "source": "อังกฤษ", "target": "ไทย", "opacity": 85, "color": 0,
    "font_size": 15, "api_key": "", "model": engines.AI_MODELS[0], "tesseract": "", "compact": False,
    "hotkey": hotkey.DEFAULT,
    "speak": True, "hide_from_capture": True, "speed": 1.0, "hide_frame": False,
    "geometry": [200, 200, 640, 420],
}
TEXT_COLORS = ["#ffffff", "#ffe45c", "#111111"]
WM_HOTKEY, HOTKEY_ID = 0x0312, 1
MOD_NOREPEAT = 0x4000
WDA_NONE, WDA_EXCLUDEFROMCAPTURE = 0x0, 0x11
SPEEDS = [0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0]
AI_MIN_GAP = 6  # วินาที ระหว่างการเรียก AI ในโหมดแปลต่อเนื่อง
GOOGLE_MIN_GAP = 3  # วินาที สำหรับ Google กันถูกบล็อก


def to_png(pixmap):
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    pixmap.save(buf, "PNG")
    return bytes(buf.data())


def load_config():
    cfg = dict(DEFAULTS)
    for path in (CONFIG_FILE, LEGACY_CONFIG):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for key, default in DEFAULTS.items():
            value = data.get(key)
            numbers = isinstance(value, (int, float)) and isinstance(default, (int, float))
            if isinstance(value, type(default)) or (numbers and not isinstance(value, bool)):
                cfg[key] = value
        break
    if cfg["model"] == "gemini-3.8-flash":  # ค่าเริ่มต้นเดิม โควตาฟรีน้อย
        cfg["model"] = DEFAULTS["model"]
    return cfg


def save_config(cfg):
    """บันทึกลงไฟล์ คืน None ถ้าสำเร็จ หรือข้อความผิดพลาด"""
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_FILE.with_suffix(".tmp")  # เขียนไฟล์ชั่วคราวก่อนแล้วค่อยสลับ กันไฟล์พังถ้าโปรแกรมดับกลางทาง
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, CONFIG_FILE)
    except OSError as e:
        return str(e)
    return None


class HotkeyFilter(QAbstractNativeEventFilter):
    def __init__(self, callback):
        super().__init__()
        self.callback = callback

    def nativeEventFilter(self, event_type, message):
        if bytes(event_type) in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                self.callback()
                return True, 0
        return False, 0


class Overlay(QWidget):
    """แสดงภาพหน้าจอที่หยุดนิ่ง ให้ลากเลือกพื้นที่ (หนึ่งหน้าต่างต่อหนึ่งจอ)"""
    selected = Signal(object)  # (QPixmap, จอ, กรอบ) หรือ None เมื่อยกเลิก

    def __init__(self, screen):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.target_screen = screen
        self.shot = screen.grabWindow(0)
        self.start = self.end = None
        self.setCursor(Qt.CrossCursor)
        self.setScreen(screen)
        self.setGeometry(screen.geometry())

    def area(self):
        return QRect(self.start, self.end).normalized() if self.start else QRect()

    def paintEvent(self, _):
        p = QPainter(self)
        p.drawPixmap(self.rect(), self.shot)
        p.fillRect(self.rect(), QColor(0, 0, 0, 100))
        r = self.area()
        if not r.isEmpty():
            k = self.shot.width() / self.width()  # รองรับจอที่ขยาย 125%, 150%
            src = QRect(round(r.x() * k), round(r.y() * k), round(r.width() * k), round(r.height() * k))
            p.drawPixmap(r, self.shot, src)
            p.setPen(QPen(QColor("#3da9fc"), 2))
            p.drawRect(r)

    def mousePressEvent(self, e):
        if e.button() == Qt.RightButton:
            self.selected.emit(None)
            return
        self.start = self.end = e.position().toPoint()
        self.update()

    def mouseMoveEvent(self, e):
        if self.start:
            self.end = e.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.LeftButton or not self.start:
            return
        r = self.area().intersected(self.rect())
        if r.width() < 8 or r.height() < 8:
            self.selected.emit(None)
            return
        k = self.shot.width() / self.width()
        crop = self.shot.copy(
            QRect(round(r.x() * k), round(r.y() * k), round(r.width() * k), round(r.height() * k)))
        self.selected.emit((crop, self.target_screen, r))

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.selected.emit(None)


class RegionFrame(QWidget):
    """เส้นกรอบรอบช่องที่กำลังแปลต่อเนื่อง คลิกทะลุได้ และอยู่นอกพื้นที่ที่อ่าน"""

    def __init__(self, screen, rect):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setScreen(screen)
        self.setGeometry(rect.translated(screen.geometry().topLeft()).adjusted(-3, -3, 3, 3))

    def paintEvent(self, _):
        p = QPainter(self)
        p.setPen(QPen(QColor("#3da9fc"), 2))
        p.drawRect(self.rect().adjusted(1, 1, -2, -2))


class Settings(QDialog):
    def __init__(self, cfg, parent):
        super().__init__(parent)
        self.setWindowTitle("ตั้งค่า")
        self.setMinimumWidth(460)
        form = QFormLayout(self)
        self.key = QLineEdit(cfg["api_key"])
        self.key.setEchoMode(QLineEdit.Password)
        self.model = QLineEdit(cfg["model"])
        self.tess = QLineEdit(cfg["tesseract"])
        self.tess.setPlaceholderText("เว้นว่างไว้ = หาให้อัตโนมัติ")
        self.size = QLineEdit(str(cfg["font_size"]))
        # ปุ่มลัด: ติ๊กปุ่มที่ต้องกดค้าง แล้วเลือกปุ่มหลัก
        current = cfg["hotkey"].split("+")
        keys = QHBoxLayout()
        self.mods = {}
        for name in hotkey.MODIFIERS:
            self.mods[name] = QCheckBox(name)
            self.mods[name].setChecked(name in current[:-1])
            keys.addWidget(self.mods[name])
        self.main_key = QComboBox()
        self.main_key.addItems(list(hotkey.KEYS))
        self.main_key.setCurrentText(current[-1])
        keys.addWidget(self.main_key)
        form.addRow("ปุ่มลัดจับภาพ", keys)
        self.hide_capture = QCheckBox("ไม่ให้หน้าต่างนี้ติดในภาพจับหน้าจอหรือแชร์จอ")
        self.hide_capture.setChecked(cfg["hide_from_capture"])
        form.addRow(self.hide_capture)
        form.addRow("Gemini API key", self.key)
        form.addRow("ชื่อโมเดล AI", self.model)
        form.addRow("ตำแหน่ง tesseract.exe", self.tess)
        form.addRow("ขนาดตัวอักษร", self.size)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def hotkey_text(self):
        return hotkey.build([n for n, box in self.mods.items() if box.isChecked()], self.main_key.currentText())


class Signals(QObject):
    done = Signal(str, str, str)
    failed = Signal(str)
    audio = Signal(int, object)
    audio_failed = Signal(int, str)
    watch_done = Signal(int, str, str, str)
    watch_idle = Signal(int)
    watch_failed = Signal(int, str)


class MainWindow(QWidget):
    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.cfg = load_config()
        self.setWindowTitle("Screen Translator")
        self.setAttribute(Qt.WA_TranslucentBackground)  # โปร่งเฉพาะพื้นหลัง ตัวอักษรยังทึบ
        self.setGeometry(*self.cfg["geometry"])
        self.overlays = []
        self.busy = False
        self.drag_from = None
        self.hotkey_active = None  # ปุ่มลัดที่ลงทะเบียนกับ Windows อยู่
        self.source_text = self.translated = ""
        self.last_request = None  # (ข้อความ, ภาษา, โหมด) ที่แปลสำเร็จล่าสุด
        self.signals = Signals()
        self.signals.done.connect(self.on_done)
        self.signals.failed.connect(self.on_failed)
        self.signals.audio.connect(self.on_audio)
        self.signals.audio_failed.connect(self.on_audio_failed)
        self.signals.watch_done.connect(self.on_watch_done)
        self.signals.watch_idle.connect(self.on_watch_idle)
        self.signals.watch_failed.connect(self.on_watch_failed)

        self.picking_watch = False  # กำลังลากช่องสำหรับแปลต่อเนื่อง
        self.watch = None           # (จอ, กรอบ) ที่เฝ้าดูอยู่
        self.watch_frame = None
        self.watch_id = 0
        self.watch_busy = False
        self.watch_errors = 0
        self.detector = None
        self.excluded = False       # หน้าต่างถูกกันออกจากภาพจับหน้าจอแล้วหรือยัง
        self.watch_timer = QTimer(self, interval=1000)
        self.watch_timer.timeout.connect(self.watch_tick)

        self.spoken_lang = "th"   # ภาษาของคำแปลล่าสุด
        self.speech_id = 0        # ใช้ทิ้งเสียงเก่าที่โหลดมาช้า
        self.speech_loading = False
        self.audio_file = None
        self.audio_output = QAudioOutput(self)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.audio_output)

        self.view = QPlainTextEdit(readOnly=True)

        self.mode = self.combo({"AI": "ai", "Google": "google"})
        self.mode.setCurrentIndex(self.mode.findData(self.cfg["mode"]))
        self.source = self.combo(engines.SOURCES)
        self.source.setCurrentText(self.cfg["source"])
        self.target = self.combo(engines.TARGETS)
        self.target.setCurrentText(self.cfg["target"])
        self.slider = QSlider(Qt.Horizontal, minimum=5, maximum=100, value=self.cfg["opacity"])
        self.status = QLabel("พร้อมใช้งาน")
        self.original_btn = QPushButton("ดูต้นฉบับ", checkable=True)

        row1 = QHBoxLayout()
        row1.addWidget(self.button("จับภาพ", self.start_capture))
        row1.addWidget(QLabel("โหมด"))
        row1.addWidget(self.mode)
        row1.addWidget(QLabel("จาก"))
        row1.addWidget(self.source)
        row1.addWidget(QLabel("เป็น"))
        row1.addWidget(self.target)
        row1.addStretch()

        row2 = QHBoxLayout()
        row2.addWidget(self.original_btn)
        row2.addWidget(self.button("คัดลอก", lambda: QGuiApplication.clipboard().setText(self.view.toPlainText())))
        row2.addWidget(self.button("สีอักษร", self.next_color))
        row2.addWidget(QLabel("โปร่งใส"))
        row2.addWidget(self.slider, 1)
        row2.addWidget(self.button("ตั้งค่า", self.open_settings))
        row2.addWidget(self.button("ปิด", self.close))

        self.controls = QWidget()
        rows = QVBoxLayout(self.controls)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.addLayout(row1)
        rows.addLayout(row2)
        self.compact_btn = self.button("ย่อ", self.toggle_compact)

        row3 = QHBoxLayout()
        self.speak_auto = QCheckBox("อ่านออกเสียงเมื่อแปลเสร็จ")
        self.speak_auto.setChecked(self.cfg["speak"])
        self.speak_btn = self.button("ฟัง", self.toggle_speech)
        row3.addWidget(self.speak_auto)
        row3.addWidget(self.speak_btn)
        row3.addWidget(QLabel("ความเร็ว"))
        self.speed = QComboBox()
        for value in SPEEDS:
            self.speed.addItem(f"{value:g}x", value)
        self.speed.setCurrentIndex(max(self.speed.findData(self.cfg["speed"]), 0))
        self.speed.currentIndexChanged.connect(lambda _: self.player.setPlaybackRate(self.speed.currentData()))
        row3.addWidget(self.speed)
        row3.addStretch()
        self.frame_btn = QPushButton("ซ่อนกรอบ", checkable=True)
        self.frame_btn.toggled.connect(lambda _: self.update_frame())
        self.frame_btn.setChecked(self.cfg["hide_frame"])
        row3.addWidget(self.frame_btn)
        self.watch_btn = QPushButton("แปลต่อเนื่อง", checkable=True)
        self.watch_btn.clicked.connect(self.toggle_watch)
        row3.addWidget(self.watch_btn)
        rows.addLayout(row3)
        self.player.playbackStateChanged.connect(lambda _: self.update_speak_button())
        self.player.errorOccurred.connect(lambda _, message: self.status.setText(f"เล่นเสียงไม่ได้: {message}"))

        bottom = QHBoxLayout()
        bottom.addWidget(self.status, 1)
        bottom.addStretch(0)  # ตอนย่อ พื้นที่ว่างนี้ใช้ลากหน้าต่างได้
        bottom.addWidget(self.compact_btn)
        bottom.addWidget(QSizeGrip(self), 0, Qt.AlignBottom)

        layout = QVBoxLayout(self)
        layout.addWidget(self.view, 1)
        layout.addWidget(self.controls)
        layout.addLayout(bottom)

        self.slider.valueChanged.connect(lambda _: self.apply_style())
        self.original_btn.toggled.connect(self.toggle_original)
        self.apply_style()
        self.set_compact(self.cfg["compact"])
        self.show_hint()

    # ---------- ปุ่มลัด ----------
    def show_hint(self):
        self.view.setPlaceholderText(f"กด {self.cfg['hotkey']} แล้วลากกรอบข้อความที่ต้องการแปล")

    def register_hotkey(self, text):
        """ลงทะเบียนปุ่มลัดใหม่ ถ้าไม่สำเร็จจะคงปุ่มเดิมไว้"""
        parsed = hotkey.parse(text)
        if parsed is None:
            return False
        if sys.platform != "win32":
            return True
        user32 = ctypes.windll.user32
        hwnd = wintypes.HWND(int(self.winId()))
        self.unregister_hotkey()
        if user32.RegisterHotKey(hwnd, HOTKEY_ID, parsed[0] | MOD_NOREPEAT, parsed[1]):
            self.hotkey_active = text
            return True
        return False

    def unregister_hotkey(self):
        if self.hotkey_active:
            ctypes.windll.user32.UnregisterHotKey(wintypes.HWND(int(self.winId())), HOTKEY_ID)
            self.hotkey_active = None

    def change_hotkey(self, text):
        previous = self.hotkey_active
        if text == previous:
            return
        if self.register_hotkey(text):
            self.cfg["hotkey"] = text
            self.show_hint()
            self.status.setText(f"ปุ่มลัด: {text}")
            return
        if previous:
            self.register_hotkey(previous)
        reason = ("ต้องมี Ctrl, Alt หรือ Win อย่างน้อยหนึ่งปุ่ม" if hotkey.parse(text) is None
                  else "ปุ่มนี้ถูก Windows หรือโปรแกรมอื่นใช้อยู่")
        QMessageBox.warning(self, "ตั้งปุ่มลัดไม่สำเร็จ", f"{text}\n{reason}")

    def toggle_compact(self):
        self.set_compact(not self.cfg["compact"])
        self.persist()

    def set_compact(self, compact):
        """ซ่อนปุ่มและการตั้งค่าทั้งหมด เหลือคำแปลกับปุ่ม แสดง"""
        self.cfg["compact"] = compact
        self.controls.setVisible(not compact)
        self.status.setVisible(not compact)
        self.compact_btn.setText("แสดง" if compact else "ย่อ")
        if compact:
            self.setMinimumSize(220, 90)
        else:
            self.setMinimumSize(620, 300)
            self.resize(max(self.width(), 620), max(self.height(), 300))

    def combo(self, items):
        box = QComboBox()
        for label, value in items.items():
            box.addItem(label, value)
        return box

    def button(self, text, slot):
        b = QPushButton(text)
        b.clicked.connect(lambda _=False: slot())
        return b

    # ---------- หน้าตาและความโปร่งใส ----------
    def apply_style(self):
        color = TEXT_COLORS[self.cfg["color"] % len(TEXT_COLORS)]
        self.view.setStyleSheet(
            f"QPlainTextEdit {{ background: transparent; border: none; color: {color};"
            f" font-size: {self.cfg['font_size']}pt; }}")
        self.setStyleSheet(
            "QLabel { color: white; background: rgba(0,0,0,150); padding: 2px 5px; border-radius: 4px; }"
            "QPushButton, QComboBox { color: white; background: #33415c; border: none;"
            " border-radius: 5px; padding: 5px 9px; }"
            "QPushButton:hover { background: #46587d; } QPushButton:checked { background: #1f7ae0; }"
            "QComboBox QAbstractItemView { color: white; background: #33415c; }"
            "QCheckBox { color: white; }"
            "QDialog { background: #1d2433; } QLineEdit { color: black; background: white; }")
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        light = TEXT_COLORS[self.cfg["color"] % len(TEXT_COLORS)] == "#111111"
        base = QColor(245, 245, 245) if light else QColor(18, 22, 32)
        base.setAlpha(round(self.slider.value() * 2.55))
        p.setBrush(base)
        p.setPen(QPen(QColor(120, 140, 180, 160), 1))
        p.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 10, 10)

    def next_color(self):
        self.cfg["color"] = (self.cfg["color"] + 1) % len(TEXT_COLORS)
        self.apply_style()
        self.persist()

    # ลากย้ายหน้าต่างด้วยพื้นที่ว่าง
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.drag_from = e.globalPosition().toPoint() - self.pos()

    def mouseMoveEvent(self, e):
        if self.drag_from is not None and e.buttons() & Qt.LeftButton:
            self.move(e.globalPosition().toPoint() - self.drag_from)

    def mouseReleaseEvent(self, _):
        self.drag_from = None

    def open_settings(self):
        dialog = Settings(self.cfg, self)
        if dialog.exec() == QDialog.Accepted:
            self.cfg["api_key"] = dialog.key.text().strip()
            self.cfg["model"] = dialog.model.text().strip() or DEFAULTS["model"]
            self.cfg["tesseract"] = dialog.tess.text().strip().strip('"')
            if dialog.size.text().strip().isdigit():
                self.cfg["font_size"] = min(max(int(dialog.size.text()), 8), 48)
            self.apply_style()
            self.change_hotkey(dialog.hotkey_text())
            self.cfg["hide_from_capture"] = dialog.hide_capture.isChecked()
            self.apply_capture_setting()
            error = self.persist()
            if error:
                QMessageBox.warning(self, "บันทึกการตั้งค่าไม่สำเร็จ", f"{CONFIG_FILE}\n{error}")
            else:
                self.status.setText("บันทึกการตั้งค่าแล้ว")

    # ---------- จับภาพและแปล ----------
    def start_capture(self, for_watch=False):
        if self.busy or self.overlays or QApplication.activeModalWidget():
            if for_watch:
                self.watch_btn.setChecked(False)
            return
        self.stop_watch()
        self.leave_edit()
        self.picking_watch = for_watch
        self.watch_btn.setChecked(for_watch)
        self.busy = True
        self.stop_speech()
        self.hide()  # ไม่ให้หน้าต่างโปรแกรมติดไปในภาพ
        QTimer.singleShot(250, self.show_overlays)

    def show_overlays(self):
        self.overlays = [Overlay(s) for s in QGuiApplication.screens()]
        for o in self.overlays:
            o.selected.connect(self.on_selected)
            o.showFullScreen()
        active = next((o for o in self.overlays if o.geometry().contains(QCursor.pos())), self.overlays[0])
        active.activateWindow()
        active.setFocus()

    def on_selected(self, selection):
        for o in self.overlays:
            o.close()
            o.deleteLater()
        self.overlays = []
        self.showNormal()
        self.raise_()
        if selection is None:
            self.busy = False
            self.watch_btn.setChecked(False)
            return

        pixmap, screen, rect = selection
        if self.picking_watch:
            self.busy = False
            self.start_watch(screen, rect)
            return
        job = self.make_job(pixmap)
        self.spoken_lang = job["target"]
        self.status.setText("กำลังแปล...")
        self.view.setPlainText("กำลังแปล...")
        threading.Thread(target=self.work, args=(job,), daemon=True).start()

    def make_job(self, pixmap=None):
        return {
            "png": None if pixmap is None else to_png(pixmap), "mode": self.mode.currentData(), "ocr_lang": self.source.currentData(),
            "target": self.target.currentData(),
            "api_key": self.cfg["api_key"] or os.environ.get("GEMINI_API_KEY", ""),
            "model": self.cfg["model"], "tesseract": self.cfg["tesseract"],
        }

    def translate(self, job, text=None):
        """คืน (ต้นฉบับ, คำแปล, ข้อความสถานะ) ถ้ามี text ที่อ่านไว้แล้ว โหมด Google จะไม่อ่านซ้ำ"""
        note = "แปลเสร็จแล้ว"
        if job["mode"] != "ai":
            try:
                return (*self.google(job, text), note)
            except engines.GoogleBlocked:
                if not job["api_key"]:
                    raise
                source, result, model = engines.ai_translate_any(
                    job["png"], job["target"], job["api_key"], job["model"])
                return source, result, f"Google บล็อกชั่วคราว จึงแปลด้วย AI ({model})"
        try:
            source, result, model = engines.ai_translate_any(
                job["png"], job["target"], job["api_key"], job["model"])
            return source, result, f"{note} ({model})"
        except engines.AIUnavailable as ai_error:
            try:
                source, result = self.google(job, text)
            except Exception as e:
                raise engines.TranslateError(f"{ai_error}\n\nลองใช้ Google แทนแล้วแต่ไม่สำเร็จ: {e}") from e
            return source, result, "AI ใช้ไม่ได้ตอนนี้ จึงแปลด้วย Google แทน"

    def work(self, job, typed=None):
        try:
            if typed is None:
                source, result, note = self.translate(job)
            else:
                source, result, note = self.translate_typed(job, typed)
            if not source:
                raise engines.TranslateError("ไม่พบข้อความในพื้นที่ที่เลือก")
            self.signals.done.emit(source, result, note)
        except engines.TranslateError as e:
            self.signals.failed.emit(str(e))
        except Exception as e:  # กันโปรแกรมค้างที่สถานะ กำลังแปล
            self.signals.failed.emit(f"เกิดข้อผิดพลาด: {e}")

    # ---------- ต้นฉบับ: พิมพ์หรือแก้ข้อความ แล้วแปล ----------
    def leave_edit(self):
        """ออกจากหน้าต้นฉบับโดยไม่สั่งแปล"""
        self.original_btn.blockSignals(True)
        self.original_btn.setChecked(False)
        self.original_btn.blockSignals(False)
        self.original_btn.setText("ดูต้นฉบับ")
        self.view.setReadOnly(True)
        self.show_hint()

    def toggle_original(self, editing):
        if editing:
            if self.busy:  # กำลังแปลอยู่ ยังไม่ให้พิมพ์ เพราะผลจะมาทับ
                self.leave_edit()
                return
            self.stop_watch()
            self.stop_speech()
            self.original_btn.setText("แปลเลย")
            self.view.setReadOnly(False)
            self.view.setPlaceholderText("พิมพ์หรือวางข้อความที่นี่ แล้วกด แปลเลย")
            self.view.setPlainText(self.source_text)
            self.view.setFocus()
            self.status.setText("พิมพ์ได้เลย เลือกภาษาปลายทางที่ช่อง เป็น")
            return

        text = self.view.toPlainText().strip("\n")
        self.leave_edit()
        request = (text, self.target.currentData(), self.mode.currentData())
        if not text.strip():
            self.source_text = self.translated = ""
            self.last_request = None
            self.show_text()
        elif request == self.last_request:  # ไม่ได้แก้อะไร ไม่ต้องแปลซ้ำ
            self.show_text()
        else:
            self.translate_text(text)

    def translate_text(self, text):
        job = self.make_job()
        self.busy = True
        self.source_text, self.translated = text, ""  # เก็บที่พิมพ์ไว้ แม้แปลไม่สำเร็จ
        self.last_request = None
        self.spoken_lang = job["target"]
        self.status.setText("กำลังแปล...")
        self.view.setPlainText("กำลังแปล...")
        threading.Thread(target=self.work, args=(job, text), daemon=True).start()

    def update_frame(self):
        hidden = self.frame_btn.isChecked()
        self.frame_btn.setText("แสดงกรอบ" if hidden else "ซ่อนกรอบ")
        if self.watch_frame:
            self.watch_frame.setVisible(not hidden)

    # ---------- แปลต่อเนื่อง ----------
    def toggle_watch(self, on):
        if on:
            self.start_capture(for_watch=True)
        else:
            self.stop_watch()
            self.status.setText("หยุดแปลต่อเนื่องแล้ว")

    def start_watch(self, screen, rect):
        self.watch = (screen, rect)
        self.detector = watcher.ChangeDetector()
        self.watch_errors = 0
        self.watch_busy = False
        self.leave_edit()
        self.watch_frame = RegionFrame(screen, rect)
        self.update_frame()
        self.watch_btn.setText("หยุดต่อเนื่อง")
        self.watch_btn.setChecked(True)
        self.status.setText("กำลังรอข้อความในช่อง...")
        self.view.setPlainText("กำลังรอข้อความในช่อง...")
        self.watch_timer.start()

    def stop_watch(self):
        self.watch_timer.stop()
        self.watch_id += 1  # ทิ้งผลที่ยังค้างอยู่
        self.watch = None
        if self.watch_frame:
            self.watch_frame.close()
            self.watch_frame.deleteLater()
            self.watch_frame = None
        self.watch_btn.setText("แปลต่อเนื่อง")
        self.watch_btn.setChecked(False)

    def watch_tick(self):
        if not self.watch or self.watch_busy or self.busy or QApplication.activeModalWidget():
            return
        screen, rect = self.watch
        area = rect.translated(screen.geometry().topLeft())
        if not self.excluded and not self.isMinimized() and self.frameGeometry().intersects(area):
            self.status.setText("ย้ายหน้าต่างโปรแกรมออกจากช่องที่แปล")
            return
        pixmap = screen.grabWindow(0, rect.x(), rect.y(), rect.width(), rect.height())
        self.watch_busy = True
        args = (self.watch_id, self.make_job(pixmap), self.detector)
        threading.Thread(target=self.watch_work, args=args, daemon=True).start()

    def watch_work(self, watch_id, job, detector):
        try:
            text = None
            try:  # อ่านข้อความในเครื่องก่อน เพื่อรู้ว่าเปลี่ยนหรือยังโดยไม่เสียโควตา
                text = engines.ocr(job["png"], job["ocr_lang"], job["tesseract"])
                key = watcher.text_key(text)
            except engines.TranslateError:
                if job["mode"] != "ai":
                    raise
                key = watcher.image_key(job["png"])
            gap = AI_MIN_GAP if job["mode"] == "ai" or engines.google_blocked() else GOOGLE_MIN_GAP
            if detector.feed(key, time.monotonic(), gap):
                source, result, note = self.translate(job, text)
                if source:
                    self.signals.watch_done.emit(watch_id, source, result, note)
                    return
            self.signals.watch_idle.emit(watch_id)
        except Exception as e:
            self.signals.watch_failed.emit(watch_id, str(e))

    def on_watch_done(self, watch_id, source, result, note):
        if watch_id != self.watch_id:
            return
        self.watch_busy = False
        self.watch_errors = 0
        self.spoken_lang = self.target.currentData()
        self.on_done(source, result, note)

    def on_watch_idle(self, watch_id):
        if watch_id == self.watch_id:
            self.watch_busy = False

    def on_watch_failed(self, watch_id, message):
        if watch_id != self.watch_id:
            return
        self.watch_busy = False
        self.watch_errors += 1
        self.status.setText("แปลไม่สำเร็จ")
        self.view.setPlainText(message)
        if self.watch_errors >= 3:  # ผิดพลาดซ้ำ ให้หยุดเอง
            self.stop_watch()
            self.status.setText("หยุดแปลต่อเนื่อง เพราะผิดพลาดหลายครั้ง")

    def translate_typed(self, job, text):
        if job["mode"] == "ai":
            try:
                _, result, model = engines.ai_translate_any(
                    None, job["target"], job["api_key"], job["model"], text)
                return text, result, f"แปลเสร็จแล้ว ({model})"
            except engines.AIUnavailable:
                return text, engines.google_translate(text, job["target"]), "AI ใช้ไม่ได้ตอนนี้ จึงแปลด้วย Google แทน"
        try:
            return text, engines.google_translate(text, job["target"]), "แปลเสร็จแล้ว"
        except engines.GoogleBlocked:
            if not job["api_key"]:
                raise
            _, result, model = engines.ai_translate_any(
                None, job["target"], job["api_key"], job["model"], text)
            return text, result, f"Google บล็อกชั่วคราว จึงแปลด้วย AI ({model})"

    def google(self, job, text=None):
        source = engines.ocr(job["png"], job["ocr_lang"], job["tesseract"]) if text is None else text
        return source, engines.google_translate(source, job["target"]) if source else ""

    def on_done(self, source, result, note):
        self.busy = False
        self.source_text, self.translated = source, result
        self.last_request = (source, self.spoken_lang, self.mode.currentData())
        self.show_text()
        self.status.setText(note)
        if self.speak_auto.isChecked():
            self.speak()

    # ---------- อ่านออกเสียง ----------
    def toggle_speech(self):
        if self.speech_loading or self.player.playbackState() == QMediaPlayer.PlayingState:
            self.stop_speech()
        elif not self.busy:
            self.speak()

    def speak(self):
        self.stop_speech()
        if not self.translated.strip():
            return
        self.speech_loading = True
        self.update_speak_button()
        args = (self.speech_id, self.translated, self.spoken_lang)
        threading.Thread(target=self.load_speech, args=args, daemon=True).start()

    def load_speech(self, speech_id, text, lang):
        try:
            self.signals.audio.emit(speech_id, engines.speech_mp3(text, lang))
        except Exception as e:
            self.signals.audio_failed.emit(speech_id, str(e))

    def on_audio(self, speech_id, data):
        if speech_id != self.speech_id:
            return
        self.speech_loading = False
        try:
            with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
                f.write(data)
        except OSError as e:
            self.on_audio_failed(speech_id, f"บันทึกไฟล์เสียงไม่ได้: {e}")
            return
        self.audio_file = f.name
        self.player.setSource(QUrl.fromLocalFile(self.audio_file))
        self.player.setPlaybackRate(self.speed.currentData())
        self.player.play()
        self.update_speak_button()

    def on_audio_failed(self, speech_id, message):
        if speech_id == self.speech_id:
            self.speech_loading = False
            self.update_speak_button()
            self.status.setText(message)

    def stop_speech(self):
        self.speech_id += 1
        self.speech_loading = False
        self.player.stop()
        self.player.setSource(QUrl())  # ปล่อยไฟล์ก่อนลบ
        if self.audio_file:
            try:
                os.remove(self.audio_file)
            except OSError:
                pass
            self.audio_file = None
        self.update_speak_button()

    def update_speak_button(self):
        active = self.speech_loading or self.player.playbackState() == QMediaPlayer.PlayingState
        self.speak_btn.setText("หยุด" if active else "ฟัง")

    # ---------- กันหน้าต่างติดในภาพจับหน้าจอ ----------
    def apply_capture_setting(self):
        if sys.platform != "win32":
            return
        hide = self.cfg["hide_from_capture"]
        ok = False
        if not hide or sys.getwindowsversion().build >= 19041:  # Windows 10 รุ่น 2004 ขึ้นไป
            ok = ctypes.windll.user32.SetWindowDisplayAffinity(
                wintypes.HWND(int(self.winId())), WDA_EXCLUDEFROMCAPTURE if hide else WDA_NONE)
        self.excluded = bool(hide and ok)
        if hide and not ok:
            self.status.setText("เครื่องนี้กันหน้าต่างจากการจับภาพไม่ได้")

    def on_failed(self, message):
        self.busy = False
        self.view.setPlainText(message)
        self.status.setText("แปลไม่สำเร็จ")

    def show_text(self):
        self.view.setPlainText(self.translated)

    def persist(self):
        g = self.geometry()
        self.cfg.update(
            mode=self.mode.currentData(), source=self.source.currentText(),
            target=self.target.currentText(), opacity=self.slider.value(),
            speak=self.speak_auto.isChecked(), speed=self.speed.currentData(),
            hide_frame=self.frame_btn.isChecked())
        if not self.isMinimized():
            self.cfg["geometry"] = [g.x(), g.y(), g.width(), g.height()]
        return save_config(self.cfg)

    def closeEvent(self, e):
        self.stop_watch()
        self.stop_speech()
        self.persist()
        e.accept()
        QApplication.quit()


def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    window = MainWindow()

    if sys.platform == "win32":
        hotkey_filter = HotkeyFilter(window.start_capture)
        app.installNativeEventFilter(hotkey_filter)
        if not window.register_hotkey(window.cfg["hotkey"]):
            window.status.setText(f"ใช้ปุ่มลัด {window.cfg['hotkey']} ไม่ได้ เปลี่ยนได้ในปุ่ม ตั้งค่า")
        app.aboutToQuit.connect(window.unregister_hotkey)

    window.show()
    window.apply_capture_setting()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
