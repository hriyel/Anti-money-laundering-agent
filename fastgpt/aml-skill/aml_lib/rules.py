"""12 条规则引擎（R01–R12），每条命中都产出可复核的证据。

原则：
- 规则只依赖可解释的数值与交易明细，不依赖模型；
- 每条证据都带"事实描述 + 关联交易 + 资金路径"，最终报告可直接给人看；
- 同一账户同一规则只保留分数最高/金额最大的一条证据，避免刷屏。
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from statistics import mean, pstdev
from typing import Dict, List, Optional, Sequence, Set, Tuple

from .dataio import DataSet, Txn
from .features import FeatureBundle, slide_windows, window_stats
from .graph import find_chains, find_cycles, find_groups
from .params import PATTERN_NAMES, Params


@dataclass
class Evidence:
    rule_id: str
    rule_name: str
    pattern: str
    account: str
    score: int
    facts: List[str]
    txn_ids: List[str] = field(default_factory=list)
    path: List[str] = field(default_factory=list)
    metrics: Dict[str, float] = field(default_factory=dict)
    start_ts: Optional[datetime] = None
    end_ts: Optional[datetime] = None
    txns: List[Txn] = field(default_factory=list)


@dataclass
class RuleRun:
    evidences: List[Evidence] = field(default_factory=list)
    hit_counts: Counter = field(default_factory=Counter)
    notes: List[str] = field(default_factory=list)

    def by_account(self) -> Dict[str, List[Evidence]]:
        out: Dict[str, List[Evidence]] = defaultdict(list)
        for e in self.evidences:
            out[e.account].append(e)
        return out


def _fmt_money(v: float) -> str:
    if v >= 10000:
        return f"{v / 10000:,.2f} 万元"
    return f"{v:,.2f} 元"


def _fmt_ts(t: datetime) -> str:
    return t.strftime("%Y-%m-%d %H:%M")


def _amount_tier(amount: float, threshold: float) -> int:
    """金额越大加分越多（上限 +10）。"""
    if amount >= threshold * 5:
        return 10
    if amount >= threshold * 2:
        return 5
    return 0


def rule_score(base: int, amount: float, threshold: float, count: int, min_count: int) -> int:
    extra = _amount_tier(amount, threshold)
    if count >= min_count * 2:
        extra += 5
    return int(min(70, base + min(extra, 15)))


# ------------------------------------------------------------------ R01 / R02
def _counterparty_first_seen(bundle: FeatureBundle, acct: str) -> Dict[str, datetime]:
    first: Dict[str, datetime] = {}
    for lst in (bundle.out_txns.get(acct, []), bundle.in_txns.get(acct, [])):
        for t in lst:
            cp = t.cp_acct
            if cp and (cp not in first or t.ts < first[cp]):
                first[cp] = t.ts
    return first


def r01_fan_out(bundle: FeatureBundle, p: Params) -> List[Evidence]:
    out: List[Evidence] = []
    for acct, lst in bundle.out_txns.items():
        cand = [t for t in lst if t.is_transfer and not t.is_cash and t.cp_acct]
        if len(cand) < p.min_counterparties:
            continue
        first_seen = _counterparty_first_seen(bundle, acct)
        best: Optional[Evidence] = None
        for i, j in slide_windows(cand, p.window_hours):
            total, cnt, cps = window_stats(cand, i, j)
            if len(cps) < p.min_counterparties or total < p.amount_threshold:
                continue
            start = cand[i].ts
            new_cps = [c for c in cps if first_seen.get(c, start) >= start]
            new_ratio = len(new_cps) / len(cps)
            score = rule_score(p.rule_base_score, total, p.amount_threshold, len(cps), p.min_counterparties)
            if new_ratio >= 0.8:
                score += 5
            score = min(80, score)
            facts = [
                f"{p.window_hours} 小时内向 {len(cps)} 个不同对手转出 {cnt} 笔、合计 {_fmt_money(total)}",
                f"其中新出现对手 {len(new_cps)} 个（占比 {new_ratio:.0%}），呈一次性分散转出特征",
            ]
            ev = Evidence(
                rule_id="R01", rule_name="分散转出", pattern=PATTERN_NAMES["R01"], account=acct,
                score=score, facts=facts,
                txn_ids=[t.txn_id for t in cand[i:j + 1]][:50],
                txns=cand[i:j + 1][:8],
                metrics={"window_hours": p.window_hours, "distinct_cp": len(cps),
                         "count": cnt, "amount": round(total, 2), "new_ratio": round(new_ratio, 4)},
                start_ts=start, end_ts=cand[j].ts,
            )
            if best is None or total > best.metrics["amount"]:
                best = ev
        if best is not None:
            out.append(best)
    return out


def r02_fan_in(bundle: FeatureBundle, p: Params) -> List[Evidence]:
    out: List[Evidence] = []
    for acct, lst in bundle.in_txns.items():
        cand = [t for t in lst if not t.is_cash and t.cp_acct]
        if len(cand) < p.min_counterparties:
            continue
        best: Optional[Evidence] = None
        for i, j in slide_windows(cand, p.window_hours):
            total, cnt, cps = window_stats(cand, i, j)
            if len(cps) < p.min_counterparties or total < p.amount_threshold:
                continue
            score = rule_score(p.rule_base_score, total, p.amount_threshold, len(cps), p.min_counterparties)
            facts = [
                f"{p.window_hours} 小时内由 {len(cps)} 个不同对手转入 {cnt} 笔、合计 {_fmt_money(total)}",
                "资金来源分散而集中，需关注是否为多账户归集",
            ]
            ev = Evidence(
                rule_id="R02", rule_name="集中转入", pattern=PATTERN_NAMES["R02"], account=acct,
                score=score, facts=facts,
                txn_ids=[t.txn_id for t in cand[i:j + 1]][:50],
                txns=cand[i:j + 1][:8],
                metrics={"window_hours": p.window_hours, "distinct_cp": len(cps),
                         "count": cnt, "amount": round(total, 2)},
                start_ts=cand[i].ts, end_ts=cand[j].ts,
            )
            if best is None or total > best.metrics["amount"]:
                best = ev
        if best is not None:
            out.append(best)
    return out


# ------------------------------------------------------------------ R03 阈值规避
def r03_threshold_evasion(bundle: FeatureBundle, p: Params) -> List[Evidence]:
    out: List[Evidence] = []
    for acct, lst in bundle.feats.items():
        groups = {
            "现金": ([t for t in bundle.out_txns.get(acct, []) + bundle.in_txns.get(acct, []) if t.is_cash],
                    p.cash_threshold),
            "划转": ([t for t in bundle.out_txns.get(acct, []) if t.is_transfer and not t.is_cash],
                    p.transfer_threshold),
        }
        for label, (items, theta) in groups.items():
            if not items or theta <= 0:
                continue
            items = sorted(items, key=lambda t: t.ts)
            near = [t for t in items if theta * 0.9 <= t.amount < theta]
            if len(near) < 3:
                continue
            best = None
            for i, j in slide_windows(near, p.evade_window_days * 24):
                sub = near[i:j + 1]
                if len(sub) < 3:
                    continue
                total = sum(t.amount for t in sub)
                if total < theta:
                    continue
                score = p.rule_base_score + (5 if len(sub) >= 6 else 0)
                lo = min(t.amount for t in sub)
                hi = max(t.amount for t in sub)
                facts = [
                    f"{p.evade_window_days} 天内 {len(sub)} 笔{label}交易单笔金额均落在 {_fmt_money(lo)}–{_fmt_money(hi)} 区间，"
                    f"均低于大额报告阈值 {_fmt_money(theta)}",
                    f"该组交易合计 {_fmt_money(total)}，已超过阈值 {total / theta:.2f} 倍，呈结构性拆分特征",
                ]
                ev = Evidence(
                    rule_id="R03", rule_name="阈值规避", pattern=PATTERN_NAMES["R03"], account=acct,
                    score=score, facts=facts, txn_ids=[t.txn_id for t in sub][:50], txns=sub[:8],
                    metrics={"count": len(sub), "amount": round(total, 2), "threshold": theta,
                             "min_amount": round(lo, 2), "max_amount": round(hi, 2)},
                    start_ts=sub[0].ts, end_ts=sub[-1].ts,
                )
                if best is None or total > best.metrics["amount"]:
                    best = ev
            if best is not None:
                out.append(best)
    return out


# ------------------------------------------------------------------ R04 睡眠户激活
# 判定政策（W-07）：每个账户只报「首个」满足全部条件的激活点，且基线只用该激活点之前
# 的历史流水构建。不得使用全期特征（f.amt_in / f.amt_out / f.active_days 覆盖激活后
# 流水，会把激活后的未来交易算进基线，构成前视污染）。追加未来流水后，已报出的激活
# 事件证据必须保持不变（见 tests/test_rule_regression.py）。
def r04_dormant(bundle: FeatureBundle, p: Params) -> List[Evidence]:
    out: List[Evidence] = []
    for acct, lst in bundle.accounts.items():
        if len(lst) < 3:
            continue
        for k in range(1, len(lst)):
            gap = lst[k].ts - lst[k - 1].ts
            if gap.days < p.dormant_days:
                continue
            react = lst[k].ts
            # 基线只取 lst[:k]（激活前历史）：日均 = 历史流水合计 / 历史活跃天数
            hist = lst[:k]
            hist_active_days = len({t.ts.date() for t in hist})
            baseline_daily = sum(t.amount for t in hist) / max(1, hist_active_days)
            day_end = react + timedelta(hours=24)
            same_day = [t for t in lst[k:] if t.ts <= day_end]
            amt = sum(t.amount for t in same_day)
            if amt < max(p.spike_multiple * baseline_daily, 100000.0) or len(same_day) < 2:
                continue
            outflows = [t for t in same_day if t.direction == "out"]
            out_amt = sum(t.amount for t in outflows)
            score = p.rule_base_score + (5 if out_amt >= amt * 0.5 else 0)
            facts = [
                f"账户自 {_fmt_ts(lst[k - 1].ts)} 起静默 {gap.days} 天，于 {_fmt_ts(react)} 突然恢复交易",
                f"激活当日 24 小时内 {len(same_day)} 笔、合计 {_fmt_money(amt)}，"
                f"为历史日均（{_fmt_money(baseline_daily)}）的 {amt / max(1.0, baseline_daily):.1f} 倍",
            ]
            if out_amt:
                facts.append(f"其中当日转出 {_fmt_money(out_amt)}，呈快进快出特征")
            out.append(Evidence(
                rule_id="R04", rule_name="睡眠户激活", pattern=PATTERN_NAMES["R04"], account=acct,
                score=min(80, score), facts=facts,
                txn_ids=[t.txn_id for t in same_day][:50], txns=same_day[:8],
                metrics={"dormant_days": gap.days, "reactivate_amount": round(amt, 2),
                         "baseline_daily": round(baseline_daily, 2),
                         "multiple": round(amt / max(1.0, baseline_daily), 2)},
                start_ts=lst[k - 1].ts, end_ts=day_end,
            ))
            break  # 口径：每账户只保留首个激活点（见函数上方说明），不取「倍数最大」的一次
    return out


# ------------------------------------------------------------------ R05 快进快出
# 归因口径（W-08）：账户聚合 + 同窗口资金聚合。分子、分母必须覆盖同一个时间窗口：
# 分母是窗口内全部非现金转入，分子是窗口内全部转出，不能只取锚点单笔转入，否则会把
# 其他同期流入错误地排除，产生超过 100% 的比例和大量误报。每账户只保留转出金额最大的
# 一个证据；跨账户/跨笔金额汇总仍由台账层按 txn_id 去重。
# 期初余额可能使窗口转出大于窗口转入。ratio 表示窗口流入的快速流出程度，因此在 100%
# 封顶；raw_ratio 保留未封顶值，out_amount/in_amount 保留原始金额供人工复核。
def r05_fast_in_out(bundle: FeatureBundle, p: Params) -> List[Evidence]:
    out: List[Evidence] = []
    delta = timedelta(hours=p.fast_out_hours)
    for acct, ins in bundle.in_txns.items():
        outs = bundle.out_txns.get(acct, [])
        if not outs:
            continue
        anchors = sorted(
            [t for t in ins if t.amount >= 50000 and not t.is_cash],
            key=lambda t: t.ts,
        )
        if not anchors:
            continue
        # 同一笔转出只归因一次：归给最早覆盖它的大额转入窗口。否则后一笔转入
        # 单独开窗时，会把已被前窗口覆盖的转出重复计入，用更小的分母抬高比例。
        owner: Dict[str, str] = {}
        for tout in outs:
            for tin in anchors:
                if tin.ts <= tout.ts <= tin.ts + delta:
                    owner[tout.txn_id] = tin.txn_id
                    break
        if not owner:
            continue
        best: Optional[Evidence] = None
        for tin in anchors:
            window_end = tin.ts + delta
            window_in = [t for t in ins
                         if tin.ts <= t.ts <= window_end and not t.is_cash]
            window_out = [t for t in outs if owner.get(t.txn_id) == tin.txn_id]
            if not window_out:
                continue
            in_amt = sum(t.amount for t in window_in)
            out_amt = sum(t.amount for t in window_out)
            if in_amt <= 0:
                continue
            raw_ratio = out_amt / in_amt
            ratio = min(1.0, raw_ratio)
            if ratio < p.fast_out_ratio or out_amt < 50000:
                continue
            score = p.rule_base_score + (5 if in_amt >= p.amount_threshold else 0)
            facts = [
                f"{_fmt_ts(tin.ts)} 起 {p.fast_out_hours} 小时内非现金转入 "
                f"{len(window_in)} 笔合计 {_fmt_money(in_amt)}",
                f"同一窗口转出 {len(window_out)} 笔合计 {_fmt_money(out_amt)}"
                f"（窗口转出/窗口累计转入 = {ratio:.0%}"
                + (f"，未封顶比例 {raw_ratio:.0%}" if raw_ratio > 1.0 else "")
                + f"），窗口净留存 {_fmt_money(max(0.0, in_amt - out_amt))}",
            ]
            evidence_txns = sorted(window_in + window_out, key=lambda t: t.ts)
            ev = Evidence(
                rule_id="R05", rule_name="快进快出", pattern=PATTERN_NAMES["R05"], account=acct,
                score=min(80, score), facts=facts,
                txn_ids=[t.txn_id for t in evidence_txns][:50],
                txns=evidence_txns[:8],
                metrics={"in_amount": round(in_amt, 2), "out_amount": round(out_amt, 2),
                         "ratio": round(ratio, 4), "raw_ratio": round(raw_ratio, 4),
                         "retention": round(max(0.0, 1 - ratio), 4),
                         "in_count": len(window_in), "out_count": len(window_out),
                         "hours": p.fast_out_hours},
                start_ts=tin.ts, end_ts=evidence_txns[-1].ts,
            )
            if best is None or out_amt > best.metrics["out_amount"]:
                best = ev
        if best is not None:
            out.append(best)
    return out


# ------------------------------------------------------------------ R06 循环转账
def r06_cycle(bundle: FeatureBundle, p: Params) -> Tuple[List[Evidence], bool]:
    cycles, truncated = find_cycles(
        bundle, max_len=p.cycle_max_len, min_amount=max(p.min_amount_for_graph, 10000.0),
        max_span_days=max(3, int(p.window_hours * 4 / 24)),
    )
    evs: List[Evidence] = []
    best_by_acct: Dict[str, Evidence] = {}
    for cyc in cycles:
        amts = [t.amount for t in cyc.txns]
        score = min(80, p.rule_base_score + _amount_tier(max(amts), 100000))
        path_desc = " → ".join(cyc.path + [cyc.path[0]])
        facts = [
            f"资金链路成环：{path_desc}（环长 {cyc.length}）",
            f"环上 {len(amts)} 笔交易金额为 " + "、".join(_fmt_money(a) for a in amts[:6])
            + f"，单程耗时 {_fmt_ts(cyc.txns[0].ts)} 至 {_fmt_ts(cyc.txns[-1].ts)}",
        ]
        ev = Evidence(
            rule_id="R06", rule_name="循环转账", pattern=PATTERN_NAMES["R06"],
            account=cyc.path[0], score=score, facts=facts,
            txn_ids=[t.txn_id for t in cyc.txns], txns=cyc.txns[:8], path=cyc.path + [cyc.path[0]],
            metrics={"cycle_length": cyc.length, "max_amount": round(max(amts), 2),
                     "total_amount": round(sum(amts), 2)},
            start_ts=cyc.txns[0].ts, end_ts=cyc.txns[-1].ts,
        )
        for node in cyc.path:
            cur = best_by_acct.get(node)
            if cur is None or ev.metrics["max_amount"] > cur.metrics["max_amount"]:
                copy = Evidence(**{**ev.__dict__, "account": node})
                best_by_acct[node] = copy
    evs.extend(best_by_acct.values())
    return evs, truncated


# ------------------------------------------------------------------ R07 多层接力
def r07_stack(bundle: FeatureBundle, p: Params) -> Tuple[List[Evidence], bool]:
    chains, truncated = find_chains(
        bundle, window_hours=max(p.window_hours, 6), max_len=p.chain_max_len,
        min_amount=max(p.min_amount_for_graph, 10000.0),
    )
    evs: List[Evidence] = []
    best_by_acct: Dict[str, Evidence] = {}
    for ch in chains:
        score = min(80, p.rule_base_score + _amount_tier(ch.start_amount, 100000))
        path_desc = " → ".join(ch.path)
        facts = [
            f"资金经 {len(ch.path)} 个账户层层转移：{path_desc}",
            f"起点金额 {_fmt_money(ch.start_amount)}，末层保留率 {ch.retention:.0%}，"
            f"相邻转出间隔均不超过 {max(p.window_hours, 6)} 小时",
        ]
        ev = Evidence(
            rule_id="R07", rule_name="多层接力", pattern=PATTERN_NAMES["R07"], account=ch.path[0],
            score=score, facts=facts, txn_ids=[t.txn_id for t in ch.txns], txns=ch.txns[:8],
            path=ch.path,
            metrics={"layers": len(ch.path) - 1, "start_amount": round(ch.start_amount, 2),
                     "retention": round(ch.retention, 4)},
            start_ts=ch.txns[0].ts, end_ts=ch.txns[-1].ts,
        )
        for node in ch.path:
            cur = best_by_acct.get(node)
            if cur is None or ev.metrics["start_amount"] > cur.metrics["start_amount"]:
                best_by_acct[node] = Evidence(**{**ev.__dict__, "account": node})
    evs.extend(best_by_acct.values())
    return evs, truncated


# ------------------------------------------------------------------ R08 集散组合
def r08_scatter_gather(r01: List[Evidence], r02: List[Evidence], p: Params) -> List[Evidence]:
    out: List[Evidence] = []
    by_acc_out = {e.account: e for e in r01}
    for e_in in r02:
        e_out = by_acc_out.get(e_in.account)
        if not e_out:
            continue
        if e_out.start_ts is None or e_in.end_ts is None:
            continue
        if e_out.start_ts < e_in.start_ts:
            continue  # 顺序敏感：先集中转入，后分散转出
        if e_out.start_ts - e_in.end_ts > timedelta(hours=max(48, p.window_hours * 2)):
            continue
        facts = [
            f"先由 {int(e_in.metrics['distinct_cp'])} 个账户在 {int(e_in.metrics['window_hours'])} 小时内"
            f"归集 {_fmt_money(e_in.metrics['amount'])}，随后在 {_fmt_ts(e_out.start_ts)} 起向"
            f" {int(e_out.metrics['distinct_cp'])} 个对手分散转出 {_fmt_money(e_out.metrics['amount'])}",
            "集散组合（Scatter-Gather）是典型的资金拆分/归集掩饰手法，两条规则同时命中显著提高可疑度",
        ]
        out.append(Evidence(
            rule_id="R08", rule_name="集散组合", pattern=PATTERN_NAMES["R08"], account=e_in.account,
            score=70, facts=facts,
            txn_ids=list(dict.fromkeys(e_in.txn_ids + e_out.txn_ids))[:60],
            txns=(e_in.txns + e_out.txns)[:8],
            path=["", ],
            metrics={"in_amount": e_in.metrics["amount"], "out_amount": e_out.metrics["amount"],
                     "in_cp": e_in.metrics["distinct_cp"], "out_cp": e_out.metrics["distinct_cp"]},
            start_ts=e_in.start_ts, end_ts=e_out.end_ts,
        ))
    return out


# ------------------------------------------------------------------ R09 群组对倒
def r09_bipartite(bundle: FeatureBundle, p: Params) -> Tuple[List[Evidence], bool]:
    groups = find_groups(bundle, min_amount=max(p.min_amount_for_graph, 10000.0), min_rounds=2)
    truncated = len(groups) > 60
    evs: List[Evidence] = []
    for g in groups[:60]:
        score = min(80, p.rule_base_score + _amount_tier(g.total_amount, 100000))
        facts = [
            f"两组账户之间 {g.rounds} 轮双向对倒、跨组交易 {g.pair_count} 对："
            f"A 组 {len(g.side_a)} 个账户、B 组 {len(g.side_b)} 个账户",
            f"累计金额 {_fmt_money(g.total_amount)}，双向金额基本对称，呈固定群组对倒特征",
        ]
        for acct in (g.side_a + g.side_b):
            evs.append(Evidence(
                rule_id="R09", rule_name="固定群组对倒", pattern=PATTERN_NAMES["R09"], account=acct,
                score=score, facts=facts,
                txn_ids=[t.txn_id for t in g.sample_txns],
                txns=list(g.sample_txns)[:8],
                path=["|".join(g.side_a), "|".join(g.side_b)],
                metrics={"side_a": len(g.side_a), "side_b": len(g.side_b),
                         "pair_count": g.pair_count, "rounds": g.rounds,
                         "total_amount": g.total_amount},
                start_ts=min((t.ts for t in g.sample_txns), default=None),
                end_ts=max((t.ts for t in g.sample_txns), default=None),
            ))
    return evs, truncated


# ------------------------------------------------------------------ R10 现金通道
def r10_cash(bundle: FeatureBundle, p: Params) -> List[Evidence]:
    out: List[Evidence] = []
    theta = p.cash_threshold
    for acct in bundle.feats:
        f = bundle.feats[acct]
        if f.n_cash < 4:
            continue
        all_cash = sorted(
            [t for t in bundle.out_txns.get(acct, []) + bundle.in_txns.get(acct, []) if t.is_cash],
            key=lambda t: t.ts,
        )
        if len(all_cash) < 4:
            continue
        best: Optional[Evidence] = None
        for i, j in slide_windows(all_cash, 7 * 24):
            sub = all_cash[i:j + 1]
            dep = [t for t in sub if t.direction == "in"]
            wd = [t for t in sub if t.direction == "out"]
            dep_amt, wd_amt = sum(t.amount for t in dep), sum(t.amount for t in wd)
            near = [t for t in dep if theta * 0.9 <= t.amount < theta]
            if not (len(near) >= 3 and dep_amt >= theta * 3) and not (dep_amt >= 300000 and len(dep) >= 5):
                continue
            total = dep_amt + wd_amt
            if total < 200000:
                continue
            score = p.rule_base_score + (5 if len(near) >= 5 else 0)
            facts = [
                f"7 天内现金存入 {len(dep)} 笔合计 {_fmt_money(dep_amt)}、现金支取 {len(wd)} 笔合计 {_fmt_money(wd_amt)}",
                f"其中 {len(near)} 笔存入金额贴着 {_fmt_money(theta)} 阈值下方（约占该账户全部交易金额 {f.cash_ratio:.0%}）",
            ]
            ev = Evidence(
                rule_id="R10", rule_name="现金通道异常", pattern=PATTERN_NAMES["R10"], account=acct,
                score=min(80, score), facts=facts, txn_ids=[t.txn_id for t in sub][:50], txns=sub[:8],
                metrics={"deposit_amount": round(dep_amt, 2), "withdraw_amount": round(wd_amt, 2),
                         "near_threshold": len(near), "cash_ratio": round(f.cash_ratio, 4)},
                start_ts=sub[0].ts, end_ts=sub[-1].ts,
            )
            if best is None or dep_amt + wd_amt > best.metrics["deposit_amount"] + best.metrics["withdraw_amount"]:
                best = ev
        if best is not None:
            out.append(best)
    return out


# ------------------------------------------------------------------ R11 跨行跨币种
def r11_cross_bank_fx(bundle: FeatureBundle, p: Params) -> List[Evidence]:
    out: List[Evidence] = []
    for acct, lst in bundle.accounts.items():
        if len(lst) < 3:
            continue
        banks = {t.bank_cp for t in lst if t.bank_cp and t.bank_cp != "未知"}
        ccys = {t.ccy for t in lst}
        if len(banks) < 3 and len(ccys) < 2:
            continue
        ordered = sorted(lst, key=lambda t: t.ts)
        best: Optional[Evidence] = None
        for i, j in slide_windows(ordered, 7 * 24):
            sub = ordered[i:j + 1]
            w_banks = {t.bank_cp for t in sub if t.bank_cp and t.bank_cp != "未知"}
            w_ccys = {t.ccy for t in sub}
            if len(w_banks) < 3 or len(w_ccys) < 2:
                continue
            amt_in = sum(t.amount for t in sub if t.direction == "in")
            amt_out = sum(t.amount for t in sub if t.direction == "out")
            if amt_in < 100000:
                continue
            preserve = abs(amt_in - amt_out) / amt_in
            if preserve > 0.15:
                continue
            facts = [
                f"7 天内在 {len(w_banks)} 家银行（{'、'.join(sorted(w_banks))}）发生交易，"
                f"涉及币种 {'、'.join(sorted(w_ccys))}",
                f"期间转入 {_fmt_money(amt_in)}、转出 {_fmt_money(amt_out)}，资金基本保值"
                f"（差额 {preserve:.1%}），仅凭流水无法验证贸易/消费背景，需结合 KYC/合同/申报记录核实",
            ]
            ev = Evidence(
                rule_id="R11", rule_name="跨行跨币种异常", pattern=PATTERN_NAMES["R11"], account=acct,
                score=p.rule_base_score + (5 if len(w_ccys) >= 3 else 0), facts=facts,
                txn_ids=[t.txn_id for t in sub][:50], txns=sub[:8],
                metrics={"banks": len(w_banks), "ccys": len(w_ccys),
                         "amount_in": round(amt_in, 2), "amount_out": round(amt_out, 2),
                         "preserve": round(preserve, 4)},
                start_ts=sub[0].ts, end_ts=sub[-1].ts,
            )
            if best is None or amt_in > best.metrics["amount_in"]:
                best = ev
        if best is not None:
            out.append(best)
    return out


# ------------------------------------------------------------------ R12 行为基线
# 口径披露（W-19）：7 天分块以账户首笔交易为锚（连续 7 天块，非自然周），零交易块在序列
# 中保留占位，但在计算历史均值/标准差时被排除（hist 只取金额 >0 的块）。这是方法选择而非
# 缺陷：睡眠期若计入 0，历史方差会被抬到无穷、+3σ 恒不可达。统计窗口不因此改变；零周
# 纳入/排除的对照见 tests/test_rule_regression.py（两类均值同时写出）。
def r12_baseline(bundle: FeatureBundle, p: Params) -> List[Evidence]:
    out: List[Evidence] = []
    block_days = 7
    for acct, f in bundle.feats.items():
        if f.first_ts is None or f.last_ts is None:
            continue
        if (f.last_ts - f.first_ts).days < 30 or f.n_txns < 10:
            continue
        # 按 7 天分块，块金额/块笔数序列
        blocks_amt: List[Tuple[datetime, float, int]] = []
        start = f.first_ts
        txn_by_block: Dict[int, List[Txn]] = defaultdict(list)
        lst = bundle.out_txns.get(acct, []) + bundle.in_txns.get(acct, [])
        for t in lst:
            idx = int((t.ts - start).days // block_days)
            txn_by_block[idx].append(t)
        if not txn_by_block:
            continue
        for idx in range(0, max(txn_by_block) + 1):
            ts0 = start + timedelta(days=idx * block_days)
            blocks_amt.append((ts0, sum(t.amount for t in txn_by_block.get(idx, [])),
                               len(txn_by_block.get(idx, []))))
        if len(blocks_amt) < 5:
            continue
        best: Optional[Evidence] = None
        for k in range(4, len(blocks_amt)):
            hist = [b[1] for b in blocks_amt[:k] if b[1] > 0]
            if len(hist) < 3:
                continue
            mu = mean(hist)
            sd = pstdev(hist) if len(hist) > 1 else 0.0
            cur_amt, cur_cnt = blocks_amt[k][1], blocks_amt[k][2]
            if cur_amt <= 0:
                continue
            z = (cur_amt - mu) / sd if sd > 1e-9 else (999.0 if cur_amt > mu * p.spike_multiple else 0.0)
            if not (z >= 3.0 and cur_amt >= max(p.spike_multiple * mu, 100000.0)):
                continue
            ts0 = blocks_amt[k][0]
            facts = [
                f"{ts0:%Y-%m-%d} 起 7 天内交易额 {_fmt_money(cur_amt)}（{cur_cnt} 笔），"
                f"较该账户历史 7 天均值 {_fmt_money(mu)} 偏离 {z:.1f} 个标准差",
                f"偏离幅度同时满足均值 +3σ 与 {p.spike_multiple:g} 倍均值双阈值，属历史基线偏离，"
                f"是否正常增长需结合业务背景核实（流水本身不能判定）",
            ]
            ev = Evidence(
                rule_id="R12", rule_name="行为基线偏离", pattern=PATTERN_NAMES["R12"], account=acct,
                score=p.rule_base_score + (5 if z >= 5 else 0), facts=facts,
                txn_ids=[t.txn_id for t in txn_by_block.get(k, [])][:50],
                txns=sorted(txn_by_block.get(k, []), key=lambda t: t.ts)[:8],
                metrics={"block_amount": round(cur_amt, 2), "hist_mean": round(mu, 2),
                         "hist_std": round(sd, 2), "z": round(z, 2), "count": cur_cnt},
                start_ts=ts0, end_ts=ts0 + timedelta(days=block_days),
            )
            if best is None or cur_amt > best.metrics["block_amount"]:
                best = ev
        if best is not None:
            out.append(best)
    return out


# ------------------------------------------------------------------ R13
# R13 门帽（判据来自 experiments/recall/zh_zero_gap.py 的差距分布空档，敏感度见
# experiments/recall/zh_r13_ablation.py；提为模块常量供消融脚本做负向探针）：
R13_MIN_MEMBERS = 3        # 成员数下限：低于 3 户不构成"集群"
R13_MAX_MEMBERS = 12       # 成员数上限：巨型经营分量（395 户/17 户）天然排除
R13_AVG_TXN_CAP = 20.0     # 户均笔数上限：正常小商户群户均 45+ 笔，此帽排除
R13_FLOW_FLOOR = 400000.0  # 簇内互转金额下限：团伙聚合规模达标线


def r13_cluster(bundle: FeatureBundle, p: Params) -> List[Evidence]:
    """R13 集群接力过账：转账连通分量里的微型户接力团伙（对手侧补盲）。

    单户盲区（experiments/recall/zh_zero_gap.py 实测）：召回攻坚对象全期仅
    2–4 个对手、2–9 笔，24h 窗口峰值对手数≈1，R01–R12 的单户规模门槛全部够不到；
    但它们互为对手连成小型连通分量，分量级聚合规模才达标。判据取自差距分布
    的实测空档：
      - 分量成员数 3–12（巨型经营分量（户均 45+ 笔）天然排除）；
      - 户均交易笔数 ≤ 20（低活跃微型户集群）；
      - 成员互转内部流量 ≥ 40 万元（团伙聚合规模达标）。
    命中后逐户出证据：团伙接力形态本身即是可疑信号，是否为正常商户群/
    亲属互助需结合 KYC 人工核实。
    """
    members_by_comp: Dict[str, Set[str]] = {}
    # 对手侧补盲按「全量账户-账户边」重建分量：建图门槛（min_graph_amount）
    # 会剪掉小额互转边，把微型户团伙剪散（实测 AC000022/AC000448 因边被剪而漏检）；
    # 团伙接力形态看的是对手关系本身，与单笔金额无关，故不复用剪枝后的 components。
    parent: Dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    for acct, txns in bundle.accounts.items():
        find(acct)
        for t in txns:
            if t.cp_acct and t.cp_acct in bundle.feats:
                union(acct, t.cp_acct)
    for acct in list(parent):
        members_by_comp.setdefault(find(acct), set()).add(acct)

    out: List[Evidence] = []
    for _cid, members in members_by_comp.items():
        n = len(members)
        if n < R13_MIN_MEMBERS or n > R13_MAX_MEMBERS:
            continue
        txns = [t for m in members for t in bundle.accounts.get(m, [])]
        n_txn_avg = len(txns) / n
        if n_txn_avg > R13_AVG_TXN_CAP:
            continue
        internal = [t for t in txns if t.cp_acct in members]
        internal_amt = sum(t.amount for t in internal)
        if internal_amt < R13_FLOW_FLOOR:
            continue
        for acct in sorted(members):
            my_txns = bundle.accounts.get(acct, [])
            my_internal = [t for t in my_txns if t.cp_acct in members]
            facts = [
                f"所在转账连通簇共 {n} 户，成员间互转 {len(internal)} 笔、合计 "
                f"{_fmt_money(internal_amt)}，户均仅 {n_txn_avg:.1f} 笔，呈低活跃微型户接力过账形态",
                f"本户簇内互转 {len(my_internal)} 笔、合计 "
                f"{_fmt_money(sum(t.amount for t in my_internal))}；单户规模小但团伙聚合规模显著，"
                f"是否为正常商户群/亲属互助需结合 KYC 人工核实",
            ]
            score = rule_score(p.rule_base_score, internal_amt, R13_FLOW_FLOOR, n, R13_MIN_MEMBERS)
            out.append(Evidence(
                rule_id="R13", rule_name="集群接力过账", pattern=PATTERN_NAMES["R13"], account=acct,
                score=score, facts=facts,
                txn_ids=[t.txn_id for t in my_txns][:50],
                txns=sorted(my_txns, key=lambda t: t.ts)[:8],
                metrics={"cluster_size": n, "n_txn_avg": round(n_txn_avg, 2),
                         "internal_amount": round(internal_amt, 2),
                         "internal_count": len(internal), "amount": round(internal_amt, 2)},
                start_ts=min((t.ts for t in internal), default=None),
                end_ts=max((t.ts for t in internal), default=None),
            ))
    return out


# ------------------------------------------------------------------ 编排
def run_rules(ds: DataSet, bundle: FeatureBundle, p: Params) -> RuleRun:
    run = RuleRun()
    r01 = r01_fan_out(bundle, p)
    r02 = r02_fan_in(bundle, p)
    run.evidences.extend(r01)
    run.evidences.extend(r02)
    run.evidences.extend(r03_threshold_evasion(bundle, p))
    run.evidences.extend(r04_dormant(bundle, p))
    run.evidences.extend(r05_fast_in_out(bundle, p))
    cyc, cyc_trunc = r06_cycle(bundle, p)
    run.evidences.extend(cyc)
    if cyc_trunc:
        run.notes.append("循环转账搜索达到扩张预算，结果可能不完整")
    chains, ch_trunc = r07_stack(bundle, p)
    run.evidences.extend(chains)
    if ch_trunc:
        run.notes.append("多层接力搜索达到扩张预算，结果可能不完整")
    r08 = r08_scatter_gather(r01, r02, p)
    run.evidences.extend(r08)
    groups, g_trunc = r09_bipartite(bundle, p)
    run.evidences.extend(groups)
    if g_trunc:
        run.notes.append("群组对倒命中过多，仅展示前 60 组")
    run.evidences.extend(r10_cash(bundle, p))
    run.evidences.extend(r11_cross_bank_fx(bundle, p))
    run.evidences.extend(r12_baseline(bundle, p))
    run.evidences.extend(r13_cluster(bundle, p))

    # 同账户同规则去重，保留分数最高者
    dedup: Dict[Tuple[str, str], Evidence] = {}
    for e in run.evidences:
        key = (e.account, e.rule_id)
        cur = dedup.get(key)
        if cur is None or (e.score, e.metrics.get("amount", 0)) > (cur.score, cur.metrics.get("amount", 0)):
            dedup[key] = e
    run.evidences = list(dedup.values())
    for e in run.evidences:
        run.hit_counts[e.rule_id] += 1
    return run
