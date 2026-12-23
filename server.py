# -*- coding: utf-8 -*-
"""Task Manager Plus - local backend.

Real system metrics via psutil + a small Cloudflare-based speed test.
Binds to 127.0.0.1 only. No admin rights required.
"""
import ctypes
import http.client
import json
import os
import statistics
import subprocess
import sys
import threading
import time
import webbrowser
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import psutil

ROOT = os.path.dirname(os.path.abspath(__file__))
HISTORY_FILE = os.path.join(ROOT, "speedtest_history.json")
PORT_RANGE = range(8777, 8782)

# ----------------------------------------------------------------------------- display names
NAMES = {
    "explorer.exe": "Windows 资源管理器",
    "dwm.exe": "桌面窗口管理器",
    "taskmgr.exe": "任务管理器",
    "taskhostw.exe": "任务宿主程序",
    "sihost.exe": "Shell 基础结构主机",
    "ctfmon.exe": "CTF 加载程序",
    "fontdrvhost.exe": "字体驱动程序主机",
    "winlogon.exe": "Windows 登录应用程序",
    "csrss.exe": "客户端服务器运行时进程",
    "wininit.exe": "Windows 启动应用程序",
    "services.exe": "服务和控制器应用",
    "lsass.exe": "本地安全授权进程",
    "smss.exe": "Windows 会话管理器",
    "svchost.exe": "服务主机",
    "wmiprvse.exe": "WMI Provider Host",
    "audiodg.exe": "Windows 音频设备图形隔离",
    "conhost.exe": "控制台窗口主机",
    "runtimebroker.exe": "Runtime Broker",
    "searchindexer.exe": "Windows 搜索索引器",
    "searchhost.exe": "Search Host",
    "startmenuexperiencehost.exe": "开始菜单体验主机",
    "shellexperiencehost.exe": "Shell 体验主机",
    "applicationframehost.exe": "应用程序框架主机",
    "systemsettings.exe": "设置",
    "msedge.exe": "Microsoft Edge",
    "msedgewebview2.exe": "Microsoft Edge WebView2",
    "chrome.exe": "Google Chrome",
    "weixin.exe": "Weixin",
    "wechat.exe": "微信",
    "workbuddy.exe": "WorkBuddy",
    "yuanbao.exe": "元宝",
    "wow.exe": "World of Warcraft",
    "python.exe": "Python",
    "pythonw.exe": "Python (无控制台)",
    "code.exe": "Visual Studio Code",
    "sogoucloud.exe": "搜狗输入法 云计算代理",
    "sgtcloud.exe": "搜狗输入法 云计算代理",
    "sgtool.exe": "搜狗输入法输入工具",
    "sogouimebroker.exe": "搜狗输入法代理",
    "deepseekharness.exe": "DeepSeek Harness",
    "client server runtime process": "Client Server Runtime Process",
    "system": "System",
    "system interrupts": "系统中断",
    "system idle process": "系统空闲进程",
    "registry": "Registry",
    "memory compression": "内存压缩",
    "secure system": "Secure System",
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

# ----------------------------------------------------------------------------- shared state
LOCK = threading.RLock()
DATA = {
    "ok": False,
    "ts": 0,
    "cpu_percent": 0.0,
    "mem_percent": 0.0,
    "mem_used": 0,
    "mem_total": 0,
    "disk_read": 0.0,
    "disk_write": 0.0,
    "net_down": 0.0,          # bytes/s
    "net_up": 0.0,            # bytes/s
    "net_recv_total": 0,
    "net_sent_total": 0,
    "peak_down": 0.0,
    "peak_up": 0.0,
    "session_recv": 0,
    "session_sent": 0,
    "last_bandwidth": None,   # Mbps, from last successful speed test
    "processes": [],
    "nics": [],
    "hist_cpu": [],
    "hist_mem": [],
    "hist_down": [],
    "hist_up": [],
    "hist_disk": [],
    "proc_count": 0,
    "uptime": 0,
    "cpu_cores": psutil.cpu_count(logical=True) or 1,
}
PROC_IO = {}
SPEED = {
    "running": False, "phase": "idle", "progress": 0, "ping": None, "jitter": None,
    "down": None, "up": None, "error": None, "log": [], "started": None,
    "finished": None, "cancel": False,
}
HISTORY = []


def load_history():
    global HISTORY
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            v = json.load(f)
            HISTORY = v if isinstance(v, list) else []
    except Exception:
        HISTORY = []


def save_history():
    try:
        with open(HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(HISTORY[:10], f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def visible_window_pids():
    """pids owning a visible titled window -> 'Apps' group in Task Manager."""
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
    if base in NAMES:
        return NAMES[base]
    return name


def icon_for(name, exe):
    s = ((name or "") + " " + (exe or "")).lower()
    for key, (txt, color) in ICON_HINT.items():
        if key in s:
            return txt, color
    return ("▢", "#8a97a8")


def push(hist, value, cap=60):
    hist.append(round(value, 3))
    if len(hist) > cap:
        del hist[0:len(hist) - cap]


def collector():
    """Sample real counters once per second; all deltas are computed here only."""
    global PROC_IO
    prev_net = psutil.net_io_counters()
    prev_nic = psutil.net_io_counters(pernic=True)
    prev_disk = psutil.disk_io_counters()
    t_prev = time.monotonic()
    psutil.cpu_percent(interval=None)
    boot = time.time() - psutil.boot_time()
    while True:
        time.sleep(1)
        now = time.monotonic()
        dt = max(now - t_prev, 0.05)
        t_prev = now
        try:
            net = psutil.net_io_counters()
            nic = psutil.net_io_counters(pernic=True)
            disk = psutil.disk_io_counters()
            vm = psutil.virtual_memory()
            cpu = psutil.cpu_percent(interval=None)

            down = max(0.0, (net.bytes_recv - prev_net.bytes_recv) / dt)
            up = max(0.0, (net.bytes_sent - prev_net.bytes_sent) / dt)
            d_read = max(0.0, ((disk.read_bytes if disk else 0) - (prev_disk.read_bytes if prev_disk else 0)) / dt)
            d_write = max(0.0, ((disk.write_bytes if disk else 0) - (prev_disk.write_bytes if prev_disk else 0)) / dt)
            prev_net, prev_nic_snapshot, prev_disk = net, dict(prev_nic), disk

            nic_list = []
            for k, c in nic.items():
                p = prev_nic_snapshot.get(k)
                if p:
                    nic_list.append({
                        "name": k,
                        "down": max(0.0, (c.bytes_recv - p.bytes_recv) / dt),
                        "up": max(0.0, (c.bytes_sent - p.bytes_sent) / dt),
                    })
            nic_list.sort(key=lambda x: x["down"] + x["up"], reverse=True)
            prev_nic = nic

            windows = visible_window_pids()
            procs, new_io = [], {}
            for p in psutil.process_iter(["pid", "name", "exe", "status"]):
                try:
                    pid, name, exe, status = p.info["pid"], p.info["name"], p.info["exe"], p.info["status"]
                    try:
                        cpu_p = p.cpu_percent() / DATA["cpu_cores"]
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
                        old = PROC_IO.get(pid)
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
                    procs.append({
                        "pid": pid, "name": display_name(name, exe), "raw": name,
                        "title": title, "group": group, "icon": ico, "color": color,
                        "status": status or "", "cpu": cpu_p, "mem": rss,
                        "disk": disk_rate, "net": None, "gpu": None,
                    })
                except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                    continue
            PROC_IO = new_io

            with LOCK:
                DATA.update({
                    "ok": True, "ts": time.time(), "cpu_percent": cpu,
                    "mem_percent": vm.percent, "mem_used": vm.used, "mem_total": vm.total,
                    "disk_read": d_read, "disk_write": d_write,
                    "net_down": down, "net_up": up,
                    "net_recv_total": net.bytes_recv, "net_sent_total": net.bytes_sent,
                    "peak_down": max(DATA["peak_down"], down), "peak_up": max(DATA["peak_up"], up),
                    "session_recv": DATA["session_recv"] + down * dt,
                    "session_sent": DATA["session_sent"] + up * dt,
                    "processes": procs, "nics": nic_list,
                    "proc_count": len(procs), "uptime": boot + (time.time() - psutil.boot_time() - boot),
                })
                push(DATA["hist_cpu"], cpu)
                push(DATA["hist_mem"], vm.percent)
                push(DATA["hist_down"], down / 1e6)
                push(DATA["hist_up"], up / 1e6)
                push(DATA["hist_disk"], (d_read + d_write) / 1e6)
        except Exception as e:
            with LOCK:
                DATA["ok"] = False
                DATA["error"] = str(e)


# ----------------------------------------------------------------------------- speed test
CF_HOST = "speed.cloudflare.com"
CF_HEADERS = {
    "Content-Type": "application/octet-stream",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    "Referer": "https://speed.cloudflare.com/",
    "Origin": "https://speed.cloudflare.com",
}


def log(msg):
    with LOCK:
        SPEED["log"].append(f"{time.strftime('%H:%M:%S')}  {msg}")
        if len(SPEED["log"]) > 40:
            del SPEED["log"][0]


def cf_conn():
    return http.client.HTTPSConnection(CF_HOST, 443, timeout=6)


def measure_ping(count=8):
    """One keep-alive connection: warm-up (TLS/connect) is excluded from RTT samples."""
    times = []
    c = cf_conn()
    hdr = {"User-Agent": CF_HEADERS["User-Agent"]}
    try:
        try:  # warm-up: connect + TLS handshake, not counted
            c.request("GET", "/__down?bytes=0", headers=hdr)
            c.getresponse().read()
        except Exception:
            pass
        for i in range(count):
            if SPEED["cancel"]:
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
            with LOCK:
                SPEED["progress"] = round(5 + 15 * (i + 1) / count, 1)
    finally:
        try:
            c.close()
        except Exception:
            pass
    clean = [t for t in times if 0 < t < 2000]   # drop socket-timeout / reconnect samples
    if not clean:
        raise RuntimeError("无法连接测速服务器（延迟测试失败）")
    avg = statistics.median(clean)
    jitter = statistics.mean([abs(clean[i]-clean[i-1]) for i in range(1, len(clean))]) if len(clean) > 1 else 0.0
    with LOCK:
        SPEED["ping"], SPEED["jitter"] = round(avg, 1), round(jitter, 1)
    log(f"延迟(中位) {round(avg,1)} ms，抖动 {round(jitter,1)} ms（有效 {len(clean)}/{count} 次采样）")


def download_worker(deadline, counter, idx):
    """Reuse one keep-alive connection for the whole window."""
    try:
        c = cf_conn()
        while time.perf_counter() < deadline and not SPEED["cancel"]:
            try:
                c.request("GET", "/__down?bytes=1000000", headers={"User-Agent": CF_HEADERS["User-Agent"]})
                r = c.getresponse()
                data = r.read()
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


def upload_worker(deadline, counter, payload):
    try:
        c = cf_conn()
        while time.perf_counter() < deadline and not SPEED["cancel"]:
            try:
                c.request("POST", "/__up", body=payload, headers=CF_HEADERS)
                r = c.getresponse()
                r.read()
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


def run_parallel(worker, seconds, threads, phase_start, phase_span, live_key, payload=None):
    counter = {"bytes": 0, "lock": threading.Lock(), "errors": []}
    start = time.perf_counter()
    deadline = start + seconds
    hard_deadline = start + seconds + 4   # never let a stuck socket hang the test
    pool = []
    for i in range(threads):
        args = (deadline, counter, i) if payload is None else (deadline, counter, payload)
        t = threading.Thread(target=worker, args=args, daemon=True)
        t.start()
        pool.append(t)
    while any(t.is_alive() for t in pool):
        if SPEED["cancel"] or time.perf_counter() > hard_deadline:
            break
        elapsed = time.perf_counter() - start
        with LOCK:
            SPEED["progress"] = round(phase_start + phase_span * min(elapsed / seconds, 1), 1)
            SPEED[live_key] = round(counter["bytes"] * 8 / max(elapsed, 0.1) / 1e6, 2)
        time.sleep(0.2)
    for t in pool:
        t.join(timeout=3)
    elapsed = max(time.perf_counter() - start, 0.1)
    return counter["bytes"] * 8 / elapsed / 1e6, counter["errors"]


def speedtest_job():
    global HISTORY
    try:
        with LOCK:
            SPEED.update({"running": True, "phase": "ping", "progress": 2, "ping": None,
                          "jitter": None, "down": None, "up": None, "error": None,
                          "log": [], "started": time.time(), "finished": None, "cancel": False})
        log("开始测速 · 节点 speed.cloudflare.com")
        measure_ping()
        if SPEED["cancel"]:
            raise RuntimeError("已取消")

        with LOCK:
            SPEED["phase"] = "down"
        log("正在测试下行带宽（8 秒 / 6 并发）")
        down, e1 = run_parallel(download_worker, 8, 6, 20, 45, "down")
        if down <= 0:
            raise RuntimeError("下行测试失败：" + (e1[0] if e1 else "无数据"))
        with LOCK:
            SPEED["down"] = round(down, 2)
        log(f"下行 {round(down,2)} Mbps")
        if SPEED["cancel"]:
            raise RuntimeError("已取消")

        with LOCK:
            SPEED["phase"] = "up"
        log("正在测试上行带宽（6 秒 / 3 并发）")
        payload = b"x" * 500000
        up, e2 = run_parallel(upload_worker, 6, 3, 65, 33, "up", payload)
        with LOCK:
            SPEED["up"] = round(up, 2) if up > 0 else None
        if up <= 0:
            log("上行测试端点不可用，本次不记录上行值")
        else:
            log(f"上行 {round(up,2)} Mbps")

        with LOCK:
            SPEED["phase"] = "done"
            SPEED["progress"] = 100
            DATA["last_bandwidth"] = SPEED["down"]
            record = {
                "time": time.strftime("%Y-%m-%d %H:%M"),
                "ping": SPEED["ping"], "jitter": SPEED["jitter"],
                "down": SPEED["down"], "up": SPEED["up"],
            }
            HISTORY.insert(0, record)
            HISTORY = HISTORY[:10]
            save_history()
        log("测速完成")
    except Exception as e:
        with LOCK:
            SPEED["error"] = str(e)
            SPEED["phase"] = "error" if str(e) != "已取消" else "idle"
        log("结束：" + str(e))
    finally:
        with LOCK:
            SPEED["running"] = False
            SPEED["finished"] = time.time()


# ----------------------------------------------------------------------------- HTTP
STATIC = {"index.html": "text/html; charset=utf-8", "style.css": "text/css; charset=utf-8",
          "app.js": "application/javascript; charset=utf-8"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/stats":
            with LOCK:
                snap = dict(DATA)
                snap["processes"] = list(DATA["processes"])
                snap["nics"] = list(DATA["nics"])
                for k in ("hist_cpu", "hist_mem", "hist_down", "hist_up", "hist_disk"):
                    snap[k] = list(DATA[k])
                snap["speed_running"] = SPEED["running"]
            return self.send_json(snap)
        if path == "/api/speedtest/status":
            with LOCK:
                s = dict(SPEED)
                s["log"] = list(SPEED["log"])
                s["history"] = list(HISTORY)
            return self.send_json(s)
        if path == "/api/history":
            with LOCK:
                return self.send_json({"history": list(HISTORY)})
        name = "index.html" if path in ("/", "") else os.path.basename(path).lstrip("/")
        if name in STATIC:
            fp = os.path.join(ROOT, name)
            try:
                with open(fp, "rb") as f:
                    body = f.read()
                self.send_response(200)
                self.send_header("Content-Type", STATIC[name])
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            except Exception:
                self.send_error(404)
            return
        self.send_error(404)

    def do_POST(self):
        path = urlparse(self.path).path
        n = int(self.headers.get("Content-Length", 0) or 0)
        try:
            payload = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
        except Exception:
            payload = {}
        if path == "/api/speedtest/start":
            with LOCK:
                if SPEED["running"]:
                    return self.send_json({"ok": False, "msg": "测速正在进行中"})
            threading.Thread(target=speedtest_job, daemon=True).start()
            return self.send_json({"ok": True})
        if path == "/api/speedtest/cancel":
            with LOCK:
                SPEED["cancel"] = True
            return self.send_json({"ok": True})
        if path == "/api/open-taskmgr":
            try:
                subprocess.Popen("taskmgr.exe", shell=True)
                return self.send_json({"ok": True})
            except Exception as e:
                return self.send_json({"ok": False, "msg": str(e)})
        if path == "/api/kill":
            pid = payload.get("pid")
            try:
                p = psutil.Process(int(pid))
                nm = p.name()
                p.terminate()
                return self.send_json({"ok": True, "msg": f"已结束 {nm} (PID {pid})"})
            except Exception as e:
                return self.send_json({"ok": False, "msg": f"无法结束进程：{e}"}, 200)
        self.send_error(404)


def main():
    load_history()
    threading.Thread(target=collector, daemon=True).start()
    srv = None
    port = None
    for p in PORT_RANGE:
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", p), Handler)
            port = p
            break
        except OSError:
            continue
    if srv is None:
        print("No free port in 8777-8781. Close another instance first.")
        return
    url = f"http://127.0.0.1:{port}/"
    print("Task Manager Plus running:", url)
    print("Press Ctrl+C or close this window to stop.")
    if "--no-browser" not in sys.argv:
        threading.Thread(target=lambda: (time.sleep(1.2), webbrowser.open(url)), daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
