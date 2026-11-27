"""单账户证据链与资金路径展开（现场演示"展开 A_10293 的资金路径"）。

对外函数：
    explain_account(data, account, overrides=None, max_rows=40) -> markdown 文本
"""
from __future__ import annotations

import csv
from collections import Counter, defaultdict
from datetime import datetime
from typing import Dict, List, Optional

from .dataio import DataSet, Txn, load_transactions
from .features import FeatureBundle, build_features
from .fusion import AccountAlert, fuse
from .params import Params
from .rules import RuleRun, run_rules


def _money(v: float) -> str:
    if abs(v) >= 10000:
        return f"{v / 10000:,.2f} 万元"
    return f"{v:,.2f} 元"


def explain_account(data: str, account: str, overrides: Optional[dict] = None,
                    p: Optional[Params] = None, max_rows: int = 40) -> str:
    p = p or Params()
    if overrides:
        p = p.with_overrides(overrides)
    ds = load_transactions(data)
    bundle = build_features(ds)
    rule_run = run_rules(ds, bundle, p)
    # fuse 会按 max_alerts 截断（缺陷 1 的改动）：解释入口需要覆盖任意账户，故放大输出条数
    p_all = p.with_overrides({"max_alerts": 100000})
    alerts = {a.account: a for a in fuse(ds, bundle, rule_run, p_all)}
    alert = alerts.get(account)
    feats = bundle.feats.get(account)
    txns = sorted(ds.accounts.get(account, []), key=lambda t: t.ts)

    lines: List[str] = []
    add = lines.append
    add(f"# 账户 {account} 资金路径与判定依据")
    add("")

    if feats is None:
        add(f"> 未在输入数据中找到账户 **{account}** 的任何交易，请核对账号是否正确。")
        return "\n".join(lines)

    cust = next((t.cust_id for t in txns), "")
    add(f"- 客户编号：{cust or '未知'}")
    add(f"- 交易笔数：{feats.n_txns} 笔（转入 {feats.n_in} / 转出 {feats.n_out}）")
    if feats.first_ts and feats.last_ts:
        add(f"- 活跃区间：{feats.first_ts:%Y-%m-%d %H:%M} — {feats.last_ts:%Y-%m-%d %H:%M}（{feats.active_days} 天）")
    add(f"- 累计流入 {_money(feats.amt_in)}，累计流出 {_money(feats.amt_out)}")
    add(f"- 现金交易占比 {feats.cash_ratio:.1%}，夜间交易占比 {feats.night_ratio:.1%}，"
        f"转出对手 {feats.distinct_cp_out} 个，转入对手 {feats.distinct_cp_in} 个")
    add("")

    if alert:
        add("## 一、风险判定")
        add("")
        add(f"| 项目 | 结果 |")
        add("|---|---|")
        add(f"| 风险分 | **{alert.risk_score}** 分 |")
        add(f"| 风险等级 | {alert.risk_level} |")
        add(f"| 命中规则 | {'、'.join(alert.rule_ids)} |")
        add(f"| 异常模式 | {'、'.join(alert.patterns)} |")
        add(f"| 组合加成 / 模型加成 | +{alert.combo_bonus} / +{alert.model_bonus}"
            f"（无监督分位 {alert.model_percentile:.1f}）|")
        add("")
        add("## 二、证据链（每条结论均可回溯到具体交易）")
        add("")
        for i, ev in enumerate(alert.evidences, 1):
            add(f"### 证据 {i}：{ev.rule_id} {ev.rule_name}（{ev.score} 分）")
            add("")
            for f in ev.facts:
                add(f"- {f}")
            if ev.path:
                add(f"- 资金路径：{' → '.join(ev.path)}")
            if ev.start_ts and ev.end_ts:
                add(f"- 时间区间：{ev.start_ts:%Y-%m-%d %H:%M} — {ev.end_ts:%Y-%m-%d %H:%M}")
            add("")
    else:
        add("## 一、风险判定")
        add("")
        add("该账户本次未达到输出阈值（可能是正常客户，或异常模式尚未被现有规则覆盖）。"
            "以下为其完整交易明细，供人工复核。")
        add("")

    # 资金往来对象
    out_cp: Counter = Counter()
    in_cp: Counter = Counter()
    out_amt: Dict[str, float] = defaultdict(float)
    in_amt: Dict[str, float] = defaultdict(float)
    for t in txns:
        if t.direction == "out" and t.cp_acct:
            out_cp[t.cp_acct] += 1
            out_amt[t.cp_acct] += t.amount
        elif t.direction == "in" and t.cp_acct:
            in_cp[t.cp_acct] += 1
            in_amt[t.cp_acct] += t.amount
    add("## 三、资金往来路径")
    add("")
    add("| 方向 | 对手账号 | 笔数 | 金额合计 |")
    add("|---|---|---|---|")
    for cp, cnt in in_cp.most_common(8):
        add(f"| 流入 ← | {cp} | {cnt} | {_money(in_amt[cp])} |")
    for cp, cnt in out_cp.most_common(8):
        add(f"| 流出 → | {cp} | {cnt} | {_money(out_amt[cp])} |")
    add("")

    add(f"## 四、交易明细（共 {len(txns)} 笔，展示前 {min(max_rows, len(txns))} 笔）")
    add("")
    add("| 交易时间 | 方向 | 金额 | 对手账号 | 渠道 | 类型 | 交易后余额 |")
    add("|---|---|---|---|---|---|---|")
    for t in txns[:max_rows]:
        bal = f"{t.balance_after:,.2f}" if t.balance_after is not None else "—"
        add(f"| {t.ts:%Y-%m-%d %H:%M:%S} | {'转出' if t.direction == 'out' else '转入'} | "
            f"{t.amount:,.2f} | {t.cp_acct} | {t.channel} | {t.txn_type} | {bal} |")
    add("")

    if alert and alert.suggestions:
        add("## 五、核查建议")
        add("")
        for s in alert.suggestions:
            add(f"1. {s}")
        add("")
    add("> 本结论由规则引擎自动生成，仅作为人工复核的线索；所有判断需结合客户身份、职业、收入与业务背景最终确认。")
    return "\n".join(lines)
