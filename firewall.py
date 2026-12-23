# -*- coding: utf-8 -*-
"""Per-program network blocking via Windows Firewall (netsh advfirewall).

Rules are outbound + inbound BLOCK rules scoped to one executable path.
State is kept in blocklist.json so the app can list / unblock later.
Requires administrator rights (the exe is built with --uac-admin).
"""
import ctypes
import hashlib
import json
import os
import subprocess
import sys
import time

PREFIX = "TMP_Plus_"
CREATE_NO_WINDOW = 0x08000000


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def app_data_path(filename):
    """Prefer the exe folder; fall back to %APPDATA% when read-only."""
    base = os.path.dirname(os.path.abspath(sys.executable))
    try:
        probe = os.path.join(base, ".write_probe")
        with open(probe, "w") as f:
            f.write("ok")
        os.remove(probe)
        return os.path.join(base, filename)
    except Exception:
        return os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")),
                            "TaskManagerPlus", filename)


def _netsh(args):
    try:
        r = subprocess.run(["netsh"] + args, capture_output=True,
                           creationflags=CREATE_NO_WINDOW, timeout=20)
        out = (r.stdout + r.stderr).decode("gbk", errors="replace").strip()
        return r.returncode == 0, out
    except Exception as e:
        return False, str(e)


def rule_names(exe):
    tag = hashlib.md5(exe.lower().encode("utf-8", "replace")).hexdigest()[:10]
    return PREFIX + tag + "_OUT", PREFIX + tag + "_IN"


def load(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            v = json.load(f)
            return v if isinstance(v, list) else []
    except Exception:
        return []


def save(path, items):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(items[:100], f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _add(exe, direction, name):
    return _netsh(["advfirewall", "firewall", "add", "rule",
                   "name=" + name, "dir=" + direction, "program=" + exe,
                   "action=block", "enable=yes",
                   "description=TaskManagerPlus blocked program"])


def _delete(name):
    return _netsh(["advfirewall", "firewall", "delete", "rule", "name=" + name])


def block(exe, display_name, path):
    if not exe or not os.path.isfile(exe):
        return False, "无法获取有效的程序路径（系统进程或权限受限）"
    if not is_admin():
        return False, "需要管理员权限；请右键 exe 选择「以管理员身份运行」"
    out_r, in_r = rule_names(exe)
    ok1, o1 = _add(exe, "out", out_r)
    ok2, o2 = _add(exe, "in", in_r)
    if not (ok1 and ok2):
        if ok1:
            _delete(out_r)
        if ok2:
            _delete(in_r)
        return False, "防火墙规则添加失败：" + (o1 if not ok1 else o2)[:200]
    items = [x for x in load(path) if (x.get("exe") or "").lower() != exe.lower()]
    items.insert(0, {"name": display_name, "exe": exe, "rules": [out_r, in_r],
                     "time": time.strftime("%Y-%m-%d %H:%M")})
    save(path, items)
    return True, f"已禁止 {display_name} 联网（出站 + 入站）"


def unblock(exe, path):
    if not is_admin():
        return False, "需要管理员权限；请右键 exe 选择「以管理员身份运行」"
    out_r, in_r = rule_names(exe)
    results = [_delete(out_r), _delete(in_r)]
    items = [x for x in load(path) if (x.get("exe") or "").lower() != exe.lower()]
    save(path, items)
    if not any(rc for rc, _ in results) and any("没有与指定标准" in (o or "") for _, o in results):
        return True, "规则原本已不存在，已从列表移除"
    return True, "已解除联网禁止（出站 / 入站规则已删除）"


def rule_status(exe, path=None):
    """Verify that rules still exist (external firewall edits may remove them)."""
    out_r, in_r = rule_names(exe)
    rc1, _ = _netsh(["advfirewall", "firewall", "show", "rule", "name=" + out_r])
    rc2, _ = _netsh(["advfirewall", "firewall", "show", "rule", "name=" + in_r])
    return rc1 and rc2


def list_blocks(path, verify=False):
    items = load(path)
    if verify:
        for it in items:
            it["active"] = rule_status(it.get("exe", "")) if it.get("exe") else False
    return items
