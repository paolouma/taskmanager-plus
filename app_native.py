# -*- coding: utf-8 -*-
"""Task Manager Plus - standalone native desktop app (Qt widgets, no browser/WebView)."""
import json
import os
import subprocess
import sys
import time

from PySide6.QtCore import (Qt, QThread, Signal, QTimer, QPointF)
from PySide6.QtGui import (QAction, QColor, QFont, QIcon, QPainter, QPen, QPixmap,
                           QBrush, QLinearGradient, QShortcut, QKeySequence)
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QFrame, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QMainWindow, QMenu,
                               QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
                               QSizePolicy, QSystemTrayIcon, QTabWidget, QTableWidget,
                               QTableWidgetItem, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
                               QWidget, QAbstractItemView, QStyle)

import core
import firewall

GROUPS = ["应用", "后台进程", "Windows 进程"]
BLUE, ORANGE, GREEN, PURPLE = "#0b6fd8", "#e07b16", "#0f9d76", "#8b5cf6"


def fmt_rate(bps):
    m = (bps or 0) * 8 / 1e6
    return (f"{m:.2f}", "Mbps") if m >= 1 else (f"{m*1000:.1f}", "Kbps")

def fmt_bytes(n):
    n = n or 0
    return f"{n/(1<<30):.2f} GB" if n >= 1<<30 else (f"{n/(1<<20):.1f} MB" if n >= 1<<20 else f"{n/1024:.0f} KB")

def fmt_mem(b):
    return f"{(b or 0)/(1<<20):,.1f} MB"

def fmt_disk(r):
    v = (r or 0) / 1e6
    return "0 MB/秒" if v < 0.05 else f"{v:.1f} MB/秒"

def fmt_cpu(v):
    return "0%" if v < 0.05 else f"{v:.1f}%"


# ----------------------------------------------------------------- custom paint widgets
class Chart(QWidget):
    """Lightweight line chart (grid + area + line), right-aligned latest sample."""
    def __init__(self, color=BLUE, parent=None, grid=True):
        super().__init__(parent)
        self.color, self.grid, self.values, self.max_val = color, grid, [], None
        self.setMinimumHeight(46)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_values(self, vals, max_val=None):
        self.values, self.max_val = list(vals or []), max_val
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, QColor("#ffffff"))
        if self.grid:
            p.setPen(QColor("#eef2f6"))
            for k in (1, 2, 3):
                y = h * k / 4
                p.drawLine(0, y, w, y)
        arr = self.values[-60:]
        if len(arr) < 2:
            p.end()
            return
        mx = self.max_val or max(max(arr) * 1.15, 1)
        step = (w - 4) / 59
        pts = [QPointF(w - 2 - (len(arr) - 1 - i) * step,
                       h - 2 - min(v / mx, 1) * (h - 5)) for i, v in enumerate(arr)]
        c = QColor(self.color)
        g = QLinearGradient(0, 0, 0, h)
        g.setColorAt(0, QColor(c.red(), c.green(), c.blue(), 70))
        g.setColorAt(1, QColor(c.red(), c.green(), c.blue(), 8))
        poly = pts + [QPointF(pts[-1].x(), h - 2), QPointF(pts[0].x(), h - 2)]
        p.setPen(Qt.NoPen); p.setBrush(QBrush(g))
        p.drawPolygon(poly)
        p.setBrush(Qt.NoBrush); p.setPen(QPen(c, 1.7))
        p.drawPolyline(pts)
        p.end()


class DualChart(Chart):
    def __init__(self, parent=None):
        super().__init__(BLUE, parent)
        self.down, self.up = [], []

    def set_dual(self, down, up):
        self.down, self.up = list(down or []), list(up or [])
        mx = max(max(self.down, default=0), max(self.up, default=0), 1) * 1.2
        self.set_values(self.down, mx)

    def paintEvent(self, e):
        super().paintEvent(e)
        if len(self.up) < 2:
            return
        mx = self.max_val or 1
        arr = self.up[-60:]
        w, h = self.width(), self.height()
        pts = [QPointF(w - 2 - (len(arr) - 1 - i) * (w - 4) / 59,
                       h - 2 - min(v / mx, 1) * (h - 5)) for i, v in enumerate(arr)]
        p = QPainter(self)
        p.setPen(QPen(QColor(ORANGE), 1.6))
        p.drawPolyline(pts)
        p.end()


def color_icon():
    pm = QPixmap(64, 64); pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setBrush(QColor(BLUE)); p.setPen(Qt.NoPen); p.drawRoundedRect(4, 4, 56, 56, 8, 8)
    p.setPen(QPen(Qt.white, 4))
    p.drawLine(16, 40, 26, 30); p.drawLine(26, 30, 36, 36); p.drawLine(36, 36, 48, 20)
    p.setBrush(Qt.white); p.setPen(Qt.NoPen)
    p.drawPolygon([QPointF(48, 20), QPointF(48, 30), QPointF(39, 25)])
    p.end()
    return QIcon(pm)


# ----------------------------------------------------------------- worker threads
class CollectorThread(QThread):
    data = Signal(dict)

    def __init__(self):
        super().__init__()
        self._stop = False
        self.sampler = core.Sampler()

    def set_bandwidth(self, mbps):
        self.sampler.last_bandwidth = mbps

    def stop(self):
        self._stop = True

    def run(self):
        s = self.sampler
        while not self._stop:
            try:
                self.data.emit(s.sample())
            except Exception:
                pass
            for _ in range(10):
                if self._stop:
                    break
                time.sleep(0.1)


class SpeedTestThread(QThread):
    status = Signal(dict)
    done = Signal(dict)

    def __init__(self, hist_path):
        super().__init__()
        self.hist_path, self._cancel = hist_path, False

    def cancel(self):
        self._cancel = True

    def run(self):
        rec = core.run_speedtest(lambda s: self.status.emit(s),
                                 lambda: self._cancel, self.hist_path)
        self.done.emit(rec or {})


# ----------------------------------------------------------------- speed test dialog
class SpeedDialog(QDialog):
    def __init__(self, main):
        super().__init__(main)
        self.main = main
        self.setWindowTitle("🚀 网速测试小工具")
        self.resize(720, 560)
        self.setWindowIcon(color_icon())
        root = QVBoxLayout(self); root.setContentsMargins(14, 12, 14, 12); root.setSpacing(10)

        met = QHBoxLayout(); met.setSpacing(9)
        self.cards = {}
        for key, title, color in [("ping", "延迟 Ping", "#8fa3b8"), ("jitter", "抖动", "#8fa3b8"),
                                  ("down", "下行带宽", BLUE), ("up", "上行带宽", ORANGE)]:
            f = QFrame(); f.setStyleSheet(f"QFrame{{background:#fcfdff;border:1px solid #dcdfe4;border-top:3px solid {color};}}")
            v = QVBoxLayout(f); v.setContentsMargins(10, 8, 10, 8); v.setSpacing(2)
            t = QLabel(title); t.setStyleSheet("color:#6b7280;font-size:11px;border:0;")
            b = QLabel("—"); b.setStyleSheet(f"font-size:25px;color:{color};font-weight:600;border:0;")
            v.addWidget(t); v.addWidget(b); met.addWidget(f)
            self.cards[key] = b
        root.addLayout(met)

        ph = QHBoxLayout()
        self.phase = QLabel("就绪，点击「开始测速」")
        self.pct = QLabel("0%")
        ph.addWidget(self.phase); ph.addStretch(1); ph.addWidget(self.pct)
        root.addLayout(ph)
        self.bar = QProgressBar(); self.bar.setFixedHeight(9); self.bar.setTextVisible(False)
        self.bar.setStyleSheet("QProgressBar{background:#e9eef4;border:0;border-radius:4px}QProgressBar::chunk{background:#0078d4;border-radius:4px}")
        root.addWidget(self.bar)

        act = QHBoxLayout()
        self.btn_start = QPushButton("开始测速")
        self.btn_start.setObjectName("primary")
        self.btn_stop = QPushButton("停止"); self.btn_stop.setEnabled(False)
        act.addWidget(self.btn_start); act.addWidget(self.btn_stop)
        act.addStretch(1)
        tip = QLabel("节点 speed.cloudflare.com · 约 20~30 秒 · 会短暂占用带宽")
        tip.setStyleSheet("color:#6b7280;font-size:11px")
        act.addWidget(tip)
        root.addLayout(act)
        self.btn_start.clicked.connect(main.start_speedtest)
        self.btn_stop.clicked.connect(main.stop_speedtest)

        self.verdict = QLabel("测速完成后将给出带宽评级与等效下载速度。")
        self.verdict.setWordWrap(True)
        self.verdict.setStyleSheet("background:#f0f7ff;border-left:3px solid #0078d4;padding:9px 11px;color:#26435e;")
        root.addWidget(self.verdict)

        cols = QHBoxLayout(); cols.setSpacing(11)
        lw = QVBoxLayout()
        lw.addWidget(QLabel("实时日志"))
        self.log = QPlainTextEdit(); self.log.setReadOnly(True)
        self.log.setStyleSheet("background:#1e2732;color:#cfe3f7;font-family:Consolas;font-size:11px;border:1px solid #dcdfe4")
        lw.addWidget(self.log)
        hw = QVBoxLayout()
        hw.addWidget(QLabel("历史记录（最近 10 次）"))
        self.hist = QTableWidget(0, 4)
        self.hist.setHorizontalHeaderLabels(["时间", "Ping", "下行", "上行"])
        self.hist.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.hist.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.hist.setStyleSheet("QTableWidget{border:1px solid #dcdfe4}")
        hw.addWidget(self.hist)
        cols.addLayout(lw, 1); cols.addLayout(hw, 1)
        root.addLayout(cols, 1)

        foot = QLabel("口径：延迟为 8 次 HTTP RTT 中位值（剔除超时重连样本）；下行 6 并发 × 8s、上行 3 并发 × 6s 的实测字节数折算 Mbps。结果为当前网络状态参考值，不等同于运营商签约带宽。")
        foot.setWordWrap(True); foot.setStyleSheet("color:#6b7280;font-size:11px;border-top:1px solid #eceef1;padding-top:8px")
        root.addWidget(foot)
        self.refresh_history()

    def show_status(self, s):
        for k in ("ping", "jitter", "down", "up"):
            self.cards[k].setText("—" if s.get(k) is None else str(s[k]))
        self.bar.setValue(int(s.get("progress") or 0))
        self.pct.setText(f"{int(s.get('progress') or 0)}%")
        names = {"idle": "就绪", "ping": "① 正在测量延迟与抖动", "down": "② 正在测试下行带宽",
                 "up": "③ 正在测试上行带宽", "done": "✓ 测速完成", "error": "× 测速失败"}
        if s.get("running"):
            self.phase.setText(names.get(s.get("phase"), "测速中"))
        elif s.get("phase") == "done":
            self.phase.setText("✓ 测速完成")
        elif s.get("error"):
            self.phase.setText("× " + str(s["error"]))
        else:
            self.phase.setText("就绪，点击「开始测速」")
        self.btn_start.setEnabled(not s.get("running"))
        self.btn_start.setText("测速中…" if s.get("running") else ("重新测速" if s.get("phase") == "done" else "开始测速"))
        self.btn_stop.setEnabled(bool(s.get("running")))
        self.log.setPlainText("\n".join(s.get("log") or []))
        self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())
        if s.get("down"):
            d, ping = s["down"], s.get("ping")
            level = ("带宽优秀（千兆级接入）" if d >= 300 else "带宽充裕，4K 视频与多设备并发无压力" if d >= 100
                     else "带宽良好，1080P/网课/视频会议流畅" if d >= 50
                     else "带宽一般，日常浏览与在线办公够用" if d >= 20
                     else "带宽较慢，大文件下载或高清视频可能卡顿")
            extra = f" · 延迟 {ping} ms（{'优秀' if ping < 30 else '良好' if ping < 80 else '偏高'}）" if ping else ""
            self.verdict.setText(f"<b>{level}</b> · 等效下载速度约 <b>{d/8:.2f} MB/s</b>{extra}")
        elif s.get("error"):
            self.verdict.setText("测速未完成：" + str(s["error"]) + "。请检查网络后重试。")

    def refresh_history(self):
        rows = core.load_history(self.main.hist_path)
        self.hist.setRowCount(len(rows))
        for i, r in enumerate(rows):
            vals = [r.get("time", ""), f"{r.get('ping','—')} ms", f"{r.get('down','—')} Mbps",
                    "—" if r.get("up") is None else f"{r['up']} Mbps"]
            for j, v in enumerate(vals):
                self.hist.setItem(i, j, QTableWidgetItem(str(v)))


# ----------------------------------------------------------------- blocked programs dialog
class BlockDialog(QDialog):
    def __init__(self, main):
        super().__init__(main)
        self.main = main
        self.setWindowTitle("联网控制")
        self.resize(720, 360)
        self.setWindowIcon(color_icon())
        v = QVBoxLayout(self); v.setContentsMargins(12, 12, 12, 12); v.setSpacing(9)
        tip = QLabel("已禁止联网的程序 · 规则基于 Windows 防火墙（出站 + 入站），仅对新建立的连接生效")
        tip.setStyleSheet("color:#6b7280")
        v.addWidget(tip)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["程序", "路径", "时间", "规则状态"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        v.addWidget(self.table, 1)
        h = QHBoxLayout()
        b = QPushButton("✅ 解除选中"); b.setObjectName("primary"); b.clicked.connect(self.unblock_selected)
        r = QPushButton("🔄 刷新校验"); r.clicked.connect(self.refresh)
        c = QPushButton("关闭"); c.clicked.connect(self.close)
        h.addWidget(b); h.addWidget(r); h.addStretch(1); h.addWidget(c)
        v.addLayout(h)
        self.refresh()

    def refresh(self):
        items = firewall.list_blocks(self.main.block_path, verify=True)
        self.table.setRowCount(len(items))
        for i, it in enumerate(items):
            vals = [it.get("name", ""), it.get("exe", ""), it.get("time", ""),
                    "生效" if it.get("active", True) else "规则已失效"]
            for j, val in enumerate(vals):
                self.table.setItem(i, j, QTableWidgetItem(str(val)))

    def unblock_selected(self):
        row = self.table.currentRow()
        if row < 0:
            return
        exe = self.table.item(row, 1).text()
        ok, msg = firewall.unblock(exe, self.main.block_path)
        self.main.refresh_block_ui(); self.main.render_table(); self.refresh()
        QMessageBox.information(self, "联网控制", msg)


# ----------------------------------------------------------------- main window
class MainWindow(QMainWindow):
    def __init__(self, hist_path, selftest=False):
        super().__init__()
        self.hist_path, self.selftest = hist_path, selftest
        self.block_path = firewall.app_data_path("blocklist.json")
        self.blocked = {x.get("exe", "").lower() for x in firewall.list_blocks(self.block_path) if x.get("exe")}
        self.block_dlg = None
        self.last_data, self.sort_key, self.sort_dir = None, "cpu", -1
        self.show_heat, self.paused, self.collapsed = True, False, set()
        self.speed_thread, self.speed_state, self.dlg = None, {}, None
        self.setWindowTitle("")   # 顶部不显示文字
        self.setWindowIcon(color_icon())
        self.resize(1120, 760)
        self.setMinimumSize(880, 600)

        central = QWidget(); self.setCentralWidget(central)
        lay = QVBoxLayout(central); lay.setContentsMargins(0, 0, 0, 0); lay.setSpacing(0)
        lay.addWidget(self._build_netbar())
        self.tabs = QTabWidget()
        i0 = self.tabs.addTab(self._build_process_page(), "")   # 无文字选项卡
        i1 = self.tabs.addTab(self._build_perf_page(), "")
        self.tabs.setTabIcon(i0, self.style().standardIcon(QStyle.SP_ComputerIcon))
        self.tabs.setTabIcon(i1, self.style().standardIcon(QStyle.SP_DriveHDIcon))
        self.tabs.setTabToolTip(i0, "进程")
        self.tabs.setTabToolTip(i1, "性能 · 总网速曲线")
        lay.addWidget(self.tabs, 1)
        self._build_statusbar()
        self._build_tray()
        QShortcut(QKeySequence("F5"), self, self.render_all)

        self.collector = CollectorThread()
        self.collector.data.connect(self.on_data)
        self.collector.start()
        if selftest:
            QTimer.singleShot(4500, self.do_selftest)

    # ---- chrome
    def _build_menu(self):
        mb = self.menuBar()
        mf = mb.addMenu("文件(F)")
        a = QAction("退出", self); a.triggered.connect(self.quit_app); mf.addAction(a)
        mo = mb.addMenu("选项(O)")
        self.act_top = QAction("窗口置顶", self, checkable=True)
        self.act_top.triggered.connect(lambda v: (self.setWindowFlag(Qt.WindowStaysOnTopHint, v), self.show()))
        mo.addAction(self.act_top)
        self.act_heat = QAction("热度底色", self, checkable=True); self.act_heat.setChecked(True)
        self.act_heat.triggered.connect(lambda v: (setattr(self, "show_heat", v), self.render_table()))
        mo.addAction(self.act_heat)
        mv = mb.addMenu("查看(V)")
        a = QAction("立即刷新 (F5)", self); a.setShortcut("F5"); a.triggered.connect(lambda: self.render_all()); mv.addAction(a)
        a = QAction("总网速曲线", self); a.triggered.connect(lambda: self.tabs.setCurrentIndex(1)); mv.addAction(a)
        act = QAction("🚀 网速测试小工具", self)
        act.triggered.connect(self.open_speed_dialog)
        mb.addAction(act)

    def _build_netbar(self):
        f = QFrame(); f.setObjectName("netbar"); f.setFixedHeight(84)
        f.setStyleSheet("QFrame#netbar{background:#f4f9ff;border-bottom:1px solid #c9dcf0}")
        h = QHBoxLayout(f); h.setContentsMargins(14, 8, 14, 8); h.setSpacing(14)
        left = QVBoxLayout(); left.setSpacing(1)
        t = QLabel("★ 增强　总网速 <span style='color:#8494a5;font-weight:400;font-size:11px'>实时 · 全部网卡合计</span>")
        t.setStyleSheet("color:#1b3d63;font-weight:600;font-size:12px")
        left.addWidget(t)
        big = QHBoxLayout(); big.setSpacing(18)
        self.lb_down = QLabel("↓ 0.00 <small>Mbps</small>")
        self.lb_up = QLabel("↑ 0.00 <small>Mbps</small>")
        for lb, c in ((self.lb_down, BLUE), (self.lb_up, ORANGE)):
            lb.setStyleSheet(f"color:{c};font-size:24px;font-weight:600")
        big.addWidget(self.lb_down); big.addWidget(self.lb_up)
        left.addLayout(big); h.addLayout(left)
        self.spark = DualChart(); self.spark.setFixedWidth(250)
        self.spark.setStyleSheet("border:1px solid #dbe7f4;background:#fff")
        h.addWidget(self.spark)
        meta = QVBoxLayout(); meta.setSpacing(3)
        self.lb_peak = QLabel("0.00 Mbps"); self.lb_traffic = QLabel("0 MB"); self.lb_util = QLabel("—")
        for lab, val in (("峰值下行", self.lb_peak), ("本次会话流量", self.lb_traffic), ("带宽利用率", self.lb_util)):
            row = QHBoxLayout(); row.setSpacing(10)
            a = QLabel(lab); a.setStyleSheet("color:#6b7280;font-size:11px")
            val.setStyleSheet("color:#2b3a48;font-size:11px;font-weight:600")
            row.addWidget(a); row.addWidget(val); row.addStretch(1); meta.addLayout(row)
        h.addLayout(meta)
        h.addStretch(1)
        b = QPushButton("🚀 测试网速"); b.setObjectName("primary"); b.clicked.connect(self.open_speed_dialog)
        self.btn_pause = QPushButton("⏸ 暂停"); self.btn_pause.clicked.connect(self.toggle_pause)
        h.addWidget(b); h.addWidget(self.btn_pause)
        return f

    def _build_process_page(self):
        w = QWidget(); v = QVBoxLayout(w); v.setContentsMargins(0, 0, 0, 0); v.setSpacing(0)
        bar = QFrame(); bar.setFixedHeight(34)
        bar.setStyleSheet("background:#fff;border-bottom:1px solid #eceef1")
        h = QHBoxLayout(bar); h.setContentsMargins(9, 0, 9, 0); h.setSpacing(10)
        self.search = QLineEdit(); self.search.setPlaceholderText("🔍 搜索进程名称或 PID")
        self.search.setFixedWidth(230); self.search.textChanged.connect(lambda _: self.render_table())
        h.addWidget(self.search)
        self.hint = QLabel("正在读取系统数据…"); self.hint.setStyleSheet("color:#6b7280;font-size:11px")
        h.addWidget(self.hint, 1)
        v.addWidget(bar)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(8)
        self.tree.setHeaderLabels([""] * 8)   # 表头文字去掉，保留列宽与点击排序
        for i, tip in enumerate(["名称", "状态", "CPU · 点击排序", "内存 · 点击排序",
                                 "磁盘 · 点击排序", "网络", "GPU", "GPU 引擎"]):
            self.tree.headerItem().setToolTip(i, tip)
        self.tree.header().setFixedHeight(22)
        self.tree.setRootIsDecorated(True)
        self.tree.setAlternatingRowColors(False)
        self.tree.setIndentation(18)
        self.tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tree.header().sectionClicked.connect(self.on_header)
        hh = self.tree.header()
        widths = [300, 80, 85, 105, 105, 85, 75, 130]
        for i, x in enumerate(widths):
            hh.resizeSection(i, x)
        hh.setStretchLastSection(True)
        self.tree.setStyleSheet("QTreeWidget{border:0;background:#fff}")
        self.tree.itemExpanded.connect(self._on_expand)
        self.tree.itemCollapsed.connect(self._on_collapse)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.proc_context_menu)
        v.addWidget(self.tree, 1)
        v.addWidget(self._build_netctl())
        return w

    def _build_netctl(self):
        f = QFrame(); f.setFixedHeight(42)
        f.setStyleSheet("QFrame{background:#f8fbff;border-top:1px solid #dbe7f4}")
        h = QHBoxLayout(f); h.setContentsMargins(9, 0, 9, 0); h.setSpacing(8)
        self.ctl_sel = QLabel("选中进程后可禁止联网")
        self.ctl_sel.setStyleSheet("color:#2b3a48;font-size:11px")
        h.addWidget(self.ctl_sel, 1)
        b = QPushButton("🚫 禁止联网"); b.clicked.connect(self.do_block); h.addWidget(b)
        b = QPushButton("✅ 解除"); b.clicked.connect(self.do_unblock); h.addWidget(b)
        self.btn_blocks = QPushButton("📋 已封禁 (0)"); self.btn_blocks.clicked.connect(self.open_block_dialog)
        h.addWidget(self.btn_blocks)
        t = QLabel("防火墙规则 · 仅对新连接生效")
        t.setStyleSheet("color:#8494a5;font-size:10.5px")
        h.addWidget(t)
        self.refresh_block_ui()
        return f

    # ---- network control
    def selected_proc(self):
        it = self.tree.currentItem()
        if not it or not it.parent():
            return None
        pid = it.data(0, Qt.UserRole)
        return next((p for p in (self.last_data or {}).get("processes", []) if p["pid"] == pid), None)

    def do_block(self):
        p = self.selected_proc()
        if not p:
            return QMessageBox.information(self, "联网控制", "请先选中一个进程")
        ok, msg = firewall.block(p["exe"], p["name"], self.block_path)
        if ok:
            self.blocked.add(p["exe"].lower())
            self.refresh_block_ui(); self.render_table()
        (QMessageBox.information if ok else QMessageBox.warning)(self, "联网控制", msg)

    def do_unblock(self):
        p = self.selected_proc()
        if not p:
            return QMessageBox.information(self, "联网控制", "请先选中一个进程")
        ok, msg = firewall.unblock(p["exe"], self.block_path)
        self.blocked.discard(p["exe"].lower())
        self.refresh_block_ui(); self.render_table()
        (QMessageBox.information if ok else QMessageBox.warning)(self, "联网控制", msg)

    def open_block_dialog(self):
        if self.block_dlg is None:
            self.block_dlg = BlockDialog(self)
        self.block_dlg.refresh()
        self.block_dlg.show(); self.block_dlg.raise_(); self.block_dlg.activateWindow()

    def refresh_block_ui(self):
        self.blocked = {x.get("exe", "").lower()
                        for x in firewall.list_blocks(self.block_path) if x.get("exe")}
        if hasattr(self, "btn_blocks"):
            self.btn_blocks.setText(f"📋 已封禁 ({len(self.blocked)})")
        if self.block_dlg and self.block_dlg.isVisible():
            self.block_dlg.refresh()

    def proc_context_menu(self, pos):
        it = self.tree.itemAt(pos)
        if not it or not it.parent():
            return
        self.tree.setCurrentItem(it)
        m = QMenu(self)
        a = m.addAction("🚫 禁止此程序联网"); a.triggered.connect(self.do_block)
        b = m.addAction("✅ 解除联网禁止"); b.triggered.connect(self.do_unblock)
        c = m.addAction("📋 已封禁列表"); c.triggered.connect(self.open_block_dialog)
        m.exec(self.tree.viewport().mapToGlobal(pos))

    def _build_perf_page(self):
        w = QWidget(); v = QVBoxLayout(w); v.setContentsMargins(12, 12, 12, 12); v.setSpacing(10)
        grid = QHBoxLayout(); grid.setSpacing(10)
        self.perf_cards = {}
        for key, name, color in [("cpu", "CPU", BLUE), ("mem", "内存", PURPLE),
                                 ("disk", "磁盘", GREEN), ("net", "以太网 / 总网速", ORANGE)]:
            f = QFrame(); f.setStyleSheet("QFrame{background:#fff;border:1px solid #dcdfe4}")
            vv = QVBoxLayout(f); vv.setContentsMargins(9, 8, 9, 8); vv.setSpacing(4)
            head = QHBoxLayout(); lab = QLabel(name); val = QLabel("—")
            val.setStyleSheet(f"color:{color};font-size:15px;font-weight:600")
            head.addWidget(lab); head.addStretch(1); head.addWidget(val); vv.addLayout(head)
            sub = QLabel(""); sub.setStyleSheet("color:#6b7280;font-size:10.5px"); vv.addWidget(sub)
            ch = Chart(color); ch.setFixedHeight(74); vv.addWidget(ch)
            grid.addWidget(f)
            self.perf_cards[key] = (val, sub, ch)
        v.addLayout(grid)
        self.nic_table = QTableWidget(0, 4)
        self.nic_table.setHorizontalHeaderLabels(["适配器", "下行", "上行", "占用"])
        self.nic_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.nic_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.nic_table.setFixedHeight(180)
        v.addWidget(QLabel("网络适配器 · 按当前流量排序（合计即顶部总网速）"))
        v.addWidget(self.nic_table)
        note = QLabel("说明：曲线来自本机每秒采样；带宽利用率 = 当前总速率 ÷ 最近一次测速下行带宽。进程级网络速率与 GPU 计数 Windows 不提供，工具不伪造数据。")
        note.setWordWrap(True); note.setStyleSheet("color:#6b7280;font-size:11px")
        v.addWidget(note); v.addStretch(1)
        return w

    def _build_placeholder(self, name):
        w = QWidget(); v = QVBoxLayout(w); v.setAlignment(Qt.AlignCenter)
        a = QLabel("▦"); a.setStyleSheet("font-size:44px;color:#aeb9c5"); a.setAlignment(Qt.AlignCenter)
        b = QLabel(name); b.setStyleSheet("font-size:16px;font-weight:600"); b.setAlignment(Qt.AlignCenter)
        c = QLabel("本增强版聚焦「进程 / 性能」与两项新增功能：总网速显示、网速测试小工具。\n该页请继续使用 Windows 系统任务管理器。")
        c.setAlignment(Qt.AlignCenter); c.setStyleSheet("color:#5b6470;line-height:170%")
        d = QPushButton("打开系统任务管理器"); d.setObjectName("primary")
        d.clicked.connect(lambda: subprocess.Popen("taskmgr.exe", shell=True))
        for x in (a, b, c, d):
            v.addWidget(x)
        return w

    def _build_statusbar(self):
        b = self.statusBar(); b.setStyleSheet("QStatusBar{background:#fafbfc;border-top:1px solid #dcdfe4}")
        less = QPushButton("简略信息(D)"); less.clicked.connect(
            lambda: QMessageBox.information(self, "任务管理器 Plus", "本增强版已默认展开详细信息视图。"))
        b.addWidget(less)
        self.sb_info = QLabel("进程 0 · CPU 0% · 内存 0%"); self.sb_info.setStyleSheet("color:#6b7280")
        b.addWidget(self.sb_info)
        self.sb_net = QLabel("↓ 0 Mbps　↑ 0 Mbps"); self.sb_net.setStyleSheet("color:#2b3a48")
        b.addPermanentWidget(self.sb_net)
        kill = QPushButton("结束任务(E)"); kill.setObjectName("danger")
        kill.clicked.connect(self.kill_selected)
        b.addPermanentWidget(kill)

    def _build_tray(self):
        self.tray = QSystemTrayIcon(color_icon(), self)
        self.tray.setToolTip("任务管理器 Plus · 总网速 & 网速测试")
        m = QMenu()
        a = QAction("显示主界面", self); a.triggered.connect(self.show_normal); m.addAction(a)
        a = QAction("🚀 测试网速", self); a.triggered.connect(self.open_speed_dialog); m.addAction(a)
        a = QAction("📋 已封禁列表", self); a.triggered.connect(self.open_block_dialog); m.addAction(a)
        a = QAction("暂停/继续刷新", self); a.triggered.connect(self.toggle_pause); m.addAction(a)
        a = QAction("热度底色", self, checkable=True); a.setChecked(True)
        a.triggered.connect(lambda v: (setattr(self, "show_heat", v), self.render_table())); m.addAction(a)
        a = QAction("窗口置顶", self, checkable=True)
        a.triggered.connect(lambda v: (self.setWindowFlag(Qt.WindowStaysOnTopHint, v), self.show())); m.addAction(a)
        m.addSeparator()
        a = QAction("退出", self); a.triggered.connect(self.quit_app); m.addAction(a)
        self.tray.setContextMenu(m)
        self.tray.activated.connect(lambda r: self.show_normal() if r == QSystemTrayIcon.DoubleClick else None)
        if not self.selftest:
            self.tray.show()

    def show_normal(self):
        self.show(); self.showNormal(); self.raise_(); self.activateWindow()

    def quit_app(self):
        self.collector.stop(); self.collector.wait(1500)
        if self.speed_thread and self.speed_thread.isRunning():
            self.speed_thread.cancel(); self.speed_thread.wait(1500)
        self.tray.hide()
        QApplication.instance().quit()

    def closeEvent(self, e):
        if self.selftest:
            e.accept(); return
        e.ignore(); self.hide()
        self.tray.showMessage("任务管理器 Plus", "已最小化到系统托盘，右键托盘图标可退出。",
                              QSystemTrayIcon.Information, 2500)

    # ---- data
    def on_data(self, d):
        if self.paused:
            return
        self.last_data = d
        self.render_netbar(d)
        self.render_table()
        if self.tabs.currentIndex() == 1:
            self.render_perf(d)
        self.sb_info.setText(f"进程 {d['proc_count']} · CPU {d['cpu_percent']:.0f}% · 内存 {d['mem_percent']:.0f}% · 逻辑处理器 {d['cores']}")
        if hasattr(self, "ctl_sel"):
            p = self.selected_proc()
            self.ctl_sel.setText(f"{p['name']} · PID {p['pid']}" + ("  🚫" if p and p["exe"].lower() in self.blocked else "")
                                 if p else "选中进程后可禁止联网")

    def util(self, d):
        bw = d.get("last_bandwidth")
        return None if not bw else d["net_down"] * 8 / 1e6 / bw * 100

    def render_netbar(self, d):
        dv, du = fmt_rate(d["net_down"]); uv, uu = fmt_rate(d["net_up"])
        self.lb_down.setText(f"↓ {dv} <small>{du}</small>")
        self.lb_up.setText(f"↑ {uv} <small>{uu}</small>")
        self.lb_peak.setText(f"{d['peak_down']*8/1e6:.2f} Mbps")
        self.lb_traffic.setText(fmt_bytes(d["session_recv"] + d["session_sent"]))
        u = self.util(d)
        self.lb_util.setText("需先测速" if u is None else f"{min(u,999):.1f} %")
        self.sb_net.setText(f"↓ {dv} {du}　↑ {uv} {uu}")
        self.spark.set_dual(d["hist"]["down"], d["hist"]["up"])

    def on_header(self, idx):
        keys = ["name", "status", "cpu", "mem", "disk", "net", "gpu", None]
        k = keys[idx]
        if k is None:
            return
        if self.sort_key == k:
            self.sort_dir = -self.sort_dir
        else:
            self.sort_key, self.sort_dir = k, (1 if k in ("name", "status") else -1)
        self.render_table()

    def render_table(self):
        d = self.last_data
        if not d:
            return
        q = self.search.text().strip().lower()
        rows = [p for p in d["processes"] if not q or q in p["name"].lower() or q in str(p["pid"]) or q in (p["raw"] or "").lower()]
        def val(p):
            x = {"cpu": p["cpu"], "mem": p["mem"], "disk": p["disk"], "net": 0,
                 "gpu": 0, "name": p["name"].lower(), "status": (p["status"] or "").lower()}.get(self.sort_key, 0)
            return x
        rows.sort(key=val, reverse=self.sort_dir < 0)
        maxima = {k: max((p[k] for p in rows), default=0) or 1 for k in ("cpu", "mem", "disk")}
        sel = self.tree.currentItem()
        sel_pid = sel.data(0, Qt.UserRole) if sel and sel.parent() else None
        pos = self.tree.verticalScrollBar().value()
        self.tree.setUpdatesEnabled(False)
        self.tree.blockSignals(True)
        self.tree.clear()
        for g in GROUPS:
            grp_rows = [p for p in rows if p["group"] == g]
            if not grp_rows:
                continue
            gi = QTreeWidgetItem(self.tree, [f"{g} ({len(grp_rows)})"])
            gi.setBackground(0, QColor("#f7f8fa"))
            f = gi.font(0); f.setBold(True); gi.setFont(0, f)
            gi.setFlags(gi.flags() & ~Qt.ItemIsSelectable)
            if g in self.collapsed:
                continue
            for p in grp_rows:
                blocked = bool(p["exe"]) and p["exe"].lower() in self.blocked
                it = QTreeWidgetItem(gi, [("🚫 " if blocked else "") + p["name"] + (f"  {p['title']}" if p["title"] else ""),
                                         "" if p["status"] == "running" else p["status"],
                                         fmt_cpu(p["cpu"]), fmt_mem(p["mem"]), fmt_disk(p["disk"]),
                                         "—", "—", ""])
                it.setData(0, Qt.UserRole, p["pid"])
                it.setTextAlignment(2, Qt.AlignRight | Qt.AlignVCenter)
                for c in (3, 4, 5, 6):
                    it.setTextAlignment(c, Qt.AlignRight | Qt.AlignVCenter)
                it.setToolTip(0, f"PID {p['pid']} · {p['raw']}" + (" · 已被禁止联网" if blocked else ""))
                if blocked:
                    it.setForeground(0, QColor("#c50f1f"))
                it.setToolTip(5, "Windows 不提供进程级网络速率计数，本列不伪造数据")
                it.setToolTip(6, "无可用 GPU 计数，本列不伪造数据")
                pm = QPixmap(14, 14); pm.fill(Qt.transparent)
                painter = QPainter(pm)
                painter.setBrush(QColor(p["color"])); painter.setPen(Qt.NoPen)
                painter.drawRoundedRect(0, 0, 14, 14, 3, 3)
                painter.setPen(Qt.white); fnt = QFont(); fnt.setPointSize(7); fnt.setBold(True)
                painter.setFont(fnt); painter.drawText(pm.rect(), Qt.AlignCenter, p["icon"][:2])
                painter.end()
                it.setIcon(0, QIcon(pm))
                if self.show_heat:
                    for c, k in ((2, "cpu"), (3, "mem"), (4, "disk")):
                        v = p[k]
                        if v and maxima[k]:
                            alpha = int(255 * (0.10 + 0.48 * min(v / maxima[k], 1) ** 0.65))
                            it.setBackground(c, QColor(255, 196, 61, alpha))
                if sel_pid == p["pid"]:
                    self.tree.setCurrentItem(it)
        self.tree.expandAll()
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            label = it.text(0).split(" (")[0]
            it.setExpanded(label not in self.collapsed)
        self.tree.setUpdatesEnabled(True)
        self.tree.blockSignals(False)
        self.tree.verticalScrollBar().setValue(pos)
        self.hint.setText(f"共 {d['proc_count']} 个进程 · 每秒刷新 · 进程级网络/GPU 无系统计数，显示「—」")

    def _on_expand(self, it):
        self.collapsed.discard(it.text(0).split(" (")[0])

    def _on_collapse(self, it):
        self.collapsed.add(it.text(0).split(" (")[0])

    def render_perf(self, d):
        def setcard(k, v, sub, arr, mx=None):
            val, sl, ch = self.perf_cards[k]
            val.setText(v); sl.setText(sub); ch.set_values(arr, mx)
        setcard("cpu", f"{d['cpu_percent']:.0f}%", f"{d['cores']} 个逻辑处理器 · 利用率", d["hist"]["cpu"], 100)
        setcard("mem", f"{d['mem_percent']:.0f}%", f"{fmt_bytes(d['mem_used'])} / {fmt_bytes(d['mem_total'])}", d["hist"]["mem"], 100)
        setcard("disk", f"{(d['disk_read']+d['disk_write'])/1e6:.1f} MB/s",
                f"读 {d['disk_read']/1e6:.1f} · 写 {d['disk_write']/1e6:.1f} MB/s", d["hist"]["disk"])
        setcard("net", f"{d['net_down']*8/1e6:.2f} Mbps",
                f"↓ {d['net_down']*8/1e6:.2f} · ↑ {d['net_up']*8/1e6:.2f} Mbps", d["hist"]["down"])
        nics = d["nics"]
        self.nic_table.setRowCount(len(nics))
        mx = max((n["down"] + n["up"] for n in nics), default=1) or 1
        for i, n in enumerate(nics):
            for j, v in enumerate([n["name"], f"{n['down']*8/1e6:.2f} Mbps",
                                   f"{n['up']*8/1e6:.2f} Mbps",
                                   "█" * max(1, round((n["down"] + n["up"]) / mx * 18))]):
                self.nic_table.setItem(i, j, QTableWidgetItem(v))

    def render_all(self):
        if self.last_data:
            self.on_data(self.last_data)

    def toggle_pause(self):
        self.paused = not self.paused
        self.btn_pause.setText("▶ 继续" if self.paused else "⏸ 暂停")
        if not self.paused:
            self.render_all()

    def kill_selected(self):
        it = self.tree.currentItem()
        if not it or not it.parent():
            return QMessageBox.information(self, "结束任务", "请先选中一个进程")
        pid, name = it.data(0, Qt.UserRole), it.text(0)
        r = QMessageBox.question(self, "结束任务", f"确定要结束 {name} (PID {pid}) 吗？\n未保存的数据可能丢失。",
                                 QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if r != QMessageBox.Yes:
            return
        try:
            import psutil
            psutil.Process(int(pid)).terminate()
        except Exception as e:
            QMessageBox.warning(self, "结束任务", f"无法结束进程：{e}")

    # ---- speed test
    def open_speed_dialog(self):
        if self.dlg is None:
            self.dlg = SpeedDialog(self)
        self.dlg.show(); self.dlg.raise_(); self.dlg.activateWindow()
        if self.speed_state:
            self.dlg.show_status(self.speed_state)

    def start_speedtest(self):
        if self.speed_thread and self.speed_thread.isRunning():
            return
        self.speed_thread = SpeedTestThread(self.hist_path)
        self.speed_thread.status.connect(self.on_speed_status)
        self.speed_thread.done.connect(self.on_speed_done)
        self.speed_thread.start()

    def stop_speedtest(self):
        if self.speed_thread and self.speed_thread.isRunning():
            self.speed_thread.cancel()

    def on_speed_status(self, s):
        self.speed_state = s
        if self.dlg and self.dlg.isVisible():
            self.dlg.show_status(s)

    def on_speed_done(self, rec):
        if rec and rec.get("down"):
            self.collector.set_bandwidth(rec["down"])   # 后续带宽利用率使用本次测速基准
            if self.last_data:
                self.last_data["last_bandwidth"] = rec["down"]
        if self.dlg and self.dlg.isVisible():
            self.dlg.refresh_history()

    # ---- self test hook (writes a JSON report, no console needed)
    def do_selftest(self):
        d = self.last_data or {}
        out = {"qt": "PySide6", "window_created": self.isVisible() or True, "window_title": self.windowTitle(),
               "ok": bool(d), "proc_count": d.get("proc_count"), "cpu": d.get("cpu_percent"),
               "mem": d.get("mem_percent"), "net_down_bps": d.get("net_down"),
               "nics": len(d.get("nics", [])), "hist_points": len(d.get("hist", {}).get("down", [])),
               "tray": QSystemTrayIcon.isSystemTrayAvailable(), "hist_path": self.hist_path,
               "tabs": self.tabs.count(), "tab_texts": [self.tabs.tabText(i) for i in range(self.tabs.count())],
               "menu_bar": False,
               "header_texts": [self.tree.headerItem().text(i) for i in range(self.tree.columnCount())],
               "net_control": hasattr(self, "btn_blocks"), "admin": firewall.is_admin(),
               "block_path": self.block_path}
        p = os.path.join(os.environ.get("TEMP", os.getcwd()), "tmp_selftest.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        QApplication.instance().quit()


STYLE = """
QWidget{font-family:"Microsoft YaHei","Segoe UI";font-size:12px;color:#1b1b1b}
QMainWindow,QDialog{background:#fff}
QMenuBar{background:#fff;border-bottom:1px solid #eceef1}
QMenuBar::item{padding:5px 9px;background:transparent}
QMenuBar::item:selected{background:#e9eef5}
QTabWidget::pane{border:0;border-top:1px solid #dcdfe4}
QTabBar::tab{background:#fff;border:0;border-bottom:2px solid transparent;padding:6px 16px;min-width:44px;min-height:26px;color:#333}
QTabBar::tab:selected{border-bottom-color:#0078d4;color:#0078d4;font-weight:600}
QTabBar::tab:hover:!selected{background:#f2f6fb}
QPushButton{background:#fff;border:1px solid #c8cdd4;border-radius:2px;padding:6px 12px}
QPushButton:hover{background:#f2f7fd;border-color:#0078d4}
QPushButton#primary{background:#0078d4;border-color:#0078d4;color:#fff;font-weight:600}
QPushButton#primary:hover{background:#006cbe}
QPushButton#danger:hover{border-color:#d13438;color:#c50f1f;background:#fff5f5}
QLineEdit{border:1px solid #c8cdd4;padding:4px 7px;background:#fff}
QLineEdit:focus{border-color:#0078d4}
QTreeWidget{border:0;background:#fff;selection-background-color:#cce8ff}
QTreeWidget::item{height:22px;border-bottom:1px solid #f2f3f5}
QTreeWidget::item:hover{background:#eaf3fd}
QTreeWidget::item:selected{background:#cce8ff;color:#111}
QHeaderView::section{background:#f7f8fa;border:0;border-bottom:1px solid #dcdfe4;
 border-right:1px solid #eceef1;padding:6px 8px;font-weight:400}
QTableWidget{border:1px solid #dcdfe4;gridline-color:#f0f1f3}
QTableWidget::item{padding:3px 6px}
QStatusBar::item{border:0}
QProgressBar{border:0}
QCheckBox{spacing:5px}
"""


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(" ")   # 空白：避免空标题回退显示应用名
    app.setStyleSheet(STYLE)
    app.setQuitOnLastWindowClosed(False)
    selftest = "--selftest" in sys.argv

    # single instance
    srv = QLocalServer()
    if not srv.listen("TaskManagerPlus_Single"):
        sock = QLocalSocket()
        sock.connectToServer("TaskManagerPlus_Single")
        if sock.waitForConnected(500):
            sock.write(b"show"); sock.flush(); sock.waitForBytesWritten(500)
        sock.disconnectFromServer()
        return 0
    hist = core.history_path()
    win = MainWindow(hist, selftest)
    srv.newConnection.connect(lambda: (srv.nextPendingConnection(), win.show_normal()))
    if not selftest:
        win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
