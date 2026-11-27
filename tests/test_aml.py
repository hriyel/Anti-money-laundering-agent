"""aml_lib 单元测试：数据装载、参数、规则命中、融合打分、报告与结论一致性。

运行：
    python3 -m unittest discover -s tests -v
    或 python3 tests/test_aml.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from aml_lib import Params, aml_screen  # noqa: E402
from aml_lib.dataio import load_transactions  # noqa: E402
from aml_lib.explain import explain_account  # noqa: E402
from aml_lib.features import build_features  # noqa: E402
from aml_lib.fusion import fuse  # noqa: E402
from aml_lib.rules import run_rules  # noqa: E402

HEADER = ("交易编号,交易时间,客户编号,账号,交易方向,交易金额,交易后余额,"
          "对手账号,交易渠道,交易类型,币种,本方银行,对手银行")

BASE = datetime(2026, 7, 1, 9, 0, 0)


def row(idx: int, ts: datetime, acct: str, direction: str, amount: float,
        cp: str, channel: str = "手机银行", txn_type: str = "转账",
        balance: float = 1000.0) -> str:
    return (f"T{idx:05d},{ts:%Y-%m-%d %H:%M:%S},CU{idx:05d},{acct},{direction},"
            f"{amount:.2f},{balance:.2f},{cp},{channel},{txn_type},CNY,某银行,他行")


def write_csv(lines: list[str]) -> str:
    fd, path = tempfile.mkstemp(suffix=".csv")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(HEADER + "\n")
        f.write("\n".join(lines) + "\n")
    return path


def fan_out_csv() -> str:
    """主控账户 A1 在 24 小时内向 6 个对手分散转出，合计 18 万元。"""
    lines: list[str] = []
    n = 0
    for i in range(6):
        n += 1
        lines.append(row(n, BASE + timedelta(hours=i), "A1", "out", 30000.0, f"C{i}"))
        n += 1
        lines.append(row(n, BASE - timedelta(days=1), f"C{i}", "in", 1000.0, "M0"))
    return write_csv(lines)


class TestDataIO(unittest.TestCase):
    def test_chinese_alias_and_dirty_rows(self):
        fd, path = tempfile.mkstemp(suffix=".csv")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(HEADER + "\n")
            f.write(row(1, BASE, "A1", "out", 1000.0, "B1") + "\n")
            f.write("坏行,不是时间,A1,out,abc,B1\n")          # 时间与金额都非法
            f.write(row(2, BASE, "A1", "in", 500.0, "B2") + "\n")
        ds = load_transactions(path)
        self.assertEqual(ds.stats["rows"], 3)
        self.assertEqual(ds.stats["valid"], 2)
        self.assertTrue(ds.warnings, "脏行应产生 warnings 而不是抛出异常")
        self.assertIn("A1", ds.accounts)
        self.assertEqual(len(ds.accounts["A1"]), 2)

    def test_direction_normalised(self):
        ds = load_transactions(fan_out_csv())
        directions = {t.direction for ts in ds.accounts.values() for t in ts}
        self.assertTrue(directions <= {"in", "out"}, f"方向未归一化：{directions}")


class TestParams(unittest.TestCase):
    def test_unknown_override_rejected(self):
        with self.assertRaises(ValueError):
            Params().with_overrides({"no_such_param": 1})

    def test_sensitivity_moves_thresholds(self):
        high, low = Params().with_sensitivity("high"), Params().with_sensitivity("low")
        self.assertLess(high.min_counterparties, low.min_counterparties)
        self.assertLess(high.fast_out_ratio, low.fast_out_ratio, "高灵敏应放宽 ρ，更容易命中快进快出")

    def test_roundtrip_dict(self):
        p = Params().with_overrides({"window_hours": 48})
        self.assertEqual(Params().with_overrides(p.as_dict()).window_hours, 48)


class TestRules(unittest.TestCase):
    def test_fan_out_hits_r01(self):
        ds = load_transactions(fan_out_csv())
        bundle = build_features(ds)
        run = run_rules(ds, bundle, Params())
        ids = {e.rule_id for e in run.evidences}
        self.assertIn("R01", ids, f"分散转出未命中 R01，实际命中：{sorted(ids)}")

    def test_evidence_is_traceable(self):
        ds = load_transactions(fan_out_csv())
        bundle = build_features(ds)
        run = run_rules(ds, bundle, Params())
        for e in run.evidences:
            self.assertTrue(e.facts, f"{e.rule_id} 证据缺事实描述")
            self.assertTrue(e.account)

    def test_hit_counts_consistent(self):
        ds = load_transactions(fan_out_csv())
        run = run_rules(ds, build_features(ds), Params())
        self.assertEqual(sum(run.hit_counts.values()), len(run.evidences))


class TestFusion(unittest.TestCase):
    def test_score_bounded_and_sorted(self):
        ds = load_transactions(fan_out_csv())
        bundle = build_features(ds)
        run = run_rules(ds, bundle, Params())
        alerts = fuse(ds, bundle, run, Params())
        scores = [a.risk_score for a in alerts]
        self.assertEqual(scores, sorted(scores, reverse=True), "告警应按风险分降序")
        for a in alerts:
            self.assertLessEqual(a.risk_score, 100)
            self.assertGreaterEqual(a.risk_score, 40)
            self.assertIn(a.risk_level, {"高", "中", "低"})
            self.assertTrue(a.evidences, "告警必须携带证据")

    def test_level_thresholds(self):
        ds = load_transactions(fan_out_csv())
        bundle = build_features(ds)
        alerts = fuse(ds, bundle, run_rules(ds, bundle, Params()), Params())
        for a in alerts:
            if a.risk_score >= 80:
                self.assertEqual(a.risk_level, "高")
            elif a.risk_score >= 60:
                self.assertEqual(a.risk_level, "中")


class TestScreen(unittest.TestCase):
    def test_contract_and_determinism(self):
        path = fan_out_csv()
        first = aml_screen(data=path, out_dir=None, write_files=False)
        second = aml_screen(data=path, out_dir=None, write_files=False)
        self.assertTrue(first["ok"])
        for key in ("summary", "alerts", "warnings", "params", "report_markdown"):
            self.assertIn(key, first)
        self.assertEqual([a["account"] for a in first["alerts"]],
                         [a["account"] for a in second["alerts"]],
                         "同一输入两次运行结果必须一致")
        for a in first["alerts"]:
            self.assertIn("evidence", a)
            for e in a["evidence"]:
                self.assertTrue(e["facts"])

    def test_builtin_demo_available(self):
        res = aml_screen(data=None, out_dir=None, write_files=False)
        self.assertTrue(res["ok"])
        self.assertGreater(res["summary"]["total_transactions"], 0)

    def test_min_alert_score_filters(self):
        path = fan_out_csv()
        low = aml_screen(data=path, out_dir=None, write_files=False,
                         overrides={"min_alert_score": 40})
        high = aml_screen(data=path, out_dir=None, write_files=False,
                          overrides={"min_alert_score": 95})
        self.assertGreaterEqual(len(low["alerts"]), len(high["alerts"]))


class TestExplain(unittest.TestCase):
    def test_explain_returns_markdown(self):
        path = fan_out_csv()
        text = explain_account(path, "A1")
        self.assertIn("A1", text)
        self.assertIn("交易明细", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
