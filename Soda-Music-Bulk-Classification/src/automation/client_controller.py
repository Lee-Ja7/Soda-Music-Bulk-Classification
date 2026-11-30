"""汽水音乐客户端操作控制器。

⚠️ 诚实声明（对应需求文档第十章）：
本模块是"框架就绪 + 探测驱动"的第一版实现：
  - 窗口查找 / 聚焦 / 登录状态粗检：基于 pywinauto UIA，已实现。
  - 搜索框定位：优先 UIA 控件树查找（Edit/ComboBox/可编辑文本），失败退回配置坐标。
  - 搜索结果读取：尝试 UIA 抓取列表文本（list_item/document 文本行）。
  - 歌单创建 / 添加歌曲：依赖真实客户端控件路径，尚未实测验证 —— 必须先运行
    probe_client.py 生成《客户端自动化可行性报告》，根据报告里的控件树把
    concrete 操作路径固化后才能保证可靠执行。

当前版本对"添加歌曲/创建歌单"步骤默认返回 NOT_VERIFIED 状态并记录日志，
不盲目点击、不伪造成功 —— 这是有意设计，符合需求文档的执行安全要求。
"""
from __future__ import annotations

import random
import time

from .window_detector import find_soda_window, is_client_ready

NOT_VERIFIED = "NOT_VERIFIED"


class ClientController:
    def __init__(self, cfg: dict, log=print):
        self.cfg = cfg
        self.log = log
        self._win = None

    # ---------- 基础 ----------

    def ready(self) -> tuple[bool, str]:
        return is_client_ready(self.cfg)

    def focus(self) -> bool:
        win = self._get_window()
        if not win:
            return False
        try:
            win.set_focus()
            time.sleep(0.4)
            return True
        except Exception as e:
            self.log(f"聚焦窗口失败: {e}")
            return False

    def _get_window(self):
        kw = self.cfg["client"].get("window_title_keywords") or ["汽水音乐"]
        self._win = find_soda_window(kw)
        return self._win

    # ---------- 搜索 ----------

    def search(self, keyword: str) -> list[dict]:
        """执行搜索并尝试读取结果。返回 [{title, artist}]（可能为空）。"""
        win = self._get_window()
        if not win or not self.focus():
            return []

        box = self._find_search_box(win)
        if box is None:
            self.log("未定位到搜索框：请先运行 probe_client.py 探测并填写 search_box_coords")
            return []

        try:
            if hasattr(box, "set_edit_text"):
                box.set_edit_text("")
            box.type_keys(keyword, with_spaces=True, pause=0.03)
            time.sleep(0.3)
            from pywinauto.keyboard import send_keys
            send_keys("{ENTER}")
        except Exception as e:
            self.log(f"输入搜索词失败: {e}")
            return []

        time.sleep(random.uniform(1.0, 2.0))
        mode = self.cfg["client"].get("result_read", "uia")
        if mode == "uia":
            return self._read_results_uia(win)
        return []

    def _find_search_box(self, win):
        mode = self.cfg["client"].get("search_box_mode", "auto")
        if mode in ("auto", "uia"):
            try:
                # Electron/Chromium 树中搜索框通常是 edit/combo/document 可编辑元素
                cands = win.descendants(control_type=["Edit", "ComboBox"])
                for c in cands:
                    try:
                        if c.is_editable() and c.element_info.name in ("", None, "搜索", "Search"):
                            return c
                    except Exception:
                        continue
                if cands:
                    return cands[0]
            except Exception:
                pass
        coords = self.cfg["client"].get("search_box_coords")
        if coords:
            # 用 pywinauto 自带鼠标点击替代 pyautogui，去掉 pillow/pyscreeze 等重依赖链。
            from pywinauto.mouse import click
            rect = win.rectangle()
            x, y = rect.left + int(coords[0]), rect.top + int(coords[1])
            click(coords=(x, y))
            return _FakeFocusTarget()
        return None

    def _read_results_uia(self, win) -> list[dict]:
        """从 UIA 控件树抓取搜索结果文本行（best effort，需实测校准）。"""
        out = []
        try:
            for el in win.descendants(control_type=["ListItem", "DataItem", "Text"]):
                try:
                    name = (el.element_info.name or "").strip()
                except Exception:
                    continue
                if " - " in name and 4 < len(name) < 120:
                    artist, title = name.split(" - ", 1)
                    out.append({"title": title.strip(), "artist": artist.strip()})
                if len(out) >= 20:
                    break
        except Exception as e:
            self.log(f"读取搜索结果失败: {e}")
        return out

    # ---------- 歌单与添加（待实测固化的部分） ----------

    def create_playlist(self, name: str) -> str:
        """创建歌单。当前版本不执行真实点击，返回 NOT_VERIFIED。"""
        self.log(f"[待实测] 创建歌单「{name}」：需要 probe_client.py 确认新建歌单控件路径后启用")
        return NOT_VERIFIED

    def open_playlist(self, name: str) -> bool:
        self.log(f"[待实测] 打开歌单「{name}」")
        return False

    def add_current_song_to_playlist(self, playlist_name: str) -> str:
        """把当前选中的搜索结果加入歌单。返回 SUCCESS / ALREADY / FAILED / NOT_VERIFIED。"""
        self.log(f"[待实测] 将歌曲加入歌单「{playlist_name}」")
        return NOT_VERIFIED

    def verify_in_playlist(self, playlist_name: str, title: str) -> bool | None:
        """验证歌曲是否已在歌单中。None = 无法确认。"""
        return None


class _FakeFocusTarget:
    """坐标点击后输入仍用键盘 send，包装 type_keys。"""

    def type_keys(self, text, **kwargs):
        from pywinauto.keyboard import send_keys
        send_keys(text, with_spaces=True, pause=0.03)

    def set_edit_text(self, _):
        from pywinauto.keyboard import send_keys
        send_keys("^a{BACKSPACE}")
