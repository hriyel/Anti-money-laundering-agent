"""账户级特征、图结构与无监督异常分（纯标准库实现）。

特征分四组（对应方案表 5-1）：
1) 窗口聚合：笔数、金额、不同对手数、新对手占比、现金占比、跨行占比；
2) 时间结构：夜间占比、最早/最晚时间、活跃天数；
3) 资金留存：转出/转入比、留存率、余额回落；
4) 图特征：入/出度、加权度、对手集中度 HHI、是否在环上、所在连通分量规模。
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .dataio import DataSet, Txn


@dataclass
class AccountFeatures:
    acct: str
    n_txns: int = 0
    n_in: int = 0
    n_out: int = 0
    amt_in: float = 0.0
    amt_out: float = 0.0
    n_cash: int = 0
    amt_cash: float = 0.0
    n_night: int = 0
    cp_out: Dict[str, int] = field(default_factory=dict)
    cp_in: Dict[str, int] = field(default_factory=dict)
    banks_cp: Dict[str, int] = field(default_factory=dict)
    ccys: Dict[str, int] = field(default_factory=dict)
    channels: Dict[str, int] = field(default_factory=dict)
    first_ts: Optional[datetime] = None
    last_ts: Optional[datetime] = None
    active_days: int = 0
    daily_amt: Dict[str, float] = field(default_factory=dict)
    daily_cnt: Dict[str, int] = field(default_factory=dict)

    # ---- 派生指标 ----
    @property
    def distinct_cp_out(self) -> int:
        return len(self.cp_out)

    @property
    def distinct_cp_in(self) -> int:
        return len(self.cp_in)

    @property
    def cash_ratio(self) -> float:
        total = self.amt_in + self.amt_out
        return self.amt_cash / total if total else 0.0

    @property
    def night_ratio(self) -> float:
        return self.n_night / self.n_txns if self.n_txns else 0.0

    @property
    def hhi_out(self) -> float:
        """对手集中度（0–1，越大越集中）。"""
        total = sum(self.cp_out.values())
        if not total:
            return 0.0
        return sum((v / total) ** 2 for v in self.cp_out.values())

    @property
    def max_daily_amt(self) -> float:
        return max(self.daily_amt.values(), default=0.0)

    @property
    def max_daily_cnt(self) -> int:
        return max(self.daily_cnt.values(), default=0)


@dataclass
class FeatureBundle:
    feats: Dict[str, AccountFeatures]
    out_txns: Dict[str, List[Txn]]
    in_txns: Dict[str, List[Txn]]
    edges: List[Tuple[str, str, float, datetime, Txn]]  # u -> v（转账/消费对手）
    neighbors_in: Dict[str, set]
    neighbors_out: Dict[str, set]
    components: Dict[str, int]
    cycle_accounts: set = field(default_factory=set)
    anomaly: Dict[str, float] = field(default_factory=dict)   # acct -> 0..100
    # 账户级合并视图的缓存。它原先是纯 property：每次访问都重建全部账户的
    # 合并+排序列表；而 baseline._stable_profile 等判据按账户逐个取用，累计代价是
    # O(户数 × 全量笔数)，12 万笔实测 86.5s（T7 的真实耗时来源，与 graph.py 无关）。
    _accounts_cache: Optional[Dict[str, List[Txn]]] = field(default=None, repr=False, compare=False)

    @property
    def accounts(self) -> Dict[str, List[Txn]]:
        """按账户合并、按时间排序的交易列表（供规则层按账户遍历）。首次访问后缓存。"""
        if self._accounts_cache is None:
            out: Dict[str, List[Txn]] = {}
            for acct in set(self.out_txns) | set(self.in_txns):
                lst = list(self.out_txns.get(acct, ())) + list(self.in_txns.get(acct, ()))
                lst.sort(key=lambda t: (t.ts, t.idx))
                out[acct] = lst
            self._accounts_cache = out
        return self._accounts_cache


NIGHT_HOURS = set(range(0, 6)) | {23}


def build_features(ds: DataSet, min_graph_amount: float = 0.0) -> FeatureBundle:
    feats: Dict[str, AccountFeatures] = {}
    out_txns: Dict[str, List[Txn]] = defaultdict(list)
    in_txns: Dict[str, List[Txn]] = defaultdict(list)

    for t in ds.txns:
        f = feats.get(t.acct)
        if f is None:
            f = feats[t.acct] = AccountFeatures(acct=t.acct)
        f.n_txns += 1
        day = t.ts.strftime("%Y-%m-%d")
        f.daily_amt[day] = f.daily_amt.get(day, 0.0) + t.amount
        f.daily_cnt[day] = f.daily_cnt.get(day, 0) + 1
        f.banks_cp[t.bank_cp] = f.banks_cp.get(t.bank_cp, 0) + 1
        f.ccys[t.ccy] = f.ccys.get(t.ccy, 0) + 1
        f.channels[t.channel] = f.channels.get(t.channel, 0) + 1
        if t.ts.hour in NIGHT_HOURS:
            f.n_night += 1
        if t.is_cash:
            f.n_cash += 1
            f.amt_cash += t.amount
        if t.direction == "out":
            f.n_out += 1
            f.amt_out += t.amount
            out_txns[t.acct].append(t)
            if t.cp_acct:
                f.cp_out[t.cp_acct] = f.cp_out.get(t.cp_acct, 0) + 1
        else:
            f.n_in += 1
            f.amt_in += t.amount
            in_txns[t.acct].append(t)
            if t.cp_acct:
                f.cp_in[t.cp_acct] = f.cp_in.get(t.cp_acct, 0) + 1
        if f.first_ts is None or t.ts < f.first_ts:
            f.first_ts = t.ts
        if f.last_ts is None or t.ts > f.last_ts:
            f.last_ts = t.ts
    for f in feats.values():
        f.active_days = len(f.daily_cnt)

    accounts = set(feats)
    edges: List[Tuple[str, str, float, datetime, Txn]] = []
    nbr_out: Dict[str, set] = defaultdict(set)
    nbr_in: Dict[str, set] = defaultdict(set)
    for acct, lst in out_txns.items():
        for t in lst:
            cp = t.cp_acct
            if not cp or cp not in accounts or cp == acct:
                continue
            if t.amount < min_graph_amount:
                continue
            edges.append((acct, cp, t.amount, t.ts, t))
            nbr_out[acct].add(cp)
            nbr_in[cp].add(acct)
    edges.sort(key=lambda e: (e[3], e[4].idx))

    components = _components(accounts, nbr_out, nbr_in)
    bundle = FeatureBundle(
        feats=feats,
        out_txns=dict(out_txns),
        in_txns=dict(in_txns),
        edges=edges,
        neighbors_in=dict(nbr_in),
        neighbors_out=dict(nbr_out),
        components=components,
    )
    bundle.anomaly = anomaly_scores(bundle)
    return bundle


def _components(accounts: set, nbr_out: Dict[str, set], nbr_in: Dict[str, set]) -> Dict[str, int]:
    """弱连通分量编号（含孤立点）。"""
    seen: Dict[str, int] = {}
    cid = 0
    for a in accounts:
        if a in seen:
            continue
        stack = [a]
        seen[a] = cid
        size = 0
        while stack:
            cur = stack.pop()
            size += 1
            for nb in list(nbr_out.get(cur, ())) + list(nbr_in.get(cur, ())):
                if nb not in seen:
                    seen[nb] = cid
                    stack.append(nb)
        cid += 1
    return seen


def component_sizes(components: Dict[str, int]) -> Dict[int, int]:
    sizes: Dict[int, int] = Counter(components.values())
    return dict(sizes)


# ------------------------------------------------------------------ 无监督分
_FEATURE_EXTRACTORS = (
    ("n_txns", lambda f: float(f.n_txns)),
    ("amt_total", lambda f: f.amt_in + f.amt_out),
    ("amt_out", lambda f: f.amt_out),
    ("distinct_cp_out", lambda f: float(f.distinct_cp_out)),
    ("distinct_cp_in", lambda f: float(f.distinct_cp_in)),
    ("cash_ratio", lambda f: f.cash_ratio),
    ("night_ratio", lambda f: f.night_ratio),
    ("max_daily_amt", lambda f: f.max_daily_amt),
    ("max_daily_cnt", lambda f: float(f.max_daily_cnt)),
    ("hhi_out", lambda f: f.hhi_out),
    ("in_out_ratio", lambda f: (f.amt_in / f.amt_out) if f.amt_out else 0.0),
)


def anomaly_scores(bundle: FeatureBundle) -> Dict[str, float]:
    """稳健 z-score 的最大值 → 百分位映射（0–100）。

    不用第三方库：以中位数/MAD 做稳健标准化，规避极端值污染；再对账户做百分位排名。
    """
    accts = list(bundle.feats)
    if not accts:
        return {}
    values: Dict[str, List[float]] = {name: [] for name, _ in _FEATURE_EXTRACTORS}
    for a in accts:
        f = bundle.feats[a]
        for name, fn in _FEATURE_EXTRACTORS:
            values[name].append(fn(f))

    stats = {}
    for name, vals in values.items():
        med, mad = _median_mad(vals)
        stats[name] = (med, mad)

    raw: Dict[str, float] = {}
    for i, a in enumerate(accts):
        best = 0.0
        for name, _ in _FEATURE_EXTRACTORS:
            med, mad = stats[name]
            v = values[name][i]
            z = (v - med) / mad if mad > 1e-9 else 0.0
            best = max(best, min(z, 12.0))
        raw[a] = best

    ordered = sorted(raw.items(), key=lambda kv: kv[1])
    n = len(ordered)
    scores: Dict[str, float] = {}
    for rank, (a, _) in enumerate(ordered):
        scores[a] = round(100.0 * rank / max(1, n - 1), 2)
    return scores


def _median_mad(vals: Sequence[float]) -> Tuple[float, float]:
    if not vals:
        return 0.0, 0.0
    s = sorted(vals)
    med = s[len(s) // 2] if len(s) % 2 else (s[len(s) // 2 - 1] + s[len(s) // 2]) / 2.0
    devs = sorted(abs(v - med) for v in vals)
    mad = devs[len(devs) // 2] if len(devs) % 2 else (devs[len(devs) // 2 - 1] + devs[len(devs) // 2]) / 2.0
    # 1.4826 使 MAD 与正态标准差同尺度
    return med, mad * 1.4826


# ------------------------------------------------------------------ 窗口工具
def slide_windows(items: Sequence[Txn], hours: float) -> Iterable[Tuple[int, int]]:
    """对按时间排序的序列，产出 [i, j] 窗口（时间跨度 ≤ hours）。"""
    if not items:
        return
    delta = timedelta(hours=hours)
    j = 0
    n = len(items)
    for i in range(n):
        if j < i:
            j = i
        while j + 1 < n and items[j + 1].ts - items[i].ts <= delta:
            j += 1
        yield i, j


def window_stats(items: Sequence[Txn], i: int, j: int) -> Tuple[float, int, set]:
    total = 0.0
    cps = set()
    for k in range(i, j + 1):
        total += items[k].amount
        cps.add(items[k].cp_acct)
    return total, j - i + 1, cps
