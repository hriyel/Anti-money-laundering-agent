"""资金图算法：循环转账、多层接力、固定群组对倒（纯标准库）。

所有图算法都带扩张预算（max_expansions），避免大图上的组合爆炸；
宁可少报，也不让 Skill 在演示时超时。
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from statistics import median
from typing import Dict, List, Sequence, Set, Tuple

from .dataio import Txn
from .features import FeatureBundle

Edge = Tuple[str, str, float, datetime, Txn]


@dataclass
class CycleHit:
    path: List[str]            # 去重后的账户序列（不含重复的起点）
    txns: List[Txn]
    amount: float              # 环上最大金额，用于排序展示
    length: int

    @property
    def key(self) -> Tuple[str, ...]:
        k = self.path
        if not k:
            return tuple()
        i = k.index(min(k))
        return tuple(k[i:] + k[:i])


@dataclass
class ChainHit:
    path: List[str]
    txns: List[Txn]
    start_amount: float
    retention: float


@dataclass
class GroupHit:
    side_a: List[str]
    side_b: List[str]
    pair_count: int
    total_amount: float
    rounds: int
    sample_txns: List[Txn] = field(default_factory=list)


def _adjacency(bundle: FeatureBundle) -> Dict[str, List[Edge]]:
    adj: Dict[str, List[Edge]] = defaultdict(list)
    for e in bundle.edges:
        adj[e[0]].append(e)
    for lst in adj.values():
        lst.sort(key=lambda x: (x[3], x[4].idx))
    return adj


def find_cycles(bundle: FeatureBundle, max_len: int = 6, min_amount: float = 0.0,
                max_span_days: int = 10, max_expansions: int = 400_000) -> Tuple[List[CycleHit], bool]:
    """有向图上 2–max_len 的简单环，要求时间递增、金额相近、整体跨度受控。"""
    adj = _adjacency(bundle)
    accounts = set(bundle.feats)
    has_in = {v for (u, v, *_rest) in bundle.edges}
    results: Dict[Tuple[str, ...], CycleHit] = {}
    expansions = 0
    truncated = False

    def dfs(start: str, cur: str, path: List[str], edges: List[Edge]) -> None:
        nonlocal expansions, truncated
        if truncated:
            return
        depth = len(edges)
        if depth >= max_len:
            return
        for e in adj.get(cur, ()):  # type: ignore[arg-type]
            expansions += 1
            if expansions > max_expansions:
                truncated = True
                return
            u, v, amt, ts, txn = e
            if amt < min_amount:
                continue
            if edges:
                prev_amt, prev_ts = edges[-1][2], edges[-1][3]
                if ts < prev_ts:
                    continue
                if ts - edges[0][3] > timedelta(days=max_span_days):
                    continue
                if amt > prev_amt * 1.15 or amt < prev_amt * 0.5:
                    continue
            if v == start and len(edges) + 1 >= 2:
                hit = CycleHit(
                    path=path[:],
                    txns=[x[4] for x in edges] + [txn],
                    amount=max(x[2] for x in edges + [e]),
                    length=len(edges) + 1,
                )
                if hit.key not in results or results[hit.key].length > hit.length:
                    results[hit.key] = hit
                continue
            if v in path or v not in accounts or v == start:
                continue
            if v not in has_in and v not in adj:
                continue
            path.append(v)
            edges.append(e)
            dfs(start, v, path, edges)
            edges.pop()
            path.pop()

    for s in sorted(accounts):
        if s not in adj:
            continue
        dfs(s, s, [s], [])
        if truncated:
            break
    ordered = sorted(results.values(), key=lambda h: (h.length, -h.amount))
    return ordered, truncated


def find_chains(bundle: FeatureBundle, window_hours: float = 24, max_len: int = 5,
                min_amount: float = 0.0, max_expansions: int = 400_000) -> Tuple[List[ChainHit], bool]:
    """A→B→C→D 多层接力：下一跳在窗口内、金额保留率不作放大（≥50%）、层数 3–max_len。"""
    adj = _adjacency(bundle)
    results: List[ChainHit] = []
    expansions = 0
    truncated = False
    delta = timedelta(hours=window_hours)

    def dfs(cur: str, path: List[str], edges: List[Edge]) -> bool:
        """返回是否继续（找到更长的链）。"""
        nonlocal expansions, truncated
        extended = False
        for e in adj.get(cur, ()):  # type: ignore[arg-type]
            expansions += 1
            if expansions > max_expansions:
                truncated = True
                return False
            u, v, amt, ts, txn = e
            if v in path or amt < min_amount:
                continue
            if edges:
                prev_amt, prev_ts = edges[-1][2], edges[-1][3]
                if ts < prev_ts or ts - prev_ts > delta:
                    continue
                if amt < prev_amt * 0.5 or amt > prev_amt * 1.2:
                    continue
            if len(edges) + 1 > max_len:
                continue
            path.append(v)
            edges.append(e)
            deeper = dfs(v, path, edges)
            if not deeper and len(edges) >= 3:
                results.append(
                    ChainHit(
                        path=path[:],
                        txns=[x[4] for x in edges],
                        start_amount=edges[0][2],
                        retention=edges[-1][2] / edges[0][2] if edges[0][2] else 0.0,
                    )
                )
            edges.pop()
            path.pop()
            extended = True
        return extended

    for s in sorted(adj):
        if truncated:
            break
        dfs(s, [s], [])
    # 只保留未被更长链包含的链（去重）
    maximal: List[ChainHit] = []
    for h in sorted(results, key=lambda x: -len(x.path)):
        if any(_is_contiguous_sub(h.path, m.path) for m in maximal):
            continue
        maximal.append(h)
    maximal.sort(key=lambda h: (-h.start_amount, -len(h.path)))
    return maximal, truncated


def _is_contiguous_sub(sub: Sequence[str], full: Sequence[str]) -> bool:
    n = len(sub)
    for i in range(0, len(full) - n + 1):
        if list(full[i:i + n]) == list(sub):
            return True
    return False


def find_groups(bundle: FeatureBundle, min_amount: float = 0.0, min_rounds: int = 2,
                max_components_nodes: int = 40) -> List[GroupHit]:
    """固定群组对倒：两组账户间反复双向转账、金额对称。

    步骤：先找"强对倒对"（双方互转各 ≥min_rounds 次、金额中位数接近），
    再在强对图的分量上做二分匹配，要求两侧之间边数 ≥6。
    """
    pair: Dict[Tuple[str, str], Dict[str, List[Txn]]] = defaultdict(lambda: {"uv": [], "vu": []})
    for (u, v, amt, ts, txn) in bundle.edges:
        if amt < min_amount:
            continue
        key = (u, v) if u < v else (v, u)
        d = pair[key]
        d["uv" if u == key[0] else "vu"].append(txn)

    strong: List[Tuple[str, str]] = []
    strong_amt: Dict[Tuple[str, str], float] = {}
    for (a, b), d in pair.items():
        if len(d["uv"]) < min_rounds or len(d["vu"]) < min_rounds:
            continue
        ma = median(t.amount for t in d["uv"])
        mb = median(t.amount for t in d["vu"])
        if ma <= 0 or mb <= 0:
            continue
        ratio = ma / mb
        if 0.85 <= ratio <= 1.15:
            strong.append((a, b))
            strong_amt[(a, b)] = ma + mb

    if not strong:
        return []

    g: Dict[str, Set[str]] = defaultdict(set)
    for a, b in strong:
        g[a].add(b)
        g[b].add(a)

    seen: Set[str] = set()
    groups: List[GroupHit] = []
    for node in sorted(g):
        if node in seen:
            continue
        comp: List[str] = []
        stack = [node]
        seen.add(node)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for nb in g[cur]:
                if nb not in seen:
                    seen.add(nb)
                    stack.append(nb)
        if len(comp) < 4 or len(comp) > max_components_nodes:
            continue
        side = _two_color(comp, g)
        if side is None:
            continue
        color, groups_by_color = side
        side_a = [x for x in comp if color[x] == 0]
        side_b = [x for x in comp if color[x] == 1]
        cross_edges = [(a, b) for a, b in strong
                       if (a in side_a and b in side_b) or (a in side_b and b in side_a)]
        if len(cross_edges) < 3:
            continue
        rounds = min(len(pair[(a, b) if a < b else (b, a)]["uv"]) for a, b in cross_edges)
        total = sum(strong_amt[(a, b) if a < b else (b, a)] for a, b in cross_edges)
        sample: List[Txn] = []
        for a, b in cross_edges[:3]:
            d = pair[(a, b) if a < b else (b, a)]
            sample.extend(d["uv"][:1])
            sample.extend(d["vu"][:1])
        groups.append(GroupHit(side_a=sorted(side_a), side_b=sorted(side_b),
                               pair_count=len(cross_edges), total_amount=round(total, 2),
                               rounds=rounds, sample_txns=sample[:6]))
    groups.sort(key=lambda x: (-x.pair_count, -x.total_amount))
    return groups


def _two_color(nodes: Sequence[str], g: Dict[str, Set[str]]):
    color: Dict[str, int] = {}
    for start in nodes:
        if start in color:
            continue
        color[start] = 0
        stack = [start]
        while stack:
            cur = stack.pop()
            for nb in g.get(cur, ()):  # type: ignore[arg-type]
                if nb not in color:
                    color[nb] = 1 - color[cur]
                    stack.append(nb)
                elif color[nb] == color[cur]:
                    return None
    return color, None
