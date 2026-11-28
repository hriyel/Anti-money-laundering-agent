#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WP-2：zh_retail FN(104) 结构化归因 + T1 消融对比（只读诊断实验）。

分桶维度（计划 §4 WP-2）：
  分数段（<50 / 50–54 / ≥55）× 是否命中家庭群画像 × 截断归因（rank_score 截断 vs 降分 vs 均非）
分数 = 每户最佳可观测分：规则 recompute 分（有告警）> 模型单信号分（model_only）> 0。
截断归因：
  - rank_score 截断：有规则证据且分数 ≥ 50，但按降分前 rank_score 排序落在 Top-N（max_alerts）之外；
  - 降分压低：降分前分数 ≥ 50、降分后 < 50 且该降分改变了入列/排序结果；
  - 均非：无规则证据（规则盲区）或分数 < 50（门槛不足），与 T1 降分、Top-N 截断均无关。
合同护栏：E2 必须复现 89 告警 / TP67 / FP22 / FN104 / P0.7528 / R0.3918 / F1 0.5154
（±2e-3，与 scripts/selftest.py 同容差），且数据指纹命中 evaluate.BASELINE_FINGERPRINT，
否则立即 exit 1 报告差异——不改代码迁就。

用法：
    python3 experiments/recall/zh_fn_breakdown.py                  # 当前工作树
    python3 experiments/recall/zh_fn_breakdown.py --root /tmp/wt   # A/B：指向临时工作树
    python3 experiments/recall/zh_fn_breakdown.py --out fn.json    # 指定产物路径
产物：Markdown 表打印到 stdout + JSON（默认 experiments/recall/zh_fn_breakdown.json）。
不写任何受管文件；不修改 aml_lib/、data/、eval/、tests/、scripts/。
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import sys
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_ROOT = os.path.dirname(os.path.dirname(HERE))

# 与 scripts/selftest.py:249-255 相同的合同数字与容差
CONTRACT = {"alerts": 89, "tp": 67, "fp": 22, "fn": 104,
            "precision": 0.7528, "recall": 0.3918, "f1": 0.5154}
TOL = 2e-3
EVAL_OVERRIDES = {"max_alerts": 10000, "min_alert_score": 1}
QUEUE_MAX_ALERTS = 60          # 生产队列口径（T3 后 max_alerts=60）


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_eval_module(root: str):
    """从 root 树加载 eval/evaluate.py，保证 aml_lib 也解析到 root（A/B 用）。

    先清掉已缓存的 aml_lib/evaluate，再把 root 插到 sys.path[0]，
    这样 `from aml_lib.fusion import ...` 永远解析到 root 的副本。
    """
    for name in list(sys.modules):
        if name == "evaluate" or name == "aml_lib" or name.startswith("aml_lib."):
            del sys.modules[name]
    if root in sys.path:
        sys.path.remove(root)
    sys.path.insert(0, root)
    spec = importlib.util.spec_from_file_location(
        "evaluate", os.path.join(root, "eval", "evaluate.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules["evaluate"] = mod
    spec.loader.exec_module(mod)
    return mod


def score_band(score: float) -> str:
    if score < 50:
        return "<50"
    if score < 55:
        return "50-54"
    return ">=55"


def main() -> int:
    ap = argparse.ArgumentParser(description="zh_retail FN(104) 结构化归因（只读）")
    ap.add_argument("--root", default=DEFAULT_ROOT, help="代码树根（A/B 时指向临时工作树）")
    ap.add_argument("--data", default=None, help="交易流水（默认 root/data/zh_retail.csv）")
    ap.add_argument("--labels", default=None, help="账户标签（默认 root/data/zh_retail_account_labels.csv）")
    ap.add_argument("--out", default=None, help="JSON 产物路径（默认 root/experiments/recall/zh_fn_breakdown.json）")
    args = ap.parse_args()

    root = os.path.abspath(args.root)
    data_path = args.data or os.path.join(root, "data", "zh_retail.csv")
    labels_path = args.labels or os.path.join(root, "data", "zh_retail_account_labels.csv")
    out_path = args.out or os.path.join(root, "experiments", "recall", "zh_fn_breakdown.json")

    ev = load_eval_module(root)
    # aml_lib 必须在 evaluate 加载之后 import（沿用同一解析路径）
    from aml_lib.baseline import profile_accounts, KIND_FAMILY   # noqa: E402
    from aml_lib.features import build_features                  # noqa: E402
    try:
        from aml_lib.fusion import MIN_CONFIDENCE, downgrade_block_reason  # noqa: E402
    except ImportError:  # 665e67b^ 之前的树没有 T1 互斥约束：一律不禁降
        from aml_lib.baseline import MIN_CONFIDENCE  # noqa: E402

        def downgrade_block_reason(evids, p):  # noqa: E306
            return None
    from aml_lib.params import Params                            # noqa: E402
    from aml_lib.screen import screen                            # noqa: E402

    # ---- 基线指纹护栏 ----
    fp = ev.BASELINE_FINGERPRINT
    d_sha, l_sha = _sha256(data_path), _sha256(labels_path)
    fingerprint_ok = (d_sha == fp["data_sha256"] and l_sha == fp["labels_sha256"])

    # ---- 合同口径复算（与 eval/evaluate.py main 完全同参）----
    labels, label_report = ev.validate_labels(data_path, labels_path)
    p = Params(sensitivity="medium", min_alert_score=1, max_alerts=10000)
    res = screen(data=data_path, out_dir=None, write_files=False, write_ledger=False,
                 overrides=dict(EVAL_OVERRIDES), params=p)
    result = res.to_dict()
    e2 = ev.run_variant(result, labels, use_model=True, threshold=50)

    diffs = []
    for k in ("alerts", "tp", "fp", "fn"):
        if e2[k] != CONTRACT[k]:
            diffs.append(f"{k}: 实测 {e2[k]} ≠ 合同 {CONTRACT[k]}")
    for k in ("precision", "recall", "f1"):
        if abs(e2[k] - CONTRACT[k]) >= TOL:
            diffs.append(f"{k}: 实测 {e2[k]:.4f} ≠ 合同 {CONTRACT[k]:.4f}（容差 {TOL}）")

    print(f"# zh_retail FN 归因（root={root}）")
    print(f"- 数据指纹: {'命中' if fingerprint_ok else '未命中'}"
          f"（data {d_sha[:12]}… / labels {l_sha[:12]}…）")
    print(f"- 合同口径复算: 告警 {e2['alerts']} / TP {e2['tp']} / FP {e2['fp']} / FN {e2['fn']} /"
          f" P {e2['precision']:.4f} / R {e2['recall']:.4f} / F1 {e2['f1']:.4f}")
    if diffs:
        print("!! 合同护栏未通过，立即停止：")
        for d in diffs:
            print(f"   - {d}")
        json.dump({"root": root, "fingerprint_ok": fingerprint_ok, "e2": e2,
                   "contract_ok": False, "diffs": diffs},
                  open(out_path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        return 1
    if not fingerprint_ok:
        print("!! 数据指纹未命中 BASELINE_FINGERPRINT，立即停止（数据被改动，拒绝出结论）")
        return 1

    # ---- 画像与证据索引 ----
    bundle = build_features(res.dataset)
    profiles = profile_accounts(bundle, p)
    alert_by_acct = {a["account"]: a for a in result["alerts"]}
    model_only = result.get("model_only") or []
    mo_by_acct = {}
    for m in model_only:
        acct = m.get("account") or m.get("acct")
        if acct:
            mo_by_acct[acct] = m

    truth = {k for k, (v, _) in labels.items() if v}
    pred = {a for a, x in alert_by_acct.items() if ev.recompute(x) >= 50}
    fn_set = sorted(truth - pred)
    assert len(fn_set) == CONTRACT["fn"], f"FN 集 {len(fn_set)} ≠ {CONTRACT['fn']}"

    # 队列口径截断参照：全量告警按降分前分数排序取 Top-60
    def pre_score(a):
        return a.get("rank_score", ev.recompute(a))

    ranked = sorted(alert_by_acct.values(), key=lambda a: (-pre_score(a), a["account"]))
    queue_top = {a["account"] for a in ranked[:QUEUE_MAX_ALERTS]}
    truncated = [a for a in ranked[QUEUE_MAX_ALERTS:]]   # 队列口径下被 Top-N 截断的告警
    truncated_tp = [a["account"] for a in truncated if a["account"] in truth]

    # ---- 逐户归因 ----
    rows = []
    for acct in fn_set:
        a = alert_by_acct.get(acct)
        mo = mo_by_acct.get(acct)
        if a is not None:
            s_rule = ev.recompute(a)
            best, source = s_rule, "规则证据"
            evids = [{"rule_id": e["rule_id"], "score": e["score"],
                      "metrics": e.get("metrics") or {}} for e in a["evidence"]]
        elif mo is not None:
            best = float(mo.get("risk_score", 69))
            source = "模型单信号"
            evids = []
        else:
            best, source, evids = 0.0, "零信号", []

        prof = profiles.get(acct)
        fam_hit = (prof is not None and prof.kind == KIND_FAMILY
                   and prof.confidence >= MIN_CONFIDENCE)

        # 截断归因三分桶
        if a is not None and pre_score(a) >= 50 and acct not in queue_top:
            cause = "rank_score截断"
        elif a is not None and ev.recompute(a) < 50:
            cause = "门槛不足(<50)"
        elif a is not None:
            cause = "降分压低"      # 理论不可达：pred 由 recompute（不含降分）决定
        elif mo is not None:
            cause = "模型单信号未入列(无规则证据)"
        else:
            cause = "规则盲区(零信号)"

        # T1 反事实：若该户有证据，降分是否会被 T1 禁止（只影响展示分，不影响 pred）
        if evids:
            ev_objs = [SimpleNamespace(rule_id=e["rule_id"], metrics=e.get("metrics") or {}) for e in evids]
            block = downgrade_block_reason(ev_objs, p)
        else:
            block = "不适用(无证据)"
        downgraded = (a is not None and a.get("normal_context") is not None)

        rows.append({
            "account": acct,
            "pattern": labels[acct][1],
            "best_score": best,
            "score_source": source,
            "band": score_band(best),
            "family_profile_hit": fam_hit,
            "profile_kind": prof.kind if prof is not None else None,
            "cause": cause,
            "downgraded_in_output": downgraded,
            "t1_block_reason": block if isinstance(block, str) else (block or "无(允许降分)"),
            "in_queue_top60": acct in queue_top,
        })

    # ---- 分布表：分数段 × 家庭群画像 × 截断归因 ----
    table, band_totals, cause_totals = {}, {}, {}
    for r in rows:
        key = (r["band"], "命中" if r["family_profile_hit"] else "未命中", r["cause"])
        table[key] = table.get(key, 0) + 1
        band_totals[r["band"]] = band_totals.get(r["band"], 0) + 1
        cause_totals[r["cause"]] = cause_totals.get(r["cause"], 0) + 1

    print(f"\n## FN 分桶表（分数段 × 家庭群画像 × 截断归因，合计 {len(rows)} = 104）\n")
    print("| 分数段 | 家庭群画像 | 截断归因 | FN 数 |")
    print("|---|---|---|---|")
    for (band, fam, cause) in sorted(table):
        print(f"| {band} | {fam} | {cause} | {table[(band, fam, cause)]} |")
    print(f"\n- 分数段小计: {band_totals}")
    print(f"- 截断归因小计: {cause_totals}")
    print(f"- 分数来源小计: "
          f"{ {s: sum(1 for r in rows if r['score_source'] == s) for s in ('规则证据', '模型单信号', '零信号')} }")
    n_fam = sum(1 for r in rows if r["family_profile_hit"])
    print(f"- 家庭群画像命中: {n_fam} / {len(rows)}")

    print(f"\n## 队列口径（max_alerts={QUEUE_MAX_ALERTS}）Top-N 截断参照\n")
    print(f"- 全量告警 {len(ranked)} 条（= pred {len(pred)}）；Top-{QUEUE_MAX_ALERTS} 之外被 rank_score 截断 "
          f"{len(truncated)} 条，其中正样本 {len(truncated_tp)} 户")
    print("  → Top-N 截断压掉的是这 {} 个（若有），不是 104 个 FN 里的户".format(len(truncated_tp)))

    # T1 消融暴露面（89 告警中画像降分/禁降分的分布，只影响展示分与级别）
    exposure = {"被降分": 0, "T1禁降": 0, "无画像": 0, "降分不适用(无证据)": 0}
    downgraded_accounts = []
    for a in alert_by_acct.values():
        ev_objs = [SimpleNamespace(rule_id=e["rule_id"], metrics=e.get("metrics") or {}) for e in a["evidence"]]
        block = downgrade_block_reason(ev_objs, p)
        prof = profiles.get(a["account"])
        if a.get("normal_context") is not None:
            exposure["被降分"] += 1
            downgraded_accounts.append(a["account"])
        elif block:
            exposure["T1禁降"] += 1
        elif prof is None or prof.confidence < MIN_CONFIDENCE:
            exposure["无画像"] += 1
        else:
            exposure["降分不适用(无证据)"] += 1
    print(f"\n## T1 消融暴露面（{len(alert_by_acct)} 告警中）\n")
    print(f"- {exposure}")
    print(f"- 被降分账户: {sorted(downgraded_accounts)}")

    payload = {
        "root": root,
        "data": data_path,
        "labels": labels_path,
        "fingerprint_ok": fingerprint_ok,
        "contract_ok": True,
        "e2": e2,
        "fn_total": len(rows),
        "buckets": [{"band": b, "family": f, "cause": c, "n": n}
                    for (b, f, c), n in sorted(table.items())],
        "band_totals": band_totals,
        "cause_totals": cause_totals,
        "family_hit": n_fam,
        "queue": {"max_alerts": QUEUE_MAX_ALERTS, "total_alerts": len(ranked),
                  "truncated": len(truncated), "truncated_tp": truncated_tp},
        "t1_exposure": exposure,
        "rows": rows,
    }
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    print(f"\nJSON → {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
