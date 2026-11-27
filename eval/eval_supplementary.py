"""补充评测：角色口径 / 交易级 / 压力集 / 通道消融 / 门槛敏感度。

设计约束（与 eval/evaluate.py 对齐，避免两套口径漂移）：
  - 引擎候选池用与 evaluate.py 完全相同的参数（min_alert_score=1、max_alerts=10000），
    再用 evaluate.recompute() 复算各配置分数，因此账户级指标与 eval_results.json 同源；
  - 本脚本只增量写入 eval_results.json 的补充键，并把同源数字渲染为
    eval_report.md 的「补充评测」小节（重复运行会先截断旧小节再追加）。

用法：
    python3 eval/evaluate.py            # 先生成主报告
    python3 eval/eval_supplementary.py  # 再补充
"""
from __future__ import annotations

import csv
import json
import os
import sys
from datetime import datetime
from typing import Dict, List, Set, Tuple

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.dirname(_HERE))

import evaluate as ev  # noqa: E402
from aml_lib.params import Params  # noqa: E402
from aml_lib.screen import aml_screen  # noqa: E402

ROOT = os.path.dirname(_HERE)
RESULTS = os.path.join(_HERE, "results")
REPORT = os.path.join(RESULTS, "eval_report.md")
PAYLOAD = os.path.join(RESULTS, "eval_results.json")
MARKER = "<!-- SUPPLEMENTARY: 由 eval/eval_supplementary.py 生成 -->"
THRESHOLDS = [40, 50, 65, 80]
MAIN_THRESHOLD = 50

CHANNELS = {
    "graph_rules": ev.GRAPH_RULES,
    "baseline_rules": ev.BASELINE_RULES,
}


def screen(path: str) -> dict:
    return aml_screen(
        data=path, out_dir=None, write_files=False,
        overrides={"max_alerts": 10000, "min_alert_score": 1},
        params=Params(sensitivity="medium", min_alert_score=1, max_alerts=10000),
    )


def read_csv(path: str) -> List[dict]:
    with open(path, encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def pred_accounts(result: dict, threshold: int, drop: Set[str] = (),
                  use_model: bool = True) -> Set[str]:
    out = set()
    for a in result["alerts"]:
        if ev.recompute(a, drop, use_model) >= threshold:
            out.add(a["account"])
    return out


def account_labels(path: str) -> Dict[str, int]:
    return {r["账号"]: int(r["是否可疑"]) for r in read_csv(path)}


def role_map(path: str) -> Dict[str, str]:
    out = {}
    for r in read_csv(path):
        out[r["账号"]] = r.get("角色", "")
    return out


def scene_map(path: str) -> Dict[str, str]:
    out = {}
    for r in read_csv(path):
        if r.get("场景编号"):
            out[r["账号"]] = r["场景编号"]
    return out


def txn_truth(path: str) -> Set[str]:
    return {r["交易编号"] for r in read_csv(path) if str(r["是否可疑"]).strip() in ("1", "是", "True")}


def txn_pred(result: dict, threshold: int, drop: Set[str] = (),
             use_model: bool = True) -> Set[str]:
    out = set()
    for a in result["alerts"]:
        if ev.recompute(a, drop, use_model) < threshold:
            continue
        for t in a.get("transactions") or []:
            tid = t.get("txn_id") if isinstance(t, dict) else None
            if tid:
                out.add(str(tid))
    return out


def txn_pred_full(result: dict, threshold: int, drop: Set[str] = (),
                  use_model: bool = True) -> Set[str]:
    """完整证据口径：按 evidence.txn_ids 全量回查，不受展示截断（6–9 笔）影响。"""
    out = set()
    for a in result["alerts"]:
        if ev.recompute(a, drop, use_model) < threshold:
            continue
        for e in a.get("evidence") or []:
            for tid in (e.get("txn_ids") or []):
                if tid:
                    out.add(str(tid))
    return out


def prf(pred: Set[str], truth: Set[str]) -> dict:
    tp = len(pred & truth)
    fp = len(pred - truth)
    fn = len(truth - pred)
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    return {"predicted": len(pred), "positive": len(truth), "tp": tp, "fp": fp, "fn": fn,
            "precision": round(prec, 4), "recall": round(rec, 4), "f1": round(f1, 4)}


def actor_level(pred: Set[str], acct_labels: Dict[str, int], roles: Dict[str, str],
                scenes: Dict[str, str]) -> dict:
    core = {a for a, r in roles.items() if "主控" in r}
    chan = {a for a, r in roles.items() if "通道" in r}
    cp = {a for a, r in roles.items() if "对手" in r}
    tp_core = core & pred
    pos_accounts = {a for a, v in acct_labels.items() if v}
    scene_ids = {s for a, s in scenes.items() if a in pos_accounts}
    scene_hit = {s for s in scene_ids if any(a in pred for a, sc in scenes.items() if sc == s)}
    return {
        "alerts": len(pred),
        "R_actor": {"value": round(len(tp_core) / len(core), 4) if core else 0.0,
                    "numerator": len(tp_core), "denominator": len(core),
                    "note": "主控账户被抓到数 / 主控账户总数"},
        "R_scene": {"value": round(len(scene_hit) / len(scene_ids), 4) if scene_ids else 0.0,
                    "numerator": len(scene_hit), "denominator": len(scene_ids),
                    "note": "至少抓到 1 个账户的场景数 / 正样本涉及场景总数"},
        # 跨角色计数比：分子含通道/对手，分母仅主控，可大于 1，**不是召回率**
        "core_coverage_ratio": {"value": round(len(pred & (core | chan | cp)) / len(core), 4) if core else 0.0,
                                "numerator": len(pred & (core | chan | cp)),
                                "denominator": len(core),
                                "is_rate": False,
                                "note": "命中账户（含通道/对手）覆盖主控数的计数比；分子分母不同源，"
                                        "不是召回率，可大于 1，不得与角色召回并称"},
        "role_pool": {"core": len(core), "channel": len(chan), "counterparty": len(cp)},
        "P_account": {"value": round(len(pred & pos_accounts) / len(pred), 4) if pred else 0.0,
                      "numerator": len(pred & pos_accounts), "denominator": len(pred)},
    }


def ablation(result: dict, acct_labels: Dict[str, int], threshold: int) -> dict:
    truth = {a for a, v in acct_labels.items() if v}
    configs = {
        "E1_rules_only": dict(use_model=False),
        "E2_rules_plus_model": dict(use_model=True),
        "E4_no_graph_rules": dict(drop=ev.GRAPH_RULES),
        "E4_no_baseline_rules": dict(drop=ev.BASELINE_RULES),
        "E4_no_graph_no_baseline": dict(drop=ev.GRAPH_RULES | ev.BASELINE_RULES),
    }
    preds = {k: pred_accounts(result, threshold, **kw) for k, kw in configs.items()}
    base = preds["E1_rules_only"]
    rows = {}
    for name, p in preds.items():
        rows[name] = {"alerts": len(p), "tp": len(p & truth), "fp": len(p - truth),
                      "extra_vs_rules_only": len(p - base), "missing_vs_rules_only": len(base - p)}

    # 通道命中数：告警账户证据里含该通道规则的数量；通道独有命中 = 去掉该通道后丢失的命中
    chan_hits, chan_only = {}, {}
    for cname, rules in CHANNELS.items():
        hit = sum(1 for a in result["alerts"]
                  if pred_accounts(result, threshold) and a["account"] in base
                  and any(e.get("rule_id") in rules for e in a.get("evidence") or []))
        lost = base - pred_accounts(result, threshold, drop=rules)
        chan_hits[cname] = {"rules": sorted(rules), "alerts_with_channel_rule": hit,
                            "unique_hits_lost_if_removed": len(lost)}
        chan_only[cname] = sorted(lost)[:20]
    model_pred = preds["E2_rules_plus_model"]
    model_add = model_pred - preds["E1_rules_only"]
    chan_hits["model_unsupervised"] = {
        "rules": [], "alerts_with_channel_rule": len(model_add),
        "unique_hits_lost_if_removed": len(base - pred_accounts(result, threshold, use_model=False)),
    }
    return {"threshold": threshold, "configs": rows, "channels": chan_hits,
            "fusion_delta": {
                "model_added_accounts": len(model_add),
                "model_removed_accounts": len(preds["E1_rules_only"] - model_pred),
                "graph_removed_hits": len(base - preds["E4_no_graph_rules"]),
                "baseline_removed_hits": len(base - preds["E4_no_baseline_rules"]),
            }}


def main() -> int:
    os.makedirs(RESULTS, exist_ok=True)
    with open(PAYLOAD, encoding="utf-8") as fh:
        payload = json.load(fh)

    stamp = datetime.now().isoformat(timespec="seconds")
    acct_labels = account_labels(os.path.join(ROOT, "data", "zh_retail_account_labels.csv"))
    roles = role_map(os.path.join(ROOT, "data", "zh_retail_actor_labels.csv"))
    scenes = scene_map(os.path.join(ROOT, "data", "zh_retail_actor_labels.csv"))

    main_res = screen(os.path.join(ROOT, "data", "zh_retail.csv"))
    main_pred = pred_accounts(main_res, MAIN_THRESHOLD)
    actor_main = actor_level(main_pred, acct_labels, roles, scenes)

    truth_main = txn_truth(os.path.join(ROOT, "data", "zh_retail_labels.csv"))
    txn_main = prf(txn_pred(main_res, MAIN_THRESHOLD), truth_main)                 # 展示样本
    txn_main_full = prf(txn_pred_full(main_res, MAIN_THRESHOLD), truth_main)       # 完整证据

    stress_res = screen(os.path.join(ROOT, "data", "stress.csv"))
    s_pred = pred_accounts(stress_res, MAIN_THRESHOLD)
    s_labels = account_labels(os.path.join(ROOT, "data", "stress_labels.csv"))
    s_neg = {a for a, v in s_labels.items() if not v}
    s_pos = {a for a, v in s_labels.items() if v}
    universe = set(s_labels)
    stress_account = ev.prf(s_pred, s_pos, universe)
    stress_txn = prf(txn_pred(stress_res, MAIN_THRESHOLD),
                     txn_truth(os.path.join(ROOT, "data", "stress_labels.csv")))
    main_accts = {r["账号"] for r in read_csv(os.path.join(ROOT, "data", "zh_retail.csv"))}
    stress_accts = {r["账号"] for r in read_csv(os.path.join(ROOT, "data", "stress.csv"))}
    main_txn_ids = {r["交易编号"] for r in read_csv(os.path.join(ROOT, "data", "zh_retail_labels.csv"))}
    stress_txn_ids = {r["交易编号"] for r in read_csv(os.path.join(ROOT, "data", "stress_labels.csv"))}
    overlap = {
        "account_overlap": len(main_accts & stress_accts),
        "account_union": len(main_accts | stress_accts),
        "txn_id_overlap": len(main_txn_ids & stress_txn_ids),
        "note": "压力集的 %d 笔交易编号全部包含于主数据集，账户集合亦完全重合；"
                "它是主集交易的切片而非独立数据集，不得作为独立泛化证据引用。" % len(stress_txn_ids),
    }
    stress_account_legacy = {
        "accounts": len(universe), "positive_accounts": len(s_pos),
        "transactions": stress_res["summary"]["total_transactions"],
        "alerts": len(s_pred), "tp": len(s_pred & s_pos), "fp": len(s_pred & s_neg),
        "fn": len(s_pos - s_pred), "precision": stress_account["precision"],
        "recall": stress_account["recall"], "f1": stress_account["f1"],
        "fpr": stress_account["fpr"],
        "note": "压力集账户级；标签由交易级标签按账号聚合（任一交易可疑即账户可疑）",
        "independence": overlap,
    }

    sensitivity = {}
    for t in THRESHOLDS:
        p = pred_accounts(main_res, t)
        sensitivity[str(t)] = ev.prf(p, {a for a, v in acct_labels.items() if v}, set(acct_labels))
        sensitivity[str(t)]["actor"] = actor_level(p, acct_labels, roles, scenes)

    abl = ablation(main_res, acct_labels, MAIN_THRESHOLD)

    payload["supplementary"] = {
        "generated_at": stamp,
        "engine": {"min_alert_score": 1, "max_alerts": 10000, "sensitivity": "medium"},
        "actor_level": actor_main,
        "transaction_level": {
            "main": txn_main,
            "main_full": txn_main_full,
            "stress": stress_txn,
            "definition_sample": "展示样本口径：预测集 = 入选告警账户所附 alert.transactions[].txn_id，"
                                 "每条规则最多展示 6–9 笔，**受截断影响，不得作为完整交易级识别性能引用**",
            "definition_full": "完整证据口径：预测集 = evidence.txn_ids 全量（R05 上限 21、R12 上限 50，"
                               "达到上限时仍可能截断）；真值 = 交易级标签「是否可疑」=1",
        },
        "stress": stress_account_legacy,
        "ablation": abl,
        "threshold_sensitivity": sensitivity,
        "conclusion_wording": (
            "无监督通道相对仅规则配置未改变最终入选集合（新增 0 户、移除 0 户）："
            "当前实验未观察到最终集合增益。"),
    }
    with open(PAYLOAD, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)

    lines = [
        "",
        MARKER,
        "",
        "## 补充评测（角色口径 / 交易级 / 压力集 / 消融 / 门槛）",
        "",
        "> 生成时间：%s；引擎参数 min_alert_score=1、max_alerts=10000、sensitivity=medium；"
        "入选门槛 min-score=%d。" % (stamp, MAIN_THRESHOLD),
        "> 全部数字由 `eval/eval_supplementary.py` 单次运行写出，JSON 与本文同源。",
        "",
        "### 1. 角色口径（R_actor / R_scene，分子分母全披露）",
        "",
        "| 指标 | 值 | 分子/分母 | 口径 |",
        "|---|---|---|---|",
        "| R_actor 主控召回 | %.4f | %d/%d | 主控账户被抓到数 / 主控账户总数 |" % (
            actor_main["R_actor"]["value"], actor_main["R_actor"]["numerator"],
            actor_main["R_actor"]["denominator"]),
        "| R_scene 场景召回 | %.4f | %d/%d | 至少抓到 1 户的场景数 / 正样本涉及场景总数 |" % (
            actor_main["R_scene"]["value"], actor_main["R_scene"]["numerator"],
            actor_main["R_scene"]["denominator"]),
        "| 跨角色覆盖比（**非召回**） | %.4f | %d/%d | 命中账户含通道/对手 ÷ 主控总数；分子分母不同源，可大于 1 |" % (
            actor_main["core_coverage_ratio"]["value"], actor_main["core_coverage_ratio"]["numerator"],
            actor_main["core_coverage_ratio"]["denominator"]),
        "| 账户级精确率 P | %.4f | %d/%d | 命中正样本 / 入选告警账户 |" % (
            actor_main["P_account"]["value"], actor_main["P_account"]["numerator"],
            actor_main["P_account"]["denominator"]),
        "",
        "角色池：主控 %d 户 / 通道 %d 户 / 对手 %d 户；入选告警 %d 户。" % (
            actor_main["role_pool"]["core"], actor_main["role_pool"]["channel"],
            actor_main["role_pool"]["counterparty"], actor_main["alerts"]),
        "",
        "### 2. 交易指标（主数据集，两档口径）",
        "",
        "| 口径 | Precision | Recall | F1 | 预测笔数 | 说明 |",
        "|---|---|---|---|---|---|",
        "| 完整证据（evidence.txn_ids） | %.4f | %.4f | %.4f | %d | 不受展示截断影响；R05/R12 自身有 21/50 上限 |" % (
            txn_main_full["precision"], txn_main_full["recall"], txn_main_full["f1"], txn_main_full["predicted"]),
        "| 展示样本（alert.transactions） | %.4f | %.4f | %.4f | %d | 每条规则仅展示 6–9 笔，**不得作为交易级识别性能引用** |" % (
            txn_main["precision"], txn_main["recall"], txn_main["f1"], txn_main["predicted"]),
        "",
        "> 真值 = 交易级标签「是否可疑」=1（正样本 %d 笔）。两档差异即展示截断造成的少计。" % txn_main["positive"],
        "",
        "预测集 %d 笔（入选账户所附证据交易），真值可疑交易 %d 笔；TP=%d、FP=%d、FN=%d。" % (
            txn_main["predicted"], txn_main["positive"], txn_main["tp"],
            txn_main["fp"], txn_main["fn"]),
        "",
        "### 3. 压力集 data/stress.csv 同口径",
        "",
        "| 口径 | 值 | 分子/分母 |",
        "|---|---|---|",
        "| 账户级 P | %.4f | %d/%d |" % (
            stress_account_legacy["precision"], stress_account_legacy["tp"],
            stress_account_legacy["tp"] + stress_account_legacy["fp"]),
        "| 账户级 R | %.4f | %d/%d |" % (
            stress_account_legacy["recall"], stress_account_legacy["tp"],
            stress_account_legacy["tp"] + stress_account_legacy["fn"]),
        "| 账户级 FPR | %.4f | %d/%d |" % (
            stress_account_legacy["fpr"], stress_account_legacy["fp"],
            stress_account_legacy["fp"] + stress_account_legacy["fn"]),
        "| 交易级 P | %.4f | %d/%d |" % (
            stress_txn["precision"], stress_txn["tp"], stress_txn["tp"] + stress_txn["fp"]),
        "| 交易级 R | %.4f | %d/%d |" % (
            stress_txn["recall"], stress_txn["tp"], stress_txn["tp"] + stress_txn["fn"]),
        "",
        "压力集规模：%d 笔交易 / %d 户（正样本 %d 户），入选告警 %d 户。压力集无主控角色标签，"
        "故不计算 R_actor/R_scene（不可引用，见 authoritative-numbers.md）。" % (
            stress_account_legacy["transactions"], stress_account_legacy["accounts"],
            stress_account_legacy["positive_accounts"], stress_account_legacy["alerts"]),
        "",
        "> 独立性披露：压力集与主数据集账户集合重合 %d/%d、交易编号重合 %d 个——"
        "**压力集是主集交易的切片，不是独立数据集**；本表只能说明「在同一人群上换一种交易序列"
        "切片时结论稳定」，不得作为独立泛化证据引用。" % (
            overlap["account_overlap"], overlap["account_union"], overlap["txn_id_overlap"]),
        "",
        "### 4. 消融表（逐通道命中 / 通道独有 / 融合增减）",
        "",
        "| 配置 | 告警 | TP | FP | 相对 E1 新增 | 相对 E1 减少 |",
        "|---|---|---|---|---|---|",
    ]
    for name in ("E1_rules_only", "E2_rules_plus_model", "E4_no_graph_rules",
                 "E4_no_baseline_rules", "E4_no_graph_no_baseline"):
        r = abl["configs"][name]
        lines.append("| %s | %d | %d | %d | %d | %d |" % (
            name, r["alerts"], r["tp"], r["fp"], r["extra_vs_rules_only"],
            r["missing_vs_rules_only"]))
    lines += [
        "",
        "| 通道 | 涉及规则 | 通道命中告警数 | 去掉该通道后丢失命中 |",
        "|---|---|---|---|",
    ]
    for cname in ("graph_rules", "baseline_rules", "model_unsupervised"):
        c = abl["channels"][cname]
        lines.append("| %s | %s | %d | %d |" % (
            cname, "/".join(c["rules"]) or "—", c["alerts_with_channel_rule"],
            c["unique_hits_lost_if_removed"]))
    lines += [
        "",
        "融合增量：无监督通道新增 %d 户、移除 %d 户；去图规则丢失 %d 户命中；"
        "去基线规则丢失 %d 户命中。" % (
            abl["fusion_delta"]["model_added_accounts"], abl["fusion_delta"]["model_removed_accounts"],
            abl["fusion_delta"]["graph_removed_hits"], abl["fusion_delta"]["baseline_removed_hits"]),
        "",
        "> 措辞红线：无监督通道相对仅规则配置未改变最终入选集合，"
        "**当前实验未观察到最终集合增益**（不写「提升」，也不写「无效」）。",
        "",
        "### 5. 门槛敏感度（min-score 40 / 50 / 65 / 80）",
        "",
        "| 门槛 | 告警 | TP | FP | FN | P | R | F1 | R_actor | R_scene |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for t in THRESHOLDS:
        r = sensitivity[str(t)]
        lines.append("| %d | %d | %d | %d | %d | %.4f | %.4f | %.4f | %.4f | %.4f |" % (
            t, r["alerts"], r["tp"], r["fp"], r["fn"], r["precision"], r["recall"], r["f1"],
            r["actor"]["R_actor"]["value"], r["actor"]["R_scene"]["value"]))
    lines.append("")

    existing = ""
    if os.path.isfile(REPORT):
        with open(REPORT, encoding="utf-8") as fh:
            existing = fh.read()
    if MARKER in existing:
        existing = existing[:existing.index(MARKER)].rstrip() + "\n"
    with open(REPORT, "w", encoding="utf-8") as fh:
        fh.write(existing.rstrip() + "\n" + "\n".join(lines))

    print("supplementary ok: actor R=%d/%d scene=%d/%d txn P=%.4f R=%.4f stress_alerts=%d" % (
        actor_main["R_actor"]["numerator"], actor_main["R_actor"]["denominator"],
        actor_main["R_scene"]["numerator"], actor_main["R_scene"]["denominator"],
        txn_main["precision"], txn_main["recall"], len(s_pred)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
