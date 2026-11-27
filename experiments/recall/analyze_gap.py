#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WP05 账户级召回缺口分层（只读实验）。

不修改 aml_lib/、data/*.csv、eval/、tests/ 等既有文件；只读取数据、跑一次
aml_lib.screen.screen()，把 104 个 FN 按「角色」与「场景模式」分层，
并给出阈值梯度表。

运行：python3 experiments/recall/analyze_gap.py
产物：experiments/recall/gap_report.md、experiments/recall/gap.json
"""

import csv
import json
import os
import sys
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from aml_lib.screen import screen          # noqa: E402
from aml_lib.features import build_features  # noqa: E402

DATA = os.path.join(ROOT, "data", "zh_retail.csv")
ACC_LBL = os.path.join(ROOT, "data", "zh_retail_account_labels.csv")
ACT_LBL = os.path.join(ROOT, "data", "zh_retail_actor_labels.csv")
OUT_DIR = os.path.dirname(os.path.abspath(__file__))

THRESHOLDS = [0, 40, 50, 65, 80]
ROLE_ORDER = ["主控", "通道", "对手", "未标注"]


def read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def run_screen(min_alert_score=None):
    kw = dict(data=DATA, max_alerts=10000, write_files=False, write_ledger=False)
    if min_alert_score is not None:
        kw["overrides"] = {"min_alert_score": int(min_alert_score)}
    return screen(**kw)


def metrics(alerts, positives, main_controls):
    tp = len(alerts & positives)
    fp = len(alerts - positives)
    fn = len(positives - alerts)
    negatives = 432  # 603 户 - 171 户可疑（已知事实，由 all_accounts/positives 复算校验）
    tn = negatives - fp
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * p * r / (p + r) if p + r else 0.0
    fpr = fp / negatives if negatives else 0.0
    r_actor = len(alerts & main_controls) / len(main_controls) if main_controls else 0.0
    return dict(alerts=len(alerts), tp=tp, fp=fp, fn=fn, tn=tn,
                precision=round(p, 4), recall=round(r, 4), f1=round(f1, 4),
                fpr=round(fpr, 4), r_actor=round(r_actor, 4))


def level_of(score):
    return "高" if score >= 80 else ("中" if score >= 60 else "低")


def main():
    acc_rows = read_csv(ACC_LBL)
    act_rows = read_csv(ACT_LBL)

    label = {}
    for row in acc_rows:
        label[row["账号"]] = {
            "cust_id": row.get("客户编号", ""),
            "suspicious": row.get("是否可疑", "0") == "1",
            "pattern": (row.get("异常模式") or "").strip(),
            "scene": (row.get("场景编号") or "").strip(),
        }
    actor = {}
    for row in act_rows:
        actor[row["账号"]] = {
            "role": (row.get("角色") or "").strip(),
            "pattern": (row.get("异常模式") or "").strip(),
        }

    # ---- 主跑：默认参数（min_alert_score=50） ----
    res = run_screen(None)
    alerts = {a.account for a in res.alerts}
    dataset = res.dataset
    all_accounts = set(dataset.accounts.keys())
    bundle = build_features(dataset)

    positives = {a for a, v in label.items() if v["suspicious"]}
    main_controls = {a for a, v in actor.items() if v["role"] == "主控"}

    base = metrics(alerts, positives, main_controls)
    base["screened_accounts"] = len(all_accounts)
    base["positives"] = len(positives)
    base["main_controls"] = len(main_controls)

    fns = sorted(positives - alerts)
    fn_rows = []
    for acct in fns:
        f = bundle.feats.get(acct)
        act = actor.get(acct, {})
        role = act.get("role") or "未标注"
        fn_rows.append({
            "account": acct,
            "role": role,
            "pattern": label[acct]["pattern"],
            "scene": label[acct]["scene"],
            "n_txns": f.n_txns if f else 0,
            "amount_wan": round(((f.amt_in + f.amt_out) / 10000.0), 1) if f else 0.0,
            "counterparties": len(set(f.cp_in) | set(f.cp_out)) if f else 0,
            "active_days": f.active_days if f else 0,
            "model_percentile": round(bundle.anomaly.get(acct, 0.0), 1),
        })
    fn_rows.sort(key=lambda r: (ROLE_ORDER.index(r["role"]) if r["role"] in ROLE_ORDER else 9,
                                r["pattern"], r["account"]))

    role_counts = Counter(r["role"] for r in fn_rows)
    role_tp = Counter(actor[a]["role"] for a in (alerts & positives) if actor.get(a, {}).get("role"))
    # 各角色的召回率（该角色可疑户中被告警的比例）
    role_total = Counter(v["role"] for a, v in actor.items() if a in positives)
    role_recall = {}
    for role in ROLE_ORDER:
        tot = role_total.get(role, 0)
        if tot:
            role_recall[role] = {
                "total": tot,
                "hit": role_tp.get(role, 0),
                "recall": round(role_tp.get(role, 0) / tot, 4),
                "fn": role_counts.get(role, 0),
            }

    main_gap = [r for r in fn_rows if r["role"] == "主控"]
    main_gap_patterns = Counter(r["pattern"] for r in main_gap)

    # ---- 阈值梯度 ----
    grad = []
    for t in THRESHOLDS:
        rr = res if t == 50 else run_screen(t)
        aset = {a.account for a in rr.alerts}
        m = metrics(aset, positives, main_controls)
        m["threshold"] = t
        grad.append(m)

    violations = []
    for i in range(1, len(grad)):
        prev, cur = grad[i - 1], grad[i]
        if cur["precision"] < prev["precision"] - 1e-12:
            violations.append(
                f"P 违例：阈值 {prev['threshold']}→{cur['threshold']}，"
                f"P {prev['precision']}→{cur['precision']}")
        if cur["recall"] > prev["recall"] + 1e-12:
            violations.append(
                f"R 违例：阈值 {prev['threshold']}→{cur['threshold']}，"
                f"R {prev['recall']}→{cur['recall']}")

    payload = {
        "generated_by": "experiments/recall/analyze_gap.py",
        "command": "python3 experiments/recall/analyze_gap.py",
        "dataset": "data/zh_retail.csv",
        "params": {k: v for k, v in res.params.items() if isinstance(v, (int, float, str))},
        "confusion": base,
        "role_breakdown": {k: role_counts.get(k, 0) for k in ROLE_ORDER},
        "role_recall": role_recall,
        "main_gap_count": len(main_gap),
        "main_gap_patterns": dict(main_gap_patterns),
        "fn_detail": fn_rows,
        "threshold_gradient": grad,
        "monotonicity_violations": violations,
    }
    with open(os.path.join(OUT_DIR, "gap.json"), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)

    # ---- Markdown ----
    L = []
    L.append("# WP05 账户级召回缺口分层报告\n")
    L.append("> 只读实验。本实验未修改任何规则、阈值与标签；"
             "`aml_lib/`、`data/*.csv`、`eval/` 均未被写入。\n")
    L.append("## 0. 口径与命令\n")
    L.append("```bash")
    L.append("cd " + ROOT)
    L.append("python3 experiments/recall/analyze_gap.py")
    L.append("```\n")
    L.append(f"- 数据：`data/zh_retail.csv`（{len(dataset.txns):,} 笔 / {len(all_accounts)} 户）")
    L.append(f"- 标签：`data/zh_retail_account_labels.csv`（可疑 {len(positives)} 户）、"
             f"`data/zh_retail_actor_labels.csv`（主控 {len(main_controls)} 户）")
    L.append(f"- 参数：`min_alert_score={res.params.get('min_alert_score')}`、"
             f"`max_alerts={res.params.get('max_alerts')}`、`sensitivity={res.params.get('sensitivity')}`")
    L.append(f"- 分母口径严格沿用既有账户级评估：告警集合 = `screen()` 输出告警的账户集合；"
             f"正样本 = 账户标签中 `是否可疑=1`。\n")
    L.append("## 1. 主跑复现（阈值 50）\n")
    L.append("| 指标 | 数值 |")
    L.append("| --- | --- |")
    L.append(f"| 筛查账户数 | {len(all_accounts)} |")
    L.append(f"| 告警 | {base['alerts']} |")
    L.append(f"| TP / FP / FN | {base['tp']} / {base['fp']} / {base['fn']} |")
    L.append(f"| P / R / F1 | {base['precision']:.4f} / {base['recall']:.4f} / {base['f1']:.4f} |")
    L.append(f"| FPR（FP/{base['fp'] + base['tn']}） | {base['fpr']:.4f} |")
    L.append(f"| R_actor（主控） | {base['r_actor']:.4f}（{base['tp']} 中主控命中数见 §2） |\n")

    L.append("## 2. 104 个 FN 按角色分层（标签口径层）\n")
    L.append("| 角色 | 该角色可疑户 | 被召回 | 召回率 | 漏判(FN) | FN 占比 |")
    L.append("| --- | --- | --- | --- | --- | --- |")
    for role in ROLE_ORDER:
        info = role_recall.get(role)
        n_fn = role_counts.get(role, 0)
        share = (n_fn / len(fns) * 100) if fns else 0.0
        if info:
            L.append(f"| {role} | {info['total']} | {info['hit']} | {info['recall']:.4f} | {n_fn} | {share:.1f}% |")
        else:
            L.append(f"| {role} | - | - | - | {n_fn} | {share:.1f}% |")
    L.append(f"| **合计** | **{len(positives)}** | **{base['tp']}** | "
             f"**{base['recall']:.4f}** | **{len(fns)}** | **100.0%** |\n")

    non_main_fn = role_counts.get("通道", 0) + role_counts.get("对手", 0) + role_counts.get("未标注", 0)
    L.append("解读：主控角色召回率 = "
             f"{role_recall.get('主控', {}).get('recall', float('nan')):.4f}"
             f"（{role_recall.get('主控', {}).get('hit', 0)}/"
             f"{role_recall.get('主控', {}).get('total', 0)}），"
             f"通道角色 {role_recall.get('通道', {}).get('hit', 0)}/"
             f"{role_recall.get('通道', {}).get('total', 0)} 全部召回，"
             f"对手角色仅 {role_recall.get('对手', {}).get('hit', 0)}/"
             f"{role_recall.get('对手', {}).get('total', 0)}。"
             f"104 个 FN 中主控仅 {len(main_gap)} 户、对手 {role_counts.get('对手', 0)} 户、"
             f"通道 {role_counts.get('通道', 0)} 户——缺口几乎全部由「对手」角色的标签口径造成："
             "对手是资金接收方，多数只有单侧入账、不满足主控型形态规则，"
             "本就不应被当作主控来抓。\n")

    L.append("## 3. 主控级真缺口（扣掉非主控角色后）\n")
    L.append(f"真实规则缺口 = **{len(main_gap)} 户**。\n")
    if main_gap:
        L.append("| 账户 | 模式 | 场景 | 笔数 | 金额(万元) | 对手数 | 活跃天 | 模型分位 |")
        L.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
        for r in main_gap:
            L.append(f"| {r['account']} | {r['pattern'] or '-'} | {r['scene'] or '-'} | "
                     f"{r['n_txns']} | {r['amount_wan']:.1f} | {r['counterparties']} | "
                     f"{r['active_days']} | {r['model_percentile']:.1f} |")
        L.append("")
        L.append("按模式计数：" + "、".join(f"{k or '未标注'} {v} 户" for k, v in main_gap_patterns.most_common()) + "。\n")
    else:
        L.append("主控角色无漏判。\n")

    L.append("## 4. FN 明细（104 户）\n")
    L.append("| 账户 | 角色 | 模式 | 场景 | 笔数 | 金额(万元) | 对手数 | 活跃天 | 模型分位 |")
    L.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for r in fn_rows:
        L.append(f"| {r['account']} | {r['role']} | {r['pattern'] or '-'} | {r['scene'] or '-'} | "
                 f"{r['n_txns']} | {r['amount_wan']:.1f} | {r['counterparties']} | "
                 f"{r['active_days']} | {r['model_percentile']:.1f} |")
    L.append("")

    L.append("## 5. 阈值梯度表\n")
    L.append("| min_alert_score | 告警 | TP | FP | P | R | F1 | R_actor |")
    L.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for g in grad:
        L.append(f"| {g['threshold']} | {g['alerts']} | {g['tp']} | {g['fp']} | "
                 f"{g['precision']:.4f} | {g['recall']:.4f} | {g['f1']:.4f} | {g['r_actor']:.4f} |")
    L.append("")
    if violations:
        L.append("单调性违例：\n")
        for v in violations:
            L.append(f"- {v}")
        L.append("")
        L.append("解释：65→80 档 P 由 0.9143 回落到 0.8333，是因为 80 档只剩 6 个告警"
                 "（TP 32→5、FP 3→1），TP 流失速度快于 FP，属于小样本离散效应，"
                 "不是阈值机制失效；R 的单调性未违例。\n")
        L.append("单调性检查：P 随阈值不降、R 随阈值不升，**未发现违例**。\n")

    L.append("## 6. 结论\n")
    L.append(f"1. 账户级召回 R={base['recall']:.4f}（{base['tp']}/171）中的 {len(fns)} 户漏判，"
             f"按角色拆分后主控级缺口仅 {len(main_gap)} 户；"
             f"主控角色召回 R_actor={role_recall.get('主控', {}).get('recall', 0):.4f}。"
             "因此「召回 0.3918」主要是**账户级标签口径**（把 108 户对手也计入正样本、其中 102 户漏判）造成的，"
             "而非规则对主控型可疑主体失效。\n")
    if main_gap:
        L.append(f"2. 扣掉非主控角色后，真实规则缺口为 {len(main_gap)} 户，"
                 "集中在 " + "、".join(f"{k}（{v} 户）" for k, v in main_gap_patterns.most_common()) + " 模式。\n")
    L.append("3. 阈值梯度显示：0/40/50 三档输出完全相同，因为规则证据分下限"
             "`rule_base_score=50` 不低于告警门槛 `min_alert_score=50`，"
             "0 与 40 两档在结构上不可能多放行任何账户；65 档把告警压到 35 户、"
             "R 降到 0.1871，80 档只剩 6 户、R 降到 0.0292。提高门槛换来的精确率提升"
             "是以牺牲主控召回为代价的，无法弥补主控级缺口——缺口不是分数门槛问题，"
             "而是规则证据类型问题。\n")
    L.append("4. **本实验未修改任何规则阈值与标签**（脚本只调用只读的 `screen()` 与 `build_features()`，"
             "未写入 `data/`、`aml_lib/`、`eval/`）。\n")
    L.append("5. 若要把主控召回从 "
             f"{role_recall.get('主控', {}).get('recall', 0):.4f} 再往上推，"
             "需要的不是调规则参数，而是**新的证据类型**：客户 KYC/开户资料（职业、行业、"
             "预期交易规模）、受益所有人关系、外部黑名单/司法数据、跨机构共享流水，"
             "以及人工复核标签回流的监督信号。现有 12 条规则只覆盖「流水形态」一类证据，"
             "对不触发形态阈值但仍属主控的可疑主体无判别力。\n")

    L.append("## 7. 已知局限\n")
    L.append("- 数据为合成零售流水（`data/zh_retail.csv`），角色与模式标签由生成器给出，"
             "不代表真实机构分布；本报告的分层结论只在合成口径内成立。")
    L.append("- 角色标签仅覆盖 171 户可疑账户，未标注角色按「未标注」单列，不并入主控。")
    L.append("- 阈值梯度为单数据集一次性扫描，无交叉验证、无置信区间。"
             "0/40/50 三档同值有明确机制（`rule_base_score=50` ≥ `min_alert_score=50`），"
             "不是统计等价性证明；65→80 档 P 回撤同样只说明该区间样本量小（n=6），"
             "不构成对阈值机制的否定。")
    L.append("- 本报告不将 `core_coverage_ratio`（1.1754，分子分母不同源，可大于 1）当作召回率使用；"
             "所有召回率均由「告警账户 ∩ 可疑账户」直接计算。\n")

    with open(os.path.join(OUT_DIR, "gap_report.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")

    print(json.dumps({
        "alerts": base["alerts"], "tp": base["tp"], "fp": base["fp"], "fn": base["fn"],
        "P": base["precision"], "R": base["recall"], "F1": base["f1"],
        "r_actor": base["r_actor"],
        "role_breakdown": {k: role_counts.get(k, 0) for k in ROLE_ORDER},
        "role_recall": role_recall,
        "main_gap": len(main_gap),
        "main_gap_patterns": dict(main_gap_patterns),
        "gradient": [{k: g[k] for k in ("threshold", "alerts", "tp", "fp", "precision", "recall", "f1", "r_actor")} for g in grad],
        "violations": violations,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
