#!/usr/bin/env python3
"""zh_r13_ablation — R13 集群接力过账消融 + 门帽敏感度负向探针（WP-8 修复方向 1）。

口径与 zh_fn_breakdown / zh_zero_gap 完全一致（EVAL_OVERRIDES 全量口径：
min_alert_score=1, max_alerts=10000；pred = recompute >= 50；TP/FP/FN 全量）。

对照组：
  A0  R13 关闭（= 修复前合同基线）
  A1  R13 开启（默认门帽：成员 3-12 / 户均笔数 ≤20 / 簇内互转 ≥40 万）
负向探针（每次只放宽一个门帽，验证门帽确实在起作用、不是过拟合摆设）：
  N1  户均笔数帽 20 → 50（放行活跃小商户群，预期 FP 上升）
  N2  成员数帽 12 → 20（放行 17 户大簇，预期 FP 上升）
  N3  簇内互转下限 40 万 → 10 万（放行低聚合规模簇，预期 FP 上升）
路线 3（生产口径对照）：全量 pred 按 risk_score 降序截 Top-N 的 P/R/F1 衰减曲线。

用法（仓库根目录）：python3 experiments/recall/zh_r13_ablation.py
产物：experiments/recall/zh_r13_ablation.json
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)

from zh_fn_breakdown import load_eval_module  # noqa: E402
import aml_lib.rules as rules_mod  # noqa: E402
from aml_lib.params import Params  # noqa: E402
from aml_lib.screen import screen  # noqa: E402

DATA = os.path.join(ROOT, "data", "zh_retail.csv")
LABELS = os.path.join(ROOT, "data", "zh_retail_account_labels.csv")
OUT = os.path.join(HERE, "zh_r13_ablation.json")

DEFAULT_CAPS = {
    "R13_MIN_MEMBERS": 3,
    "R13_MAX_MEMBERS": 12,
    "R13_AVG_TXN_CAP": 20.0,
    "R13_FLOW_FLOOR": 400000.0,
}


def run_one(ev, labels, *, off=False, caps=None):
    """跑一遍全量口径评估；off=True 时 r13_cluster 返回空（A0 组）。"""
    saved = {k: getattr(rules_mod, k) for k in DEFAULT_CAPS}
    orig_fn = rules_mod.r13_cluster
    try:
        if off:
            rules_mod.r13_cluster = lambda bundle, p: []
        for k, v in (caps or {}).items():
            setattr(rules_mod, k, v)
        p = Params(sensitivity="medium", min_alert_score=1, max_alerts=10000)
        res = screen(data=DATA, out_dir=None, write_files=False, write_ledger=False,
                     overrides={"max_alerts": 10000, "min_alert_score": 1}, params=p)
        result = res.to_dict()
    finally:
        rules_mod.r13_cluster = orig_fn
        for k, v in saved.items():
            setattr(rules_mod, k, v)
    m = ev.run_variant(result, labels, use_model=True, threshold=50)
    alert_by = {a["account"]: a for a in result["alerts"]}
    truth = {k for k, (v, _) in labels.items() if v}
    pred = {a for a, x in alert_by.items() if ev.recompute(x) >= 50}
    return {
        "metrics": {k: m[k] for k in ("alerts", "tp", "fp", "fn",
                                      "precision", "recall", "f1")},
        "fn": sorted(truth - pred),
        "fp": sorted(pred - truth),
        "alert_by": alert_by,
        "pred": pred,
    }


def topn_curve(alert_by, pred, truth, ns=(60, 80, 100, 120, 140, 160, 180)):
    """路线 3：全量 pred 按 risk_score 降序截 Top-N 的 P/R/F1（生产口径对照）。"""
    ranked = sorted(pred, key=lambda a: (-alert_by[a]["risk_score"], a))
    rows = []
    for n in ns:
        top = set(ranked[:n])
        tp = len(top & truth)
        fp = len(top - truth)
        fn = len(truth) - tp
        pr = tp / max(1, tp + fp)
        rc = tp / max(1, tp + fn)
        rows.append({"n": n, "tp": tp, "fp": fp, "fn": fn,
                     "precision": round(pr, 4), "recall": round(rc, 4),
                     "f1": round(2 * pr * rc / max(1e-9, pr + rc), 4)})
    return rows


def main():
    ev = load_eval_module(ROOT)
    labels, _ = ev.validate_labels(DATA, LABELS)
    truth = {k for k, (v, _) in labels.items() if v}
    pat = {k: p for k, (v, p) in labels.items() if v}

    print("== A0 R13 关闭（修复前基线）")
    a0 = run_one(ev, labels, off=True)
    print(a0["metrics"], "FN:", len(a0["fn"]))
    print("== A1 R13 开启（默认门帽）")
    a1 = run_one(ev, labels)
    print(a1["metrics"], "FN:", a1["fn"])

    probes = []
    for name, caps in (
        ("N1 户均笔数帽 20→50", {"R13_AVG_TXN_CAP": 50.0}),
        ("N2 成员数帽 12→20", {"R13_MAX_MEMBERS": 20}),
        ("N3 互转下限 40万→10万", {"R13_FLOW_FLOOR": 100000.0}),
    ):
        print(f"== 负向探针 {name}")
        r = run_one(ev, labels, caps=caps)
        print(r["metrics"])
        probes.append({"name": name, "caps": caps, "metrics": r["metrics"],
                       "fp_added": sorted(set(r["fp"]) - set(a0["fp"]))})

    recovered = [a for a in a0["fn"] if a in a1["pred"]]
    by_pattern = {}
    for a in recovered:
        by_pattern[pat[a]] = by_pattern.get(pat[a], 0) + 1
    print("== R13 拉回 FN 按 pattern 归因:", by_pattern)

    curve = topn_curve(a1["alert_by"], a1["pred"], truth)
    print("== 路线3 Top-N P 衰减曲线（生产口径对照）")
    for row in curve:
        print(row)

    out = {
        "caliber": "min_alert_score=1 max_alerts=10000, pred=recompute>=50",
        "a0_r13_off": a0["metrics"],
        "a0_fn": a0["fn"],
        "a1_r13_on": a1["metrics"],
        "a1_fn": a1["fn"],
        "recovered": len(recovered),
        "recovered_by_pattern": by_pattern,
        "negative_probes": probes,
        "topn_curve": curve,
    }
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=2)
    print("产物:", OUT)


if __name__ == "__main__":
    main()
