"""E3 压力测试 + 交易级指标：补齐消融之外的最后一组实验。

E3（低异常比压力集）：把同一批可疑场景放进 30,000 笔正常交易里稀释，检验
    精确率/召回是否随信噪比变化而崩。
交易级：告警账户名下被点出的交易（证据链引用的交易 + 账户流水）与交易级答案表比对。

用法：
    python3 eval/eval_e3.py --out eval/results
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from aml_lib import aml_screen  # noqa: E402


def read_rows(path: str) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def prf(pred: set, truth: set, universe: set) -> dict:
    tp = len(pred & truth)
    fp = len(pred - truth)
    fn = len(truth - pred)
    p = tp / max(1, tp + fp)
    r = tp / max(1, tp + fn)
    f1 = 2 * p * r / max(1e-9, p + r)
    tn = len(universe - truth - pred)
    fpr = fp / max(1, tn + fp)
    return {"alerts": len(pred), "tp": tp, "fp": fp, "fn": fn,
            "precision": round(p, 4), "recall": round(r, 4), "f1": round(f1, 4),
            "fpr": round(fpr, 4)}


def account_truth_from_txn_labels(path: str) -> set:
    return {r["账号"] for r in read_rows(path) if r["是否可疑"] == "1"}


def run_case(data: str, txn_labels: str, threshold: int = 50) -> dict:
    t0 = time.time()
    res = aml_screen(data=data, out_dir=None, write_files=False,
                     overrides={"min_alert_score": threshold, "max_alerts": 5000})
    elapsed = round(time.time() - t0, 3)
    labeled = read_rows(txn_labels)
    truth_accts = {r["账号"] for r in labeled if r["是否可疑"] == "1"}
    truth_txns = {r["交易编号"] for r in labeled if r["是否可疑"] == "1"}
    universe = {r["账号"] for r in labeled}

    pred_accts = {a["account"] for a in res["alerts"]}
    flagged_txns: set[str] = set()
    for a in res["alerts"]:
        for t in a.get("transactions", []):
            flagged_txns.add(t["txn_id"])
    txn_universe = {r["交易编号"] for r in labeled}

    return {
        "data": data,
        "transactions": res["summary"]["total_transactions"],
        "accounts": res["summary"]["screened_accounts"],
        "elapsed_seconds": elapsed,
        "account_level": prf(pred_accts, truth_accts, universe),
        "txn_level": prf(flagged_txns, truth_txns, txn_universe),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="eval/results")
    ap.add_argument("--threshold", type=int, default=50)
    args = ap.parse_args()

    cases = {
        "E3_stress_30k": run_case("data/stress.csv", "data/stress_labels.csv", args.threshold),
        "zh_retail_33k": run_case("data/zh_retail.csv", "data/zh_retail_labels.csv", args.threshold),
    }
    report = {"threshold": args.threshold, "cases": cases}
    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "e3_stress.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print("## E3 压力集与交易级指标\n")
    print("| 实验 | 交易 | 告警账户 | 账户 P | 账户 R | 账户 F1 | 命中交易 | 交易 P | 交易 R | 耗时 s |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    names = {"E3_stress_30k": "E3 压力集（30,000 笔，可疑 2.81%）",
             "zh_retail_33k": "主数据集（33,535 笔，可疑 2.51%）"}
    for key, c in cases.items():
        al, tl = c["account_level"], c["txn_level"]
        print(f"| {names[key]} | {c['transactions']:,} | {al['alerts']} | {al['precision']:.3f} | "
              f"{al['recall']:.3f} | {al['f1']:.3f} | {tl['alerts']} | {tl['precision']:.3f} | "
              f"{tl['recall']:.3f} | {c['elapsed_seconds']:.3f} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
