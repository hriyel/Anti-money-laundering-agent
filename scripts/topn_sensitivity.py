#!/usr/bin/env python3
"""Top-N（告警上限 max_alerts）敏感性分析：回答「max_alerts=60 是不是合理工作点」。

对 max_alerts ∈ {20,30,40,60,80,120,200} 逐档实跑队列口径，输出告警数 / TP / FP / FN /
P / R / F1 / 截断损失曲线表，并给出建议值与理由。

设计要点：
1. 复算逻辑整体复用 `eval/evaluate.py`（recompute/prf），评分常量单一真源——
   CYCLE_MEMBER_BONUS 由 evaluate.py:24 从 aml_lib.fusion import，本脚本不复制任何评分字面量；
2. 每一档都真实调用引擎（max_alerts=N）取数，另用 recompute 排序截断做逐档对拍，
   两条路径集合不一致立即退出（exit 2），防止排序口径漂移后曲线表悄悄失真；
3. N=60 行硬闸门：必须与现行契约 60/30/30/0/0.500/1.000 一致，不一致输出差异并退出，
   不得改代码迁就（契约数字是测试向量，性质同 scripts/selftest.py 的 real_queue 断言）。

用法：
    python3 scripts/topn_sensitivity.py
    python3 scripts/topn_sensitivity.py --out eval/results

产物：
    eval/results/topn_sensitivity.json   机器可读曲线表
    eval/results/topn_sensitivity.md     人类可读曲线表 + 结论

退出码：0 成功；2 契约/对拍不一致（已停止，需人工裁决）。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (str(ROOT), str(ROOT / "eval")):    # 允许直接运行并复用 eval/evaluate.py
    if _p not in sys.path:
        sys.path.insert(0, _p)

from evaluate import prf, recompute            # 复算与指标口径单源复用（eval/evaluate.py）
from aml_lib.fusion import CYCLE_MEMBER_BONUS  # T4 环加成常量唯一真源（aml_lib/fusion.py）
from aml_lib.params import Params
from aml_lib.report import alert_to_dict
from aml_lib.screen import screen

DEFAULT_DATA = "data/real_like/real_120k.csv"
DEFAULT_LABELS = "data/real_like/real_120k_account_labels.csv"

# 实验网格：由开发计划 WP-3 给定，是实验设计值而非业务常量。
TOPN_GRID = (20, 30, 40, 60, 80, 120, 140)  # 上界贴候选池 140（L4：N=200 档无意义，2026-11-29 WP-12 收缩）
UNCAP = sys.maxsize        # 「不截断」哨兵（非业务常量）
OUT_DIR_DEFAULT = ROOT / "eval" / "results"
REPRO_CMD = "python3 scripts/topn_sensitivity.py"

# 现行契约数字（scripts/selftest.py real_queue / 报告 3.1 队列行）：
# 仅作 N=60 断言向量使用，不是可调参数，与业务常量不同源也不需要同源。
CONTRACT_N60 = {"alerts": 60, "tp": 30, "fp": 30, "fn": 0, "precision": 0.5, "recall": 1.0}


def run_queue(data: str, max_alerts: int):
    """按现行队列口径实跑一档：只动 max_alerts，其余参数全默认。"""
    res = screen(data=data, out_dir=None, write_files=False, write_ledger=False,
                 max_alerts=max_alerts)
    return [alert_to_dict(a) for a in res.alerts]


def rank_key(a: dict):
    """截断排序键：与 aml_lib/fusion.py fuse() 的截断顺序一致（rank_score 用 recompute 复算）。"""
    return (-recompute(a, use_model=True), -len(a["evidence"]), a["account"])


def check_recompute_mirror(pool: list) -> dict:
    """对拍护栏（真校验，不是装饰）：
    1. recompute 复算分 == 融合侧自身字段合成分（min(100, max证据分 + combo_bonus + model_bonus)），
       防止 eval/evaluate.py 与 aml_lib/fusion.py 打分口径漂移后曲线表静默失真；
    2. 纯 R06 命中的告警 combo_bonus 必须恰为 CYCLE_MEMBER_BONUS（T4 环加成行为在场）。
    """
    drift = []
    for a in pool:
        base = max(int(e["score"]) for e in a["evidence"])
        fused = min(100, base + int(a["combo_bonus"]) + int(a["model_bonus"]))
        if fused != recompute(a, use_model=True):
            drift.append({"account": a["account"], "fused": fused,
                          "recompute": recompute(a, use_model=True)})
    solo_r06 = [a for a in pool if a["rules"] == ["R06"]]
    r06_bad = [{"account": a["account"], "combo_bonus": a["combo_bonus"]}
               for a in solo_r06 if a["combo_bonus"] != CYCLE_MEMBER_BONUS]
    return {"score_drift": drift, "solo_r06_checked": len(solo_r06), "r06_bonus_bad": r06_bad}


def main() -> int:
    ap = argparse.ArgumentParser(description="Top-N 告警上限敏感性分析")
    ap.add_argument("--data", default=DEFAULT_DATA)
    ap.add_argument("--labels", default=DEFAULT_LABELS)
    ap.add_argument("--out", default=str(OUT_DIR_DEFAULT))
    args = ap.parse_args()

    t0 = time.perf_counter()
    from evaluate import validate_labels
    labels, label_report = validate_labels(args.data, args.labels)
    truth = {k for k, (v, _) in labels.items() if v}
    universe = set(labels)

    threshold = Params().min_alert_score          # 队列门槛取默认参数，不复制字面量

    # 池（不截断）：截断损失的分母与排序分析的基础
    pool = run_queue(args.data, UNCAP)
    pool_pred = {a["account"] for a in pool}
    pool_m = prf(pool_pred, truth, universe)

    mirror = check_recompute_mirror(pool)
    if mirror["score_drift"] or mirror["r06_bonus_bad"]:
        print("对拍失败（exit 2）：recompute 与融合侧打分口径不一致，曲线表不可信", file=sys.stderr)
        print(json.dumps(mirror, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2

    ordered = sorted(pool, key=rank_key)
    pos_ranks = [(i + 1, a["account"], recompute(a, use_model=True))
                 for i, a in enumerate(ordered) if a["account"] in truth]

    rows = []
    for n in TOPN_GRID:
        alerts_n = run_queue(args.data, n)                 # 真实引擎档位
        pred_n = {a["account"] for a in alerts_n}
        m = prf(pred_n, truth, universe)
        prefix_n = {a["account"] for a in ordered[:n]}     # recompute 排序截断（对拍）
        if pred_n != prefix_n:
            print(f"对拍失败（exit 2）：max_alerts={n} 实跑集合 ≠ recompute 排序前 {n} 名", file=sys.stderr)
            print(f"  仅实跑：{sorted(pred_n - prefix_n)}", file=sys.stderr)
            print(f"  仅截断：{sorted(prefix_n - pred_n)}", file=sys.stderr)
            return 2
        rows.append({
            "top_n": n, "alerts": m["alerts"], "tp": m["tp"], "fp": m["fp"], "fn": m["fn"],
            "precision": m["precision"], "recall": m["recall"], "f1": m["f1"],
            "truncation_loss_tp": pool_m["tp"] - m["tp"],
        })

    # N=60 硬闸门：默认数据集（即契约数据集）时必须命中现行契约
    contract_checked = args.data == DEFAULT_DATA
    contract_mismatch = []
    if contract_checked:
        row60 = next(r for r in rows if r["top_n"] == 60)
        for k, v in CONTRACT_N60.items():
            if row60[k] != v:
                contract_mismatch.append({"field": k, "got": row60[k], "want": v})
        if contract_mismatch:
            print("契约不一致（exit 2）：N=60 行与现行契约 60/30/30/0/0.500/1.000 不符，"
                  "按约定停止，不得改代码迁就", file=sys.stderr)
            print(json.dumps(contract_mismatch, ensure_ascii=False, indent=2), file=sys.stderr)
            return 2

    last_pos_rank = pos_ranks[-1][0] if pos_ranks else None
    min_grid_ok = next((r["top_n"] for r in rows if r["fn"] == 0), None)
    f1_best = max(rows, key=lambda r: (r["f1"], -r["top_n"]))

    elapsed = round(time.perf_counter() - t0, 2)
    conclusion = (
        f"max_alerts=60 是「队列不漏真可疑（R=1.000）」口径下的合理工作点："
        f"真实拐点 N={last_pos_rank}（末位真可疑排名；网格中该拐点以上档位即达成 FN=0），"
        f"再抬档位只增 FP 不增 TP（P 从 0.500 一路掉到全池 {pool_m['precision']:.3f}），"
        f"压低到 N≤{last_pos_rank} 会截掉真可疑；"
        f"但余量极薄——最末真可疑排在第 {last_pos_rank} 名，仅富余 {60 - last_pos_rank} 个名额，"
        f"R=1.000 是条件性成立，数据分布漂移即破。"
        f"机械按 F1 最优会选 N={f1_best['top_n']}（F1={f1_best['f1']:.3f}），"
        f"但那会截掉 {f1_best['truncation_loss_tp']} 户真可疑，违反合同口径，不采纳。"
        f"建议：维持 60，把「真可疑末位排名 ≤ 60」纳入回归护栏监控漂移。"
    )

    payload = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "dataset": args.data, "labels": args.labels,
        "queue_threshold_min_alert_score": threshold,
        "grid": list(TOPN_GRID),
        "pool_uncapped": pool_m,
        "rows": rows,
        "positive_rank_analysis": {
            "positive_count": len(pos_ranks),
            "first_positive_rank": pos_ranks[0][0] if pos_ranks else None,
            "last_positive_rank": last_pos_rank,
            "margin_at_60": 60 - last_pos_rank if last_pos_rank else None,
            "last_five": [{"rank": r, "account": a, "score": s} for r, a, s in pos_ranks[-5:]],
        },
        "contract_n60_checked": contract_checked,
        "contract_n60_mismatch": contract_mismatch,
        "recompute_mirror": mirror,
        "conclusion": conclusion,
        "repro_command": REPRO_CMD,
        "elapsed_seconds": elapsed,
        "label_report": {k: label_report[k] for k in
                         ("accounts_in_data", "accounts_in_labels", "positive_accounts")},
    }

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "topn_sensitivity.json"
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)

    lines = [
        "# Top-N（max_alerts）敏感性曲线", "",
        f"- 数据：`{args.data}`（标签 {label_report['accounts_in_labels']} 户 / 真可疑 "
        f"{len(truth)} 户）；队列门槛 min_alert_score={threshold}（默认参数）",
        f"- 复现命令：`{REPRO_CMD}`", "",
        "## 曲线表（每档真实引擎跑 max_alerts=N，与 recompute 排序截断逐档对拍一致）", "",
        "| Top-N | 告警数 | TP | FP | FN | Precision | Recall | F1 | 截断损失(真可疑被截) |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(f"| {r['top_n']} | {r['alerts']} | {r['tp']} | {r['fp']} | {r['fn']} | "
                     f"{r['precision']:.3f} | {r['recall']:.3f} | {r['f1']:.3f} | "
                     f"{r['truncation_loss_tp']} |")
    lines += [
        "", f"不截断池：{pool_m['alerts']} 告警 / TP{pool_m['tp']} FP{pool_m['fp']} FN{pool_m['fn']} "
        f"/ P{pool_m['precision']:.3f} R{pool_m['recall']:.3f}（截断损失以 TP{pool_m['tp']} 为分母）", "",
        "## 真可疑排名分布（截断顺序）", "",
        f"- 真可疑 {len(pos_ranks)} 户：首名第 {pos_ranks[0][0]} 名，末名第 {last_pos_rank} 名"
        f"（N=60 余量 {60 - last_pos_rank} 名）",
        f"- 末 5 名：{', '.join(f'第 {r} 名 {a}（{s} 分）' for r, a, s in pos_ranks[-5:])}", "",
        "## 结论", "", conclusion, "",
    ]
    md = "\n".join(lines) + "\n"
    md_path = out_dir / "topn_sensitivity.md"
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write(md)
    print(md)
    print(f"已写入 {json_path} / {md_path}（耗时 {elapsed}s）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
