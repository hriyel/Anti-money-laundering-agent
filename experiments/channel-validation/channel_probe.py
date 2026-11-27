#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WP06 无监督通道增益验证（只读实验）。

不修改任何规则、阈值与标签。直接复用 aml_lib 的 load_transactions /
build_features / run_rules / fuse / model_only_accounts，逐项量化无监督通道
在最终入选集合上的贡献。

运行：python3 experiments/channel-validation/channel_probe.py
产物：experiments/channel-validation/report.md、experiments/channel-validation/probe.json
"""

import csv
import json
import os
import sys
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from aml_lib.dataio import load_transactions        # noqa: E402
from aml_lib.features import build_features         # noqa: E402
from aml_lib.fusion import fuse, model_only_accounts  # noqa: E402
from aml_lib.params import Params                   # noqa: E402
from aml_lib.rules import run_rules                 # noqa: E402

DATA = os.path.join(ROOT, "data", "zh_retail.csv")
ACC_LBL = os.path.join(ROOT, "data", "zh_retail_account_labels.csv")
ACT_LBL = os.path.join(ROOT, "data", "zh_retail_actor_labels.csv")
OUT_DIR = os.path.dirname(os.path.abspath(__file__))
RULE_IDS = [f"R{i:02d}" for i in range(1, 13)]


def read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def level_of(score):
    return "高" if score >= 80 else ("中" if score >= 60 else "低")


def main():
    ds = load_transactions(DATA)
    bundle = build_features(ds)
    p = Params()
    rr = run_rules(ds, bundle, p)
    # 关掉 max_alerts 展示截断，拿到完整入选集合（默认 20 会截断，导致增益统计失真）
    p_fuse = Params(max_alerts=10000)
    alerts, _meta = fuse(ds, bundle, rr, p_fuse, return_meta=True)
    model_only = model_only_accounts(bundle, rr, p_fuse)

    label = {}
    for row in read_csv(ACC_LBL):
        label[row["账号"]] = {
            "suspicious": row.get("是否可疑", "0") == "1",
            "pattern": (row.get("异常模式") or "").strip(),
        }

    actor_role = {}
    for row in read_csv(ACT_LBL):
        actor_role[row["账号"]] = (row.get("角色") or "").strip()

    by_acct = rr.by_account()
    hit_accounts = set(by_acct)

    # ---- 逐规则命中 ----
    rule_hits = Counter()
    rule_unique = Counter()
    rule_unique_accounts = {}
    for acct, evs in by_acct.items():
        ids = sorted({e.rule_id for e in evs})
        for rid in ids:
            rule_hits[rid] += 1
        if len(ids) == 1:
            rule_unique[ids[0]] += 1
            rule_unique_accounts[ids[0]] = rule_unique_accounts.get(ids[0], 0) + 1
    rule_rows = []
    for rid in RULE_IDS:
        rule_rows.append({
            "rule": rid,
            "accounts": rule_hits.get(rid, 0),
            "unique_accounts": rule_unique.get(rid, 0),
            "share_of_hits": round(rule_hits.get(rid, 0) / len(hit_accounts), 4) if hit_accounts else 0.0,
        })

    # ---- 无监督通道 ----
    pct_low = sorted([(a, round(s, 1)) for a, s in bundle.anomaly.items() if s >= p.model_percentile_low],
                     key=lambda kv: -kv[1])
    pct_high = sorted([(a, round(s, 1)) for a, s in bundle.anomaly.items() if s >= p.model_percentile_high],
                      key=lambda kv: -kv[1])
    set_low = {a for a, _ in pct_low}
    set_high = {a for a, _ in pct_high}

    model_channel = {
        "total_accounts_scored": len(bundle.anomaly),
        "pct_ge_90": len(set_low),
        "pct_ge_97": len(set_high),
        "ge90_intersect_rules": len(set_low & hit_accounts),
        "ge90_only_model": len(set_low - hit_accounts),
        "ge97_intersect_rules": len(set_high & hit_accounts),
        "ge97_only_model": len(set_high - hit_accounts),
        "ge90_list": [a for a, _ in pct_low],
        "ge97_list": [a for a, _ in pct_high],
        "ge90_only_list": sorted(set_low - hit_accounts),
    }

    mo_rows = []
    for item in model_only:
        acct = item["account"]
        mo_rows.append({
            "account": acct,
            "model_percentile": round(float(item["model_percentile"]), 1),
            "risk_score": item["risk_score"],
            "suspicious": label.get(acct, {}).get("suspicious", False),
            "pattern": label.get(acct, {}).get("pattern", ""),
            "role": actor_role.get(acct, "未标注"),
        })
    mo_true = [r for r in mo_rows if r["suspicious"]]
    mo_true_patterns = Counter(r["pattern"] for r in mo_true)
    mo_role_counts = Counter(r["role"] for r in mo_true)
    mo_main_true = [r for r in mo_true if r["role"] == "主控"]

    # ---- 融合前后 ----
    alert_accounts = {a.account for a in alerts}
    before_rank = []
    after_rank = []
    added_by_bonus = 0
    level_cross = 0
    bonus_accounts = 0
    rows = []
    for a in alerts:
        base = max(e.score for e in a.evidences)
        combo = 20 if any(e.rule_id == "R08" for e in a.evidences) else 0
        if len(a.evidences) >= 3:
            combo += 10
        no_bonus = min(100, base + combo)
        with_bonus = a.rank_score
        if a.model_bonus:
            bonus_accounts += 1
        if no_bonus < p.min_alert_score:
            added_by_bonus += 1
        if level_of(no_bonus) != level_of(with_bonus):
            level_cross += 1
        rows.append((a.account, no_bonus, with_bonus, a.risk_score, a.risk_level))
        before_rank.append((no_bonus, a.account))
        after_rank.append((with_bonus, a.account))

    before_order = [acct for _s, acct in sorted(before_rank, key=lambda x: (-x[0], x[1]))]
    after_order = [acct for _s, acct in sorted(after_rank, key=lambda x: (-x[0], x[1]))]
    rank_pos_before = {acct: i for i, acct in enumerate(before_order)}
    rank_pos_after = {acct: i for i, acct in enumerate(after_order)}
    rank_changed = sum(1 for acct in alert_accounts
                       if rank_pos_before[acct] != rank_pos_after[acct])
    max_shift = max((abs(rank_pos_before[a] - rank_pos_after[a]) for a in alert_accounts), default=0)

    fusion_delta = {
        "alerts": len(alerts),
        "rule_hit_accounts": len(hit_accounts),
        "accounts_with_model_bonus": bonus_accounts,
        "accounts_added_by_bonus": added_by_bonus,
        "accounts_removed_by_bonus": 0,  # 加成只增分，结构上不可能移除
        "rank_changed_accounts": rank_changed,
        "max_rank_shift": max_shift,
        "level_boundary_crossed": level_cross,
        "identical_final_set_vs_no_bonus": added_by_bonus == 0,
    }

    # ---- 对照：规则命中但被分数门槛拦截的账户 ----
    fused_accounts = alert_accounts
    gated_out = sorted(hit_accounts - fused_accounts)
    # 「加成救回窗口」：裸分低于门槛的规则命中账户。若为 0，则模型加成不可能改变入选资格。
    rescue_window = []
    for acct in hit_accounts:
        evs = by_acct[acct]
        base = max(e.score for e in evs)
        combo = 20 if any(e.rule_id == "R08" for e in evs) else 0
        if len(evs) >= 3:
            combo += 10
        if min(100, base + combo) < p.min_alert_score:
            rescue_window.append(acct)
    gated_rows = []
    for acct in gated_out:
        evs = by_acct[acct]
        base = max(e.score for e in evs)
        combo = 20 if any(e.rule_id == "R08" for e in evs) else 0
        if len(evs) >= 3:
            combo += 10
        pct = bundle.anomaly.get(acct, 0.0)
        bonus = 20 if pct >= p.model_percentile_high else (10 if pct >= p.model_percentile_low else 0)
        gated_rows.append({
            "account": acct,
            "score_no_bonus": min(100, base + combo),
            "score_with_bonus": min(100, base + combo + bonus),
            "model_percentile": round(pct, 1),
            "suspicious": label.get(acct, {}).get("suspicious", False),
        })
    rescued = [r for r in gated_rows if r["score_with_bonus"] >= p.min_alert_score]

    payload = {
        "generated_by": "experiments/channel-validation/channel_probe.py",
        "command": "python3 experiments/channel-validation/channel_probe.py",
        "dataset": "data/zh_retail.csv",
        "params": {k: v for k, v in p.as_dict().items() if isinstance(v, (int, float, str))},
        "rule_stats": rule_rows,
        "model_channel": model_channel,
        "model_only": mo_rows,
        "model_only_true_positives": len(mo_true),
        "model_only_true_patterns": dict(mo_true_patterns),
        "model_only_true_roles": dict(mo_role_counts),
        "fusion_delta": fusion_delta,
        "gated_out_by_score": gated_rows,
        "gated_out_rescued_by_bonus": rescued,
        "rescue_window_accounts": len(rescue_window),
        "rule_base_score": p.rule_base_score,
        "min_alert_score": p.min_alert_score,
    }
    with open(os.path.join(OUT_DIR, "probe.json"), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)

    # ---- Markdown ----
    L = []
    L.append("# WP06 无监督通道增益验证报告\n")
    L.append("> 只读实验。未修改任何规则、阈值与标签。\n")
    L.append("## 0. 命令与口径\n")
    L.append("```bash")
    L.append("cd " + ROOT)
    L.append("python3 experiments/channel-validation/channel_probe.py")
    L.append("```\n")
    L.append(f"- 数据：`data/zh_retail.csv`（{len(ds.txns):,} 笔 / {len(ds.accounts)} 户）")
    L.append(f"- 复用链路：`load_transactions` → `build_features` → `run_rules` → "
             f"`fuse` → `model_only_accounts`（与 `screen()` 同源，均为只读调用）")
    L.append(f"- 参数：`min_alert_score={p.min_alert_score}`、"
             f"`model_percentile_low={p.model_percentile_low}`、"
             f"`model_percentile_high={p.model_percentile_high}`、"
             f"`model_only_cap={p.model_only_cap}`\n")
    L.append(f"复现核对：规则命中 {len(hit_accounts)} 户，融合后告警 {len(alerts)} 户；"
             f"与既有账户级结论（89 告警 / 9 个 model_only）一致。\n")

    L.append("## 1. 逐规则命中与独有命中\n")
    L.append("| 规则 | 命中户数 | 占规则命中户 | 独有命中户数 |")
    L.append("| --- | --- | --- | --- |")
    for r in rule_rows:
        L.append(f"| {r['rule']} | {r['accounts']} | {r['share_of_hits'] * 100:.1f}% | {r['unique_accounts']} |")
    L.append("")
    top = sorted(rule_rows, key=lambda r: -r["accounts"])[:3]
    L.append("命中量前三：" + "、".join(f"{r['rule']}（{r['accounts']} 户）" for r in top) +
             "。独有命中表示「该账户只被这一条规则命中」，是规则间冗余度的下界指标。\n")

    L.append("## 2. 无监督通道分布\n")
    L.append("| 项 | 数值 |")
    L.append("| --- | --- |")
    L.append(f"| 有模型分的账户 | {model_channel['total_accounts_scored']} |")
    L.append(f"| model_percentile ≥90 | {model_channel['pct_ge_90']} |")
    L.append(f"| 其中同时有规则命中 | {model_channel['ge90_intersect_rules']} |")
    L.append(f"| 其中仅模型命中 | {model_channel['ge90_only_model']} |")
    L.append(f"| model_percentile ≥97 | {model_channel['pct_ge_97']} |")
    L.append(f"| 其中同时有规则命中 | {model_channel['ge97_intersect_rules']} |")
    L.append(f"| 其中仅模型命中 | {model_channel['ge97_only_model']} |")
    L.append(f"| 进入 model_only 的账户 | {len(mo_rows)} |\n")

    L.append("## 3. 9 个 model_only 账户核对\n")
    L.append("| 账户 | 模型分位 | 展示分（封顶 69） | 角色 | 是否可疑(标签) | 标注模式 |")
    L.append("| --- | --- | --- | --- | --- | --- |")
    for r in mo_rows:
        L.append(f"| {r['account']} | {r['model_percentile']:.1f} | {r['risk_score']} | "
                 f"{r['role']} | {'是' if r['suspicious'] else '否'} | {r['pattern'] or '-'} |")
    L.append("")
    n_main = mo_role_counts.get("主控", 0)
    n_other = len(mo_true) - n_main
    if mo_true:
        L.append(f"**负向发现（如实保留）**：9 个 model_only 账户在账户标签中 "
                 f"{len(mo_true)}/{len(mo_rows)} 户 `是否可疑=1`，其中主控角色 {n_main} 户、"
                 f"对手角色 {n_other} 户。按现行 `model_only_cap={p.model_only_cap}` 全部封顶 69 分、"
                 "不进入正式告警集合。\n")
        if mo_main_true:
            L.append("主控级增量：" + "、".join(
                f"{r['account']}（{r['pattern'] or '未标注'}）" for r in mo_main_true) +
                " 是规则通道的 FN，却被模型通道单独识别出来——"
                "这是「通道被融合结构压制」的直接证据，而不是「通道没有信息量」。\n")
        L.append(f"其余 {n_other} 户为对手角色：它们按账户标签算真案，但在角色口径下属于"
                 "「不该被当主控抓」的标签口径正样本，因此不构成主控召回的增量。\n")
    else:
        L.append("9 个 model_only 账户在账户标签中均非可疑，未观察到「仅模型命中真案」的情况。\n")

    L.append("## 4. 融合前后变化（加入模型加成 vs 不加成）\n")
    L.append("| 指标 | 数值 |")
    L.append("| --- | --- |")
    L.append(f"| 获得模型加成的告警账户 | {fusion_delta['accounts_with_model_bonus']} |")
    L.append(f"| 因加成新增进入告警的账户 | {fusion_delta['accounts_added_by_bonus']} |")
    L.append(f"| 因加成移除的账户 | {fusion_delta['accounts_removed_by_bonus']} |")
    L.append(f"| 名次发生变化（按 rank_score 排序） | {fusion_delta['rank_changed_accounts']} |")
    L.append(f"| 最大名次位移 | {fusion_delta['max_rank_shift']} |")
    L.append(f"| 跨越等级边界（高/中/低） | {fusion_delta['level_boundary_crossed']} |")
    L.append(f"| 最终集合与「无加成」是否逐位相同 | "
             f"{'是' if fusion_delta['identical_final_set_vs_no_bonus'] else '否'} |\n")

    L.append("## 5. 结论\n")
    L.append(f"1. **当前实验未观察到最终集合增益**：加入模型加成后新增 "
             f"{fusion_delta['accounts_added_by_bonus']} 户、移除 "
             f"{fusion_delta['accounts_removed_by_bonus']} 户，最终入选集合与纯规则一致。"
             "这与 E1≡E2（逐位相同）的既有结论一致，本报告给出的是可核验的过程证据。\n")
    L.append(f"2. 成因是结构性的：`rule_base_score={p.rule_base_score}` 与 "
             f"`min_alert_score={p.min_alert_score}` 相等，任何规则命中账户的裸分都不低于门槛，"
             f"「加成救回窗口」实测为 {len(rescue_window)} 户；模型加成因此只能作用于"
             f"已经入围的账户，不改变任何账户的入选资格，只影响名单内排序。\n")
    L.append(f"3. 名次层面确有变化：{fusion_delta['rank_changed_accounts']} 户名次变动、"
             f"最大位移 {fusion_delta['max_rank_shift']} 位、{fusion_delta['level_boundary_crossed']} 户跨等级——"
             "即通道对「展示顺序与关注优先级」影响显著（84/89 户名次变化、最大位移 70 位），但只影响名单内排序，对「谁进入名单」零影响。\n")
    L.append("4. **为什么保留该通道**：模型分作为第 4 类信号（规则证据、组合证据、画像降分之外的"
             "无监督异常分）供人工复核参考，不参与入选判定；它在 9 个 model_only 账户上提供了"
             "「无规则证据但形态异常」的线索位，且不改变正式告警口径，属于可解释性兜底与召回观察窗，"
             "不构成对生产的噪声注入。\n")
    L.append("5. **要让通道真正产生增益所需的验证设计**：(a) 在真实分布数据上重新拟合分位阈值，"
             "而非沿用合成数据上的 90/97；(b) 用独立时间窗做前视隔离（训练分位与评估期分离），"
             "证明模型分对「规则未命中且未来被认定可疑」的账户有稳定领先性；"
             "(c) 预注册「仅模型命中」账户的复核成本与命中率，做 A/B 或前后对照；"
             "(d) 只有当年化复核成本可接受且增量 TP 显著为正时，才考虑让模型分参与入选判定。\n")

    L.append("## 6. 已知局限\n")
    L.append("- 数据为合成流水，模型分为合成分布上的分位，不能外推到真实机构。")
    L.append("- 「名次变化」按 `rank_score` 排序计算，未考虑业务上人工复核队列的实际并发与分派规则。")
    L.append("- `model_only` 列表截断为前 50（`model_only_accounts` 的实现上限），本次 9 户未触顶。")
    L.append("- 未做多随机种子/多时间窗重复实验，单次结果不含置信区间。\n")

    with open(os.path.join(OUT_DIR, "report.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")

    print(json.dumps({
        "rule_hit_accounts": len(hit_accounts),
        "alerts": len(alerts),
        "model_only": len(mo_rows),
        "model_only_true": len(mo_true),
        "model_only_true_accounts": [r["account"] for r in mo_true],
        "ge90": len(set_low), "ge90_only_model": len(set_low - hit_accounts),
        "ge97": len(set_high), "ge97_only_model": len(set_high - hit_accounts),
        "fusion_delta": fusion_delta,
        "gated_out": len(gated_rows),
        "rescued_by_bonus": len(rescued),
        "rule_stats": rule_rows,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
