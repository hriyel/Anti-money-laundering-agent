"""评估脚本：在带答案表（标签）的合成数据上计算账户级指标与分模式召回。

用法：
    python3 eval/evaluate.py --data data/zh_retail.csv --labels data/zh_retail_account_labels.csv

实验：
  E1 仅规则（去掉模型加成）
  E2 规则 + 无监督融合（默认配置，主报告）
  E4 分组消融（关闭图规则 R06–R09 / 关闭基线规则 R04、R12）
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sys
from datetime import datetime
from typing import Dict, List, Set, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aml_lib.fusion import CYCLE_MEMBER_BONUS
from aml_lib.params import Params
from aml_lib.screen import aml_screen

PATTERN_TO_RULES = {
    "fan_out": ["R01"],
    "fan_in": ["R02"],
    "threshold_evasion": ["R03"],
    "dormant_activation": ["R04"],
    "fast_in_out": ["R05"],
    "cycle": ["R06"],
    "stack": ["R07"],
    "scatter_gather": ["R08"],
    "bipartite": ["R09"],
    "cash_anomaly": ["R10"],
    "cross_bank_fx": ["R11"],
    "behavior_drift": ["R12"],
}
GRAPH_RULES = {"R06", "R07", "R08", "R09"}
BASELINE_RULES = {"R04", "R12"}

POSITIVE_TOKENS = ("1", "是", "true", "True", "TRUE")
ACCOUNT_COLUMN = "账号"

# 基线指纹：603 户 / 171 正样本是「这一份数据」的事实，不是通用常量。
# 只有数据与标签的 SHA256 同时命中时才断言这两个数字；换数据后断言自动失效（不误报）。
# 指纹与条数的单一事实源是 eval/baseline/manifest.json（由 scripts/rebuild_baseline.py 生成）。
_BASELINE_MANIFEST = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  "baseline", "manifest.json")


def _load_baseline_fingerprint():
    """从清单读基线指纹；清单缺失时返回 None，由 check_baseline_fingerprint 显式报错。"""
    if not os.path.isfile(_BASELINE_MANIFEST):
        return None
    with open(_BASELINE_MANIFEST, encoding="utf-8") as fh:
        m = json.load(fh)
    return {
        "data_sha256": m["data_sha256"],
        "labels_sha256": m["labels_sha256"],
        "accounts": m["accounts"],
        "positive_accounts": m["positive_accounts"],
    }


BASELINE_FINGERPRINT = _load_baseline_fingerprint()


class LabelValidationError(Exception):
    """标签表与交易流水不一致（缺失/多余/重复/空账号）。"""


class BaselineMismatchError(Exception):
    """数据 SHA256 命中基线，但账户数或正样本数与记录不符。"""


def _sha256_file(path: str) -> str:
    hasher = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _is_positive(value) -> bool:
    return (value or "0").strip() in POSITIVE_TOKENS


def load_labels(path: str) -> Dict[str, Tuple[int, str]]:
    """读取标签表（不做与流水的一致性校验；重复账号直接视为数据错误）。"""
    out: Dict[str, Tuple[int, str]] = {}
    duplicates: List[str] = []
    blank_rows = 0
    with open(path, encoding="utf-8-sig", newline="") as fh:
        for lineno, row in enumerate(csv.DictReader(fh), start=2):
            acct = (row.get(ACCOUNT_COLUMN) or "").strip()
            if not acct:
                blank_rows += 1
                continue
            if acct in out:
                duplicates.append(f"{acct}（第 {lineno} 行）")
                continue
            out[acct] = (1 if _is_positive(row.get("是否可疑")) else 0,
                         (row.get("异常模式") or "").strip())
    if duplicates or blank_rows:
        problems = []
        if duplicates:
            problems.append(f"重复标签 {len(duplicates)} 条（同一账号出现多行，以首次出现为准）："
                            + "、".join(duplicates[:10])
                            + ("" if len(duplicates) <= 10 else f" …（共 {len(duplicates)} 条）"))
            problems.append("纠正指引：同一账号多行多半是误传了交易级标签表"
                            "（如 real_120k_txn_labels.csv）；"
                            "这是交易级标签，请改用账户级标签 real_120k_account_labels.csv")
        if blank_rows:
            problems.append(f"空账号行 {blank_rows} 条：账号列为空，无法归属到任何账户")
        raise LabelValidationError(_format_problems(problems))
    return out


def data_accounts(path: str) -> Set[str]:
    """从交易流水中抽取账户集合（只读账号列）。"""
    accounts: Set[str] = set()
    with open(path, encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames or ACCOUNT_COLUMN not in reader.fieldnames:
            raise LabelValidationError(
                f"交易流水缺少「{ACCOUNT_COLUMN}」列，实际列：{', '.join(reader.fieldnames or [])}")
        for row in reader:
            acct = (row.get(ACCOUNT_COLUMN) or "").strip()
            if acct:
                accounts.add(acct)
    return accounts


def _format_problems(problems: List[str]) -> str:
    return "标签校验失败（%d 类问题）：\n" % len(problems) + "\n".join(f"  - {p}" for p in problems)


def validate_labels(data_path: str, labels_path: str,
                    allow_missing: bool = False) -> Tuple[Dict[str, Tuple[int, str]], dict]:
    """显式校验标签表与流水的三类不一致，并返回（标签, 校验报告）。

    原实现 `labels = {k: v for k, v in labels.items() if k in labels}` 是恒真过滤，
    缺失/多余/重复标签都不会被发现，指标可以在脏标签下静默通过。这里改为集合差集比对：
      缺失 = 流水里有、标签表里没有的账户
      多余 = 标签表里有、流水里没有的账户
      重复 = 同一账号在标签表中出现多行（load_labels 中已拦截）
    allow_missing=True 时缺失降级为告警（适合只对部分账户打标的实验）。
    """
    labels = load_labels(labels_path)  # 重复/空账号在这里报错
    accounts = data_accounts(data_path)
    missing = sorted(accounts - set(labels))
    extra = sorted(set(labels) - accounts)
    report = {
        "labels_file": labels_path,
        "data_file": data_path,
        "accounts_in_data": len(accounts),
        "accounts_in_labels": len(labels),
        "positive_accounts": sum(1 for v, _ in labels.values() if v),
        "missing": missing,
        "extra": extra,
        "allow_missing": allow_missing,
    }
    problems = []
    if extra:
        problems.append(f"多余标签 {len(extra)} 个（标签表中有、流水中无）："
                        + "、".join(extra[:10]) + ("" if len(extra) <= 10 else f" …（共 {len(extra)} 个）"))
    if missing and not allow_missing:
        problems.append(f"缺失标签 {len(missing)} 个（流水中有、标签表中无）："
                        + "、".join(missing[:10])
                        + ("" if len(missing) <= 10 else f" …（共 {len(missing)} 个）"))
    if problems:
        raise LabelValidationError(_format_problems(problems))
    if missing:
        print(f"[标签告警] 缺失标签 {len(missing)} 个已按 allow_missing 降级忽略："
              + "、".join(missing[:10])
              + ("" if len(missing) <= 10 else f" …（共 {len(missing)} 个）"), file=sys.stderr)
    return labels, report


def check_baseline_fingerprint(data_path: str, labels_path: str,
                               labels: Dict[str, Tuple[int, str]]) -> dict:
    """基线条数断言只在数据 SHA256 命中时成立。

    603 户 / 171 正样本不是任何数据的通用常量：换了数据或重新生成数据，这两个数字
    就没有意义，写成硬编码会让评测在数据变更后误报或静默通过。
    """
    if BASELINE_FINGERPRINT is None:
        raise BaselineMismatchError(
            "缺少基线清单 eval/baseline/manifest.json：请先运行 "
            "python3 scripts/rebuild_baseline.py --accept 生成。")
    got = {"data_sha256": _sha256_file(data_path), "labels_sha256": _sha256_file(labels_path)}
    report = {
        "fingerprint": got,
        "expected": {"data_sha256": BASELINE_FINGERPRINT["data_sha256"],
                     "labels_sha256": BASELINE_FINGERPRINT["labels_sha256"],
                     "accounts": BASELINE_FINGERPRINT["accounts"],
                     "positive_accounts": BASELINE_FINGERPRINT["positive_accounts"]},
        "baseline_matched": False,
        "asserted": False,
        "skip_reason": None,
    }
    if (got["data_sha256"] != BASELINE_FINGERPRINT["data_sha256"]
            or got["labels_sha256"] != BASELINE_FINGERPRINT["labels_sha256"]):
        report["skip_reason"] = (
            "数据/标签 SHA256 未命中基线，跳过 603 户 / 171 正样本断言；"
            "本次指标只对当前数据成立")
        print("[基线指纹] " + report["skip_reason"], file=sys.stderr)
        return report
    report["baseline_matched"] = True
    positives = sum(1 for v, _ in labels.values() if v)
    problems = []
    if len(labels) != BASELINE_FINGERPRINT["accounts"]:
        problems.append(f"账户数 {len(labels)} ≠ 基线 {BASELINE_FINGERPRINT['accounts']}")
    if positives != BASELINE_FINGERPRINT["positive_accounts"]:
        problems.append(f"正样本数 {positives} ≠ 基线 {BASELINE_FINGERPRINT['positive_accounts']}")
    if problems:
        raise BaselineMismatchError(
            "数据 SHA256 与基线一致，但条数不符（数据可能被就地修改）：\n"
            + "\n".join(f"  - {p}" for p in problems))
    report["asserted"] = True
    return report


def recompute(alert: dict, drop_rules: Set[str] = (), use_model: bool = True,
              p: Params = None) -> int:
    p = p or Params()
    evs = [e for e in alert["evidence"] if e["rule_id"] not in drop_rules]
    if not evs:
        return 0
    base = max(int(e["score"]) for e in evs)
    combo = 0
    if any(e["rule_id"] == "R08" for e in evs):
        combo += 20
    if any(e["rule_id"] == "R06" for e in evs):
        combo += CYCLE_MEMBER_BONUS   # T4：闭环成员加成，须与 fusion.fuse 同步
    if len(evs) >= 3:
        combo += 10
    model = int(alert.get("model_bonus", 0)) if use_model else 0
    return min(100, base + combo + model)


def prf(pred: Set[str], truth: Set[str], universe: Set[str]) -> dict:
    tp = len(pred & truth)
    fp = len(pred - truth)
    fn = len(truth - pred)
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    neg = universe - truth
    fpr = len(pred & neg) / len(neg) if neg else 0.0
    return {"tp": tp, "fp": fp, "fn": fn, "precision": round(prec, 4),
            "recall": round(rec, 4), "f1": round(f1, 4), "fpr": round(fpr, 4),
            "alerts": len(pred)}


def run_variant(result: dict, labels: Dict[str, Tuple[int, str]], drop_rules: Set[str] = (),
                use_model: bool = True, threshold: int = 50, universe: Set[str] = None) -> dict:
    pred = set()
    for a in result["alerts"]:
        if recompute(a, drop_rules, use_model) >= threshold:
            pred.add(a["account"])
    truth = {k for k, (v, _) in labels.items() if v}
    return prf(pred, truth, universe or set(labels))


def pattern_recall(result: dict, labels: Dict[str, Tuple[int, str]], threshold: int = 50) -> List[dict]:
    pred_patterns: Dict[str, Set[str]] = {}
    for a in result["alerts"]:
        s = recompute(a)
        if s < threshold:
            continue
        pred_patterns[a["account"]] = {e["rule_id"] for e in a["evidence"]}
    rows = []
    for pattern, rules in PATTERN_TO_RULES.items():
        pos = [k for k, (v, pat) in labels.items() if v and pat == pattern]
        if not pos:
            continue
        any_hit = [k for k in pos if k in pred_patterns]
        exact = [k for k in pos if k in pred_patterns and set(rules) & pred_patterns[k]]
        rows.append({
            "pattern": pattern, "rules": "/".join(rules), "positives": len(pos),
            "flagged": len(any_hit), "pattern_matched": len(exact),
            "recall_any": round(len(any_hit) / len(pos), 3),
            "recall_pattern": round(len(exact) / len(pos), 3),
        })
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data/zh_retail.csv")
    ap.add_argument("--labels", default="data/zh_retail_account_labels.csv")
    ap.add_argument("--out", default="eval/results")
    ap.add_argument("--threshold", type=int, default=50)
    ap.add_argument("--sensitivity", default="medium")
    ap.add_argument("--allow-missing-labels", action="store_true",
                    help="允许流水中有账户未出现在标签表（默认报错退出，适合部分打标实验）")
    args = ap.parse_args()

    try:
        labels, label_report = validate_labels(args.data, args.labels,
                                               allow_missing=args.allow_missing_labels)
        baseline_report = check_baseline_fingerprint(args.data, args.labels, labels)
    except LabelValidationError as exc:
        print(str(exc), file=sys.stderr)
        print("评测中止（exit 2）：先修正标签表，避免在脏标签上算出不可用的指标。", file=sys.stderr)
        return 2
    except BaselineMismatchError as exc:
        print(str(exc), file=sys.stderr)
        print("评测中止（exit 3）：数据与基线指纹一致但条数不符，请确认数据是否被就地修改。",
              file=sys.stderr)
        return 3
    universe = set(labels)

    t0 = datetime.now()
    result = aml_screen(data=args.data, out_dir=None, write_files=False,
                        overrides={"max_alerts": 10000, "min_alert_score": 1},
                        params=Params(sensitivity=args.sensitivity, min_alert_score=1,
                                      max_alerts=10000))
    elapsed = result["timings"]["total_seconds"]

    experiments = {
        "E1_rules_only": run_variant(result, labels, use_model=False, threshold=args.threshold),
        "E2_rules_plus_model": run_variant(result, labels, use_model=True, threshold=args.threshold),
        "E4_no_graph_rules": run_variant(result, labels, drop_rules=GRAPH_RULES, threshold=args.threshold),
        "E4_no_baseline_rules": run_variant(result, labels, drop_rules=BASELINE_RULES, threshold=args.threshold),
        "E4_no_graph_no_baseline": run_variant(result, labels, drop_rules=GRAPH_RULES | BASELINE_RULES,
                                               threshold=args.threshold),
    }
    per_pattern = pattern_recall(result, labels, threshold=args.threshold)
    summary = result["summary"]

    os.makedirs(args.out, exist_ok=True)
    payload = {
        "dataset": args.data,
        "labels": args.labels,
        "generated_at": t0.isoformat(timespec="seconds"),
        "sensitivity": args.sensitivity,
        "threshold": args.threshold,
        "data_stats": {
            "transactions": summary["total_transactions"],
            "accounts": summary["screened_accounts"],
            "positive_accounts": sum(1 for v, _ in labels.values() if v),
            "positive_ratio": round(sum(1 for v, _ in labels.values() if v) / max(1, len(labels)), 4),
            "rule_hit_counts": summary["rule_hit_counts"],
        },
        "timings": result["timings"],
        "experiments": experiments,
        "per_pattern": per_pattern,
        "label_contract": label_report,
        "baseline": baseline_report,
        "warnings": result["warnings"],
    }
    json_path = os.path.join(args.out, "eval_results.json")
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)

    lines = ["# 评估结果", "",
             f"- 数据：`{args.data}`（{summary['total_transactions']:,} 笔 / {summary['screened_accounts']} 户；"
             f"可疑账户 {payload['data_stats']['positive_accounts']} 户，"
             f"占比 {payload['data_stats']['positive_ratio']:.1%}）",
             f"- 阈值：风险分 ≥ {args.threshold} 输出告警；灵敏度 {args.sensitivity}",
             f"- 标签校验：流水 {label_report['accounts_in_data']} 户 / 标签表 "
             f"{label_report['accounts_in_labels']} 户（缺失 {len(label_report['missing'])}、多余 "
             f"{len(label_report['extra'])}）；基线指纹"
             f"{'命中，603 户 / 171 正样本断言已生效' if baseline_report['asserted'] else '未命中，跳过条数断言'}",
             f"- 耗时：{elapsed} 秒（含解析）", "",
             "## 账户级指标", "",
             "| 实验 | 告警数 | TP | FP | FN | Precision | Recall | F1 | 误报率 |",
             "|---|---|---|---|---|---|---|---|---|"]
    name_cn = {"E1_rules_only": "E1 仅规则", "E2_rules_plus_model": "E2 规则+无监督（采用）",
               "E4_no_graph_rules": "E4 去图规则 R06–R09", "E4_no_baseline_rules": "E4 去基线规则 R04/R12",
               "E4_no_graph_no_baseline": "E4 去图+基线规则"}
    for key, m in experiments.items():
        lines.append(f"| {name_cn.get(key, key)} | {m['alerts']} | {m['tp']} | {m['fp']} | {m['fn']} | "
                     f"{m['precision']:.3f} | {m['recall']:.3f} | {m['f1']:.3f} | {m['fpr']:.3f} |")
    lines += ["", "## 分模式召回（E2）", "",
              "| 模式 | 规则 | 正样本 | 有告警 | 模式命中 | 召回(任意告警) | 召回(模式命中) |",
              "|---|---|---|---|---|---|---|"]
    for r in per_pattern:
        lines.append(f"| {r['pattern']} | {r['rules']} | {r['positives']} | {r['flagged']} | "
                     f"{r['pattern_matched']} | {r['recall_any']:.2f} | {r['recall_pattern']:.2f} |")
    md = "\n".join(lines) + "\n"
    with open(os.path.join(args.out, "eval_report.md"), "w", encoding="utf-8") as fh:
        fh.write(md)
    print(md)
    print(f"\n已写入 {json_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
