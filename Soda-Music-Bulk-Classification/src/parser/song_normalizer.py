"""歌曲标准化与去重键生成。

去重依据 = 标准化歌名 + 标准化歌手。版本词（Live/Remix/翻唱/伴奏等）保留在键中，
不同版本不会合并；同版本重复记录会被合并。
"""
from __future__ import annotations

import re
import unicodedata

# 常见版本标记，保留在标准化结果中（不合并版本）
_VW = r"(?:live|remix|cover|acoustic|demo|inst|伴奏|现场|翻唱|纯音乐|演奏|remaster)"
VERSION_PAT = re.compile(
    r"\([^)]*" + _VW + r"[^)]*\)"
    r"|\[[^\]]*" + _VW + r"[^\]]*\]"
    r"|（[^）]*" + _VW + r"[^）]*）",
    re.IGNORECASE,
)

FULL2HALF = {ord(c): ord(f) for f, c in zip("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz", (
    "０１２３４５６７８９ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺ"
    "ａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ"))}
PUNCT_MAP = {
    "（": "(", "）": ")", "，": ",", "。": ".", "：": ":", "；": ";",
    "！": "!", "？": "?", "＆": "&", "　": " ", "－": "-", "～": "~",
    "‘": "'", "’": "'", "“": '"', "”": '"', "／": "/", "＼": "\\",
    "《": "", "》": "", "【": "", "】": "", "・": " ",
}


def normalize_text(s: str) -> str:
    """全角->半角、统一标点、去首尾与多余空白、统一小写。"""
    if not s:
        return ""
    s = s.translate(FULL2HALF)
    for k, v in PUNCT_MAP.items():
        s = s.replace(k, v)
    s = unicodedata.normalize("NFKC", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


def normalize_artists(s: str) -> str:
    """多歌手统一为排序后逗号拼接，消除 'A/B' 与 'B、A' 差异。"""
    s = normalize_text(s)
    parts = re.split(r"[/、,，&]|feat\.?\s|ft\.?\s", s)
    parts = sorted({p.strip() for p in parts if p.strip()})
    return ",".join(parts)


def norm_key(title: str, artist: str) -> str:
    """去重键：标准化歌名|标准化歌手。保留版本标记。"""
    return f"{normalize_text(title)}|{normalize_artists(artist)}"


def display_key(title: str, artist: str) -> str:
    """去除版本标记的宽松键，仅用于搜索结果对比（不用于去重）。"""
    t = VERSION_PAT.sub("", normalize_text(title)).strip()
    return f"{t}|{normalize_artists(artist)}"
