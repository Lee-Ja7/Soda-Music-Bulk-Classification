"""TXT 歌曲清单扫描与解析。

一个 TXT = 一个分类。支持编码：UTF-8 / UTF-8 BOM / GBK / GB18030。
支持行格式：
    歌手 - 歌名
    歌名 - 歌手
    歌曲名称：xxx / 歌手：xxx
    歌名<TAB>歌手
无法解析的行不会丢弃，进入 unparseable 列表。
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

ENCODINGS = ("utf-8-sig", "utf-8", "gbk", "gb18030")
KV_PAT = re.compile(r"^(?:歌曲名称|歌名|歌曲)\s*[:：]\s*(.+?)\s*[/／|,，]\s*(?:歌手|艺人)\s*[:：]\s*(.+)$")


@dataclass
class ParsedFile:
    category: str
    path: str
    encoding: str
    songs: list = field(default_factory=list)        # [{title, artist, raw}]
    unparseable: list = field(default_factory=list)  # [{raw, reason}]
    error: str = ""


def read_text(path: str) -> tuple[str, str]:
    """返回 (text, encoding)。按常见编码依次尝试。"""
    raw = open(path, "rb").read()
    for enc in ENCODINGS:
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("gb18030", errors="replace"), "gb18030(replace)"


def parse_line(line: str, assume_order: str = "artist_first") -> tuple[str, str] | None:
    """解析单行，返回 (title, artist) 或 None。"""
    line = line.strip()
    if not line or line.startswith(("#", "//", "；", "；")):
        return None

    m = KV_PAT.match(line)
    if m:
        return m.group(1).strip(), m.group(2).strip()

    if "\t" in line:
        a, b = line.split("\t", 1)
        return a.strip(), b.strip()  # 约定：歌名 TAB 歌手

    m = re.match(r"^(.+?)\s+[-–—－]\s+(.+)$", line)
    if m:
        left, right = m.group(1).strip(), m.group(2).strip()
        if assume_order == "title_first":
            return left, right
        return right, left  # 默认：歌手 - 歌名

    # 单段：视为歌名
    if 1 <= len(line) <= 80:
        return line, "未知歌手"
    return None


def scan_directory(input_dir: str, assume_order: str = "artist_first") -> list[ParsedFile]:
    """扫描目录下全部 .txt 文件（不递归），文件名为分类名。"""
    results: list[ParsedFile] = []
    if not os.path.isdir(input_dir):
        return results
    for name in sorted(os.listdir(input_dir)):
        if not name.lower().endswith(".txt"):
            continue
        path = os.path.join(input_dir, name)
        if not os.path.isfile(path):
            continue
        pf = ParsedFile(category=os.path.splitext(name)[0].strip(), path=path, encoding="")
        try:
            text, enc = read_text(path)
            pf.encoding = enc
        except OSError as e:
            pf.error = f"读取失败: {e}"
            results.append(pf)
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith(("#", "//")):
                continue
            parsed = parse_line(line, assume_order)
            if parsed and parsed[0]:
                pf.songs.append({"title": parsed[0], "artist": parsed[1] or "未知歌手", "raw": line})
            else:
                pf.unparseable.append({"raw": line, "reason": "无法识别歌名/歌手"})
        results.append(pf)
    return results
