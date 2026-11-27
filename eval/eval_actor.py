"""按"角色标签"评估：区分主控/通道/对手，给出业务口径下的召回。

背景：自动化场景里，一个可疑场景的参与账户包含主控（受益者）、通道（过账户）、
对手（收款户）。若把三类都算作正样本，主控账户被命中也会因大量未命中的对手账户
而稀释召回。业务上更关心：
  - R_actor   ：主控账户是否被抓到（核心指标）
  - P_normal  ：告警中落在"完全正常账户"上的比例（真实误报）
  - R_scene   ：场景级召回（一个场景至少有一个账户被抓到）

用法：
    python3 eval/eval_actor.py --data data/zh_retail.csv \
        --actor-labels data/zh_retail_actor_labels.csv \
        --account-labels data/zh_retail_account_labels.csv --out eval/results
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from aml_lib import aml_screen  # noqa: E402


def read_csv(path: str) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data/zh_retail.csv")
    ap.add_argument("--actor-labels", default="data/zh_retail_actor_labels.csv")
    ap.add_argument("--account-labels", default="data/zh_retail_account_labels.csv")
    ap.add_argument("--out", default="eval/results")
    ap.add_argument("--threshold", type=int, default=50)
    ap.add_argument("--max-alerts", type=int, default=2000)
    args = ap.parse_args()

    res = aml_screen(data=args.data, out_dir=None, write_files=False,
                     overrides={"min_alert_score": args.threshold,
                                "max_alerts": args.max_alerts})
    flagged = {a["account"] for a in res["alerts"]}

    actors = read_csv(args.actor_labels)
    core = {r["账号"] for r in actors if r["角色"] == "主控"}
    chan = {r["账号"] for r in actors if r["角色"] == "通道"}
    cp = {r["账号"] for r in actors if r["角色"] == "对手"}
    allsusp = {r["账号"] for r in read_csv(args.account_labels) if r["是否可疑"] == "1"}
    scene_of = defaultdict(set)
    for r in actors:
        scene_of[r["账号"]].add(r["场景编号"])

    tp_core = flagged & core
    tp_any = flagged & (core | chan | cp)
    fp = flagged - allsusp
    precision = len(flagged & allsusp) / max(1, len(flagged))
    recall_core = len(tp_core) / max(1, len(core))
    recall_any = len(tp_any) / max(1, len(core | chan | cp))

    scenes = defaultdict(set)
    for acct, ss in scene_of.items():
        for s in ss:
            scenes[s].add(acct)
    scene_hit = sum(1 for s, accts in scenes.items() if accts & flagged)
    recall_scene = scene_hit / max(1, len(scenes))

    report = {
        "alerts": len(flagged),
        "positive_core": len(core),
        "positive_any": len(core | chan | cp),
        "tp_core": len(tp_core),
        "tp_any": len(tp_any),
        "fp": len(fp),
        "precision": round(precision, 4),
        "recall_core": round(recall_core, 4),
        "recall_any_role": round(recall_any, 4),
        "recall_scene": round(recall_scene, 4),
        "scenes": len(scenes),
        "scenes_hit": scene_hit,
    }
    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "actor_eval.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print("## 角色口径评估（主控 / 通道 / 对手 分离）\n")
    print("| 指标 | 值 |\n|---|---|")
    print(f"| 告警账户数 | {report['alerts']} |")
    print(f"| 主控账户数 | {report['positive_core']} |")
    print(f"| 主控召回 R_actor | {report['recall_core']:.3f}（{report['tp_core']}/{report['positive_core']}） |")
    print(f"| 场景召回 R_scene | {report['recall_scene']:.3f}（{report['scenes_hit']}/{report['scenes']}） |")
    print(f"| 精确率 P（非负样本告警为 FP） | {report['precision']:.3f}（FP={report['fp']}） |")
    # 不再输出“全账户 P 与主控 R 拼成的 F1”：分子分母不同总体，不构成任何有效 F1
    print(f"| 任一角色召回（分子分母同为 主控+通道+对手 集合） | {report['recall_any_role']:.3f} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
