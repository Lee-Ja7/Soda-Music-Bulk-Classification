"""搜索结果匹配评分。

不允许仅凭搜索排名第一认定匹配成功：
    >= 0.92 且歌手一致   -> 自动添加
    >= 0.80 且歌手一致   -> 视为可添加（歌名略有差异，如括号注音）
    歌名>=0.85 但歌手不一致 -> SKIP（版本/翻唱风险）
    其余               -> SKIP 并记录
"""
from __future__ import annotations

import difflib
from dataclasses import dataclass

from src.parser.song_normalizer import VERSION_PAT, normalize_artists, normalize_text

AUTO_ADD_SCORE = 0.92
FUZZY_ADD_SCORE = 0.80
ARTIST_MISMATCH_SKIP = 0.85


@dataclass
class MatchResult:
    decision: str          # ADD / SKIP
    score: float
    reason: str


def score_pair(query_title: str, query_artist: str, cand_title: str, cand_artist: str) -> float:
    qt, qa = normalize_text(query_title), normalize_artists(query_artist)
    ct, ca = normalize_text(cand_title), normalize_artists(cand_artist)
    t_ratio = difflib.SequenceMatcher(None, qt, ct).ratio()
    # 完全包含（例如搜索结果带多余后缀）按高置信处理
    if qt and (qt in ct or ct in qt):
        t_ratio = max(t_ratio, 0.95)
    a_ratio = difflib.SequenceMatcher(None, qa, ca).ratio() if qa != "未知歌手" else 1.0
    return 0.7 * t_ratio + 0.3 * a_ratio


def match(query_title: str, query_artist: str, candidates: list[dict]) -> MatchResult:
    """candidates: [{title, artist, ...}]，来自搜索结果解析。返回决策。"""
    if not candidates:
        return MatchResult("SKIP", 0.0, "无搜索结果")

    best, best_score, best_idx = None, -1.0, -1
    for i, c in enumerate(candidates):
        s = score_pair(query_title, query_artist, c.get("title", ""), c.get("artist", ""))
        if s > best_score:
            best, best_score, best_idx = c, s, i

    qt, qa = normalize_text(query_title), normalize_artists(query_artist)
    ct, ca = normalize_text(best["title"]), normalize_artists(best["artist"])
    # 去掉候选版本标记后比较核心歌名（"晴天" vs "晴天 (Live)" 属于版本差异而非歌名差异）
    ct_core = VERSION_PAT.sub("", ct).strip()
    title_ok = (
        difflib.SequenceMatcher(None, qt, ct).ratio() >= ARTIST_MISMATCH_SKIP
        or (qt and (qt in ct_core or ct_core in qt))
    )
    artist_ok = qa == ca or (qa != "未知歌手" and difflib.SequenceMatcher(None, qa, ca).ratio() >= 0.9)

    if title_ok and artist_ok:
        # 版本标记必须一致（双方都带或都不带），否则无法确认目标版本
        qv = bool(VERSION_PAT.search(qt))
        cv = bool(VERSION_PAT.search(ct))
        if qv != cv:
            return MatchResult("SKIP", best_score, "版本标记不一致，无法确认目标版本")
        return MatchResult("ADD", best_score, "歌名歌手一致" + ("(版本对齐)" if qv else ""))

    if title_ok and not artist_ok:
        return MatchResult("SKIP", best_score, f"歌名一致但歌手不一致(候选: {best.get('artist', '')})")

    if best_score >= FUZZY_ADD_SCORE:
        return MatchResult("ADD", best_score, f"高相似匹配({best_score:.2f})")

    # 存在多个得分接近的候选时，无法可靠区分版本
    scores = sorted(
        (score_pair(query_title, query_artist, c["title"], c.get("artist", "")) for c in candidates),
        reverse=True,
    )
    if len(scores) >= 2 and scores[0] - scores[1] < 0.03 and scores[0] >= 0.85:
        return MatchResult("SKIP", best_score, "存在多个无法区分的版本")
    return MatchResult("SKIP", best_score, f"匹配度过低({best_score:.2f})")
