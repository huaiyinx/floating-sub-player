"""
浮空字幕播放器 — PyQt5 裸眼 3D 透明悬浮窗
双窗口架构：底部字幕栏 + 右上控制面板
"""

import sys, os, json, re, math
from pathlib import Path
from typing import Optional

from PyQt5.QtWidgets import (
    QApplication, QWidget, QLabel, QVBoxLayout, QHBoxLayout,
    QPushButton, QSlider, QFileDialog, QSystemTrayIcon, QMenu,
    QFrame, QTreeWidget, QTreeWidgetItem, QInputDialog,
)
from PyQt5.QtCore import Qt, QTimer, QPoint, pyqtSignal
from PyQt5.QtGui import (
    QFont, QPainter, QPen, QColor, QBrush,
    QFontDatabase, QIcon, QPixmap,
)

# ═══════════════════════════════════════════════════════════
# 配置
# ═══════════════════════════════════════════════════════════

APP_DIR  = Path(os.environ.get("APPDATA", "")) / "float-subtitle"
CONFIG   = APP_DIR / "config.json"
if getattr(sys, 'frozen', False):
    PROJ = Path(sys._MEIPASS)
else:
    PROJ = Path(__file__).parent

class Config:
    def __init__(self):
        self.folders: list[str]   = []
        self.font_family: str     = "霞鹜文楷"
        self.font_px: int         = 52
        self.volume: int          = 80
        self.shadow_opacity: float = 1.0
        self.realtime_enabled: bool = False
        self.passthrough: bool    = True   # True=穿透悬浮 False=编辑（面板可见）

    @classmethod
    def load(cls):
        c = cls()
        if CONFIG.exists():
            try:
                d = json.loads(CONFIG.read_text("utf-8"))
                for k, v in d.items():
                    if hasattr(c, k): setattr(c, k, v)
            except: pass
        return c

    def save(self):
        APP_DIR.mkdir(parents=True, exist_ok=True)
        CONFIG.write_text(json.dumps(self.__dict__, ensure_ascii=False, indent=2), "utf-8")


# ═══════════════════════════════════════════════════════════
# 3D 字幕 Label
# ═══════════════════════════════════════════════════════════

class SubtitleLabel(QLabel):
    """CSS text-shadow 模拟 — 45° 斜角多层阴影 裸眼 3D"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAlignment(Qt.AlignCenter)
        self.setWordWrap(True)
        self.setTextFormat(Qt.PlainText)
        self._opacity = 1.0

    def set_opacity(self, v): self._opacity = max(0, min(1, v)); self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        text = self.text()
        if not text.strip():
            return

        font = self.font()
        # 留出足够边距给最远的阴影层
        margin = 64
        r = self.rect().adjusted(margin, margin, -margin, -margin)
        a = self._opacity

        # 8 层 CSS text-shadow: (dx, dy, blur, alpha)
        # 45° 斜角 → dx=dy，从近到远逐渐加深
        layers = [
            (0, 0, 1,  int(230*a)),
            (2, 2, 2,  int(190*a)),
            (4, 4, 4,  int(155*a)),
            (7, 7, 8,  int(125*a)),
            (12, 12, 14, int(98*a)),
            (18, 18, 22, int(72*a)),
            (26, 26, 34, int(48*a)),
            (36, 36, 50, int(28*a)),
        ]

        for dx, dy, blur, alpha in layers:
            if alpha <= 0:
                continue
            self._draw_shadow(p, text, font, r, dx, dy, blur, alpha)

        # 前景白色文字
        p.setFont(font)
        p.setPen(QPen(QColor(255, 255, 255, 245)))
        p.drawText(r, Qt.AlignCenter | Qt.TextWordWrap, text)
        p.end()

    def _draw_shadow(self, p, text, font, rect, dx, dy, blur, alpha):
        """单层阴影：偏移 + 同心采样模拟高斯模糊"""
        p.setFont(font)
        if blur <= 1:
            c = QColor(0, 0, 0, alpha)
            p.setPen(QPen(c, 1))
            p.drawText(rect.translated(dx, dy), Qt.AlignCenter | Qt.TextWordWrap, text)
            return

        rings = min(6, max(1, blur // 5))
        # 每环采样数递增
        samples = [1, 10, 18, 26, 36, 48, 60]

        for ring in range(rings + 1):
            rr = (ring / max(1, rings)) * blur
            n = samples[min(ring, 5)]
            # 高斯衰减
            falloff = math.exp(-0.35 * (rr / (blur * 0.5)) ** 2)
            aa = max(1, int(alpha * falloff / n))
            if aa < 2:
                continue
            c = QColor(0, 0, 0, aa)
            p.setPen(QPen(c, 1))
            for i in range(n):
                angle = 2 * math.pi * i / n
                sx = dx + int(rr * math.cos(angle))
                sy = dy + int(rr * math.sin(angle))
                p.drawText(rect.translated(sx, sy), Qt.AlignCenter | Qt.TextWordWrap, text)


# ═══════════════════════════════════════════════════════════
# 底部字幕窗口（纯字幕，无控制条）
# ═══════════════════════════════════════════════════════════

class SubtitleWindow(QWidget):
    def __init__(self, config: Config):
        super().__init__()
        self.config = config
        self.setWindowTitle("浮空字幕")
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, config.passthrough)

        self._text = ""
        self._subtitle_lbl: Optional[SubtitleLabel] = None
        self._drag_start: Optional[QPoint] = None
        self._init()

    def _init(self):
        lo = QVBoxLayout(self)
        lo.setContentsMargins(0, 0, 0, 0)
        self._subtitle_lbl = SubtitleLabel()
        self._subtitle_lbl.setFont(QFont(self.config.font_family, self.config.font_px, QFont.Bold))
        self._subtitle_lbl.setStyleSheet("background:transparent;")
        self._subtitle_lbl.set_opacity(self.config.shadow_opacity)
        self._subtitle_lbl.setText("皆若空游无所依")
        lo.addWidget(self._subtitle_lbl)

    def set_text(self, text: str):
        if text == self._text: return
        self._text = text
        if self._subtitle_lbl:
            self._subtitle_lbl.setText(text)

    def set_passthrough(self, on: bool):
        self.setAttribute(Qt.WA_TransparentForMouseEvents, on)
        self.config.passthrough = on

    def apply_font(self):
        if self._subtitle_lbl:
            self._subtitle_lbl.setFont(QFont(self.config.font_family, self.config.font_px, QFont.Bold))
            self.resize_to_screen()

    def apply_shadow(self):
        if self._subtitle_lbl:
            self._subtitle_lbl.set_opacity(self.config.shadow_opacity)

    def resize_to_screen(self):
        s = QApplication.primaryScreen()
        if not s: return
        g = s.availableGeometry()
        # 宽度 72% 屏幕宽，高度容纳 5 行字幕 + 阴影边距 + 额外留白
        margin = 64  # 单侧阴影空间
        line_count = 5
        line_h = int(self.config.font_px * 1.55)
        h = margin * 2 + line_h * line_count + 60
        w = int(g.width() * 0.72)
        self.resize(w, h)
        self.move((g.width() - w) // 2, g.height() - h - int(g.height() * 0.03))

    # ── 拖动 ────────────────────────────────────────────

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag_start = e.globalPos()

    def mouseMoveEvent(self, e):
        if self._drag_start is not None and e.buttons() & Qt.LeftButton:
            delta = e.globalPos() - self._drag_start
            self._drag_start = e.globalPos()
            self.move(self.x() + delta.x(), self.y() + delta.y())

    def mouseReleaseEvent(self, e):
        self._drag_start = None


# ═══════════════════════════════════════════════════════════
# 右上控制面板（独立窗口）
# ═══════════════════════════════════════════════════════════

class ControlPanel(QWidget):
    play_toggle = pyqtSignal()
    prev = pyqtSignal()
    next = pyqtSignal()
    seek = pyqtSignal(float)
    volume = pyqtSignal(int)
    folder_added = pyqtSignal(str)

    def __init__(self, config: Config):
        super().__init__()
        self.config = config
        self.setWindowTitle("控制面板")
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setMinimumSize(380, 260)
        self.setStyleSheet("background:transparent;")

        self._build()
        self._move_to_corner()

    def _build(self):
        # 外层：半透明毛玻璃容器
        outer = QFrame(self)
        outer.setObjectName("panel")
        outer.setStyleSheet("""
            #panel {
                background: rgba(10,10,26,225);
                border: 1px solid rgba(255,255,255,0.06);
                border-radius: 12px;
            }
            QTreeWidget {
                background: rgba(255,255,255,0.03);
                border: 1px solid rgba(255,255,255,0.05);
                border-radius: 6px;
                color: #ddd;
                font-size: 13px;
                outline: none;
            }
            QTreeWidget::item { padding: 3px 6px; border-radius: 2px; }
            QTreeWidget::item:hover { background: rgba(255,255,255,0.06); }
            QTreeWidget::item:selected { background: rgba(80,140,255,0.25); }
            QHeaderView::section { background: transparent; color: #999; border: none; padding: 3px; font-size:12px; }
            QPushButton {
                background: rgba(255,255,255,0.07);
                border: 1px solid rgba(255,255,255,0.12);
                border-radius: 5px;
                color: #ddd;
                padding: 5px 12px;
                font-size: 13px;
            }
            QPushButton:hover { background: rgba(255,255,255,0.16); }
            QLabel { color: #bbb; font-size: 12px; }
            QSlider::groove:horizontal { height:4px; background:rgba(255,255,255,0.08); border-radius:2px; }
            QSlider::handle:horizontal { width:12px; height:12px; margin:-5px 0; background:#fff; border-radius:6px; }
            QSlider::sub-page:horizontal { background:rgba(255,255,255,0.6); border-radius:2px; }
        """)

        lo = QVBoxLayout(outer)
        lo.setContentsMargins(12, 10, 12, 10)
        lo.setSpacing(8)

        # ── 标题栏（带隐藏按钮） ──
        hdr = QHBoxLayout()
        title = QLabel("🎬 课程控制面板")
        title.setStyleSheet("font-size:14px;font-weight:bold;color:#eee;")
        hdr.addWidget(title)
        hdr.addStretch()
        btn_hide = QPushButton("✕")
        btn_hide.setFixedSize(28, 28)
        btn_hide.clicked.connect(self.hide)
        btn_hide.setStyleSheet("QPushButton { background:rgba(255,255,255,0.05); border:none; color:#aaa; font-size:14px; } QPushButton:hover { background:rgba(255,60,60,0.4); color:#fff; }")
        hdr.addWidget(btn_hide)
        lo.addLayout(hdr)

        # ── 课程树 ──
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["课程列表"])
        self.tree.setIndentation(16)
        lo.addWidget(self.tree, stretch=1)

        # ── 信息条 ──
        self._info = QLabel("就绪")
        self._info.setStyleSheet("color:#888;font-size:12px;")
        lo.addWidget(self._info)

        # ── 播放控制 ──
        ctrl = QHBoxLayout()
        ctrl.setSpacing(6)
        b = QPushButton("⏮"); b.clicked.connect(self.prev); b.setFixedSize(36, 32); ctrl.addWidget(b)
        self._play_btn = QPushButton("▶ 播放"); self._play_btn.clicked.connect(self.play_toggle)
        self._play_btn.setMinimumWidth(64); ctrl.addWidget(self._play_btn)
        b = QPushButton("⏭"); b.clicked.connect(self.next); b.setFixedSize(36, 32); ctrl.addWidget(b)

        self._time_lbl = QLabel("--:-- / --:--")
        self._time_lbl.setStyleSheet("color:#aaa;font-size:12px;")
        ctrl.addWidget(self._time_lbl)

        self._slider = QSlider(Qt.Horizontal)
        self._slider.setRange(0, 1000)
        self._slider.sliderMoved.connect(lambda v: self.seek.emit(v / 1000.0))
        ctrl.addWidget(self._slider, stretch=1)

        ctrl.addWidget(QLabel("🔊"))
        self._vol = QSlider(Qt.Horizontal)
        self._vol.setRange(0, 100); self._vol.setValue(self.config.volume); self._vol.setFixedWidth(60)
        self._vol.valueChanged.connect(self.volume)
        ctrl.addWidget(self._vol)
        lo.addLayout(ctrl)

        # 放到窗口里
        wrap = QVBoxLayout(self)
        wrap.setContentsMargins(0, 0, 0, 0)
        wrap.addWidget(outer)

    def _move_to_corner(self):
        s = QApplication.primaryScreen()
        if not s: return
        g = s.availableGeometry()
        self.move(g.right() - self.width() - 30, g.top() + 30)
        self.resize(520, min(560, g.height() - 120))

    def set_info(self, text: str): self._info.setText(text)
    def set_time(self, text: str): self._time_lbl.setText(text)
    def set_slider(self, val: int):
        self._slider.blockSignals(True); self._slider.setValue(val); self._slider.blockSignals(False)
    def set_play_text(self, text: str): self._play_btn.setText(text)
    def set_volume(self, v: int):
        self._vol.blockSignals(True); self._vol.setValue(v); self._vol.blockSignals(False)


# ═══════════════════════════════════════════════════════════
# 扫描 & 清洗
# ═══════════════════════════════════════════════════════════

AD_RE = [
    re.compile(r"^a?\d{1,4}[\.\s\-_]+"),
    re.compile(r"\[防断更[^\]]*\]", re.I),
    re.compile(r"\[[^\]]*[广推][^\]]*\]", re.I),
    re.compile(r"加[VQ信微]{1,5}[：:]\w+"),
    re.compile(r"(关注|微信|公众号)[：:]\S+"),
    re.compile(r"【[^】]{0,40}】$"),
    re.compile(r"^\d{2,4}[-_\.]\d{1,2}[-_\.]\d{1,2}"),
]

def clean_name(raw: str) -> str:
    s = raw.strip()
    for r in AD_RE: s = r.sub("", s)
    s = re.sub(r"[\-\_\.]{2,}", "", s)
    s = re.sub(r"^\s*[\-\_\.]\s*", "", s)
    s = re.sub(r"\s*[\-\_\.]\s*$", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s or raw


def scan_folder(folder: str) -> list[dict]:
    results = []
    folder = os.path.abspath(folder)
    try:
        for f in os.listdir(folder):
            fp = os.path.join(folder, f)
            if not os.path.isfile(fp): continue
            ext = os.path.splitext(f)[1].lower()
            if ext not in (".mp3", ".wav", ".flac", ".m4a", ".ogg"): continue
            base = os.path.splitext(fp)[0]
            srt = None
            for se in (".srt", ".SRT"):
                if os.path.exists(base + se): srt = base + se; break
            results.append({
                "name": clean_name(os.path.splitext(f)[0]),
                "audio": fp, "srt": srt, "folder": folder,
                "folder_name": os.path.basename(folder),
            })
    except: pass
    results.sort(key=lambda x: (x["folder_name"], x["name"]))
    return results


# ═══════════════════════════════════════════════════════════
# SRT 解析
# ═══════════════════════════════════════════════════════════

SRT_RE = re.compile(
    r"(\d+)\s*\n"
    r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*"
    r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*\n"
    r"([\s\S]+?)(?=\n\n|\n?\Z)"
)

def parse_srt(path: str) -> list[dict]:
    try: content = Path(path).read_text("utf-8")
    except: return []
    out = []
    for m in SRT_RE.finditer(content):
        sh, sm, ss, sms = int(m[2]), int(m[3]), int(m[4]), int(m[5])
        eh, em, es, ems = int(m[6]), int(m[7]), int(m[8]), int(m[9])
        out.append({"start_ms": sh*3600000+sm*60000+ss*1000+sms,
                     "end_ms": eh*3600000+em*60000+es*1000+ems,
                     "text": m[10].strip().replace("\n"," ")})
    return out


# ═══════════════════════════════════════════════════════════
# 应用程序（协调两个窗口 + 播放引擎）
# ═══════════════════════════════════════════════════════════

class App(QApplication):
    def __init__(self, argv):
        super().__init__(argv)
        self.setQuitOnLastWindowClosed(False)
        self.setApplicationName("浮空字幕")

        # 加载本地字体
        self._load_fonts()

        self.cfg = Config.load()
        # 如果存储的字体不在已加载字体中，回退到第一个可用字体
        if self._font_families and self.cfg.font_family not in self._font_families:
            self.cfg.font_family = next(iter(self._font_families.keys()))
            self.cfg.save()

        self.courses: list[dict] = []
        self.subtitles: list[dict] = []
        self._playing = False
        self._loaded = False
        self._pos = 0
        self._dur = 0
        self._current: Optional[dict] = None
        self._last_text = ""

        # 两个窗口
        self.sub_win = SubtitleWindow(self.cfg)
        self.panel = ControlPanel(self.cfg)

        # 信号
        self.panel.play_toggle.connect(self._play_pause)
        self.panel.prev.connect(self._prev)
        self.panel.next.connect(self._next)
        self.panel.seek.connect(self._seek)
        self.panel.volume.connect(self._vol)
        self.panel.tree.itemDoubleClicked.connect(self._tree_play)

        # 托盘
        self._init_tray()

        # 刷新课程
        self._refresh_courses()

        # 显示
        self.sub_win.resize_to_screen()
        self.sub_win.show()
        self.panel.show()  # 默认显示面板

        # 50ms 轮询
        self._timer = QTimer()
        self._timer.timeout.connect(self._poll)
        self._timer.start(50)

    def _load_fonts(self):
        """加载 fonts/ 目录下所有 .ttf 字体文件"""
        fonts_dir = PROJ / "fonts"
        self._font_families = {}  # 显示名 → family_name
        if fonts_dir.is_dir():
            for tf in fonts_dir.glob("*.ttf"):
                fid = QFontDatabase.addApplicationFont(str(tf))
                if fid != -1:
                    families = QFontDatabase.applicationFontFamilies(fid)
                    for fam in families:
                        self._font_families[fam] = fam
        # 回退：如果没有加载到任何字体，用系统默认
        if not self._font_families:
            self._font_families["微软雅黑"] = "Microsoft YaHei"

    # ── 托盘 ────────────────────────────────────────────

    def _init_tray(self):
        self.tray = QSystemTrayIcon(self._tray_icon(), self)
        self.tray.setToolTip("浮空字幕播放器")
        self._build_tray()
        self.tray.show()

    def _tray_icon(self):
        px = QPixmap(32, 32); px.fill(Qt.transparent)
        p = QPainter(px); p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(QColor(255, 255, 255, 220)); p.setPen(Qt.NoPen)
        p.drawRoundedRect(6, 2, 20, 28, 5, 5)
        p.setBrush(QColor(30, 30, 45))
        p.drawRect(10, 5, 12, 3); p.drawRect(10, 11, 12, 14)
        p.end(); return QIcon(px)

    def _build_tray(self):
        m = QMenu()
        m.addAction("📂 选择本地课程文件夹...", self._add_folder)
        m.addSeparator()

        a = m.addAction("🎛️ 开启/关闭 实时游戏字幕 (Application Loopback)")
        a.setCheckable(True); a.setChecked(self.cfg.realtime_enabled)
        a.toggled.connect(lambda v: setattr(self.cfg, 'realtime_enabled', v) or self.cfg.save())

        pid_m = m.addMenu("🎧 锁定音源进程 (PID)")
        pid_m.addAction("刷新进程列表...", lambda: self._fill_pids(pid_m))

        m.addSeparator()
        ui = m.addMenu("🖼️ 界面设置")
        # 动态列出已加载的字体
        font_menu = ui.addMenu("切换字体")
        for name in sorted(self._font_families.keys()):
            font_menu.addAction(name, lambda fam=name: self._set_font(fam))
        ui.addSeparator()
        ui.addAction("调整阴影不透明度...", self._adj_shadow)
        ui.addAction("调整字号...", self._adj_fontsize)
        m.addSeparator()
        # 控制面板显隐
        panel_visible = self.panel.isVisible()
        a = m.addAction("📋 隐藏控制面板" if panel_visible else "📋 显示控制面板")
        a.triggered.connect(self._toggle_panel)
        self._panel_act = a

        a = m.addAction("🕹️ 切换至编辑控制模式" if self.cfg.passthrough
                        else "🕹️ 切换至穿透沉浸模式")
        a.triggered.connect(self._toggle_mode)
        self._toggle_act = a
        m.addSeparator()
        m.addAction("❌ 彻底退出", self._quit)
        self.tray.setContextMenu(m)

    def _toggle_mode(self):
        self.cfg.passthrough = not self.cfg.passthrough
        self.cfg.save()
        self.sub_win.set_passthrough(self.cfg.passthrough)
        self._toggle_act.setText(
            "🕹️ 切换至编辑控制模式" if self.cfg.passthrough
            else "🕹️ 切换至穿透沉浸模式"
        )

    def _toggle_panel(self):
        if self.panel.isVisible():
            self.panel.hide()
        else:
            self.panel.show()
        self._panel_act.setText(
            "📋 隐藏控制面板" if self.panel.isVisible() else "📋 显示控制面板"
        )

    def _add_folder(self):
        d = QFileDialog.getExistingDirectory(None, "选择音频课程文件夹")
        if not d: return
        d = os.path.abspath(d)
        if d not in self.cfg.folders:
            self.cfg.folders.append(d); self.cfg.save()
            self._refresh_courses()
        self.sub_win.set_text(f"已添加: {os.path.basename(d)}")

    def _fill_pids(self, menu):
        menu.clear()
        menu.addAction("刷新进程列表...", lambda: self._fill_pids(menu))
        menu.addSeparator()
        try:
            import subprocess
            r = subprocess.run(
                ["powershell","-NoProfile","-Command",
                 "Get-Process | Where {$_.MainWindowTitle} | Select -First 15 Id,ProcessName | "
                 "% { '{0}|{1}' -f $_.Id,$_.ProcessName }"],
                capture_output=True, text=True, timeout=8)
            for line in r.stdout.strip().split("\n"):
                if "|" in line:
                    pid, name = line.strip().split("|", 1)
                    menu.addAction(f"PID {pid} — {name}"[:55])
        except: menu.addAction("(获取失败)").setEnabled(False)

    def _set_font(self, fam):
        # fam 来自 self._font_families 的 key，即真实的 family name
        self.cfg.font_family = fam; self.cfg.save()
        self.sub_win.apply_font()

    def _adj_shadow(self):
        v, ok = QInputDialog.getDouble(None, "阴影不透明度", "0.0~1.0",
                                       self.cfg.shadow_opacity, 0, 1, 1)
        if ok: self.cfg.shadow_opacity = v; self.cfg.save(); self.sub_win.apply_shadow()

    def _adj_fontsize(self):
        v, ok = QInputDialog.getInt(None, "字号", "24~120", self.cfg.font_px, 24, 120, 2)
        if ok: self.cfg.font_px = v; self.cfg.save(); self.sub_win.apply_font(); self.sub_win.resize_to_screen()

    # ── 课程 ────────────────────────────────────────────

    def _refresh_courses(self):
        seen = set(); self.courses = []
        for fd in self.cfg.folders:
            for c in scan_folder(fd):
                if c["audio"] not in seen:
                    seen.add(c["audio"]); self.courses.append(c)
        self._rebuild_tree()

    def _rebuild_tree(self):
        t = self.panel.tree; t.clear()
        by_dir = {}
        for c in self.courses:
            by_dir.setdefault(c.get("folder_name", os.path.basename(c["folder"])), []).append(c)
        for dn, items in sorted(by_dir.items()):
            fi = QTreeWidgetItem([f"📁 {dn}  ({len(items)})"])
            fi.setFlags(fi.flags() & ~Qt.ItemIsSelectable)
            fi.setForeground(0, QColor(150, 160, 180))
            t.addTopLevelItem(fi)
            for c in items:
                has = "[字]" if c.get("srt") else "[  ]"
                ci = QTreeWidgetItem([f"{has} {c['name']}"])
                ci.setData(0, Qt.UserRole, c)
                ci.setForeground(0, QColor(140, 220, 140) if c.get("srt") else QColor(120, 120, 120))
                fi.addChild(ci)
            fi.setExpanded(True)

    def _tree_play(self, item, _col):
        c = item.data(0, Qt.UserRole)
        if c: self._play(c)

    # ── 播放引擎 ────────────────────────────────────────

    def _pg(self):
        try: import pygame; return pygame
        except: return None

    def _play(self, course: dict):
        pg = self._pg()
        if not pg: self.sub_win.set_text("pygame 未安装"); return
        self._stop()
        self._current = course; self._last_text = ""; self._pos = 0
        self._playing = False

        if course.get("srt") and os.path.exists(course["srt"]):
            self.subtitles = parse_srt(course["srt"])
        else:
            self.subtitles = []

        self.sub_win.set_text(f"⏳ {course['name']}")
        try:
            if not pg.mixer.get_init(): pg.mixer.init()
            pg.mixer.music.load(course["audio"])
            self._loaded = True
        except Exception as e:
            self.sub_win.set_text(f"加载失败: {e}"); return

        try:
            from mutagen.mp3 import MP3
            self._dur = int(MP3(course["audio"]).info.length * 1000)
        except: self._dur = 0

        pg.mixer.music.play()
        self._playing = True
        self._pos = 0
        self.panel.set_info(f"正在播放: {course['name']}\n字幕: {'✓' if course.get('srt') else '✗'} | 时长: {self._fmt(self._dur)}")

    def _stop(self):
        self._playing = False; self._loaded = False; self.subtitles = []
        pg = self._pg()
        if pg and pg.mixer.get_init():
            try: pg.mixer.music.stop()
            except: pass

    def _play_pause(self):
        if not self._loaded:
            # 优先播选中的课程，否则播第一个有字幕的，再否则播第一个
            item = self.panel.tree.currentItem()
            course = item.data(0, Qt.UserRole) if item else None
            if not course:
                for c in self.courses:
                    if c.get("srt"):
                        course = c; break
            if not course and self.courses:
                course = self.courses[0]
            if course:
                self._play(course)
            else:
                self.sub_win.set_text("请先添加课程文件夹")
            return
        pg = self._pg()
        if not pg: return
        if self._playing:
            pg.mixer.music.pause(); self._playing = False
        else:
            pg.mixer.music.unpause(); self._playing = True

    def _prev(self):
        if not self.courses: return
        try: i = self.courses.index(self._current); i = (i-1) % len(self.courses)
        except: i = 0
        self._play(self.courses[i])

    def _next(self):
        if not self.courses: return
        try: i = self.courses.index(self._current); i = (i+1) % len(self.courses)
        except: i = 0
        self._play(self.courses[i])

    def _seek(self, ratio):
        if self._dur <= 0: return
        ms = int(ratio * self._dur); self._pos = ms
        pg = self._pg()
        if pg:
            try: pg.mixer.music.set_pos(ms / 1000.0)
            except: pass

    def _vol(self, v):
        self.cfg.volume = v; self.cfg.save()
        pg = self._pg()
        if pg: pg.mixer.music.set_volume(v / 100.0)

    def _position(self) -> int:
        if not self._playing: return self._pos
        pg = self._pg()
        if pg and pg.mixer.get_init(): return self._pos + pg.mixer.music.get_pos()
        return 0

    # ── 50ms 轮询 ───────────────────────────────────────

    def _poll(self):
        # 字幕同步
        if self._playing and self.subtitles:
            pos = self._position()
            text = ""
            for e in self.subtitles:
                if e["start_ms"] <= pos <= e["end_ms"]:
                    text = e["text"]; break
                if e["start_ms"] > pos: break
            self.sub_win.set_text(text)

        # 面板进度
        if self._dur > 0:
            pos = self._position()
            self.panel.set_slider(int(pos / self._dur * 1000))
            self.panel.set_time(f"{self._fmt(pos)} / {self._fmt(self._dur)}")
        self.panel.set_play_text("⏸ 暂停" if self._playing else "▶ 播放")

    @staticmethod
    def _fmt(ms): s = ms // 1000; return f"{s//60:02d}:{s%60:02d}"

    def _quit(self):
        try: self._stop()
        except: pass
        try: self.tray.hide()
        except: pass
        self.quit()


def main():
    app = App(sys.argv)
    sys.exit(app.exec_())

if __name__ == "__main__":
    main()
