# -*- coding: utf-8 -*-
"""Core sampling and speed-test logic shared by the native app.

No HTTP server, no browser/WebView dependency. Pure psutil + stdlib.
"""
import ctypes
import http.client
import json
import os
import statistics
import sys
import threading
import time
from ctypes import wintypes

import psutil

NAMES = {
    "explorer.exe": "Windows 资源管理器", "dwm.exe": "桌面窗口管理器",
    "taskmgr.exe": "任务管理器", "taskhostw.exe": "任务宿主程序",
    "sihost.exe": "Shell 基础结构主机", "ctfmon.exe": "CTF 加载程序",
    "fontdrvhost.exe": "字体驱动程序主机", "winlogon.exe": "Windows 登录应用程序",
    "csrss.exe": "客户端服务器运行时进程", "wininit.exe": "Windows 启动应用程序",
    "services.exe": "服务和控制器应用", "lsass.exe": "本地安全授权进程",
    "smss.exe": "Windows 会话管理器", "svchost.exe": "服务主机",
    "wmiprvse.exe": "WMI Provider Host", "audiodg.exe": "Windows 音频设备图形隔离",
    "conhost.exe": "控制台窗口主机", "runtimebroker.exe": "Runtime Broker",
    "searchindexer.exe": "Windows 搜索索引器", "searchhost.exe": "Search Host",
    "startmenuexperiencehost.exe": "开始菜单体验主机", "shellexperiencehost.exe": "Shell 体验主机",
    "applicationframehost.exe": "应用程序框架主机", "systemsettings.exe": "设置",
    "msedge.exe": "Microsoft Edge", "msedgewebview2.exe": "Microsoft Edge WebView2",
    "chrome.exe": "Google Chrome", "weixin.exe": "Weixin", "wechat.exe": "微信",
    "workbuddy.exe": "WorkBuddy", "yuanbao.exe": "元宝", "wow.exe": "World of Warcraft",
    "python.exe": "Python", "pythonw.exe": "Python (无控制台)", "code.exe": "Visual Studio Code",
    "sogoucloud.exe": "搜狗输入法 云计算代理", "sgtcloud.exe": "搜狗输入法 云计算代理",
    "sgtool.exe": "搜狗输入法输入工具", "sogouimebroker.exe": "搜狗输入法代理",
    "deepseekharness.exe": "DeepSeek Harness", "client server runtime process": "Client Server Runtime Process",
    "system": "System", "system interrupts": "系统中断", "system idle process": "系统空闲进程",
    "registry": "Registry", "memory compression": "内存压缩", "secure system": "Secure System",
}
SYSTEM_NAMES = {
    "system", "system interrupts", "system idle process", "registry", "memory compression",
    "secure system", "smss.exe", "csrss.exe", "wininit.exe", "services.exe", "lsass.exe",
    "winlogon.exe", "svchost.exe", "dwm.exe", "fontdrvhost.exe", "sihost.exe",
    "taskhostw.exe", "audiodg.exe", "wmiprvse.exe", "conhost.exe", "searchindexer.exe",
    "runtimebroker.exe", "shellexperiencehost.exe", "startmenuexperiencehost.exe",
    "applicationframehost.exe", "ctfmon.exe", "spoolsv.exe", "wudfhost.exe",
}
ICON_HINT = {
    "msedge": ("E", "#0f7bc4"), "workbuddy": ("W", "#3b6cf6"), "yuanbao": ("元", "#12a594"),
    "weixin": ("微", "#07c160"), "wow": ("W", "#c8912f"), "python": ("Py", "#3776ab"),
    "explorer": ("▣", "#e8a33d"), "svchost": ("⚙", "#7a8ca5"), "system": ("▤", "#7a8ca5"),
    "sogou": ("搜", "#e2603f"), "sgtool": ("搜", "#e2603f"), "taskmgr": ("▦", "#3b7dd8"),
    "msedgewebview": ("E", "#3b8ac4"), "deepseek": ("D", "#4d6bfe"), "code": ("◇", "#23a9f2"),
}


def visible_window_pids():
    result = {}
    if sys.platform != "win32":
        return result
    try:
        user32 = ctypes.windll.user32
        proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def cb(hwnd, _):
            if user32.IsWindowVisible(hwnd):
                n = user32.GetWindowTextLengthW(hwnd)
                if n > 0:
                    buf = ctypes.create_unicode_buffer(n + 1)
                    user32.GetWindowTextW(hwnd, buf, n + 1)
                    pid = wintypes.DWORD()
                    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    if pid.value and buf.value.strip():
                        result[pid.value] = buf.value.strip()
            return True
        user32.EnumWindows(proc(cb), 0)
    except Exception:
        pass
    return result


def display_name(name, exe):
    key = (name or "").lower()
    if key in NAMES:
        return NAMES[key]
    base = os.path.basename(exe or "").lower()
    return NAMES.get(base, name)


def icon_for(name, exe):
    s = ((name or "") + " " + (exe or "")).lower()
    for key, (txt, color) in ICON_HINT.items():
        if key in s:
            return txt, color
    return "▢", "#8a97a8"


class Sampler:
    """One sample per second; all counter deltas are computed here."""
    def __init__(self):
        self.prev_net = psutil.net_io_counters()
        self.prev_nic = psutil.net_io_counters(pernic=True)
        self.prev_disk = psutil.disk_io_counters()
        self.t_prev = time.monotonic()
        psutil.cpu_percent(interval=None)
        self.proc_io = {}
        self.peak_down = self.peak_up = 0.0
        self.session_recv = self.session_sent = 0.0
        self.last_bandwidth = None
        self.cores = psutil.cpu_count(logical=True) or 1
        self.hist = {k: [] for k in ("cpu", "mem", "down", "up", "disk")}

    def _push(self, k, v):
        a = self.hist[k]
        a.append(round(v, 3))
        if len(a) > 60:
            del a[0:len(a) - 60]

    def sample(self):
        now = time.monotonic()
        dt = max(now - self.t_prev, 0.05)
        self.t_prev = now
        net = psutil.net_io_counters()
        nic = psutil.net_io_counters(pernic=True)
        disk = psutil.disk_io_counters()
        vm = psutil.virtual_memory()
        cpu = psutil.cpu_percent(interval=None)

        down = max(0.0, (net.bytes_recv - self.prev_net.bytes_recv) / dt)
        up = max(0.0, (net.bytes_sent - self.prev_net.bytes_sent) / dt)
        d_read = max(0.0, ((disk.read_bytes if disk else 0) - (self.prev_disk.read_bytes if self.prev_disk else 0)) / dt)
        d_write = max(0.0, ((disk.write_bytes if disk else 0) - (self.prev_disk.write_bytes if self.prev_disk else 0)) / dt)
        prev_nic = dict(self.prev_nic)
        self.prev_net, self.prev_nic, self.prev_disk = net, nic, disk

        nic_list = []
        for k, c in nic.items():
            p = prev_nic.get(k)
            if p:
                nic_list.append({"name": k,
                                 "down": max(0.0, (c.bytes_recv - p.bytes_recv) / dt),
                                 "up": max(0.0, (c.bytes_sent - p.bytes_sent) / dt)})
        nic_list.sort(key=lambda x: x["down"] + x["up"], reverse=True)

        windows = visible_window_pids()
        procs, new_io = [], {}
        for p in psutil.process_iter(["pid", "name", "exe", "status"]):
            try:
                pid, name, exe, status = p.info["pid"], p.info["name"], p.info["exe"], p.info["status"]
                try:
                    cpu_p = p.cpu_percent() / self.cores
                except Exception:
                    cpu_p = 0.0
                try:
                    rss = p.memory_info().rss
                except Exception:
                    rss = 0
                disk_rate = 0.0
                try:
                    io = p.io_counters()
                    total = io.read_bytes + io.write_bytes
                    old = self.proc_io.get(pid)
                    if old is not None:
                        disk_rate = max(0.0, (total - old) / dt)
                    new_io[pid] = total
                except Exception:
                    pass
                lname = (name or "").lower()
                if pid in windows and lname not in SYSTEM_NAMES:
                    group, title = "应用", windows[pid]
                elif lname in SYSTEM_NAMES or (exe or "").lower().startswith("c:\\windows\\"):
                    group, title = "Windows 进程", None
                else:
                    group, title = "后台进程", None
                ico, color = icon_for(name, exe)
                procs.append({"pid": pid, "name": display_name(name, exe), "raw": name,
                              "exe": exe or "", "title": title, "group": group,
                              "icon": ico, "color": color,
                              "status": status or "", "cpu": cpu_p, "mem": rss,
                              "disk": disk_rate, "net": None, "gpu": None})
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                continue
        self.proc_io = new_io
        self.peak_down = max(self.peak_down, down)
        self.peak_up = max(self.peak_up, up)
        self.session_recv += down * dt
        self.session_sent += up * dt
        self._push("cpu", cpu)
        self._push("mem", vm.percent)
        self._push("down", down * 8 / 1e6)
        self._push("up", up * 8 / 1e6)
        self._push("disk", (d_read + d_write) / 1e6)
        return {
            "cpu_percent": cpu, "mem_percent": vm.percent, "mem_used": vm.used, "mem_total": vm.total,
            "disk_read": d_read, "disk_write": d_write, "net_down": down, "net_up": up,
            "net_recv_total": net.bytes_recv, "net_sent_total": net.bytes_sent,
            "peak_down": self.peak_down, "peak_up": self.peak_up,
            "session_recv": self.session_recv, "session_sent": self.session_sent,
            "last_bandwidth": self.last_bandwidth, "processes": procs, "nics": nic_list,
            "hist": {k: list(v) for k, v in self.hist.items()},
            "proc_count": len(procs), "cores": self.cores, "uptime": time.time() - psutil.boot_time(),
        }


# --------------------------------------------------------------------------- speed test
CF_HOST = "speed.cloudflare.com"
CF_HEADERS = {"Content-Type": "application/octet-stream",
              "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
              "Referer": "https://speed.cloudflare.com/", "Origin": "https://speed.cloudflare.com"}


def cf_conn():
    return http.client.HTTPSConnection(CF_HOST, 443, timeout=6)


def run_speedtest(emit, cancelled, history_path):
    """Blocking. emit(status_dict) on updates; cancelled() -> bool. Returns record or None."""
    state = {"running": True, "phase": "ping", "progress": 2, "ping": None, "jitter": None,
             "down": None, "up": None, "error": None, "log": [], "cancel": False}
    lock = threading.Lock()

    def upd(**kw):
        with lock:
            state.update(kw)
            emit(dict(state))

    def log(msg):
        with lock:
            state["log"] = (state["log"] + [time.strftime("%H:%M:%S") + "  " + msg])[-40:]
            emit(dict(state))

    log("开始测速 · 节点 speed.cloudflare.com")

    def ping(count=8):
        times, c = [], cf_conn()
        hdr = {"User-Agent": CF_HEADERS["User-Agent"]}
        try:
            try:
                c.request("GET", "/__down?bytes=0", headers=hdr)
                c.getresponse().read()
            except Exception:
                pass
            for i in range(count):
                if cancelled():
                    break
                try:
                    t = time.perf_counter()
                    c.request("GET", "/__down?bytes=0", headers=hdr)
                    c.getresponse().read()
                    times.append((time.perf_counter() - t) * 1000)
                except Exception:
                    try:
                        c.close()
                    except Exception:
                        pass
                    c = cf_conn()
                upd(progress=round(5 + 15 * (i + 1) / count, 1))
        finally:
            try:
                c.close()
            except Exception:
                pass
        clean = [t for t in times if 0 < t < 2000]
        if not clean:
            raise RuntimeError("无法连接测速服务器（延迟测试失败）")
        med = statistics.median(clean)
        jit = statistics.mean([abs(clean[i] - clean[i-1]) for i in range(1, len(clean))]) if len(clean) > 1 else 0.0
        upd(ping=round(med, 1), jitter=round(jit, 1))
        log(f"延迟(中位) {round(med,1)} ms，抖动 {round(jit,1)} ms（有效 {len(clean)}/{count} 次采样）")

    def down_worker(deadline, counter):
        try:
            c = cf_conn()
            while time.perf_counter() < deadline and not cancelled():
                try:
                    c.request("GET", "/__down?bytes=1000000", headers={"User-Agent": CF_HEADERS["User-Agent"]})
                    r = c.getresponse(); data = r.read()
                    if r.status != 200 or not data:
                        raise RuntimeError("bad response")
                    with counter["lock"]:
                        counter["bytes"] += len(data)
                except Exception:
                    try:
                        c.close()
                    except Exception:
                        pass
                    c = cf_conn()
            c.close()
        except Exception as e:
            with counter["lock"]:
                counter["errors"].append(str(e)[:80])

    def up_worker(deadline, counter, payload):
        try:
            c = cf_conn()
            while time.perf_counter() < deadline and not cancelled():
                try:
                    c.request("POST", "/__up", body=payload, headers=CF_HEADERS)
                    r = c.getresponse(); r.read()
                    if r.status not in (200, 201, 204):
                        raise RuntimeError("upload rejected")
                    with counter["lock"]:
                        counter["bytes"] += len(payload)
                except Exception:
                    try:
                        c.close()
                    except Exception:
                        pass
                    c = cf_conn()
            c.close()
        except Exception as e:
            with counter["lock"]:
                counter["errors"].append(str(e)[:80])

    def parallel(worker, seconds, threads, p0, span, key, payload=None):
        counter = {"bytes": 0, "lock": threading.Lock(), "errors": []}
        start = time.perf_counter()
        deadline, hard = start + seconds, start + seconds + 4
        pool = []
        for _ in range(threads):
            args = (deadline, counter) if payload is None else (deadline, counter, payload)
            t = threading.Thread(target=worker, args=args, daemon=True)
            t.start(); pool.append(t)
        while any(t.is_alive() for t in pool):
            if cancelled() or time.perf_counter() > hard:
                break
            elapsed = time.perf_counter() - start
            upd(progress=round(p0 + span * min(elapsed / seconds, 1), 1),
                **{key: round(counter["bytes"] * 8 / max(elapsed, 0.1) / 1e6, 2)})
            time.sleep(0.2)
        for t in pool:
            t.join(timeout=3)
        return counter["bytes"] * 8 / max(time.perf_counter() - start, 0.1) / 1e6, counter["errors"]

    record = None
    try:
        ping()
        if cancelled():
            raise RuntimeError("已取消")
        upd(phase="down")
        log("正在测试下行带宽（8 秒 / 6 并发）")
        down, e1 = parallel(down_worker, 8, 6, 20, 45, "down")
        if down <= 0:
            raise RuntimeError("下行测试失败：" + (e1[0] if e1 else "无数据"))
        upd(down=round(down, 2))
        log(f"下行 {round(down,2)} Mbps")
        if cancelled():
            raise RuntimeError("已取消")
        upd(phase="up")
        log("正在测试上行带宽（6 秒 / 3 并发）")
        up, e2 = parallel(up_worker, 6, 3, 65, 33, "up", b"x" * 500000)
        upd(up=round(up, 2) if up > 0 else None)
        log(f"上行 {round(up,2)} Mbps" if up > 0 else "上行测试端点不可用，本次不记录上行值")
        record = {"time": time.strftime("%Y-%m-%d %H:%M"), "ping": state["ping"],
                  "jitter": state["jitter"], "down": state["down"], "up": state["up"]}
        upd(phase="done", progress=100, running=False)
        log("测速完成")
    except Exception as e:
        upd(error=str(e), phase="error" if str(e) != "已取消" else "idle", running=False)
        log("结束：" + str(e))
    finally:
        emit(dict(state))
    if record and history_path:
        try:
            os.makedirs(os.path.dirname(history_path), exist_ok=True)
            hist = []
            if os.path.isfile(history_path):
                with open(history_path, "r", encoding="utf-8") as f:
                    hist = json.load(f)
                if not isinstance(hist, list):
                    hist = []
            hist.insert(0, record)
            with open(history_path, "w", encoding="utf-8") as f:
                json.dump(hist[:10], f, ensure_ascii=False, indent=2)
        except Exception:
            pass
    return record


def history_path():
    """Writable location for speed-test history, even if the exe sits in Program Files."""
    base = os.path.dirname(os.path.abspath(sys.executable))
    try:
        probe = os.path.join(base, ".write_test")
        with open(probe, "w") as f:
            f.write("ok")
        os.remove(probe)
        return os.path.join(base, "speedtest_history.json")
    except Exception:
        return os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")),
                            "TaskManagerPlus", "speedtest_history.json")


def load_history(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            v = json.load(f)
            return v if isinstance(v, list) else []
    except Exception:
        return []
