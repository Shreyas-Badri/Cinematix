#!/usr/bin/env python3
"""
Cinematix GUI — v4.0  (PyQt6 Edition)
Hardware-accelerated desktop UI.

Run:
    python gui/app.py
"""

import os, sys, json, math, time, random, shutil, threading, importlib.util
from pathlib import Path
from datetime import datetime

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QFrame, QLabel, QPushButton,
    QLineEdit, QTextEdit, QScrollArea, QVBoxLayout, QHBoxLayout,
    QGridLayout, QStackedWidget, QFileDialog, QMessageBox, QDialog,
    QFormLayout, QComboBox, QGraphicsDropShadowEffect, QGraphicsOpacityEffect,
    QSizePolicy, QRadioButton, QCheckBox, QButtonGroup, QAbstractScrollArea,
    QScrollBar,
)
from PyQt6.QtCore import (
    Qt, QTimer, QPropertyAnimation, QEasingCurve, QParallelAnimationGroup,
    QThread, QRect, QPoint, QSize, QRectF, QPointF, QUrl,
    pyqtSignal, pyqtProperty,
)
from PyQt6.QtGui import (
    QPainter, QColor, QPen, QBrush, QLinearGradient, QRadialGradient,
    QFont, QPainterPath, QDragEnterEvent, QDropEvent, QDragMoveEvent,
    QFontMetrics, QTextCharFormat, QTextCursor, QDesktopServices,
)

# ══════════════════════════════════════════════════════════════════════════════
#  PATHS & HELPERS
# ══════════════════════════════════════════════════════════════════════════════
GUI_DIR       = Path(__file__).parent.resolve()
PROJECT_ROOT  = GUI_DIR.parent.resolve()
PIPELINE_PATH = PROJECT_ROOT / "pipeline_v4.0.py"
ENV_FILE      = PROJECT_ROOT / ".env"
PROJECTS_JSON = GUI_DIR / "projects.json"


def load_pipeline_module():
    spec = importlib.util.spec_from_file_location("cinematix_pipeline", str(PIPELINE_PATH))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def open_local_path(path: Path):
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve())))

# ══════════════════════════════════════════════════════════════════════════════
#  COLOURS & TYPOGRAPHY
# ══════════════════════════════════════════════════════════════════════════════
BG      = "#0d0f14"
SURF    = "#161b22"
SURF2   = "#1e2530"
SURF3   = "#252d3a"
BORDER  = "#2a3347"
ACCENT  = "#6c63ff"
ACCENT2 = "#00d4aa"
ACCENT3 = "#ff6b9d"
TEXT    = "#e8eaf6"
MUTED   = "#7986a3"
ERR     = "#ff5252"
SUCCESS = "#00e676"
WARN    = "#ffb74d"
WHITE   = "#ffffff"
FONT    = "Segoe UI"
MONO    = "Consolas"

def qc(h: str) -> QColor:
    return QColor(h)

def lerp_qc(a: QColor, b: QColor, t: float) -> QColor:
    t = max(0.0, min(1.0, t))
    return QColor(int(a.red()+(b.red()-a.red())*t),
                  int(a.green()+(b.green()-a.green())*t),
                  int(a.blue()+(b.blue()-a.blue())*t))

APP_QSS = f"""
* {{ font-family: '{FONT}'; color: {TEXT}; }}
QMainWindow, QDialog {{ background: {BG}; }}
QWidget {{ background: transparent; }}
#root {{ background: {BG}; }}
QLineEdit {{
    background: {SURF2}; border: 1px solid {BORDER};
    border-radius: 7px; padding: 7px 12px;
    color: {TEXT}; font-size: 11px;
}}
QLineEdit:focus {{ border: 1.5px solid {ACCENT}; }}
QTextEdit {{
    background: {SURF}; border: none;
    color: {TEXT}; font-family: '{MONO}'; font-size: 10px;
    selection-background-color: {ACCENT};
}}
QPushButton {{
    border-radius: 7px; padding: 8px 20px;
    font-weight: bold; border: none; font-size: 11px;
}}
QLabel {{ background: transparent; }}
QCheckBox {{ spacing: 8px; font-size: 11px; }}
QCheckBox::indicator {{
    width: 16px; height: 16px; border-radius: 4px;
    border: 1.5px solid {BORDER}; background: {SURF2};
}}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}
QRadioButton {{ spacing: 8px; font-size: 11px; }}
QRadioButton::indicator {{
    width: 14px; height: 14px; border-radius: 7px;
    border: 1.5px solid {BORDER}; background: {SURF2};
}}
QRadioButton::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}
QScrollBar:vertical {{
    background: {SURF}; width: 7px; border-radius: 3px;
}}
QScrollBar::handle:vertical {{
    background: {BORDER}; border-radius: 3px; min-height: 24px;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: none; }}
"""

# ══════════════════════════════════════════════════════════════════════════════
#  STYLED BUTTON HELPER
# ══════════════════════════════════════════════════════════════════════════════
def make_btn(text: str, bg: str, fg: str = WHITE,
             hover: str | None = None, font_size: int = 11,
             pad: str = "9px 22px", radius: int = 7) -> QPushButton:
    hov = hover or bg
    b = QPushButton(text)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setStyleSheet(f"""
        QPushButton {{
            background: {bg}; color: {fg};
            padding: {pad}; border-radius: {radius}px;
            font-size: {font_size}px; font-weight: bold; border: none;
        }}
        QPushButton:hover {{ background: {hov}; }}
        QPushButton:disabled {{ background: {SURF3}; color: {MUTED}; }}
    """)
    return b

def glow_shadow(widget: QWidget, color: str = ACCENT, blur: int = 22):
    fx = QGraphicsDropShadowEffect()
    fx.setColor(qc(color))
    fx.setBlurRadius(blur)
    fx.setOffset(0, 0)
    widget.setGraphicsEffect(fx)
    return fx

# ══════════════════════════════════════════════════════════════════════════════
#  PROJECTS MANAGER
# ══════════════════════════════════════════════════════════════════════════════
class ProjectsManager:
    def __init__(self):
        self._load()

    def _load(self):
        if PROJECTS_JSON.exists():
            try:
                data = json.loads(PROJECTS_JSON.read_text("utf-8"))
                self.projects = data if isinstance(data, list) else []
            except Exception:
                backup = PROJECTS_JSON.with_suffix(f".corrupt.{int(time.time())}.json")
                try:
                    shutil.copy2(PROJECTS_JSON, backup)
                except Exception:
                    pass
                self.projects = []
        else:
            self.projects = []

    def _save(self):
        PROJECTS_JSON.write_text(json.dumps(self.projects, indent=2), "utf-8")

    def add(self, name, output_dir, audio, script) -> dict:
        p = {"id": str(int(time.time()*1000)), "name": name,
             "output_dir": output_dir, "audio": audio, "script": script,
             "status": "running",
             "created": datetime.now().strftime("%Y-%m-%d %H:%M"),
             "duration": None, "segments": None, "hits": None}
        self.projects.insert(0, p)
        self._save()
        return p

    def update(self, pid, **kw):
        for p in self.projects:
            if p["id"] == pid:
                p.update(kw)
        self._save()

    def delete(self, pid):
        p = next((x for x in self.projects if x["id"] == pid), None)
        if p:
            od = Path(p["output_dir"])
            if od.exists():
                shutil.rmtree(od, ignore_errors=True)
            self.projects = [x for x in self.projects if x["id"] != pid]
            self._save()

    def all(self):
        self._load()
        return list(self.projects)

# ══════════════════════════════════════════════════════════════════════════════
#  PIPELINE WORKER  (QThread)
# ══════════════════════════════════════════════════════════════════════════════
class PipelineWorker(QThread):
    log_line   = pyqtSignal(str, str)   # text, colour
    step_done  = pyqtSignal(str)
    seg_update = pyqtSignal(int, int)
    finished   = pyqtSignal(dict)
    cancelled  = pyqtSignal()
    errored    = pyqtSignal(str)

    def __init__(self, kwargs: dict, cancel_event: threading.Event):
        super().__init__()
        self._kw = kwargs
        self._cancel_event = cancel_event

    def run(self):
        level_colors = {
            "ok": SUCCESS,
            "warn": WARN,
            "error": ERR,
            "step": ACCENT,
            "info": TEXT,
        }

        def log_cb(msg: str, level: str = "info"):
            if msg.strip():
                self.log_line.emit(msg.rstrip(), level_colors.get(level, TEXT))

        def progress_cb(step: str, detail: str):
            if step == "segment":
                parts = detail.split(":")
                if len(parts) == 2:
                    self.seg_update.emit(int(parts[0]), int(parts[1]))
            elif step != "done":
                self.step_done.emit(step)

        try:
            mod = load_pipeline_module()
            result = mod.run_pipeline(
                progress_callback=progress_cb,
                log_callback=log_cb,
                cancel_event=self._cancel_event,
                **self._kw,
            )
            self.step_done.emit("done")
            self.finished.emit(result or {})
        except Exception as exc:
            if type(exc).__name__ == "PipelineCancelledError" or self._cancel_event.is_set():
                self.log_line.emit("⚠ Pipeline cancelled by user.", WARN)
                self.cancelled.emit()
            else:
                import traceback
                self.log_line.emit(traceback.format_exc(), ERR)
                self.errored.emit(str(exc))
        except BaseException as exc:
            self.log_line.emit(f"Fatal error: {exc}", ERR)
            self.errored.emit(str(exc))


# ══════════════════════════════════════════════════════════════════════════════
#  AMBIENT BACKGROUND  (Compose page — 25 fps QPainter canvas)
# ══════════════════════════════════════════════════════════════════════════════
class AmbientBG(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self._t       = 0
        self._stars   = []
        self._nebulae = []
        self._timer   = QTimer(self)
        self._timer.timeout.connect(self._tick)

    def start(self):
        self._init_particles()
        self._timer.start(40)

    def stop(self):
        self._timer.stop()

    def _init_particles(self):
        w, h = max(self.width(), 800), max(self.height(), 600)
        rng = random.Random(7)
        self._stars = [(rng.uniform(0,w), rng.uniform(0,h),
                        rng.uniform(0.05,0.3), rng.uniform(0.4,1.5))
                       for _ in range(90)]
        self._nebulae = [(rng.uniform(0.1,0.9), rng.uniform(0.1,0.9),
                          rng.uniform(90,200),
                          random.choice([ACCENT, ACCENT2, ACCENT3]),
                          rng.uniform(0, math.tau))
                         for _ in range(7)]

    def _tick(self):
        self._t += 1
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        t = self._t
        w, h = self.width(), self.height()

        # Nebulae — real QRadialGradient glow
        for rx, ry, rad, col, phase in self._nebulae:
            cx = rx*w + math.sin(t*0.008+phase)*20
            cy = ry*h + math.cos(t*0.006+phase)*14
            pulse = 1 + 0.09*math.sin(t*0.03+phase)
            r = rad*pulse
            alpha = int((0.035 + 0.018*math.sin(t*0.02+phase))*255)
            c = qc(col)
            c.setAlpha(alpha)
            trans = QColor(c); trans.setAlpha(0)
            grad = QRadialGradient(QPointF(cx, cy), r)
            grad.setColorAt(0, c)
            grad.setColorAt(1, trans)
            p.setBrush(QBrush(grad))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(cx, cy), r, r)

        # Stars
        for sx, sy, sp, sz in self._stars:
            x = (sx + t*sp) % w
            alpha = int((0.12 + 0.14*math.sin(t*0.05+sx))*255)
            c = QColor(160, 168, 192, max(0, alpha))
            p.setBrush(QBrush(c))
            p.setPen(Qt.PenStyle.NoPen)
            r = sz*0.65
            p.drawEllipse(QPointF(x, sy), r, r)

        p.end()


# ══════════════════════════════════════════════════════════════════════════════
#  LOADING VISUALISATION  (60 fps QPainter — waves, ring, aurora, grid)
# ══════════════════════════════════════════════════════════════════════════════
class LoadingViz(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(200)
        self._t     = 0
        self._stars = []
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)

    def start(self):
        self._t = 0
        w, h = max(self.width(), 800), self.height()
        rng = random.Random(42)
        self._stars = [(rng.uniform(0,w), rng.uniform(0,h),
                        rng.uniform(0.3,1.8), rng.uniform(0.4,2.0))
                       for _ in range(130)]
        self._timer.start(16)   # 60 fps

    def stop(self):
        self._timer.stop()

    def _tick(self):
        self._t += 1
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        t = self._t
        w, h = self.width(), self.height()
        cx, cy = w/2, h/2

        # Stars
        for sx, sy, sp, sz in self._stars:
            x = (sx + t*sp*0.4) % w
            alpha = int((0.22+0.22*math.sin(t*0.04+sx))*255)
            c = QColor(128, 144, 176, max(0, alpha))
            p.setBrush(QBrush(c)); p.setPen(Qt.PenStyle.NoPen)
            r = sz*0.65
            p.drawEllipse(QPointF(x, sy), r, r)

        # Aurora bands — wide semi-transparent sine paths
        for band_i, (col_str, y_off, speed, amp) in enumerate([
            (ACCENT,  -45, 0.012, 32),
            (ACCENT2,  28, 0.009, 22),
            (ACCENT3, -18, 0.007, 16),
        ]):
            pts = QPainterPath()
            alpha = int((0.09+0.04*math.sin(t*0.03+band_i*1.2))*255)
            col = qc(col_str); col.setAlpha(alpha)
            pen = QPen(col, 28)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen); p.setBrush(Qt.BrushStyle.NoBrush)
            first = True
            for px in range(0, w+8, 6):
                y = cy + y_off + math.sin(px*0.008 + t*speed + band_i)*amp
                if first: pts.moveTo(px, y); first = False
                else: pts.lineTo(px, y)
            p.drawPath(pts)

        # Perspective grid (bottom strip)
        vx = w/2; base = h
        gcol = qc(ACCENT); gcol.setAlpha(int(0.07*255))
        p.setPen(QPen(gcol, 1)); p.setBrush(Qt.BrushStyle.NoBrush)
        scroll = (t*1.2) % 40
        for i in range(9):
            yf = (i/8 + scroll/(8*40)) % 1.0
            y  = base - yf*100
            xl = vx + (0 - vx)*(1-yf)
            xr = vx + (w - vx)*(1-yf)
            p.drawLine(QPointF(xl,y), QPointF(xr,y))
        for i in range(15):
            xb = i/14*w
            p.drawLine(QPointF(xb, base), QPointF(vx, base-100))

        # Wave lines
        for wdata in [
            (ACCENT,  0.45, 2, 0.014, 0.07, 26, 0),
            (ACCENT2, 0.30, 1, 0.022, 0.05, 16, 20),
            (ACCENT3, 0.22, 1, 0.009, 0.03, 10,-20),
            ("#8b85ff",0.18,1, 0.030, 0.10,  7,  8),
        ]:
            col_str, alpha, width, f1, f2, amp, yoff = wdata
            wave_path = QPainterPath()
            wc = qc(col_str); wc.setAlpha(int(alpha*255))
            p.setPen(QPen(wc, width)); p.setBrush(Qt.BrushStyle.NoBrush)
            first = True
            for px in range(0, w+4, 4):
                y = cy + yoff + math.sin(px*f1 + t*f2)*amp
                if first: wave_path.moveTo(px, y); first = False
                else: wave_path.lineTo(px, y)
            p.drawPath(wave_path)

        # Outer orbiting ring
        R1 = min(cx, cy)*0.30
        for i in range(20):
            angle = (math.tau*i/20) + t*0.025
            x = cx + R1*math.cos(angle)
            y = cy + R1*math.sin(angle)
            phase = math.sin(t*0.07 + i*0.6)
            r = 2.5 + phase*1.8
            alpha = max(0, int((0.4+0.4*phase)*255))
            col = qc([ACCENT, ACCENT2, ACCENT3][i % 3])
            col.setAlpha(alpha)
            p.setBrush(QBrush(col)); p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(x, y), r, r)

        # Inner counter-ring
        R2 = min(cx, cy)*0.16
        for i in range(10):
            angle = (math.tau*i/10) - t*0.05
            x = cx + R2*math.cos(angle)
            y = cy + R2*math.sin(angle)
            phase = math.sin(t*0.12 + i)
            r = 1.8 + phase*1.2
            alpha = max(0, int((0.5+0.3*phase)*255))
            col = QColor(255,255,255,alpha) if i%2==0 else qc("#8b85ff")
            if i%2!=0: col.setAlpha(alpha)
            p.setBrush(QBrush(col)); p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(x, y), r, r)

        # Central glow — colour-shifting via lerp
        pulse = 1 + 0.14*math.sin(t*0.09)
        hue_t = (t*0.008) % 1.0
        if hue_t < 0.33:
            core = lerp_qc(qc(ACCENT), qc(ACCENT2), hue_t/0.33)
        elif hue_t < 0.66:
            core = lerp_qc(qc(ACCENT2), qc(ACCENT3), (hue_t-0.33)/0.33)
        else:
            core = lerp_qc(qc(ACCENT3), qc(ACCENT), (hue_t-0.66)/0.34)

        for col, r_base, a in [
            (qc(ACCENT), 42, 0.07), (core, 30, 0.18),
            (core,       18, 0.42), (qc("#b0adff"), 10, 0.72),
            (qc(WHITE),   5, 1.00),
        ]:
            col.setAlpha(int(a*255))
            grad = QRadialGradient(QPointF(cx, cy), r_base*pulse)
            col_t = QColor(col); col_t.setAlpha(0)
            grad.setColorAt(0, col); grad.setColorAt(1, col_t)
            p.setBrush(QBrush(grad)); p.setPen(Qt.PenStyle.NoPen)
            r = r_base*pulse
            p.drawEllipse(QPointF(cx, cy), r, r)

        p.end()


# ══════════════════════════════════════════════════════════════════════════════
#  FIREWORK BURST  (Done page — 60 fps particles with physics)
# ══════════════════════════════════════════════════════════════════════════════
class BurstViz(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._particles = []
        self._t         = 0
        self._timer     = QTimer(self)
        self._timer.timeout.connect(self._tick)

    def start(self):
        self._t = 0
        self._particles.clear()
        self._burst()
        self._timer.start(16)

    def stop(self):
        self._timer.stop()
        self._particles.clear()
        self.update()

    def _burst(self):
        cx, cy = self.width()/2, self.height()/2
        rng = random.Random()
        cols = [ACCENT, ACCENT2, ACCENT3, WHITE, WARN, SUCCESS, "#8b85ff"]
        for _ in range(100):
            angle = rng.uniform(0, math.tau)
            speed = rng.uniform(2.5, 9)
            life  = rng.randint(35, 65)
            self._particles.append({
                "x": cx, "y": cy,
                "vx": math.cos(angle)*speed,
                "vy": math.sin(angle)*speed,
                "col": rng.choice(cols),
                "size": rng.uniform(2, 5),
                "life": life, "max": life,
            })

    def _tick(self):
        self._t += 1
        if self._t == 22: self._burst()
        if self._t == 44: self._burst()
        alive = []
        for pt in self._particles:
            pt["x"] += pt["vx"]; pt["y"] += pt["vy"]
            pt["vy"] += 0.20; pt["vx"] *= 0.965
            pt["life"] -= 1
            if pt["life"] > 0:
                alive.append(pt)
        self._particles = alive
        self.update()
        if not alive and self._t > 60:
            self._timer.stop()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        for pt in self._particles:
            frac  = (pt["life"] / pt["max"]) ** 0.6
            alpha = int(frac * 255)
            c = qc(pt["col"]); c.setAlpha(alpha)
            r = pt["size"] * frac
            grad = QRadialGradient(QPointF(pt["x"], pt["y"]), r*2)
            grad.setColorAt(0, c)
            c2 = QColor(c); c2.setAlpha(0)
            grad.setColorAt(1, c2)
            p.setBrush(QBrush(grad)); p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(pt["x"], pt["y"]), r*2, r*2)
        p.end()


# ══════════════════════════════════════════════════════════════════════════════
#  DROP ZONE  — animated glow border via QPropertyAnimation
# ══════════════════════════════════════════════════════════════════════════════
class DropZone(QWidget):
    file_dropped = pyqtSignal(str)

    def __init__(self, title: str, subtitle: str,
                 extensions: list, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self._ext       = [e.lower() for e in extensions]
        self._has_file  = False
        self._glow_val  = 0.0
        self._hover_val = 0.0
        self._path      = ""

        # ── layout ──────────────────────────────────────────────────────────
        lay = QVBoxLayout(self)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.setSpacing(6)

        self._icon_lbl = QLabel("⬇")
        self._icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._icon_lbl.setStyleSheet(f"font-size: 36px; color: {ACCENT};")

        self._title_lbl = QLabel(title)
        self._title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._title_lbl.setStyleSheet(f"font-size: 13px; font-weight: bold; color: {TEXT};")

        self._sub_lbl = QLabel(subtitle)
        self._sub_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._sub_lbl.setStyleSheet(f"font-size: 9px; color: {MUTED};")

        ext_str = "  ".join(extensions)
        self._ext_lbl = QLabel(ext_str)
        self._ext_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._ext_lbl.setStyleSheet(f"font-size: 8px; color: {MUTED};")

        self._file_lbl = QLabel("No file selected")
        self._file_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._file_lbl.setStyleSheet(f"font-size: 9px; font-style: italic; color: {MUTED};")

        browse_btn = make_btn("Browse…", ACCENT, WHITE, "#5a52e0",
                              font_size=9, pad="7px 20px")
        browse_btn.clicked.connect(self._browse)

        for w in [self._icon_lbl, self._title_lbl, self._sub_lbl,
                  self._ext_lbl, self._file_lbl]:
            lay.addWidget(w)
        lay.addSpacing(8)
        lay.addWidget(browse_btn, 0, Qt.AlignmentFlag.AlignCenter)

        # ── idle pulse animation (like CSS animation: pulse 2s ease-in-out infinite) ──
        self._pulse_anim = QPropertyAnimation(self, b"glow")
        self._pulse_anim.setLoopCount(-1)
        self._pulse_anim.setDuration(2200)
        self._pulse_anim.setKeyValueAt(0.0, 0.10)
        self._pulse_anim.setKeyValueAt(0.5, 0.65)
        self._pulse_anim.setKeyValueAt(1.0, 0.10)
        self._pulse_anim.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._pulse_anim.start()

        # ── hover animation ─────────────────────────────────────────────────
        self._hover_anim = QPropertyAnimation(self, b"hoverT")
        self._hover_anim.setDuration(180)
        self._hover_anim.setEasingCurve(QEasingCurve.Type.OutQuad)

    # ── Qt properties (required for QPropertyAnimation) ─────────────────────
    @pyqtProperty(float)
    def glow(self): return self._glow_val

    @glow.setter
    def glow(self, v):
        self._glow_val = v
        self.update()

    @pyqtProperty(float)
    def hoverT(self): return self._hover_val

    @hoverT.setter
    def hoverT(self, v):
        self._hover_val = v
        self.update()

    # ── painting ─────────────────────────────────────────────────────────────
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(1, 1, self.width()-2, self.height()-2)

        # Background
        bg_col = lerp_qc(qc(SURF), qc(SURF2), self._hover_val)
        p.setBrush(QBrush(bg_col)); p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(rect, 12, 12)

        # Glow halos
        if not self._has_file:
            for i in range(4, 0, -1):
                halo = qc(ACCENT)
                halo.setAlphaF(self._glow_val * 0.08 * i)
                halo_rect = QRectF(rect).adjusted(-i*2, -i*2, i*2, i*2)
                p.setPen(QPen(halo, i*1.5))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(halo_rect, 12+i*2, 12+i*2)

        # Border
        if self._has_file:
            bc = qc(ACCENT2)
        else:
            bc = lerp_qc(qc(BORDER), qc(ACCENT), self._glow_val)
        bc.setAlphaF(min(1.0, 0.5 + self._glow_val*0.5))
        p.setPen(QPen(bc, 1.8))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(rect, 12, 12)
        p.end()

    # ── events ───────────────────────────────────────────────────────────────
    def enterEvent(self, _):
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._hover_val)
        self._hover_anim.setEndValue(1.0)
        self._hover_anim.start()

    def leaveEvent(self, _):
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._hover_val)
        self._hover_anim.setEndValue(0.0)
        self._hover_anim.start()

    def dragEnterEvent(self, e: QDragEnterEvent):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dragMoveEvent(self, e: QDragMoveEvent):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e: QDropEvent):
        urls = e.mimeData().urls()
        if urls:
            self._set_path(urls[0].toLocalFile())

    def _browse(self):
        all_exts = " ".join(f"*{ext}" for ext in self._ext)
        pairs = [(f"Supported files", all_exts)]
        pairs += [(f"{ext.upper()} files", f"*{ext}") for ext in self._ext]
        pairs.append(("All files", "*.*"))
        filt = ";;".join(f"{n} ({p})" for n, p in pairs)
        path, _ = QFileDialog.getOpenFileName(self, "Select file", "", filt)
        if path:
            self._set_path(path)

    def _set_path(self, path: str):
        pth = Path(path)
        if not pth.exists():
            return
        if self._ext and pth.suffix.lower() not in self._ext:
            QMessageBox.critical(self, "Wrong file type",
                f"Expected: {', '.join(self._ext)}\nGot: {pth.suffix}")
            return
        self._path = str(pth)
        name = pth.name if len(pth.name) <= 42 else pth.name[:39]+"…"
        self._file_lbl.setText(name)
        self._file_lbl.setStyleSheet(f"font-size: 9px; color: {ACCENT2};")
        self._icon_lbl.setStyleSheet(f"font-size: 40px; color: {ACCENT2};")
        self._has_file = True

        # Accept flash: bright → settle
        flash_anim = QPropertyAnimation(self, b"glow")
        flash_anim.setDuration(600)
        flash_anim.setKeyValueAt(0.0, 1.0)
        flash_anim.setKeyValueAt(0.4, 0.9)
        flash_anim.setKeyValueAt(1.0, 0.8)
        flash_anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)

        self.file_dropped.emit(self._path)

    def get(self) -> str: return self._path

    def clear(self):
        self._path = ""
        self._has_file = False
        self._file_lbl.setText("No file selected")
        self._file_lbl.setStyleSheet(f"font-size: 9px; font-style: italic; color: {MUTED};")
        self._icon_lbl.setStyleSheet(f"font-size: 36px; color: {ACCENT};")
        self.update()


# ══════════════════════════════════════════════════════════════════════════════
#  COMPOSE BUTTON  — shimmer + breathing glow + press
# ══════════════════════════════════════════════════════════════════════════════
class ComposeButton(QWidget):
    clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(280, 56)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._enabled   = False
        self._label     = "⚡  Drop an audio file first"
        self._shimmer_v = 0.0
        self._glow_v    = 0.0
        self._pressed   = False
        self._hovering  = False

        # Shimmer: 0→1 linear loop (like CSS `@keyframes shimmer`)
        self._sh_anim = QPropertyAnimation(self, b"shimmer")
        self._sh_anim.setLoopCount(-1)
        self._sh_anim.setDuration(1600)
        self._sh_anim.setStartValue(0.0)
        self._sh_anim.setEndValue(1.0)

        # Glow pulse: 0→1→0 infinite sine (like CSS `animation: glow 3s ease-in-out infinite`)
        self._glow_anim = QPropertyAnimation(self, b"glowP")
        self._glow_anim.setLoopCount(-1)
        self._glow_anim.setDuration(2800)
        self._glow_anim.setKeyValueAt(0.0, 0.0)
        self._glow_anim.setKeyValueAt(0.5, 1.0)
        self._glow_anim.setKeyValueAt(1.0, 0.0)
        self._glow_anim.setEasingCurve(QEasingCurve.Type.InOutSine)

    @pyqtProperty(float)
    def shimmer(self): return self._shimmer_v

    @shimmer.setter
    def shimmer(self, v):
        self._shimmer_v = v
        self.update()

    @pyqtProperty(float)
    def glowP(self): return self._glow_v

    @glowP.setter
    def glowP(self, v):
        self._glow_v = v
        self.update()

    def set_enabled(self, on: bool, label: str = "⚡  COMPOSE"):
        self._enabled = on
        self._label   = label
        if on:
            self._sh_anim.start()
            self._glow_anim.start()
        else:
            self._sh_anim.stop()
            self._glow_anim.stop()
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        scale = 0.94 if self._pressed else (1.03 if self._hovering and self._enabled else 1.0)
        sw, sh = int(w*scale), int(h*scale)
        ox, oy = (w-sw)//2, (h-sh)//2

        if self._enabled:
            # Outer glow ring via QRadialGradient
            glow_alpha = int((0.10 + 0.12*self._glow_v)*255)
            glow_c = qc(ACCENT); glow_c.setAlpha(glow_alpha)
            glow_c0 = QColor(glow_c); glow_c0.setAlpha(0)
            grad_g = QRadialGradient(QPointF(w/2, h/2), max(sw,sh)*0.7)
            grad_g.setColorAt(0.5, glow_c)
            grad_g.setColorAt(1.0, glow_c0)
            p.setBrush(QBrush(grad_g)); p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(ox-10, oy-10, sw+20, sh+20, 18, 18)

            # Button body gradient
            grad = QLinearGradient(ox, oy, ox+sw, oy)
            grad.setColorAt(0.0, qc("#6c63ff"))
            grad.setColorAt(1.0, qc("#8b7fff"))
            p.setBrush(QBrush(grad))
        else:
            p.setBrush(QBrush(qc(SURF3)))

        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(ox, oy, sw, sh, 10, 10)

        # Shimmer band
        if self._enabled:
            sx = int(ox + self._shimmer_v*(sw+100) - 50)
            band = QLinearGradient(sx, oy, sx+90, oy)
            band.setColorAt(0.0, QColor(255,255,255,0))
            band.setColorAt(0.5, QColor(255,255,255,55))
            band.setColorAt(1.0, QColor(255,255,255,0))
            p.setBrush(QBrush(band))
            path = QPainterPath()
            path.addRoundedRect(QRectF(ox, oy, sw, sh), 10, 10)
            p.setClipPath(path)
            p.drawRect(sx, oy, 90, sh)
            p.setClipping(False)

        # Label
        col = qc(WHITE) if self._enabled else qc(MUTED)
        p.setPen(QPen(col))
        fnt = QFont(FONT, 13, QFont.Weight.Bold)
        p.setFont(fnt)
        p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter, self._label)
        p.end()

    def mousePressEvent(self, _):
        if self._enabled:
            self._pressed = True
            self.update()

    def mouseReleaseEvent(self, _):
        if self._enabled and self._pressed:
            self._pressed = False
            self.update()
            self.clicked.emit()
        self._pressed = False

    def enterEvent(self, _): self._hovering = True;  self.update()
    def leaveEvent(self, _): self._hovering = False; self._pressed = False; self.update()


# ══════════════════════════════════════════════════════════════════════════════
#  STEP TRACKER  — animated connector + pulsing active icon
# ══════════════════════════════════════════════════════════════════════════════
class StepBar(QWidget):
    STEPS = [
        ("transcribe", "🎙", "Transcribe"),
        ("director",   "🎬", "Director"),
        ("footage",    "🔍", "Footage"),
        ("assemble",   "✂",  "Assemble"),
        ("edl",        "📋", "EDL"),
        ("manifest",   "💾", "Manifest"),
        ("done",       "✅", "Done"),
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(72)
        self._active_idx = 0
        self._progress   = 0.0   # animated fill 0→1 per step

        # Animated progress bar fill
        self._prog_anim = QPropertyAnimation(self, b"progress")
        self._prog_anim.setDuration(500)
        self._prog_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        # Active icon pulse
        self._pulse_v = 0.5
        self._pulse_anim = QPropertyAnimation(self, b"pulseV")
        self._pulse_anim.setLoopCount(-1)
        self._pulse_anim.setDuration(900)
        self._pulse_anim.setKeyValueAt(0.0, 0.4)
        self._pulse_anim.setKeyValueAt(0.5, 1.0)
        self._pulse_anim.setKeyValueAt(1.0, 0.4)
        self._pulse_anim.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._pulse_anim.start()

    @pyqtProperty(float)
    def progress(self): return self._progress

    @progress.setter
    def progress(self, v):
        self._progress = v
        self.update()

    @pyqtProperty(float)
    def pulseV(self): return self._pulse_v

    @pulseV.setter
    def pulseV(self, v):
        self._pulse_v = v
        self.update()

    def set_step(self, step_id: str):
        ids = [s[0] for s in self.STEPS]
        if step_id in ids:
            new_idx = ids.index(step_id)
            old_prog = self._active_idx / max(len(self.STEPS)-1, 1)
            new_prog = new_idx / max(len(self.STEPS)-1, 1)
            self._active_idx = new_idx
            self._prog_anim.stop()
            self._prog_anim.setStartValue(old_prog)
            self._prog_anim.setEndValue(new_prog)
            self._prog_anim.start()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        n = len(self.STEPS)
        step_w = w / n

        # Connector track
        track_y = h // 2 - 8
        p.setBrush(QBrush(qc(SURF3))); p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(20, track_y, w-40, 4, 2, 2)

        # Filled portion
        fill_w = int((w-40) * self._progress)
        if fill_w > 0:
            p.setBrush(QBrush(qc(SUCCESS)))
            p.drawRoundedRect(20, track_y, fill_w, 4, 2, 2)

        # Lead dot on active position
        lead_x = 20 + int((w-40) * self._progress)
        lc = qc(ACCENT); lc.setAlphaF(self._pulse_v)
        p.setBrush(QBrush(lc)); p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(lead_x, track_y+2), 6, 6)

        # Step icons & labels
        for i, (sid, icon, label) in enumerate(self.STEPS):
            cx = step_w*i + step_w/2
            if i < self._active_idx:
                icon_col = qc(SUCCESS)
                txt_col  = qc(SUCCESS)
                font_size = 14
            elif i == self._active_idx:
                # Pulse the active icon
                icon_col = lerp_qc(qc(MUTED), qc(ACCENT), self._pulse_v)
                txt_col  = qc(ACCENT)
                font_size = 16
            else:
                icon_col = qc(MUTED)
                txt_col  = qc(MUTED)
                font_size = 13

            # Icon
            p.setPen(QPen(icon_col))
            p.setFont(QFont(FONT, font_size))
            p.drawText(QRectF(cx-30, 2, 60, 38), Qt.AlignmentFlag.AlignCenter, icon)

            # Label
            p.setPen(QPen(txt_col))
            p.setFont(QFont(FONT, 7, QFont.Weight.Bold if i == self._active_idx else QFont.Weight.Normal))
            p.drawText(QRectF(cx-30, 40, 60, 28), Qt.AlignmentFlag.AlignCenter, label)

        p.end()


# ══════════════════════════════════════════════════════════════════════════════
#  SETTINGS DIALOG  (edits .env in project root)
# ══════════════════════════════════════════════════════════════════════════════
class SettingsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Cinematix Settings")
        self.setMinimumWidth(480)
        self.setStyleSheet(f"QDialog {{ background: {SURF}; color: {TEXT}; }}")

        mod = load_pipeline_module()
        mod.reload_config()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(14)

        hdr = QLabel("API Keys & Model Configuration")
        hdr.setStyleSheet(f"font-size: 15px; font-weight: bold; color: {WHITE};")
        lay.addWidget(hdr)

        sub = QLabel(f"Saved locally to {ENV_FILE}")
        sub.setStyleSheet(f"font-size: 9px; color: {MUTED};")
        lay.addWidget(sub)

        form = QFormLayout()
        form.setSpacing(10)

        self._pexels = QLineEdit(mod.PEXELS_API_KEY)
        self._pexels.setEchoMode(QLineEdit.EchoMode.Password)
        self._pexels.setPlaceholderText("Pexels API key")

        self._pixabay = QLineEdit(mod.PIXABAY_API_KEY)
        self._pixabay.setEchoMode(QLineEdit.EchoMode.Password)
        self._pixabay.setPlaceholderText("Pixabay API key")

        self._ollama = QLineEdit(mod.OLLAMA_HOST)
        self._director = QLineEdit(mod.DIRECTOR_MODEL)
        self._vision = QLineEdit(mod.VISION_MODEL)

        form.addRow("Pexels API Key", self._pexels)
        form.addRow("Pixabay API Key", self._pixabay)
        form.addRow("Ollama Host", self._ollama)
        form.addRow("Director Model", self._director)
        form.addRow("Vision Model", self._vision)
        lay.addLayout(form)

        btns = QHBoxLayout()
        btns.addStretch()
        cancel = make_btn("Cancel", SURF2, TEXT, SURF3, 9, "7px 16px")
        save = make_btn("Save", ACCENT, WHITE, "#5a52e0", 9, "7px 18px")
        cancel.clicked.connect(self.reject)
        save.clicked.connect(self._save)
        btns.addWidget(cancel)
        btns.addWidget(save)
        lay.addLayout(btns)

    def _save(self):
        existing: dict[str, str] = {}
        if ENV_FILE.exists():
            for line in ENV_FILE.read_text("utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    existing[k.strip()] = v.strip()

        existing["PEXELS_API_KEY"] = self._pexels.text().strip()
        existing["PIXABAY_API_KEY"] = self._pixabay.text().strip()
        existing["OLLAMA_HOST"] = self._ollama.text().strip() or "http://localhost:11434"
        existing["DIRECTOR_MODEL"] = self._director.text().strip() or "qwen2.5:14b"
        existing["VISION_MODEL"] = self._vision.text().strip() or "llava"

        lines = [f"{k}={v}" for k, v in existing.items()]
        ENV_FILE.write_text("\n".join(lines) + "\n", "utf-8")
        self.accept()


# ══════════════════════════════════════════════════════════════════════════════
#  COMPOSE PAGE
# ══════════════════════════════════════════════════════════════════════════════
class ComposePage(QWidget):
    compose_requested = pyqtSignal(dict)

    def __init__(self, manager, parent=None):
        super().__init__(parent)
        self._manager = manager
        self._build()

    def _build(self):
        # Ambient background layer (behind everything)
        self._ambient = AmbientBG(self)
        self._ambient.setGeometry(self.rect())

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── Header ────────────────────────────────────────────────────────────
        hdr = QWidget(); hdr.setStyleSheet(f"background: transparent;")
        hl  = QHBoxLayout(hdr)
        hl.setContentsMargins(30, 20, 30, 10)

        self._proj_btn = make_btn("☰  Projects", SURF, TEXT, SURF2, 10, "9px 16px")
        self._proj_btn.setFixedWidth(120)
        hl.addWidget(self._proj_btn)
        hl.addSpacing(20)

        title = QLabel("Cinematix")
        title.setStyleSheet(f"font-size: 24px; font-weight: bold; color: {WHITE};")
        hl.addWidget(title)

        self._title_t = 0
        self._title_timer = QTimer(self)
        self._title_timer.timeout.connect(self._animate_title)
        self._title_timer.start(50)
        self._title_lbl = title

        ver = QLabel("Pipeline v4.0")
        ver.setStyleSheet(f"font-size: 13px; color: {ACCENT};")
        hl.addWidget(ver)
        hl.addStretch()

        self._settings_btn = make_btn("⚙  Settings", SURF, TEXT, SURF2, 10, "9px 16px")
        self._settings_btn.clicked.connect(self._open_settings)
        hl.addWidget(self._settings_btn)
        root.addWidget(hdr)

        # Subtitle
        sub = QLabel("Drop your script & audio — Cinematix handles the rest.")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setStyleSheet(f"font-size: 11px; color: {MUTED};")
        root.addWidget(sub)
        root.addSpacing(12)

        # ── Drop zones ────────────────────────────────────────────────────────
        zones_row = QHBoxLayout()
        zones_row.setContentsMargins(30, 0, 30, 0)
        zones_row.setSpacing(16)

        self._script_box = DropZone("Script (.txt)", "Drag & drop or click Browse",
                                    [".txt"])
        self._audio_box  = DropZone("Voiceover Audio", "Drag & drop or click Browse",
                                    [".mp3", ".m4a", ".wav", ".flac"])
        self._audio_box.file_dropped.connect(self._on_audio_dropped)
        self._script_box.file_dropped.connect(lambda _: self._update_btn())

        zones_row.addWidget(self._script_box, 1)
        zones_row.addWidget(self._audio_box,  1)
        root.addLayout(zones_row, 1)
        root.addSpacing(16)

        # ── Output dir ────────────────────────────────────────────────────────
        out_row = QHBoxLayout()
        out_row.setContentsMargins(30, 0, 30, 0)
        out_lbl = QLabel("Output directory")
        out_lbl.setStyleSheet(f"color: {MUTED}; font-size: 10px; font-weight: bold;")
        out_lbl.setFixedWidth(130)
        self._out_entry = QLineEdit(str(Path(GUI_DIR.parent / "output").resolve()))
        browse_out = make_btn("Browse…", SURF2, TEXT, SURF3, 9, "6px 14px")
        browse_out.clicked.connect(self._browse_out)
        out_row.addWidget(out_lbl)
        out_row.addWidget(self._out_entry, 1)
        out_row.addWidget(browse_out)
        root.addLayout(out_row)
        root.addSpacing(8)

        # ── Project name ──────────────────────────────────────────────────────
        name_row = QHBoxLayout()
        name_row.setContentsMargins(30, 0, 30, 0)
        name_lbl = QLabel("Project name")
        name_lbl.setStyleSheet(f"color: {MUTED}; font-size: 10px; font-weight: bold;")
        name_lbl.setFixedWidth(130)
        self._name_entry = QLineEdit(f"Project_{datetime.now().strftime('%Y%m%d_%H%M')}")
        name_row.addWidget(name_lbl)
        name_row.addWidget(self._name_entry, 1)
        root.addLayout(name_row)
        root.addSpacing(10)

        # ── Advanced toggle ───────────────────────────────────────────────────
        self._adv_btn = make_btn("⚙  Advanced options ▾", "transparent", MUTED,
                                 "transparent", 9, "4px 30px")
        self._adv_btn.clicked.connect(self._toggle_adv)
        root.addWidget(self._adv_btn, 0, Qt.AlignmentFlag.AlignLeft)
        root.setContentsMargins(0, 0, 0, 0)

        self._adv_panel = QWidget()
        self._adv_panel.setStyleSheet(f"background: {SURF2}; border-radius: 8px;")
        self._adv_panel.setVisible(False)
        ap_outer = QVBoxLayout(self._adv_panel)
        ap_outer.setContentsMargins(20, 12, 20, 12)
        ap_outer.setSpacing(8)

        ap = QHBoxLayout()
        ap.addWidget(QLabel("Whisper:"))

        self._model_var = "base"
        self._model_btns = QButtonGroup(self)
        for m in ["tiny","base","small","medium","large"]:
            rb = QRadioButton(m)
            rb.setChecked(m == "base")
            rb.toggled.connect(lambda chk, mm=m: setattr(self, "_model_var", mm) if chk else None)
            self._model_btns.addButton(rb)
            ap.addWidget(rb)

        ap.addSpacing(16)
        ap.addWidget(QLabel("Lang:"))
        self._lang_combo = QComboBox()
        self._lang_combo.addItems(["en", "auto", "hi", "es", "fr", "de"])
        self._lang_combo.setStyleSheet(
            f"background: {SURF}; border: 1px solid {BORDER}; border-radius: 5px; padding: 3px 8px; color: {TEXT};"
        )
        ap.addWidget(self._lang_combo)
        ap.addStretch()

        ap2 = QHBoxLayout()
        self._gpu_cb    = QCheckBox("GPU");          self._gpu_cb.setChecked(True)
        self._vision_cb = QCheckBox("Vision (LLaVA)"); self._vision_cb.setChecked(True)
        self._split_cb  = QCheckBox("Auto-split");   self._split_cb.setChecked(True)
        self._yake_cb   = QCheckBox("Allow YAKE fallback"); self._yake_cb.setChecked(False)
        for cb in [self._gpu_cb, self._vision_cb, self._split_cb, self._yake_cb]:
            ap2.addWidget(cb)
        ap2.addStretch()

        ap_outer.addLayout(ap)
        ap_outer.addLayout(ap2)

        adv_wrapper = QHBoxLayout()
        adv_wrapper.setContentsMargins(30, 0, 30, 0)
        adv_wrapper.addWidget(self._adv_panel)
        root.addLayout(adv_wrapper)

        # ── Compose button ────────────────────────────────────────────────────
        self._compose_btn = ComposeButton(self)
        self._compose_btn.clicked.connect(self._on_compose)
        root.addWidget(self._compose_btn, 0, Qt.AlignmentFlag.AlignCenter)
        root.addSpacing(28)

        self._adv_open = False
        self._update_btn()

    def _open_settings(self):
        SettingsDialog(self).exec()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._ambient.setGeometry(self.rect())

    def _animate_title(self):
        self._title_t += 1
        t = self._title_t
        r = int(108 + 60*max(0, math.sin(t*0.06))*0.4)
        g = int(99  + 60*max(0, math.sin(t*0.06+1))*0.2)
        b = int(255 - 30*max(0, math.sin(t*0.06+2))*0.3)
        self._title_lbl.setStyleSheet(
            f"font-size: 24px; font-weight: bold; "
            f"color: rgb({min(255,r)},{min(255,g)},{min(255,b)});")

    def _toggle_adv(self):
        self._adv_open = not self._adv_open
        self._adv_panel.setVisible(self._adv_open)
        self._adv_btn.setText("⚙  Advanced options ▴" if self._adv_open
                              else "⚙  Advanced options ▾")

    def _browse_out(self):
        d = QFileDialog.getExistingDirectory(self, "Select output folder")
        if d: self._out_entry.setText(d)

    def _on_audio_dropped(self, path):
        self._name_entry.setText(Path(path).stem)
        self._update_btn()

    def _update_btn(self):
        has = bool(self._audio_box.get())
        self._compose_btn.set_enabled(has, "⚡  COMPOSE" if has
                                      else "⚡  Drop an audio file first")

    def _on_compose(self):
        audio  = self._audio_box.get()
        script = self._script_box.get()
        out    = self._out_entry.text().strip()
        name   = self._name_entry.text().strip() or "Untitled"
        if not audio:
            QMessageBox.warning(self, "Missing audio", "Please select a voiceover file.")
            return
        if not out:
            QMessageBox.warning(self, "Missing output dir", "Please set an output directory.")
            return
        self.compose_requested.emit({
            "audio_path":          audio,
            "script_path":         script or None,
            "whisper_model":       self._model_var,
            "language":            self._lang_combo.currentText(),
            "use_gpu":             self._gpu_cb.isChecked(),
            "use_vision":          self._vision_cb.isChecked(),
            "allow_split":         self._split_cb.isChecked(),
            "allow_yake_fallback": self._yake_cb.isChecked(),
            "output_dir":          str(Path(out) / name),
            "project_name":        name,
        })

    def start_ambient(self): self._ambient.start()
    def stop_ambient(self):  self._ambient.stop()

    def reset(self):
        self._script_box.clear()
        self._audio_box.clear()
        self._update_btn()


# ══════════════════════════════════════════════════════════════════════════════
#  LOADING PAGE
# ══════════════════════════════════════════════════════════════════════════════
class LoadingPage(QWidget):
    cancel_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._build()

    def _build(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # Animation canvas
        self._viz = LoadingViz(self)
        lay.addWidget(self._viz)

        content = QWidget()
        content.setStyleSheet(f"background: transparent;")
        cl = QVBoxLayout(content)
        cl.setContentsMargins(40, 10, 40, 16)
        cl.setSpacing(8)

        # Status label with animated dots
        status_row = QHBoxLayout()
        self._status_lbl = QLabel("Initialising")
        self._status_lbl.setStyleSheet(f"font-size: 14px; font-weight: bold; color: {ACCENT};")
        self._dots_lbl = QLabel("…")
        self._dots_lbl.setStyleSheet(f"font-size: 14px; font-weight: bold; color: {ACCENT};")
        status_row.addStretch()
        status_row.addWidget(self._status_lbl)
        status_row.addWidget(self._dots_lbl)
        status_row.addStretch()
        cl.addLayout(status_row)

        self._seg_lbl = QLabel("")
        self._seg_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._seg_lbl.setStyleSheet(f"font-size: 10px; color: {MUTED};")
        cl.addWidget(self._seg_lbl)

        # Step tracker
        self._step_bar = StepBar(self)
        cl.addWidget(self._step_bar)

        # Log
        log_frame = QFrame()
        log_frame.setStyleSheet(
            f"QFrame {{ background: {SURF}; border: 1px solid {BORDER}; border-radius: 8px; }}")
        lfl = QVBoxLayout(log_frame)
        lfl.setContentsMargins(0, 0, 0, 0)
        lfl.setSpacing(0)

        log_hdr = QWidget()
        log_hdr.setStyleSheet(f"background: {SURF2}; border-radius: 8px 8px 0 0;")
        lhh = QHBoxLayout(log_hdr)
        lhh.setContentsMargins(14, 7, 14, 7)
        lhh.addWidget(QLabel("  Live log"))
        lfl.addWidget(log_hdr)

        self._log = QTextEdit()
        self._log.setReadOnly(True)
        self._log.setMinimumHeight(160)
        lfl.addWidget(self._log)
        cl.addWidget(log_frame, 1)

        # Cancel
        self._cancel_btn = make_btn("✕  Cancel", SURF, ERR, SURF2, 10, "8px 20px")
        self._cancel_btn.clicked.connect(self.cancel_requested.emit)
        cl.addWidget(self._cancel_btn, 0, Qt.AlignmentFlag.AlignCenter)

        lay.addWidget(content, 1)

        # Dot animation timer
        self._dots_t = 0
        self._dots_timer = QTimer(self)
        self._dots_timer.timeout.connect(self._tick_dots)

    def start(self):
        self._log.clear()
        self._viz.start()
        self._step_bar.set_step("transcribe")
        self._status_lbl.setText("Initialising")
        self._seg_lbl.setText("")
        self._cancel_btn.setEnabled(True)
        self._cancel_btn.setText("✕  Cancel")
        self._dots_t = 0
        self._dots_timer.start(350)

    def set_cancelling(self):
        self._cancel_btn.setEnabled(False)
        self._cancel_btn.setText("Cancelling…")
        self._status_lbl.setText("Cancelling")

    def stop(self):
        self._viz.stop()
        self._dots_timer.stop()

    def _tick_dots(self):
        self._dots_t += 1
        dots = ["   ", ".  ", ".. ", "..."][self._dots_t % 4]
        self._dots_lbl.setText(dots)

    def append_log(self, text: str, colour: str = TEXT):
        cur = self._log.textCursor()
        cur.movePosition(QTextCursor.MoveOperation.End)
        fmt = QTextCharFormat()
        fmt.setForeground(qc(colour))
        cur.insertText(text + "\n", fmt)
        self._log.setTextCursor(cur)
        self._log.ensureCursorVisible()

    def set_status(self, text: str):
        self._status_lbl.setText(text)

    def set_segment(self, cur: int, total: int):
        self._seg_lbl.setText(f"Segment {cur} / {total}" if total else "")

    def set_step(self, step_id: str):
        self._step_bar.set_step(step_id)


# ══════════════════════════════════════════════════════════════════════════════
#  DONE PAGE
# ══════════════════════════════════════════════════════════════════════════════
class DonePage(QWidget):
    new_project = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._out_path = ""

        # Firework layer (behind)
        self._burst = BurstViz(self)
        self._burst.setGeometry(self.rect())

        # Content overlay
        outer = QWidget(self)
        ol    = QVBoxLayout(outer)
        ol.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ol.setSpacing(14)

        self._check_lbl = QLabel("✅")
        self._check_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._check_lbl.setStyleSheet("font-size: 80px;")
        ol.addWidget(self._check_lbl)

        title = QLabel("Pipeline Complete!")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet(f"font-size: 26px; font-weight: bold; color: {WHITE};")
        ol.addWidget(title)

        self._info = QLabel("")
        self._info.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._info.setStyleSheet(f"font-size: 12px; color: {MUTED};")
        ol.addWidget(self._info)

        btn_row = QHBoxLayout()
        btn_row.setAlignment(Qt.AlignmentFlag.AlignCenter)
        btn_row.setSpacing(12)
        play_btn   = make_btn("▶  Play Video",   ACCENT,  WHITE, "#5a52e0")
        open_btn   = make_btn("📂  Open Folder", SURF2,   WHITE, SURF3)
        new_btn    = make_btn("⚡  New Project", ACCENT2, WHITE, "#00b890")
        play_btn.clicked.connect(self._play)
        open_btn.clicked.connect(self._open)
        new_btn.clicked.connect(self.new_project.emit)
        for b in [play_btn, open_btn, new_btn]:
            btn_row.addWidget(b)
        ol.addLayout(btn_row)

        outer.setGeometry(0, 0, 600, 400)
        outer.move(0, 0)

        # Center outer on resize
        self._outer = outer

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._burst.setGeometry(self.rect())
        w, h = self.width(), self.height()
        ow, oh = self._outer.sizeHint().width(), self._outer.sizeHint().height()
        self._outer.move(max(0,(w-max(ow,500))//2), max(0,(h-max(oh,350))//2))
        self._outer.resize(max(ow, 500), max(oh, 350))

    def set_result(self, result: dict):
        self._out_path = result.get("output_dir","")
        dur  = result.get("total_min", 0)
        segs = result.get("segments", 0)
        hits = result.get("hits", 0)
        self._info.setText(f"{dur:.1f} min  ·  {segs} segments  ·  {hits}/{segs} clips found")

    def play_entrance(self):
        self._burst.start()
        # Bounce check icon
        sizes = [80, 86, 94, 100, 94, 86, 80]
        def _step(i=0):
            if i < len(sizes):
                self._check_lbl.setStyleSheet(f"font-size: {sizes[i]}px;")
                QTimer.singleShot(60, lambda: _step(i+1))
        _step()

    def _play(self):
        vid = Path(self._out_path) / "rough_cut.mp4"
        if vid.exists(): open_local_path(vid)
        else: QMessageBox.warning(self, "Not found", "rough_cut.mp4 not found.")

    def _open(self):
        od = Path(self._out_path)
        if od.exists(): open_local_path(od)
        else: QMessageBox.warning(self, "Not found", f"Folder:\n{self._out_path}")


# ══════════════════════════════════════════════════════════════════════════════
#  PROJECTS SIDEBAR  — animated slide (QPropertyAnimation on maximumWidth)
# ══════════════════════════════════════════════════════════════════════════════
class ProjectsSidebar(QWidget):
    FULL_W = 400

    def __init__(self, manager: ProjectsManager, parent=None):
        super().__init__(parent)
        self._manager = manager
        self.setStyleSheet(f"background: {SURF};")
        self.setMaximumWidth(0)
        self.raise_()

        # ── layout ──────────────────────────────────────────────────────────
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # Header
        hdr = QWidget()
        hdr.setFixedHeight(52)
        hdr.setStyleSheet(f"background: {SURF2};")
        hl  = QHBoxLayout(hdr)
        hl.setContentsMargins(18, 0, 12, 0)
        title = QLabel("📁  Projects")
        title.setStyleSheet(f"font-size: 15px; font-weight: bold; color: {TEXT};")
        hl.addWidget(title); hl.addStretch()
        close = make_btn("✕", "transparent", MUTED, "transparent", 14, "6px 12px")
        close.clicked.connect(self.hide_panel)
        hl.addWidget(close)
        lay.addWidget(hdr)

        div = QFrame(); div.setFixedHeight(1)
        div.setStyleSheet(f"background: {BORDER};")
        lay.addWidget(div)

        # Scroll area for cards
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet(f"border: none; background: {SURF};")
        self._inner = QWidget()
        self._inner.setStyleSheet(f"background: {SURF};")
        self._inner_lay = QVBoxLayout(self._inner)
        self._inner_lay.setContentsMargins(12, 12, 12, 12)
        self._inner_lay.setSpacing(10)
        self._inner_lay.addStretch()
        self._scroll.setWidget(self._inner)
        lay.addWidget(self._scroll, 1)

        # Slide animation on maximumWidth
        self._anim = QPropertyAnimation(self, b"maximumWidth")
        self._anim.setDuration(280)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        # Drop shadow on left edge when open
        self._shadow = QGraphicsDropShadowEffect()
        self._shadow.setColor(QColor(0, 0, 0, 120))
        self._shadow.setBlurRadius(30)
        self._shadow.setOffset(6, 0)
        self.setGraphicsEffect(self._shadow)

    def show_panel(self):
        self.raise_()
        self._refresh()
        self._anim.stop()
        self._anim.setStartValue(self.maximumWidth())
        self._anim.setEndValue(self.FULL_W)
        self._anim.start()

    def hide_panel(self):
        self._anim.stop()
        self._anim.setStartValue(self.maximumWidth())
        self._anim.setEndValue(0)
        self._anim.start()

    def toggle(self):
        if self.maximumWidth() > 10:
            self.hide_panel()
        else:
            self.show_panel()

    def _refresh(self):
        # Clear
        for i in reversed(range(self._inner_lay.count())):
            item = self._inner_lay.itemAt(i)
            if item and item.widget():
                item.widget().deleteLater()
                self._inner_lay.removeItem(item)

        projects = self._manager.all()
        if not projects:
            no = QLabel("No projects yet.")
            no.setAlignment(Qt.AlignmentFlag.AlignCenter)
            no.setStyleSheet(f"color: {MUTED}; font-style: italic; padding: 30px;")
            self._inner_lay.addWidget(no)
        else:
            for i, p in enumerate(projects):
                card = self._make_card(p)
                self._inner_lay.addWidget(card)
                # Stagger entrance: flash border
                QTimer.singleShot(i * 55, lambda c=card: self._flash_card(c))

        self._inner_lay.addStretch()

    def _flash_card(self, card: QFrame):
        card.setStyleSheet(
            f"QFrame {{ background: {SURF2}; border: 1.5px solid {ACCENT}; border-radius: 10px; }}")
        QTimer.singleShot(350, lambda: card.setStyleSheet(
            f"QFrame {{ background: {SURF2}; border: 1px solid {BORDER}; border-radius: 10px; }}"))

    def _make_card(self, p: dict) -> QFrame:
        card = QFrame()
        card.setStyleSheet(
            f"QFrame {{ background: {SURF2}; border: 1px solid {BORDER}; border-radius: 10px; }}")

        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 12, 14, 12)
        cl.setSpacing(6)

        # Title row
        tr = QHBoxLayout()
        status_dot = QLabel("●")
        dot_col = {
            "running": WARN, "done": SUCCESS, "failed": ERR
        }.get(p.get("status",""), MUTED)
        status_dot.setStyleSheet(f"color: {dot_col}; font-size: 11px;")
        name_lbl = QLabel(p.get("name","Untitled"))
        name_lbl.setStyleSheet(f"font-size: 12px; font-weight: bold; color: {TEXT};")
        tr.addWidget(status_dot); tr.addWidget(name_lbl); tr.addStretch()
        cl.addLayout(tr)

        # Meta
        meta = []
        if p.get("created"): meta.append(p["created"])
        if p.get("duration"): meta.append(f"{p['duration']:.1f} min")
        if p.get("segments"): meta.append(f"{p['segments']} segs")
        if p.get("hits") is not None and p.get("segments"):
            meta.append(f"{p['hits']}/{p['segments']} clips")
        meta_lbl = QLabel("  ·  ".join(meta))
        meta_lbl.setStyleSheet(f"font-size: 8px; color: {MUTED};")
        cl.addWidget(meta_lbl)

        od = p.get("output_dir","")
        path_lbl = QLabel(od)
        path_lbl.setStyleSheet(f"font-family: '{MONO}'; font-size: 7px; color: {MUTED};")
        path_lbl.setWordWrap(True)
        cl.addWidget(path_lbl)

        # Buttons
        br = QHBoxLayout(); br.setSpacing(8)
        od_path = Path(od)
        pid = p["id"]

        def open_f(odp=od_path, s=od):
            if odp.exists(): open_local_path(odp)
            else: QMessageBox.warning(self, "Not found", f"Folder:\n{s}")

        def play_f(odp=od_path):
            vid = odp / "rough_cut.mp4"
            if vid.exists(): open_local_path(vid)
            else: QMessageBox.warning(self, "Not found", "rough_cut.mp4 not found.")

        def del_f(p_id=pid, pname=p.get("name","project"), pod=od):
            if QMessageBox.question(
                self, "Delete Project",
                f"Delete «{pname}»?\n\nThis removes all clips, keyframes, and video.\n"
                f"Folder: {pod}\n\nCannot be undone.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
            ) == QMessageBox.StandardButton.Yes:
                self._manager.delete(p_id)
                self._refresh()

        for txt, col, hov, fn in [
            ("📂 Open",  SURF3,  BORDER,  open_f),
            ("▶ Play",   ACCENT, "#5a52e0", play_f),
            ("🗑 Delete", ERR,   "#cc2222", del_f),
        ]:
            b = make_btn(txt, col, WHITE, hov, 8, "5px 12px")
            b.clicked.connect(fn)
            br.addWidget(b)
        br.addStretch()
        cl.addLayout(br)
        return card


# ══════════════════════════════════════════════════════════════════════════════
#  MAIN WINDOW
# ══════════════════════════════════════════════════════════════════════════════
class MainWindow(QMainWindow):
    FADE_MS = 200

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Cinematix — Pipeline v4.0")
        self.resize(1060, 740)
        self.setMinimumSize(820, 600)
        self.setStyleSheet(f"QMainWindow {{ background: {BG}; }}")

        # Center
        screen = QApplication.primaryScreen().availableGeometry()
        self.move((screen.width()-1060)//2, (screen.height()-740)//2)

        self._manager      = ProjectsManager()
        self._worker       = None
        self._cancel_event = None
        self._project_id   = None
        self._build_ui()

    def _build_ui(self):
        root = QWidget(); root.setObjectName("root")
        root.setStyleSheet(f"#root {{ background: {BG}; }}")
        self.setCentralWidget(root)

        main_lay = QHBoxLayout(root)
        main_lay.setContentsMargins(0, 0, 0, 0)
        main_lay.setSpacing(0)

        # Sidebar (fixed width panel that animates in/out)
        self._sidebar = ProjectsSidebar(self._manager, root)
        self._sidebar.setFixedHeight(self.height())
        main_lay.addWidget(self._sidebar)

        # Pages stack
        self._stack = QStackedWidget()
        self._stack.setStyleSheet(f"background: {BG};")
        main_lay.addWidget(self._stack, 1)

        # Pages
        self._compose_pg = ComposePage(self._manager)
        self._loading_pg = LoadingPage()
        self._done_pg    = DonePage()

        self._stack.addWidget(self._compose_pg)
        self._stack.addWidget(self._loading_pg)
        self._stack.addWidget(self._done_pg)

        # Connections
        self._compose_pg._proj_btn.clicked.connect(self._sidebar.toggle)
        self._compose_pg.compose_requested.connect(self._start_pipeline)
        self._loading_pg.cancel_requested.connect(self._cancel_pipeline)
        self._done_pg.new_project.connect(lambda: self._show_page(self._compose_pg))

        # Show compose — defer ambient start until window is painted
        self._stack.setCurrentWidget(self._compose_pg)
        QTimer.singleShot(150, self._compose_pg.start_ambient)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "_sidebar"):
            self._sidebar.setFixedHeight(self.height())

    def fade_in(self):
        """Called from main() AFTER win.show() to avoid GC of local anim."""
        self.setWindowOpacity(0.0)
        self._fade_anim = QPropertyAnimation(self, b"windowOpacity")
        self._fade_anim.setDuration(450)
        self._fade_anim.setStartValue(0.0)
        self._fade_anim.setEndValue(1.0)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade_anim.start()

    def _show_page(self, page: QWidget, on_shown=None):
        """Cross-fade between pages."""
        # Fade out current
        cur = self._stack.currentWidget()
        fx_out = QGraphicsOpacityEffect(cur)
        cur.setGraphicsEffect(fx_out)
        a_out = QPropertyAnimation(fx_out, b"opacity")
        a_out.setDuration(self.FADE_MS)
        a_out.setStartValue(1.0); a_out.setEndValue(0.0)
        a_out.setEasingCurve(QEasingCurve.Type.InQuad)

        def _swap():
            cur.setGraphicsEffect(None)
            self._stack.setCurrentWidget(page)
            if on_shown: on_shown()
            # Fade in new
            fx_in = QGraphicsOpacityEffect(page)
            page.setGraphicsEffect(fx_in)
            a_in = QPropertyAnimation(fx_in, b"opacity")
            a_in.setDuration(self.FADE_MS)
            a_in.setStartValue(0.0); a_in.setEndValue(1.0)
            a_in.setEasingCurve(QEasingCurve.Type.OutQuad)
            a_in.finished.connect(lambda: page.setGraphicsEffect(None))
            a_in.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)

        a_out.finished.connect(_swap)
        a_out.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)

    # ── Pipeline orchestration ─────────────────────────────────────────────
    def _start_pipeline(self, kwargs: dict):
        name = kwargs.pop("project_name", "Untitled")
        p    = self._manager.add(name=name, output_dir=kwargs.get("output_dir",""),
                                 audio=kwargs.get("audio_path",""),
                                 script=kwargs.get("script_path","") or "")
        self._project_id = p["id"]
        self._compose_pg.stop_ambient()

        def _on_show():
            self._loading_pg.start()

        self._show_page(self._loading_pg, on_shown=_on_show)

        self._cancel_event = threading.Event()
        self._worker = PipelineWorker(kwargs, self._cancel_event)
        self._worker.log_line.connect(self._loading_pg.append_log)
        self._worker.step_done.connect(self._on_step)
        self._worker.seg_update.connect(self._loading_pg.set_segment)
        self._worker.finished.connect(self._on_done)
        self._worker.cancelled.connect(self._on_cancelled)
        self._worker.errored.connect(self._on_error)
        self._worker.start()

    def _on_step(self, step: str):
        labels = {
            "transcribe": "Transcribing audio",
            "director"  : "Director — building brief",
            "footage"   : "Searching & scoring footage",
            "assemble"  : "Assembling rough cut",
            "edl"       : "Exporting EDL",
            "manifest"  : "Saving manifest",
            "done"      : "✅  Complete!",
        }
        self._loading_pg.set_status(labels.get(step, step))
        self._loading_pg.set_step(step)

    def _on_done(self, result: dict):
        if self._project_id:
            self._manager.update(self._project_id, status="done",
                                 duration=result.get("total_min"),
                                 segments=result.get("segments"),
                                 hits=result.get("hits"))
        self._loading_pg.stop()
        self._done_pg.set_result(result)
        self._show_page(self._done_pg,
                        on_shown=self._done_pg.play_entrance)

    def _on_cancelled(self):
        if self._project_id:
            self._manager.update(self._project_id, status="failed")
        self._loading_pg.stop()
        self._show_page(self._compose_pg,
                        on_shown=self._compose_pg.start_ambient)

    def _on_error(self, text: str):
        if self._project_id:
            self._manager.update(self._project_id, status="failed")
        self._loading_pg.stop()
        QMessageBox.critical(self, "Pipeline Error",
            f"The pipeline encountered an error:\n\n{text}\n\n"
            "Check the log panel for details.")
        self._show_page(self._compose_pg,
                        on_shown=self._compose_pg.start_ambient)

    def _cancel_pipeline(self):
        if QMessageBox.question(
            self, "Cancel?", "Stop the pipeline?\nPartial files will be kept.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        ) == QMessageBox.StandardButton.Yes:
            if self._cancel_event:
                self._cancel_event.set()
            self._loading_pg.set_cancelling()

    def closeEvent(self, e):
        if self._worker and self._worker.isRunning():
            if self._cancel_event:
                self._cancel_event.set()
            self._worker.wait(5000)
        super().closeEvent(e)


# ══════════════════════════════════════════════════════════════════════════════
#  ENTRY POINT
# ══════════════════════════════════════════════════════════════════════════════
def main():
    app = QApplication(sys.argv)
    app.setApplicationName("Cinematix")
    app.setStyleSheet(APP_QSS)
    win = MainWindow()
    win.show()
    win.fade_in()        # start AFTER show() so the window path exists
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
