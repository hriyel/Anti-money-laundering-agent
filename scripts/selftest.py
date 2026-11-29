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
import hashlib
import importlib.util
import json
import math
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Dict, List, Optional, Sequence
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # 允许直接以脚本方式运行并 import aml_lib
    sys.path.insert(0, str(ROOT))
PY = sys.executable
OUT_DIR = ROOT / "eval" / "selftest"
SCHEMA = "aml-selftest/1.0"

# ---- 契约常量单一事实源（WP-10 L2 断言连动治理，与 CYCLE_MEMBER_BONUS 单源同款）----
# live.csv 技能包 smoke 分布期望：告警数与高/中/低配比。契约数字变更只改这一处；
# WEIGHTS 描述、check_skill_copy_sync 断言、摘要全部从这里取值，禁止各处写死字面量
# （游离字面量由 find_stray_live_literals 扫描 + tests/test_wp10_guard.py 判红）。
LIVE_SMOKE_EXPECTED = {"alerts": 9, "高": 5, "中": 2, "低": 2}

# T5 时间戳抖动阈值（WP-10.4 多 seed 校准后收紧，禁止放宽区间迁就测试）。
# 生成参数（中位 40min、sigma=0.6）≠ 样本统计量：8 seed 实测中位 60.0–61.2min、
# ln_sd 0.899–0.994（原单样本 61.2/0.949），带取覆盖全部 seed 的紧界并留余量。
TS_MEDIAN_BAND = (50.0, 70.0)   # 旧带 20–80（收紧）
TS_LN_SD_BAND = (0.8, 1.1)     # 旧带 0.4–1.4（收紧）
TS_SEEDS = (20261230, 20261231, 20261232, 20261233, 20261234)  # ≥5 个 seed 逐个过带

# 护栏余量语义（WP-10.1/10.2）：告警线 = Top-N − GUARD_MARGIN_MIN，要求余量 ≥ 2，
# 禁止为绿灯放宽。
GUARD_MARGIN_MIN = 2


def live_smoke_expectation_text() -> str:
    e = LIVE_SMOKE_EXPECTED
    return f"{e['alerts']} 告警（高{e['高']}/中{e['中']}/低{e['低']}）"


def live_smoke_expectation() -> Dict[str, int]:
    """技能包 smoke 期望取值口（check_skill_copy_sync 唯一取值来源）。"""
    return dict(LIVE_SMOKE_EXPECTED)


# 权重合计 100；required=True 的检查构成闸门。
# WP-1 新增 skill_copy_sync（10 分），由既有 10 项各抽 1 分调平（见 docs/评价方案与自测说明.md 4.2）。
# WP-4 新增 ts_dist/tail_rank_guard（各 5 分）并把 cycle_bonus 改为行为级对拍，由大项各抽 1–2 分调平，合计仍 100。
WEIGHTS = {
    "unit_tests": (12, True, "全量单元测试通过"),
    "demo_contract": (11, True, "现场演示 data/live.csv 保持 1,199 笔 / 57 户 / 9 告警"),
    "real_queue": (10, True, "real_120k 人工队列 60 告警、TP30、FN0"),
    "real_full_scope": (8, True, "real_120k 全量口径 140 告警、TP30、召回 1.000（R13 后 FP+4 已仲裁接受，见 WP-8 报告偏差 1）"),
    "zh_retail": (8, True, "zh_retail 合同 192 告警 / P0.8854 / R0.9942 / F1 0.9366（R13 补盲后，2026-11-28 WP-8）"),
    "caliber_section": (8, True, "报告含 3.1 指标口径声明且双口径并列"),
    "mutex_constraint": (8, True, "降分互斥约束生效（结构类/互斥≥2/ρ≥阈值均禁止降分）"),
    "cycle_bonus": (4, False, "R06 环形成员加成：fuse A/B 分差恰为常量 12 且与 recompute 对拍一致"),
    "scenes_coverage": (8, True, "--scenes S01–S12 可生成全部 12 类手法"),
    "perf_budget": (4, True, "real_120k 端到端 ≤ 30s"),
    "skill_copy_sync": (9, True, f"技能包副本与 aml_lib 逐文件一致，且技能包入口 smoke 输出 {live_smoke_expectation_text()}"),
    "ts_dist": (5, True, f"T5 时间戳抖动：{len(TS_SEEDS)} seed 窗内相邻间隔中位 "
                f"{TS_MEDIAN_BAND[0]:.0f}–{TS_MEDIAN_BAND[1]:.0f} 分钟、"
                f"ln_sd {TS_LN_SD_BAND[0]}–{TS_LN_SD_BAND[1]}、取值 >20、截断边界点质量在场"),
    "tail_rank_guard": (5, True, "real_120k 真可疑末位截断排名 ≤ 60，且余量 ≥ 2 连续两次越线判红（R=1.000 余量护栏 + WP-10 漂移记录）"),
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
    sm = re.search(r"skipped=(\d+)", blob)
    skipped = int(sm.group(1)) if sm else 0
    # 基线段：unittest 一旦出现 skip（基线指纹未命中→指标断言被跳过）即判红，防止静默跳过溜过闸门
    ok = p.returncode == 0 and "OK" in blob and ran > 0 and skipped == 0
    tail = [ln for ln in blob.strip().splitlines() if ln.strip()][-3:]
    detail = f"Ran {ran} tests, {'OK' if ok else 'FAIL'}（exit {p.returncode}）"
    if skipped:
        detail += f"；skip={skipped}（基线断言被跳过→判红）"
    record("unit_tests", "pass" if ok else "fail", detail,
           {"tests": ran, "skipped": skipped, "tail": tail})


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
        ok = e["alerts"] == 140 and e["tp"] == 30 and e["fn"] == 0 and e["recall"] >= 0.999
        record("real_full_scope", "pass" if ok else "fail",
               f"全量 {e['alerts']} 告警 / TP{e['tp']} FP{e['fp']} FN{e['fn']} / R{e['recall']:.3f}（期望 140/30/110/0）",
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
        ok = (e["alerts"] == 192 and e["tp"] == 170 and abs(e["precision"] - 0.8854) < 2e-3
              and abs(e["recall"] - 0.9942) < 2e-3 and abs(e["f1"] - 0.9366) < 2e-3)
        record("zh_retail", "pass" if ok else "fail",
               f"{e['alerts']} 告警 / TP{e['tp']} FP{e['fp']} FN{e['fn']} / "
               f"P{e['precision']:.4f} R{e['recall']:.4f} F1 {e['f1']:.4f}（合同 192 / 0.8854 / 0.9942 / 0.9366）",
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


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _ts_stats(rows) -> Dict[str, object]:
    """同账户相邻笔间隔（≤240 分钟 = T5 截断窗内）的行为级统计。"""
    by: Dict[str, List[datetime]] = {}
    for r in rows:
        by.setdefault(r[3], []).append(datetime.strptime(r[1], "%Y-%m-%d %H:%M:%S"))
    gaps: List[float] = []
    for ts in by.values():
        ts.sort()
        for a, b in zip(ts, ts[1:]):
            g = (b - a).total_seconds() / 60
            if 1 <= g <= 240:
                gaps.append(g)
    gaps.sort()
    n = len(gaps)
    return {
        "window_gaps": n,
        "median_min": round(statistics.median(gaps), 1) if gaps else -1.0,
        "distinct_minutes": len({int(x) for x in gaps}),
        "ln_sd": round(statistics.stdev([math.log(x) for x in gaps]), 3) if n > 2 else -1.0,
        "max_gap_min": round(gaps[-1], 1) if gaps else -1.0,
    }


def _t_atom_probe(glc, n: int = 8000) -> Dict[str, int]:
    """截断边界行为检验：直接抽 _t()（span=1 消日偏移），看 d = t - m0。

    jitter 截断到 240 分钟（4 整点）会在 d ≡ 0 (mod 60) 处留下点质量
    （连续分布没有精确 240.0 的原子）；均匀化实现该原子必然消失。"""
    g = glc.Gen(20261230)
    m0 = datetime(2026, 3, 1, 0, 0, 0)
    hits = 0
    for _ in range(n):
        d = (g._t(m0, 1) - m0).total_seconds() / 60
        if abs(d - round(d)) < 1e-6 and int(round(d)) % 60 == 0:
            hits += 1
    return {"samples": n, "truncation_atom_hits": hits}


def _uniform_t(self, m0: datetime, span: int = 30) -> datetime:
    """负向探针注入：_t() 改回均匀分布（分钟抹平），不动生成器文件。"""
    base = m0 + timedelta(days=self.rng.randint(0, max(0, span - 1)),
                          hours=self.rng.randint(7, 21))
    return base + timedelta(minutes=self.rng.uniform(0, 60))


def _ts_assert(stats: Dict[str, object], atom: Dict[str, int]) -> bool:
    """WP-10.4 校准阈值（TS_MEDIAN_BAND/TS_LN_SD_BAND 单源，收紧非放宽）。"""
    return (stats["window_gaps"] >= 30
            and TS_MEDIAN_BAND[0] <= stats["median_min"] <= TS_MEDIAN_BAND[1]
            and stats["distinct_minutes"] > 20
            and TS_LN_SD_BAND[0] <= stats["ln_sd"] <= TS_LN_SD_BAND[1]
            and atom["truncation_atom_hits"] >= 1)


def check_ts_dist() -> None:
    """WP-4/WP-10.4：T5 时间戳抖动行为级分布检验（多 seed 校准）。

    样本 = 默认生成器 build_real 出的新样本；population = 同账户相邻笔间隔 ≤240min
    （T5 截断窗内）。生成参数（中位 40min、sigma=0.6）≠ 样本统计量（多 seed 实测
    中位 60.0–61.2min、ln_sd 0.899–0.994，原单样本 61.2/0.949）；阈值按样本统计量
    校准收紧至 TS_MEDIAN_BAND/TS_LN_SD_BAND。断言：≥5 个 seed 每个都过带
    （中位/ln_sd/取值 >20/窗内样本数），且截断边界点质量在场。
    负向探针：_t() 进程内改回均匀分布（0–60 分钟抹平）→ 检查必须 fail，还原后 pass。"""
    try:
        glc = _load_module("aml_gen_live_case", ROOT / "scripts" / "gen_live_case.py")
        atom = _t_atom_probe(glc)
        seed_stats: List[Dict[str, object]] = []
        all_ok = True
        for seed in TS_SEEDS:
            rows = glc.build_real(seed, 0.01, 6, days=120,
                                  target_rows=3000, scenes=glc.DEFAULT_SCENES).rows
            st_seed = _ts_stats(rows)
            ok_seed = _ts_assert(st_seed, atom)
            all_ok = all_ok and ok_seed
            seed_stats.append({"seed": seed, **st_seed, "ok": ok_seed})
        medians = [s["median_min"] for s in seed_stats]
        lns = [s["ln_sd"] for s in seed_stats]
        with mock.patch.object(glc.Gen, "_t", _uniform_t):
            probe_rows = glc.build_real(20261231, 0.01, 6, days=120,
                                        target_rows=3000, scenes=glc.DEFAULT_SCENES).rows
            probe_stats = _ts_stats(probe_rows)
            probe_atom = _t_atom_probe(glc)
        probe_ok = _ts_assert(probe_stats, probe_atom)
        detected = not probe_ok
        record("ts_dist", "pass" if (all_ok and detected) else "fail",
               f"{len(TS_SEEDS)} seed 中位 {min(medians)}–{max(medians)}min"
               f"（带 {TS_MEDIAN_BAND[0]:.0f}–{TS_MEDIAN_BAND[1]:.0f}），"
               f"ln_sd {min(lns)}–{max(lns)}（带 {TS_LN_SD_BAND[0]}–{TS_LN_SD_BAND[1]}），"
               f"窗内 n≥{min(s['window_gaps'] for s in seed_stats)}、取值 >20、"
               f"截断原子 {atom['truncation_atom_hits']}/8000（要求 ≥1）；"
               f"负向探针(均匀抹平) {'被检出→fail' if detected else '未被检出！'}",
               {"seeds": seed_stats,
                "truncation_atom": atom,
                "bands": {"median_min": list(TS_MEDIAN_BAND), "ln_sd": list(TS_LN_SD_BAND)},
                "generation_params": {"median_min": 40, "sigma_ln": 0.6},
                "sample_statistic_range": {"median_min": [min(medians), max(medians)],
                                           "ln_sd": [min(lns), max(lns)]},
                "negative_probe": {"injected": "_t()→均匀分布 U(0,60) 分钟抹平",
                                   "check_failed_as_expected": detected,
                                   "probe_stats": probe_stats, "probe_atom": probe_atom,
                                   "restored_pass": all_ok}})
    except Exception as e:  # noqa: BLE001
        record("ts_dist", "fail", f"执行异常：{e}")


def check_cycle_bonus() -> None:
    """WP-4 行为级：R06 环加成 fuse() A/B 分差 + recompute 对拍（替代源码字符串匹配）。

    同输入带/不带环成员加分，分差恰为 CYCLE_MEMBER_BONUS（aml_lib.fusion 单源 import），
    并与 eval/evaluate.py 的 recompute 对拍同一输入。负向探针：进程内把常量改 11
    → 检查必须 fail（A/B 分差 11≠12 且 fuse-vs-recompute 漂移），还原后 pass。"""
    try:
        import aml_lib.fusion as fusion_mod  # noqa: WPS433
        from aml_lib.fusion import CYCLE_MEMBER_BONUS, fuse  # noqa: WPS433
        from aml_lib.params import Params  # noqa: WPS433
        from aml_lib.rules import Evidence  # noqa: WPS433
        evaluate_mod = _load_module("aml_eval_evaluate", ROOT / "eval" / "evaluate.py")
        recompute = evaluate_mod.recompute

        def core(bonus_override: Optional[int]):
            def ev(rule: str) -> Evidence:
                return Evidence(rule_id=rule, rule_name=rule, pattern=rule,
                                account="AC_CYCLE", score=80, facts=[],
                                txn_ids=[], txns=[], path=[], metrics={})
            ds = SimpleNamespace(accounts={"AC_CYCLE": []})
            bundle = SimpleNamespace(anomaly={})
            with mock.patch.object(fusion_mod, "profile_accounts", return_value={}):
                if bonus_override is not None:
                    fusion_mod.CYCLE_MEMBER_BONUS = bonus_override
                try:
                    a_with = fuse(ds, bundle,
                                  SimpleNamespace(by_account=lambda: {"AC_CYCLE": [ev("R06")]}),
                                  Params())[0]
                    a_without = fuse(ds, bundle,
                                     SimpleNamespace(by_account=lambda: {"AC_CYCLE": [ev("R02")]}),
                                     Params())[0]
                finally:
                    if bonus_override is not None:
                        fusion_mod.CYCLE_MEMBER_BONUS = CYCLE_MEMBER_BONUS
            bonus = bonus_override if bonus_override is not None else CYCLE_MEMBER_BONUS
            alert = {"account": "AC_CYCLE",
                     "evidence": [{"rule_id": e.rule_id, "score": e.score}
                                  for e in a_with.evidences],
                     "model_bonus": a_with.model_bonus}
            rc = recompute(alert)
            diff = a_with.risk_score - a_without.risk_score
            checks = {
                "score_is_min100_base_plus_bonus": a_with.risk_score == min(100, 80 + bonus),
                "ab_diff_is_bonus": diff == bonus,
                "ab_diff_is_contract_12": diff == 12,
                "combo_bonus_field": a_with.combo_bonus == bonus,
                "fuse_matches_recompute": rc == a_with.risk_score,
            }
            return all(checks.values()), {
                "module_bonus": fusion_mod.CYCLE_MEMBER_BONUS, "used_bonus": bonus,
                "score_with_r06": a_with.risk_score, "score_without_r06": a_without.risk_score,
                "diff": diff, "recompute_same_input": rc, "checks": checks}

        ok, detail = core(None)
        probe_ok, probe_detail = core(11)
        detected = not probe_ok
        record("cycle_bonus", "pass" if (ok and detected) else "fail",
               f"fuse A/B 分差={detail['diff']}（要求恰为常量 12），"
               f"recompute 对拍={detail['recompute_same_input']}；"
               f"负向探针(常量改 11) {'被检出→fail' if detected else '未被检出！'}",
               {"detail": detail,
                "negative_probe": {"injected": "aml_lib.fusion.CYCLE_MEMBER_BONUS=11（进程内，不动文件）",
                                   "check_failed_as_expected": detected,
                                   "probe_detail": probe_detail["checks"],
                                   "restored_pass": ok}})
    except Exception as e:  # noqa: BLE001
        record("cycle_bonus", "fail", f"执行异常：{e}")


def check_tail_rank_guard() -> None:
    """WP-4/WP-10.1/10.2：real_120k 真可疑末位截断排名护栏 + 漂移记录与余量连动。

    行为级：跑引擎（max_alerts 拉满取全候选池），按 fuse 截断口径
    rank_key = (-recompute, -len(evidence), account) 排名（与 scripts/topn_sensitivity.py
    同口径），断言真可疑末位排名 ≤ top_n（生产队列 60）。WP-10.1：每次运行把末位/余量
    追加进 rank_history_real_120k.jsonl，连续两次余量 < GUARD_MARGIN_MIN 判告警→红，
    单次越线只记「观察中」。余量连动走 rank_guard_state()（Top-N 变化自动重算）。
    负向探针：把末位真可疑挪到第 top_n+1 名 → 必须 fail。"""
    try:
        top_n = 60  # 生产队列 Top-N（与 real_queue 契约同源；变更时告警线/余量连动重算）
        from aml_lib.params import Params  # noqa: WPS433
        from aml_lib.report import alert_to_dict  # noqa: WPS433
        from aml_lib.screen import aml_screen  # noqa: WPS433
        evaluate_mod = _load_module("aml_eval_evaluate", ROOT / "eval" / "evaluate.py")
        recompute = evaluate_mod.recompute

        res = aml_screen(data="data/real_like/real_120k.csv", out_dir=None,
                         write_files=False, write_ledger=False,
                         params=Params(max_alerts=10000))
        alerts = res["alerts"] if isinstance(res, dict) else res.alerts
        pool = [a if isinstance(a, dict) else alert_to_dict(a) for a in alerts]
        ordered = sorted(pool, key=lambda x: (-recompute(x, use_model=True),
                                              -len(x["evidence"]), x["account"]))
        truth = {k for k, v in load_account_labels(
            "data/real_like/real_120k_account_labels.csv").items() if v}
        pos_ranks = [i + 1 for i, x in enumerate(ordered) if x["account"] in truth]
        last = pos_ranks[-1] if pos_ranks else None
        state = rank_guard_state(top_n, last)
        # 负向探针：把末位真可疑挪到第 top_n+1 名，护栏必须 fail
        probe_order = list(ordered)
        if last:
            moved = probe_order.pop(last - 1)
            probe_order.insert(top_n, moved)
        probe_last = ([i + 1 for i, x in enumerate(probe_order)
                       if x["account"] in truth] or [None])[-1]
        detected = not (probe_last is not None and probe_last <= top_n)
        # WP-10.1 漂移历史：每次运行追加末位/余量；连续两次余量<2 → 告警判红
        hist_path = rank_history_path("real_120k")
        hist = record_rank_history(
            {"ts": datetime.now().isoformat(timespec="seconds"), "git_commit": git_commit(),
             "source": "real_120k", **state, "pool_size": len(ordered)}, hist_path)
        drift = rank_drift_alert(hist)
        ok = rank_guard_verdict(true_in_pool=len(pos_ranks), expected_true=30,
                                state=state, drift=drift, probe_detected=detected)
        drift_note = (f"⚠漂移告警：{drift['reason']}；" if drift["alert"]
                      else (f"{drift['reason']}；" if drift["reason"] else ""))
        record("tail_rank_guard", "pass" if ok else "fail",
               f"候选池 {len(ordered)} 户，真可疑 {len(pos_ranks)}/30 在池内，"
               f"末位排名 {last}（要求 ≤{top_n}，告警线 {state['alert_line']}，"
               f"余量 {state['margin']}）；{drift_note}"
               f"负向探针(末位挪到 {top_n + 1} 名) {'被检出→fail' if detected else '未被检出！'}",
               {"pool_size": len(ordered), "true_suspicious_in_pool": len(pos_ranks),
                "first_true_rank": pos_ranks[0] if pos_ranks else None,
                "last_true_rank": last,
                "top_n": top_n, "rank_guard_state": state,
                "rank_history": {"path": str(hist_path), "entries": len(hist),
                                 "drift": drift},
                "negative_probe": {"injected": f"末位真可疑挪至第 {top_n + 1} 名",
                                   "check_failed_as_expected": detected,
                                   "probe_last_rank": probe_last, "restored_pass": ok}})
    except Exception as e:  # noqa: BLE001
        record("tail_rank_guard", "fail", f"执行异常：{e}")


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


IGNORE_META_FILES = frozenset({".DS_Store"})  # OS 元数据，非源码，不参与副本比对


def source_snapshot(root: Path) -> Dict[str, str]:
    """WP-10 收敛：递归收集 root 下源码文件内容哈希，忽略 __pycache__ 与 OS 元数据。

    行为级可测（tests/test_wp10_parity_ignore.py）：仅 .DS_Store 差异不判漂移（正向），
    真实 .py 漂移必须判出（负向探针）。
    """
    out: Dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if not p.is_file() or "__pycache__" in p.parts or p.name in IGNORE_META_FILES:
            continue
        out[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def check_skill_copy_sync() -> None:
    """WP-1：技能包副本一致性闸门（P1-1 防复发）。

    两段行为级断言：
    1. 逐文件比对 aml_lib/ 与 fastgpt/aml-skill/aml_lib/（内容哈希，忽略 __pycache__
       与 .DS_Store 等 OS 元数据），等价 diff -r -x __pycache__ -x .DS_Store 无差异；
    2. 技能包入口 run.py 跑 data/live.csv，断言输出命中 LIVE_SMOKE_EXPECTED
       （单一常量源）的告警数与等级分布（告警逐条 risk_level 计数与 summary 计数双向核对）。
    """
    src = ROOT / "aml_lib"
    dst = ROOT / "fastgpt" / "aml-skill" / "aml_lib"

    try:
        a, b = source_snapshot(src), source_snapshot(dst)
        only_src = sorted(set(a) - set(b))
        only_dst = sorted(set(b) - set(a))
        content_diff = sorted(k for k in set(a) & set(b) if a[k] != b[k])
        files_ok = not (only_src or only_dst or content_diff)
    except Exception as e:  # noqa: BLE001
        record("skill_copy_sync", "fail", f"文件比对异常：{e}")
        return

    smoke_ok = False
    smoke_detail = ""
    smoke_ev: Dict[str, object] = {}
    tmp = Path(tempfile.mkdtemp(prefix="st_skill_"))
    try:
        p = run([PY, "fastgpt/aml-skill/skills/aml-screen/run.py",
                 "--input", "data/live.csv", "--json", "--out", str(tmp)], timeout=300)
        result = json.loads(p.stdout or "{}")
        s = result.get("summary") or {}
        alerts = result.get("alerts") or []
        levels = {"高": 0, "中": 0, "低": 0}
        for al in alerts:
            lv = al.get("risk_level")
            if lv in levels:
                levels[lv] += 1
        got = {"alerts": len(alerts), "高": levels["高"], "中": levels["中"], "低": levels["低"]}
        want = live_smoke_expectation()  # 单一常量源（WP-10.5 L2 连动）
        summary_ok = ((s.get("high_risk_accounts"), s.get("medium_risk_accounts"),
                       s.get("low_risk_accounts"))
                      == (want["高"], want["中"], want["低"]))
        smoke_ok = (p.returncode == 0 and bool(result.get("ok"))
                    and got == want and summary_ok)
        smoke_detail = (f"入口 smoke {got['alerts']} 告警（高{got['高']}/中{got['中']}/低{got['低']}）"
                        f"，summary 计数一致={summary_ok}")
        smoke_ev = {"got": got, "expected": want, "summary_counts_ok": summary_ok,
                    "exit": p.returncode}
    except Exception as e:  # noqa: BLE001
        smoke_detail = f"入口 smoke 异常：{e}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    ok = files_ok and smoke_ok
    if ok:
        detail = f"逐文件一致（忽略 __pycache__/.DS_Store，共 {len(a)} 个文件）；{smoke_detail}"
    else:
        diffs = []
        if only_src:
            diffs.append(f"仅主库有：{only_src[:5]}")
        if only_dst:
            diffs.append(f"仅技能包有：{only_dst[:5]}")
        if content_diff:
            diffs.append(f"内容不一致：{content_diff[:5]}")
        detail = "；".join(diffs) or "文件一致"
        detail += f"；{smoke_detail}"
    record("skill_copy_sync", "pass" if ok else "fail", detail,
           {"files_compared": len(a), "only_in_aml_lib": only_src, "only_in_skill": only_dst,
            "content_diff": content_diff, "smoke": smoke_ev})


# ------------------------------------------- WP-10/11 治理（护栏连动 + 摘要透明度）
def rank_guard_state(top_n: int, last_rank: Optional[int]) -> Dict[str, object]:
    """护栏余量连动（WP-10.2）：Top-N 变化时告警线与余量自动重算，单一连动源。

    余量 = top_n − last_rank（末位真可疑排名还能再后移几名仍在队列内）；
    告警线 = top_n − GUARD_MARGIN_MIN（要求余量 ≥ GUARD_MARGIN_MIN，禁止为绿灯放宽）。
    """
    alert_line = top_n - GUARD_MARGIN_MIN
    if last_rank is None:
        return {"top_n": top_n, "alert_line": alert_line, "last_rank": None,
                "margin": None, "margin_ok": False, "within_hard_limit": False}
    margin = top_n - last_rank
    return {"top_n": top_n, "alert_line": alert_line, "last_rank": last_rank,
            "margin": margin, "margin_ok": margin >= GUARD_MARGIN_MIN,
            "within_hard_limit": last_rank <= top_n}


def rank_history_path(source: str = "real_120k") -> Path:
    """WP-10.1 漂移历史（前缀分区命名：rank_history_<source>.jsonl）。"""
    return OUT_DIR / f"rank_history_{source}.jsonl"


def read_rank_history(path: Path) -> List[Dict[str, object]]:
    if not path.exists():
        return []
    out: List[Dict[str, object]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue  # 坏行容忍：历史不断档
    return out


def record_rank_history(entry: Dict[str, object], path: Path) -> List[Dict[str, object]]:
    """WP-10.1：每次运行把末位排名/余量追加进历史，返回含本次在内的全量。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return read_rank_history(path)


def rank_drift_alert(history: Sequence[Dict[str, object]]) -> Dict[str, object]:
    """WP-10.1 漂移告警：最近连续两条记录余量 < GUARD_MARGIN_MIN 才判告警；
    单次越线只标「观察中」，不判红（避免单点抖动误杀）。"""
    tail = list(history)[-2:]
    breaches = [e for e in tail if not e.get("margin_ok", True)]
    if len(tail) == 2 and len(breaches) == 2:
        return {"alert": True, "watching": False,
                "reason": f"连续两次余量 < {GUARD_MARGIN_MIN}"
                          f"（{tail[0].get('margin')}→{tail[1].get('margin')}）"}
    if breaches:
        return {"alert": False, "watching": True,
                "reason": f"观察中：最近一次余量 {breaches[-1].get('margin')}"
                          f" < {GUARD_MARGIN_MIN}"}
    return {"alert": False, "watching": False, "reason": ""}


def rank_guard_verdict(*, true_in_pool: int, expected_true: int,
                       state: Dict[str, object], drift: Dict[str, object],
                       probe_detected: bool) -> bool:
    """护栏判定合成（WP-10，行为级可单测）：
    池内真可疑齐全 + 硬上限 + 无漂移告警 + 负向探针检出，缺一即红。"""
    return (true_in_pool == expected_true
            and bool(state.get("within_hard_limit"))
            and not bool(drift.get("alert"))
            and probe_detected)


def find_stray_live_literals(source: str) -> List[str]:
    """L2 连动治理：live smoke 分布期望字面量只许出现在 LIVE_SMOKE_EXPECTED 定义处。

    返回游离字面量行；重新写死分布 → 扫描器报出（tests/test_wp10_guard.py 判红）。"""
    stray: List[str] = []
    for i, line in enumerate(source.splitlines(), 1):
        if "LIVE_SMOKE_EXPECTED" in line and "=" in line and "{" in line:
            continue  # 常量定义行本身
        if (re.search(r"高\s*5\s*/\s*中\s*2\s*/\s*低\s*2", line)
                or re.search(r'"高"\s*:\s*5', line)):
            stray.append(f"L{i}: {line.strip()}")
    return stray


# ---------------------------------------------------------------- WP-11 摘要透明度
# 指标断言类检查：skip 会让「指标断言实际执行数」变少（id 与 WEIGHTS 同源）。
METRIC_ASSERTION_CHECKS = (
    "demo_contract", "real_queue", "real_full_scope", "zh_retail",
    "ts_dist", "tail_rank_guard", "cycle_bonus",
)


def summary_counters(checks: Sequence[Dict[str, object]],
                     unit_tests_skipped: Optional[int] = None) -> Dict[str, object]:
    """WP-11 摘要三行计数：检查通过数 / skip 数 / 指标断言实际执行数。

    不完整判定：任一检查 skip、单元测试级 skip > 0、或指标断言未执行满额。
    """
    by_id = {c["id"]: c for c in checks}
    if unit_tests_skipped is None:
        ut_ev = (by_id.get("unit_tests", {}).get("evidence") or {})
        unit_tests_skipped = int(ut_ev.get("skipped", 0) or 0)
    skipped_checks = sum(1 for c in checks if c["status"] == "skip")
    metric_total = len(METRIC_ASSERTION_CHECKS)
    metric_exec = sum(1 for cid in METRIC_ASSERTION_CHECKS
                      if cid in by_id and by_id[cid]["status"] != "skip")
    incomplete = (skipped_checks > 0 or unit_tests_skipped > 0
                  or metric_exec < metric_total)
    return {
        "passed": sum(1 for c in checks if c["status"] == "pass"),
        "total": len(checks),
        "skip_checks": skipped_checks,
        "skip_unit_tests": unit_tests_skipped,
        "skip_total": skipped_checks + unit_tests_skipped,
        "metric_executed": metric_exec,
        "metric_total": metric_total,
        "incomplete": incomplete,
    }


def render_summary(score: int, gate: bool, runtime: float, generated_at: str,
                   git_rev: str, checks: Sequence[Dict[str, object]],
                   counters: Optional[Dict[str, object]] = None) -> Dict[str, object]:
    """WP-11 摘要渲染（stdout + Markdown 共用，行为级可单测）。

    三行计数常驻；任一 skip 或指标断言未执行 → 顶部警告行 + score_hint 标注
    「不完整」且不裸展示 100；正常全绿保持 score_hint=N/100 裸展示不变。
    """
    counters = summary_counters(checks) if counters is None else counters
    incomplete = bool(counters["incomplete"])
    score_disp = f"{score}/100" + ("（不完整）" if incomplete else "")
    warn = (f"⚠ 摘要不完整：skip {counters['skip_total']}"
            f"（检查级 {counters['skip_checks']} + 单元测试级 {counters['skip_unit_tests']}），"
            f"指标断言实际执行 {counters['metric_executed']}/{counters['metric_total']}；"
            f"score_hint 只覆盖已执行部分，不构成总分")
    counter_lines = [
        f"检查通过数：{counters['passed']}/{counters['total']}",
        f"skip 数：{counters['skip_total']}"
        f"（检查级 {counters['skip_checks']} + 单元测试级 {counters['skip_unit_tests']}）",
        f"指标断言实际执行数：{counters['metric_executed']}/{counters['metric_total']}",
    ]
    stdout: List[str] = []
    if incomplete:
        stdout.append(warn)
    stdout += [f"闸门：{'通过' if gate else '未通过'}  score_hint={score_disp}  用时 {runtime:.1f}s",
               *counter_lines]
    md: List[str] = ["# aml-comp 机械自测报告", ""]
    if incomplete:
        md += [f"> {warn}", ""]
    md += [f"- 生成时间：{generated_at}",
           f"- 提交：`{git_rev}`",
           f"- 闸门：{'通过' if gate else '未通过'}；得分（证据层）：{score_disp}",
           f"- 耗时：{runtime:.1f}s",
           *[f"- {t}" for t in counter_lines]]
    return {"stdout": stdout, "md": md, "score_display": score_disp,
            "incomplete": incomplete,
            "warnings": [warn] if incomplete else [],
            "counters": counters}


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
    check_ts_dist()
    check_skill_copy_sync()
    check_tail_rank_guard()
    runtime = time.perf_counter() - t0

    total = sum(w for w, _, _ in WEIGHTS.values())
    earned = sum(c["weight"] for c in CHECKS if c["status"] == "pass")
    gate = all(c["status"] == "pass" for c in CHECKS if c["required"])
    score = round(earned / total * 100) if total else 0
    generated_at = datetime.now().isoformat(timespec="seconds")
    git_rev = git_commit()
    counters = summary_counters(CHECKS)          # WP-11 三行计数
    summary = render_summary(score, gate, runtime, generated_at, git_rev,
                             CHECKS, counters)   # WP-11 摘要（skip→警告+不完整）
    report = {
        "schema": SCHEMA,
        "generated_at": generated_at,
        "git_commit": git_rev,
        "environment": {"python": platform.python_version(), "platform": platform.platform()},
        "score_hint": score,
        "score_hint_complete": not summary["incomplete"],
        "summary_counters": counters,
        "warnings": summary["warnings"],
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

    lines = summary["md"] + ["",
                             "| 检查项 | 权重 | 状态 | 证据 |", "|---|---|---|---|"]
    for c in CHECKS:
        lines.append(f"| {c['id']} | {c['weight']} | {c['status']} | {c['detail']} |")
    lines += ["", "> score_hint 只是事实层闸门：满分不代表方案优秀，只代表数字与契约无误。"]
    md_path = out_path.with_suffix(".md")
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print()
    for ln in summary["stdout"]:
        print(ln)
    print(f"产物：{out_path}\n      {md_path}")
    return 0 if gate else 1


if __name__ == "__main__":
    sys.exit(main())
