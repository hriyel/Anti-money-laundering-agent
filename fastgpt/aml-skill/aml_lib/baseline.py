"""正常经营流水画像引擎。

把"误报后被动解释"变成"主动识别正常经营、给出豁免理由"：

- 五类经营形态（工资代发 / 小微经营 / 家庭互转 / 周期性缴费 / 经营留存稳定）各自独立打分，
  命中即成为候选，最终取 confidence 最高的一类；
- 输出 NormalProfile（类别、置信度、人话证据、建议降分），供 fusion 层做误判抑制；
- 只做减法与标注：不删除告警、不改规则证据，仅下调风险分并标注"疑似正常经营"。
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from .dataio import Txn
from .features import FeatureBundle
from .params import Params

# ---- 类别常量（报告、台账、终端摘要共用同一套措辞） ----
KIND_SALARY = "工资代发户"
KIND_BUSINESS = "疑似经营收支户"
KIND_FAMILY = "疑似熟人互转组"
KIND_UTILITY = "周期性缴费户"
KIND_STABLE = "经营留存稳定"

# 类别优先级：confidence 相同时，越具体（越能解释"为什么正常"）的形态越优先
KIND_PRIORITY = {
    KIND_SALARY: 5,
    KIND_BUSINESS: 4,
    KIND_FAMILY: 3,
    KIND_UTILITY: 2,
    KIND_STABLE: 1,
}

MONTH_BAND = (28.0, 33.0)   # 月度周期
WEEK_BAND = (6.0, 8.0)      # 周度周期

MIN_CONFIDENCE = 0.60       # 低于该置信度不参与降分
MIN_ADJUSTMENT = 5
MAX_ADJUSTMENT = 20


@dataclass
class NormalProfile:
    """单个账户的正常经营画像。"""

    account: str
    kind: str
    confidence: float
    reasons: List[str] = field(default_factory=list)
    suggested_adjustment: int = 0

    def as_dict(self) -> Dict[str, object]:
        return {
            "account": self.account,
            "kind": self.kind,
            "confidence": self.confidence,
            "reasons": list(self.reasons),
            "adjustment": self.suggested_adjustment,
        }


# ---------------------------------------------------------------- 通用工具

def _money(v: float) -> str:
    """金额的人话表达：≥1 万用万元，否则用元。"""
    if v >= 10000:
        return f"{v / 10000:,.2f} 万元"
    return f"{v:,.2f} 元"


def _days_between(a, b) -> float:
    return (b - a).total_seconds() / 86400.0


def _adjustment(confidence: float) -> int:
    """建议降分：confidence 线性映射到 5–20 分。"""
    raw = round(confidence * MAX_ADJUSTMENT)
    return max(MIN_ADJUSTMENT, min(MAX_ADJUSTMENT, int(raw)))


def _chain_confidence(n: int, gaps: Sequence[float], base: float = 0.60) -> float:
    """按"次数 + 间隔稳定性"给周期性形态打分，落在 0.60–0.95。"""
    span = (max(gaps) - min(gaps)) if gaps else 8.0
    stability = max(0.0, 1.0 - span / 8.0)
    conf = base + 0.10 * min(3, max(0, n - 3)) + 0.15 * stability
    return round(min(0.95, conf), 2)


# ---------------------------------------------------------------- 周期性序列

def _best_chain(items: Sequence[Txn], band: Tuple[float, float],
                tol: float = 0.15) -> List[Txn]:
    """在同一对手的同类交易里找最长的"等间隔 + 金额相近"链。

    间隔必须落在 band 内（月 28–33 天 / 周 6–8 天），相邻两笔金额差异 ≤ tol。
    items 必须已按时间升序。返回链本身（可能为空）。
    """
    lo, hi = band
    chains: Dict[int, List[Txn]] = {}
    best: List[Txn] = []
    for i, cur in enumerate(items):
        cand = [cur]
        j = i - 1
        while j >= 0:
            prev = items[j]
            gap = _days_between(prev.ts, cur.ts)
            if gap > hi + 0.5:          # 时间升序，更早的只会更远，直接停
                break
            if gap >= lo - 0.5 and abs(cur.amount - prev.amount) <= tol * max(prev.amount, 1.0):
                chain = chains[j] + [cur]
                if len(chain) > len(cand):
                    cand = chain
            j -= 1
        chains[i] = cand
        if len(cand) > len(best):
            best = cand
    return best


def _periodic_hit(items: Sequence[Txn], bands: Sequence[Tuple[float, float]],
                  min_count: int = 3, max_amount: Optional[float] = None,
                  tol: float = 0.15) -> Optional[Tuple[List[Txn], Tuple[float, float]]]:
    """按对手 + 周期找最长的周期性序列；返回 (链, 命中的周期带)。"""
    if max_amount is not None:
        items = [t for t in items if t.amount < max_amount]
    if len(items) < min_count:
        return None
    items = sorted(items, key=lambda t: t.ts)
    best: Optional[Tuple[List[Txn], Tuple[float, float]]] = None
    for band in bands:
        chain = _best_chain(items, band, tol=tol)
        if len(chain) >= min_count and (best is None or len(chain) > len(best[0])):
            best = (chain, band)
    return best


def _group_by_cp(txns: Sequence[Txn]) -> Dict[str, List[Txn]]:
    out: Dict[str, List[Txn]] = {}
    for t in txns:
        if not t.cp_acct:
            continue
        out.setdefault(t.cp_acct, []).append(t)
    return out


# ---------------------------------------------------------------- 五类判据

def _salary_profile(acct: str, bundle: FeatureBundle) -> Optional[NormalProfile]:
    """判据 1：工资代发户——同一对手、金额 ±15%、间隔 28–33 天的转入 ≥3 次。"""
    ins = bundle.in_txns.get(acct) or []
    best: Optional[NormalProfile] = None
    for cp, items in _group_by_cp(ins).items():
        hit = _periodic_hit(items, [MONTH_BAND])
        if not hit:
            continue
        chain, _band = hit
        gaps = [_days_between(chain[k].ts, chain[k + 1].ts) for k in range(len(chain) - 1)]
        conf = _chain_confidence(len(chain), gaps)
        median_amt = statistics.median(t.amount for t in chain)
        reasons = [
            f"同一对手 {cp} 按月转入，金额约 {_money(median_amt)}，连续 {len(chain)} 次，"
            f"间隔 {min(gaps):.0f}–{max(gaps):.0f} 天"
        ]
        if conf < 0.6:
            reasons.append("间隔稳定性一般，按形态仅供参考")
        p = NormalProfile(acct, KIND_SALARY, conf, reasons)
        if best is None or p.confidence > best.confidence:
            best = p
    return best


def _business_profile(acct: str, bundle: FeatureBundle) -> Optional[NormalProfile]:
    """判据 2：疑似经营收支户——多进多出、余额留存、无持续归零（流水形态推断，非身份认定）。"""
    f = bundle.feats.get(acct)
    if f is None:
        return None
    if f.n_in < 20 or f.distinct_cp_out < 15:
        return None
    txns = bundle.accounts.get(acct) or []
    balances = [t.balance_after for t in txns if t.balance_after is not None]
    if not balances:
        return None
    zero_cnt = sum(1 for b in balances if b <= 0.01)
    median_balance = statistics.median(balances)
    if median_balance <= 0 or zero_cnt > 1:
        return None
    conf = 0.60
    conf += 0.15 * min(1.0, max(0.0, (f.n_in - 20) / 40.0))
    conf += 0.10 * min(1.0, max(0.0, (f.distinct_cp_out - 15) / 25.0))
    if median_balance >= max(1000.0, 0.15 * max(f.amt_out / max(f.n_out, 1), 1.0)):
        conf += 0.07
    conf = round(min(0.92, conf), 2)
    reasons = [
        f"转入 {f.n_in} 笔、转出对手 {f.distinct_cp_out} 户，交易后余额中位数 {_money(median_balance)}，"
        f"余额未出现持续归零（≤0.01 元结余 {zero_cnt} 笔），呈疑似经营收支特征；"
        f"是否为经营户需结合 KYC、营业执照与经营流水凭证核实"
    ]
    return NormalProfile(acct, KIND_BUSINESS, conf, reasons)


def _family_groups(bundle: FeatureBundle) -> Dict[str, Dict[str, object]]:
    """找出 4–6 户、双向互转的小圈子，返回 账户 -> 组信息（T1：最小群体规模 3→4）。"""
    accounts = set(bundle.accounts)
    out_edges: Dict[str, set] = {}
    for acct, txns in bundle.accounts.items():
        out_edges[acct] = {t.cp_acct for t in txns if t.cp_acct in accounts}

    parent: Dict[str, str] = {a: a for a in accounts}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    bidir_pairs = []            # 记录真实存在的双向对，用于置信度
    for a, cps in out_edges.items():
        for b in cps:
            if a < b and b in out_edges and a in out_edges[b]:
                union(a, b)
                bidir_pairs.append((a, b))

    groups: Dict[str, set] = {}
    for a in accounts:
        groups.setdefault(find(a), set()).add(a)

    result: Dict[str, Dict[str, object]] = {}
    for _root, members in groups.items():
        n = len(members)
        if n < 4 or n > 6:      # T1：家庭群至少 4 户（2 户属 R09 对倒对象，3 户样本过小易误判）
            continue
        internal: List[Txn] = []
        total_in = 0.0
        for m in members:
            for t in bundle.accounts.get(m, []):
                if t.direction == "in":
                    total_in += t.amount
                if t.cp_acct in members:
                    internal.append(t)
        if not internal:
            continue
        median_amt = statistics.median(t.amount for t in internal)
        if median_amt >= 50000.0 or total_in >= 1000000.0:
            continue
        expected = n * (n - 1) / 2
        actual = sum(1 for a, b in bidir_pairs if a in members and b in members)
        ratio = actual / expected if expected else 0.0
        conf = round(min(0.90, 0.62 + 0.18 * ratio + (0.10 if n >= 3 else 0.0)), 2)
        info = {
            "members": sorted(members),
            "bidir": actual,
            "expected": int(expected),
            "median": median_amt,
            "total_in": total_in,
            "confidence": conf,
        }
        for m in members:
            result[m] = info
    return result


def _family_profile(acct: str, info: Dict[str, object]) -> NormalProfile:
    members = list(info["members"])          # type: ignore[arg-type]
    others = [m for m in members if m != acct]
    conf = float(info["confidence"])         # type: ignore[arg-type]
    reasons = [
        f"与 {'、'.join(others)} 构成 {len(members)} 户互转组，双向关系 "
        f"{info['bidir']}/{info['expected']} 对，单笔中位数 {_money(float(info['median']))}，"
        f"组内总流入 {_money(float(info['total_in']))}，呈疑似熟人资金互助特征；"
        f"是否为亲属关系需外部 KYC 或人工核实"
    ]
    return NormalProfile(acct, KIND_FAMILY, conf, reasons)


def _utility_profile(acct: str, bundle: FeatureBundle) -> Optional[NormalProfile]:
    """判据 4：周期性缴费户——同一对手定期转出、金额相近、单笔 <1 万。"""
    outs = bundle.out_txns.get(acct) or []
    best: Optional[NormalProfile] = None
    for cp, items in _group_by_cp(outs).items():
        hit = _periodic_hit(items, [MONTH_BAND, WEEK_BAND], max_amount=10000.0)
        if not hit:
            continue
        chain, band = hit
        gaps = [_days_between(chain[k].ts, chain[k + 1].ts) for k in range(len(chain) - 1)]
        conf = _chain_confidence(len(chain), gaps, base=0.62)
        median_amt = statistics.median(t.amount for t in chain)
        word = "按月" if band == MONTH_BAND else "按周"
        reasons = [
            f"同一对手 {cp} {word}定期转出，单笔约 {_money(median_amt)}，连续 {len(chain)} 次，"
            f"间隔 {min(gaps):.0f}–{max(gaps):.0f} 天，符合代扣缴费/固定支出特征"
        ]
        p = NormalProfile(acct, KIND_UTILITY, conf, reasons)
        if best is None or p.confidence > best.confidence:
            best = p
    return best


def _stable_profile(acct: str, bundle: FeatureBundle, p: Params) -> Optional[NormalProfile]:
    """判据 5：经营留存稳定——余额始终覆盖平均单笔金额的 3 倍以上。"""
    txns = bundle.accounts.get(acct) or []
    if not txns:
        return None
    last_ts = txns[-1].ts
    recent = [t for t in txns if _days_between(t.ts, last_ts) <= p.baseline_days]
    if len(recent) < 10:
        return None
    avg_amt = sum(t.amount for t in recent) / len(recent)
    balances = [t.balance_after for t in recent if t.balance_after is not None]
    if not balances or avg_amt <= 0:
        return None
    floor = min(balances)
    need = 3.0 * avg_amt
    if floor < need:
        return None
    margin = floor / need
    conf = round(min(0.85, 0.60 + 0.25 * min(1.0, margin - 1.0)), 2)
    reasons = [
        f"近 {p.baseline_days} 天 {len(recent)} 笔交易后余额始终不低于 {_money(floor)}"
        f"（平均单笔 {_money(avg_amt)} 的 {margin:.1f} 倍），无当日清零，经营留存稳定"
    ]
    return NormalProfile(acct, KIND_STABLE, conf, reasons)


# ---------------------------------------------------------------- 对外接口

def profile_accounts(bundle: FeatureBundle, params: Params) -> Dict[str, NormalProfile]:
    """为每个账户画像；返回 账户 -> NormalProfile（未命中任何判据的账户不出现在结果里）。

    注意：调用方（fusion.fuse）只对已命中规则的账户取用画像，这里计算全量是为了让
    "疑似熟人互转组"这类需要全行关系网的判据成立。
    """
    family = _family_groups(bundle)
    profiles: Dict[str, NormalProfile] = {}
    for acct in sorted(bundle.accounts):
        candidates: List[NormalProfile] = []
        for builder in (
            lambda a=acct: _salary_profile(a, bundle),
            lambda a=acct: _business_profile(a, bundle),
            lambda a=acct: _utility_profile(a, bundle),
            lambda a=acct: _stable_profile(a, bundle, params),
        ):
            prof = builder()
            if prof is not None:
                candidates.append(prof)
        info = family.get(acct)
        if info is not None:
            candidates.append(_family_profile(acct, info))
        if not candidates:
            continue
        best = max(candidates, key=lambda pr: (pr.confidence, KIND_PRIORITY.get(pr.kind, 0)))
        best.suggested_adjustment = _adjustment(best.confidence)
        profiles[acct] = best
    return profiles


def summarize_profiles(profiles: Dict[str, NormalProfile]) -> Dict[str, int]:
    """按类别统计画像数量，供终端摘要与报告使用。"""
    out: Dict[str, int] = {}
    for prof in profiles.values():
        out[prof.kind] = out.get(prof.kind, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: (-kv[1], kv[0])))
