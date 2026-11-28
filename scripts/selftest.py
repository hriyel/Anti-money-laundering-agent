#!/usr/bin/env python3
"""机械自测：为评价 agent 生成可复现的证据包与闸门分。

设计原则：
1. 只做事实层检查（测试通过、契约数字、性能预算、源码不变量），不做主观打分；
2. 每项检查独立、可复现，失败时给出实际值而不是只说「失败」；
3. score_hint 只是闸门：满分也只代表「事实层无误」，不代表质量优秀。

用法：
    python3 scripts/selftest.py              # 全量
    python3 scripts/selftest.py --skip-zh    # 跳过 zh_retail 合同（省时）
    python3 scripts/selftest.py --json PATH  # 自定义 JSON 输出路径

产物：
    eval/selftest/latest.json  机器可读证据包（schema aml-selftest/1.0）
    eval/selftest/latest.md    人类可读摘要

退出码：全部必需项通过 → 0，否则 1。
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # 允许直接以脚本方式运行并 import aml_lib
    sys.path.insert(0, str(ROOT))
PY = sys.executable
OUT_DIR = ROOT / "eval" / "selftest"
SCHEMA = "aml-selftest/1.0"

# 权重合计 100；required=True 的检查构成闸门。
WEIGHTS = {
    "unit_tests": (15, True, "全量单元测试通过"),
    "demo_contract": (12, True, "现场演示 data/live.csv 保持 1,199 笔 / 57 户 / 9 告警"),
    "real_queue": (13, True, "real_120k 人工队列 60 告警、TP30、FN0"),
    "real_full_scope": (10, True, "real_120k 全量口径 136 告警、TP30、召回 1.000"),
    "zh_retail": (10, True, "zh_retail 合同 89 告警 / P0.7528 / R0.3918 / F1 0.5154"),
    "caliber_section": (10, True, "报告含 3.1 指标口径声明且双口径并列"),
    "mutex_constraint": (10, True, "降分互斥约束生效（结构类/互斥≥2/ρ≥阈值均禁止降分）"),
    "cycle_bonus": (5, False, "R06 环形成员加成 +12 且在 fuse 与 recompute 两侧同源"),
    "scenes_coverage": (10, True, "--scenes S01–S12 可生成全部 12 类手法"),
    "perf_budget": (5, True, "real_120k 端到端 ≤ 30s"),
}

CHECKS: List[Dict[str, object]] = []


def record(cid: str, status: str, detail: str, evidence: Optional[Dict] = None) -> None:
    weight, required, name = WEIGHTS[cid]
    CHECKS.append({
        "id": cid,
        "name": name,
        "weight": weight,
        "required": required,
        "status": status,
        "detail": detail,
        "evidence": evidence or {},
    })
    mark = {"pass": "PASS", "fail": "FAIL", "skip": "SKIP"}[status]
    print(f"[{mark}] {cid:<16} {detail}")


def run(cmd: Sequence[str], timeout: int = 900) -> subprocess.CompletedProcess:
    return subprocess.run(
        list(cmd), cwd=str(ROOT), capture_output=True, text=True, timeout=timeout,
        env={**os.environ, "PYTHONPATH": str(ROOT), "PYTHONIOENCODING": "utf-8"},
    )


def newest(pattern: str, root: Path) -> Optional[Path]:
    items = sorted(root.glob(pattern))
    return items[-1] if items else None


def screen(data: str, out_dir: Path, labels: Optional[str] = None,
           extra: Sequence[str] = ()) -> (Dict, float):
    cmd = [PY, "-m", "aml_lib.cli", "screen", "--data", data, "--out", str(out_dir), "--no-ledger"]
    if labels:
        cmd += ["--labels", labels]
    cmd += list(extra)
    t0 = time.perf_counter()
    p = run(cmd)
    elapsed = time.perf_counter() - t0
    if p.returncode != 0:
        raise RuntimeError(f"screen 失败（{p.returncode}）：{(p.stderr or p.stdout)[-600:]}")
    js = newest("aml_report_*.json", out_dir)
    if js is None:
        raise RuntimeError("未找到报告 JSON")
    return json.loads(js.read_text(encoding="utf-8")), elapsed


LABEL_KEYS = ("账号", "账户", "account", "account_id", "acct")
VALUE_KEYS = ("是否可疑", "label", "suspicious", "is_suspicious", "是否异常")
POSITIVE = {"1", "y", "yes", "true", "是", "可疑", "1.0"}
NEGATIVE = {"0", "n", "no", "false", "否", "正常", "0.0", ""}


def load_account_labels(path: str) -> Dict[str, bool]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
    if not rows:
        raise RuntimeError(f"标签表为空：{path}")
    header = [h.strip() for h in rows[0].keys()]
    acct_key = next((h for h in header if h.lower() in LABEL_KEYS), None)
    val_key = next((h for h in header if h.lower() in VALUE_KEYS), None)
    if not acct_key or not val_key:
        raise RuntimeError(f"标签表缺列：{path} -> {header}")
    out: Dict[str, bool] = {}
    for row in rows:
        acct = (row.get(acct_key) or "").strip()
        if not acct:
            continue
        raw = (row.get(val_key) or "").strip().lower()
        if raw in POSITIVE:
            out[acct] = True
        elif raw in NEGATIVE:
            out.setdefault(acct, False)
        else:
            out.setdefault(acct, False)
    return out


def prf(pred: Sequence[str], truth: Dict[str, bool]) -> Dict[str, float]:
    pset, tset = set(pred), {a for a, v in truth.items() if v}
    tp = len(pset & tset)
    fp = len(pset - tset)
    fn = len(tset - pset)
    return {
        "alerts": len(pset), "tp": tp, "fp": fp, "fn": fn,
        "precision": round(tp / len(pset), 4) if pset else 0.0,
        "recall": round(tp / len(tset), 4) if tset else 0.0,
    }


# ---------------------------------------------------------------- checks
def check_unit_tests() -> None:
    p = run([PY, "-m", "unittest", "discover", "-s", "tests"])
    blob = (p.stdout or "") + (p.stderr or "")
    m = re.search(r"Ran (\d+) tests?", blob)
    ran = int(m.group(1)) if m else 0
    ok = p.returncode == 0 and "OK" in blob and ran > 0
    tail = [ln for ln in blob.strip().splitlines() if ln.strip()][-3:]
    record("unit_tests", "pass" if ok else "fail",
           f"Ran {ran} tests, {'OK' if ok else 'FAIL'}（exit {p.returncode}）",
           {"tests": ran, "tail": tail})


def check_demo() -> None:
    out = Path(tempfile.mkdtemp(prefix="st_demo_"))
    try:
        d, _ = screen("data/live.csv", out)
        s = d["summary"]
        got = {"transactions": s.get("total_transactions"), "accounts": s.get("screened_accounts"),
               "alerts": len(d.get("alerts") or [])}
        ok = got == {"transactions": 1199, "accounts": 57, "alerts": 9}
        record("demo_contract", "pass" if ok else "fail",
               f"{got['transactions']} 笔 / {got['accounts']} 户 / {got['alerts']} 告警（契约 1,199 / 57 / 9）",
               {"got": got, "expected": {"transactions": 1199, "accounts": 57, "alerts": 9}})
    except Exception as e:  # noqa: BLE001
        record("demo_contract", "fail", f"执行异常：{e}")
    finally:
        shutil.rmtree(out, ignore_errors=True)


def check_real() -> None:
    out = Path(tempfile.mkdtemp(prefix="st_real_"))
    labels_path = "data/real_like/real_120k_account_labels.csv"
    try:
        d, elapsed = screen("data/real_like/real_120k.csv", out, labels=labels_path)
        alerts = d.get("alerts") or []
        pred = [a.get("account") for a in alerts if a.get("account")]
        truth = load_account_labels(labels_path)
        m = prf(pred, truth)
        want = {"alerts": 60, "tp": 30, "fp": 30, "fn": 0}
        ok_queue = all(m[k] == v for k, v in want.items()) and m["recall"] >= 0.999
        record("real_queue", "pass" if ok_queue else "fail",
               f"队列 {m['alerts']} 告警 / TP{m['tp']} FP{m['fp']} FN{m['fn']} / "
               f"P{m['precision']:.3f} R{m['recall']:.3f}",
               {"metrics": m, "expected": want, "elapsed_seconds": round(elapsed, 3)})
        record("perf_budget", "pass" if elapsed <= 30 else "fail",
               f"端到端 {elapsed:.2f}s（预算 ≤30s，指南 T7 目标）",
               {"elapsed_seconds": round(elapsed, 3), "budget_seconds": 30})
        md = newest("aml_report_*.md", out)
        if md is None:
            record("caliber_section", "fail", "未生成 Markdown 报告")
        else:
            text = md.read_text(encoding="utf-8")
            need = ["### 3.1 指标口径声明", "人工队列（本次报告）", "全量（阈值 1、不截断）"]
            missing = [n for n in need if n not in text]
            row_ok = "| 60 | 30 | 30 | 0 | 0.500 | 1.000 |" in text.replace("  ", " ")
            record("caliber_section", "pass" if not missing and row_ok else "fail",
                   "3.1 口径声明齐全且队列行为 60/30/30/0/0.500/1.000" if not missing and row_ok
                   else f"缺少：{missing or '队列指标行'}",
                   {"missing": missing, "queue_row_ok": row_ok})
    except Exception as e:  # noqa: BLE001
        record("real_queue", "fail", f"执行异常：{e}")
        record("perf_budget", "fail", "real_120k 未跑通，性能无从测起")
        record("caliber_section", "fail", "real_120k 未跑通，报告未生成")
    finally:
        shutil.rmtree(out, ignore_errors=True)


def eval_dataset(data: str, labels: str) -> Dict:
    out = Path(tempfile.mkdtemp(prefix="st_eval_"))
    try:
        p = run([PY, "eval/evaluate.py", "--data", data, "--labels", labels, "--out", str(out)])
        js = out / "eval_results.json"
        if p.returncode != 0 or not js.exists():
            raise RuntimeError(f"evaluate 失败（{p.returncode}）：{(p.stderr or p.stdout)[-600:]}")
        return json.loads(js.read_text(encoding="utf-8"))
    finally:
        shutil.rmtree(out, ignore_errors=True)


def check_real_full() -> None:
    try:
        d = eval_dataset("data/real_like/real_120k.csv", "data/real_like/real_120k_account_labels.csv")
        e = d["experiments"]["E1_rules_only"]
        ok = e["alerts"] == 136 and e["tp"] == 30 and e["fn"] == 0 and e["recall"] >= 0.999
        record("real_full_scope", "pass" if ok else "fail",
               f"全量 {e['alerts']} 告警 / TP{e['tp']} FP{e['fp']} FN{e['fn']} / R{e['recall']:.3f}（期望 136/30/106/0）",
               {"experiment": e, "timings": d.get("timings", {})})
    except Exception as e:  # noqa: BLE001
        record("real_full_scope", "fail", f"执行异常：{e}")


def check_zh(skip: bool) -> None:
    if skip:
        record("zh_retail", "skip", "已按 --skip-zh 跳过")
        return
    try:
        d = eval_dataset("data/zh_retail.csv", "data/zh_retail_account_labels.csv")
        e = d["experiments"]["E1_rules_only"]
        ok = (e["alerts"] == 89 and e["tp"] == 67 and abs(e["precision"] - 0.7528) < 2e-3
              and abs(e["recall"] - 0.3918) < 2e-3 and abs(e["f1"] - 0.5154) < 2e-3)
        record("zh_retail", "pass" if ok else "fail",
               f"{e['alerts']} 告警 / TP{e['tp']} FP{e['fp']} FN{e['fn']} / "
               f"P{e['precision']:.4f} R{e['recall']:.4f} F1 {e['f1']:.4f}（合同 89 / 0.7528 / 0.3918 / 0.5154）",
               {"experiment": e})
    except Exception as e:  # noqa: BLE001
        record("zh_retail", "fail", f"执行异常：{e}")


def check_mutex() -> None:
    try:
        from aml_lib.fusion import downgrade_block_reason  # noqa: WPS433
        from aml_lib.params import Params  # noqa: WPS433
        from aml_lib.rules import Evidence  # noqa: WPS433

        p = Params()

        def ev(rule: str, ratio: float = 0.0) -> Evidence:
            return Evidence(rule_id=rule, rule_name=rule, pattern=rule, account="A",
                            score=50, facts=[], metrics={"ratio": ratio} if ratio else {})

        cases = {
            "R01+R05(ρ0.5)": [ev("R01"), ev("R05", 0.5)],
            "R06 单独": [ev("R06")],
            "R05 单条 ρ≥阈值": [ev("R05", min(0.99, p.fast_out_ratio + 0.05))],
        }
        blocked = {k: downgrade_block_reason(v, p) for k, v in cases.items()}
        allow = downgrade_block_reason([ev("R05", max(0.0, p.fast_out_ratio - 0.3))], p)
        ok = all(blocked.values()) and allow is None
        record("mutex_constraint", "pass" if ok else "fail",
               "四类禁止降分判据均生效，弱规则单条仍可降分" if ok
               else f"互斥约束未全部生效：{blocked} / 允许降分={allow!r}",
               {"blocked": blocked, "allowed_weak": allow})
    except Exception as e:  # noqa: BLE001
        record("mutex_constraint", "fail", f"执行异常：{e}")


def check_cycle_bonus() -> None:
    try:
        from aml_lib.fusion import CYCLE_MEMBER_BONUS  # noqa: WPS433
        fuse_src = (ROOT / "aml_lib" / "fusion.py").read_text(encoding="utf-8")
        eval_src = (ROOT / "eval" / "evaluate.py").read_text(encoding="utf-8")
        fuse_uses = "CYCLE_MEMBER_BONUS" in fuse_src and "e.rule_id == \"R06\"" in fuse_src
        recompute_uses = "CYCLE_MEMBER_BONUS" in eval_src
        ok = CYCLE_MEMBER_BONUS == 12 and fuse_uses and recompute_uses
        record("cycle_bonus", "pass" if ok else "fail",
               f"加成常量 {CYCLE_MEMBER_BONUS}，fuse 使用={fuse_uses}，recompute 同步={recompute_uses}",
               {"bonus": CYCLE_MEMBER_BONUS, "fuse": fuse_uses, "recompute": recompute_uses})
    except Exception as e:  # noqa: BLE001
        record("cycle_bonus", "fail", f"执行异常：{e}")


def check_scenes() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="st_scenes_"))
    codes = ",".join(f"S{i:02d}" for i in range(1, 13))
    try:
        p = run([PY, "scripts/gen_live_case.py", "--real", "--rows", "4000",
                 "--scenes", codes, "--out", str(tmp / "case.csv"),
                 "--labels-dir", str(tmp), "--quiet"])
        if p.returncode != 0:
            raise RuntimeError((p.stderr or p.stdout)[-500:])
        lab = newest("*account_labels.csv", tmp)
        if lab is None:
            raise RuntimeError("未生成账户标签")
        with open(lab, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        key = next((k for k in rows[0] if k.strip() in ("场景编号", "scene", "场景代码")), None)
        if key is None:
            raise RuntimeError(f"标签表无场景列：{list(rows[0])}")
        got = sorted({(r.get(key) or "").strip() for r in rows} - {""})
        want = [f"S{i:02d}" for i in range(1, 13)]
        ok = got == want
        record("scenes_coverage", "pass" if ok else "fail",
               f"生成 {len(got)} 类手法：{','.join(got) if len(got) <= 12 else len(got)}",
               {"got": got, "expected": want, "accounts": len(rows)})
    except Exception as e:  # noqa: BLE001
        record("scenes_coverage", "fail", f"执行异常：{e}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- main
def git_commit() -> str:
    try:
        p = run(["git", "rev-parse", "--short", "HEAD"], timeout=30)
        return p.stdout.strip() if p.returncode == 0 else "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"


def main() -> int:
    ap = argparse.ArgumentParser(description="aml-comp 机械自测（评价 agent 证据包）")
    ap.add_argument("--skip-zh", action="store_true", help="跳过 zh_retail 合同")
    ap.add_argument("--json", default=str(OUT_DIR / "latest.json"), help="JSON 输出路径")
    args = ap.parse_args()

    t0 = time.perf_counter()
    print("== aml-comp 机械自测 ==")
    check_unit_tests()
    check_demo()
    check_real()
    check_real_full()
    check_zh(args.skip_zh)
    check_mutex()
    check_cycle_bonus()
    check_scenes()
    runtime = time.perf_counter() - t0

    total = sum(w for w, _, _ in WEIGHTS.values())
    earned = sum(c["weight"] for c in CHECKS if c["status"] == "pass")
    gate = all(c["status"] == "pass" for c in CHECKS if c["required"])
    score = round(earned / total * 100) if total else 0
    report = {
        "schema": SCHEMA,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "git_commit": git_commit(),
        "environment": {"python": platform.python_version(), "platform": platform.platform()},
        "score_hint": score,
        "weights_total": total,
        "weights_earned": earned,
        "gate_passed": gate,
        "runtime_seconds": round(runtime, 2),
        "checks": CHECKS,
        "interpretation": {
            "score_hint": "只作闸门，不作总分；满分仅表示事实层无误",
            "gate_passed": "全部 required 检查通过",
            "cap_rule": "score_hint < 100 → 评价总分上限 70；score_hint < 85 → 上限 55",
        },
    }

    out_path = Path(args.json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = ["# aml-comp 机械自测报告", "",
             f"- 生成时间：{report['generated_at']}",
             f"- 提交：`{report['git_commit']}`",
             f"- 闸门：{'通过' if gate else '未通过'}；得分（证据层）：{score}/100",
             f"- 耗时：{runtime:.1f}s", "",
             "| 检查项 | 权重 | 状态 | 证据 |", "|---|---|---|---|"]
    for c in CHECKS:
        lines.append(f"| {c['id']} | {c['weight']} | {c['status']} | {c['detail']} |")
    lines += ["", "> score_hint 只是事实层闸门：满分不代表方案优秀，只代表数字与契约无误。"]
    md_path = out_path.with_suffix(".md")
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(f"\n闸门：{'通过' if gate else '未通过'}  score_hint={score}/100  用时 {runtime:.1f}s")
    print(f"产物：{out_path}\n      {md_path}")
    return 0 if gate else 1


if __name__ == "__main__":
    sys.exit(main())
