"""汽水音乐 Windows 客户端窗口/进程检测。

汽水 PC 客户端为 Electron 应用（进程 SodaMusic.exe）。
本模块只做"检测"，不做点击；点击与控件读取在 client_controller 中，
且必须先由 probe_client.py 实测确认控件可访问性。
"""
from __future__ import annotations

import subprocess

try:
    import pywinauto
    HAS_PYWINAUTO = True
except ImportError:
    HAS_PYWINAUTO = False


def find_soda_process(process_names: list[str]) -> list[dict]:
    """通过 tasklist 找汽水进程，返回 [{name, pid}]。"""
    out = []
    try:
        r = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=15
        )
        for line in r.stdout.splitlines():
            for name in process_names:
                if name.lower() in line.lower():
                    parts = [p.strip('"') for p in line.split('","')]
                    if len(parts) >= 2:
                        out.append({"name": parts[0], "pid": parts[1]})
                    break
    except Exception:
        pass
    # 去重
    seen = set()
    uniq = []
    for p in out:
        k = (p["name"], p["pid"])
        if k not in seen:
            seen.add(k)
            uniq.append(p)
    return uniq


def _pid_name_map() -> dict[str, str]:
    """pid -> 进程名 小写映射。"""
    out: dict[str, str] = {}
    try:
        r = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=15)
        for line in r.stdout.splitlines():
            parts = [p.strip('"') for p in line.split('","')]
            if len(parts) >= 2:
                out[parts[1]] = parts[0].lower()
    except Exception:
        pass
    return out


def find_soda_window(keywords: list[str], process_names: list[str] | None = None) -> dict | None:
    """用 UIA 枚举顶层窗口，按标题关键字匹配。

    process_names 提供时，窗口所属进程必须命中汽水进程，
    防止把标题恰好含"汽水音乐"的浏览器/其他窗口误判为客户端。
    """
    if not HAS_PYWINAUTO:
        return None
    pid_map = _pid_name_map() if process_names else {}
    try:
        from pywinauto import Desktop
        for w in Desktop(backend="uia").windows():
            title = w.window_text() or ""
            if not any(k.lower() in title.lower() for k in keywords):
                continue
            if process_names:
                pname = pid_map.get(str(w.process_id()), "")
                if not any(p.lower() == pname for p in process_names):
                    continue  # 标题撞车（如浏览器标签页），跳过
            return {"title": title, "handle": w.handle,
                    "pid": w.process_id(), "wrapper": w}
    except Exception:
        pass
    return None


def is_client_ready(cfg: dict) -> tuple[bool, str]:
    """客户端是否就绪：进程在 + 窗口可见（且窗口属于汽水进程）。"""
    procs = find_soda_process(cfg["client"].get("process_names") or ["SodaMusic.exe"])
    if not procs:
        return False, "未检测到汽水音乐客户端进程，请先启动并登录客户端"
    win = find_soda_window(
        cfg["client"].get("window_title_keywords") or ["汽水音乐"],
        cfg["client"].get("process_names") or ["SodaMusic.exe"],
    )
    if not win:
        return False, "检测到进程但未找到主窗口（可能已最小化到托盘），请确认窗口可见"
    return True, f"客户端就绪：{win['title']} (pid {win['pid']})"


def dump_control_tree(win_wrapper, max_depth: int = 6, max_lines: int = 400) -> str:
    """导出控件树文本（供可行性分析）。截断防止超长。"""
    import io
    import contextlib
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            win_wrapper.print_control_identifiers(depth=max_depth)
    except Exception as e:
        buf.write(f"[控件树导出失败: {e}]")
    lines = buf.getvalue().splitlines()
    return "\n".join(lines[:max_lines])
