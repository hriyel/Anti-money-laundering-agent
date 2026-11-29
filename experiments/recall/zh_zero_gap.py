#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WP-8：zh_retail FN 零信号户「特征-阈值差距」分布（只读诊断实验）。

目的：动手补规则之前先出分布——95 户零信号户离 R01/R02 的阈值
（min_counterparties=5 对手 / amount_threshold=100000 / window_hours=24）差多少？
防拍脑袋定阈值：每条新规则的门槛必须落在差距分布的实测空档上。

对每个 FN 户输出：
  - 出/入向 24h 滑窗的「最大不同对手数」与「最大窗口金额」（R01/R02 同构判据）；
  - 全期对手数、笔数、总额、现金金额；
  - 互转组（KIND_FAMILY 画像）成员数/双向对数/中位数；
  - 距离阈值的差距（对手缺口 = max(0, 5 - 峰值对手数)，金额同理）。

用法：
    python3 experiments/recall/zh_zero_gap.py
    python3 experiments/recall/zh_zero_gap.py --root /tmp/wt   # A/B：指向临时工作树
产物：Markdown 表打印到 stdout + JSON（默认 experiments/recall/zh_zero_gap.json）。
只读脚本：不修改 aml_lib/、data/、eval/、tests/、scripts/。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from datetime import timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_ROOT = os.path.dirname(os.path.dirname(HERE))

sys.path.insert(0, os.path.dirname(HERE))  # 复用同目录 zh_fn_breakdown 的加载器
from zh_fn_breakdown import CONTRACT, TOL, EVAL_OVERRIDES, load_eval_module, _sha256  # noqa: E402


def window_peaks(txns, window_hours: int):
    """24h 滑窗：最大不同对手数、最大窗口金额。txns 需已按 ts 排序且方向单一。"""
    best_cp, best_amt = 0, 0.0
    n = len(txns)
    for i in range(n):
        cps, total = set(), 0.0
        for j in range(i, n):
            if txns[j].ts - txns[i].ts > timedelta(hours=window_hours):
                break
            if txns[j].cp_acct:
                cps.add(txns[j].cp_acct)
            total += txns[j].amount
        if len(cps) > best_cp:
            best_cp = len(cps)
        if total > best_amt:
            best_amt = total
    return best_cp, best_amt


def main() -> int:
    ap = argparse.ArgumentParser(description="zh_retail FN 零信号户特征-阈值差距分布（只读）")
    ap.add_argument("--root", default=DEFAULT_ROOT, help="代码树根（A/B 时指向临时工作树）")
    ap.add_argument("--data", default=None)
    ap.add_argument("--labels", default=None)
    ap.add_argument("--out", default=None, help="JSON 产物路径（默认 root/experiments/recall/zh_zero_gap.json）")
    args = ap.parse_args()

    root = os.path.abspath(args.root)
    data_path = args.data or os.path.join(root, "data", "zh_retail.csv")
    labels_path = args.labels or os.path.join(root, "data", "zh_retail_account_labels.csv")
    out_path = args.out or os.path.join(root, "experiments", "recall", "zh_zero_gap.json")

    ev = load_eval_module(root)
    from aml_lib.baseline import profile_accounts, KIND_FAMILY  # noqa: E402
    from aml_lib.features import build_features  # noqa: E402
    from aml_lib.params import Params  # noqa: E402
    from aml_lib.screen import screen  # noqa: E402

    fp = ev.BASELINE_FINGERPRINT
    fingerprint_ok = (_sha256(data_path) == fp["data_sha256"]
                      and _sha256(labels_path) == fp["labels_sha256"])

    labels, _ = ev.validate_labels(data_path, labels_path)
    p = Params(sensitivity="medium", min_alert_score=1, max_alerts=10000)
    res = screen(data=data_path, out_dir=None, write_files=False, write_ledger=False,
                 overrides=dict(EVAL_OVERRIDES), params=p)
    result = res.to_dict()
    e2 = ev.run_variant(result, labels, use_model=True, threshold=50)

    # 复算与 zh_fn_breakdown 同构的集合：pred = recompute >= 50 的户
    alert_by_acct = {a["account"]: a for a in result["alerts"]}
    truth = {k for k, (v, _) in labels.items() if v}
    pred = {a for a, x in alert_by_acct.items() if ev.recompute(x) >= 50}
    fn = sorted(truth - pred)
    assert len(fn) == CONTRACT["fn"], f"FN 集 {len(fn)} ≠ 合同 {CONTRACT['fn']}"

    bundle = build_features(res.dataset)
    profiles = profile_accounts(bundle, p)

    thr_cp, thr_amt = p.min_counterparties, p.amount_threshold
    rows = []
    for acct in fn:
        out_cand = [t for t in bundle.out_txns.get(acct, []) if t.is_transfer and not t.is_cash and t.cp_acct]
        in_cand = [t for t in bundle.in_txns.get(acct, []) if not t.is_cash and t.cp_acct]
        out_cp, out_amt = window_peaks(out_cand, p.window_hours)
        in_cp, in_amt = window_peaks(in_cand, p.window_hours)
        # 窗口敏感度：放宽到 72h/168h 后峰值对手数（判断"放宽窗口"路线是否有戏）
        peaks = {}
        for wh in (72, 168):
            ocp, _oamt = window_peaks(out_cand, wh)
            icp, _iamt = window_peaks(in_cand, wh)
            peaks[wh] = max(ocp, icp)
        all_tx = bundle.accounts.get(acct, [])
        all_cps = {t.cp_acct for t in all_tx if t.cp_acct}
        prof = profiles.get(acct)
        fam = prof is not None and prof.kind == KIND_FAMILY
        rows.append({
            "account": acct,
            "pattern": (result.get("pattern_of", {}) or {}).get(acct),  # 占位，稍后从 fn_breakdown json 带入
            "out_peak_cp": out_cp, "out_peak_amt": round(out_amt, 2),
            "in_peak_cp": in_cp, "in_peak_amt": round(in_amt, 2),
            "cp_gap": max(0, thr_cp - max(out_cp, in_cp)),
            "peak_cp_72h": peaks[72], "peak_cp_168h": peaks[168],
            "amt_gap": round(max(0.0, thr_amt - max(out_amt, in_amt)), 2),
            "n_txn": len(all_tx), "n_cp": len(all_cps),
            "total_amt": round(sum(t.amount for t in all_tx), 2),
            "cash_amt": round(sum(t.amount for t in all_tx if t.is_cash), 2),
            "family_hit": fam,
        })

    # pattern 带入：与 zh_fn_breakdown.json 对齐（同口径同集合才可信）
    fnb_path = os.path.join(root, "experiments", "recall", "zh_fn_breakdown.json")
    if os.path.exists(fnb_path):
        fnb = json.load(open(fnb_path))
        pmap = {r["account"]: r for r in fnb.get("rows", [])}
        for r in rows:
            src = pmap.get(r["account"])
            if src:
                r["pattern"] = src.get("pattern")
                fam_info = src.get("family_profile_hit")
                r["family_hit"] = bool(fam_info)

    zero = [r for r in rows if r.get("pattern")]
    by_pattern = {}
    for r in zero:
        by_pattern.setdefault(r["pattern"], []).append(r)

    print(f"FN 总数 {len(rows)} | 阈值: 对手 {thr_cp} / 窗口金额 {thr_amt:.0f} / 窗口 {p.window_hours}h")
    print(f"指纹 {'OK' if fingerprint_ok else 'MISS'} | 合同复现 alerts={e2['alerts']} tp={e2['tp']} "
          f"P={e2['precision']:.4f} R={e2['recall']:.4f}")
    print()
    print("| pattern | 户数 | 对手缺口=0 | 对手缺口=1 | 对手缺口≥2 | 金额缺口=0 | family命中 |")
    print("|---|---|---|---|---|---|---|")
    summary = []
    for pat, lst in sorted(by_pattern.items(), key=lambda kv: -len(kv[1])):
        g0 = sum(1 for r in lst if r["cp_gap"] == 0)
        g1 = sum(1 for r in lst if r["cp_gap"] == 1)
        g2 = sum(1 for r in lst if r["cp_gap"] >= 2)
        a0 = sum(1 for r in lst if r["amt_gap"] == 0)
        fam = sum(1 for r in lst if r["family_hit"])
        print(f"| {pat} | {len(lst)} | {g0} | {g1} | {g2} | {a0} | {fam} |")
        summary.append({"pattern": pat, "n": len(lst), "cp_gap_0": g0, "cp_gap_1": g1,
                        "cp_gap_ge2": g2, "amt_gap_0": a0, "family_hit": fam})

    hist24 = Counter(max(r["out_peak_cp"], r["in_peak_cp"]) for r in zero)
    hist168 = Counter(r["peak_cp_168h"] for r in zero)
    print("\n峰值对手数分布（max(out_cp,in_cp)）:")
    print("  24h :", dict(sorted(hist24.items())))
    print("  168h:", dict(sorted(hist168.items())))

    out = {
        "root": root,
        "fingerprint_ok": bool(fingerprint_ok),
        "e2": {k: e2[k] for k in ("alerts", "tp", "fp", "fn", "precision", "recall", "f1")},
        "thresholds": {"min_counterparties": thr_cp, "amount_threshold": thr_amt,
                       "window_hours": p.window_hours},
        "fn_total": len(rows),
        "hist_peak_cp_24h": dict(sorted(hist24.items())),
        "hist_peak_cp_168h": dict(sorted(hist168.items())),
        "by_pattern": summary,
        "rows": rows,
    }
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=2)
    print(f"\n[written] {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
