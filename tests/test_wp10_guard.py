"""WP-10 护栏余量与口径连动的行为级单测（只增新用例；不改 WP-7 指纹断言）。

覆盖（每条均带改坏必红语义）：
  - rank_guard_state：Top-N 变化时告警线/余量自动重算（60/30/20 三档 + 边界）
  - rank_history：前缀分区命名 + 写读回环 + 坏行容忍
  - rank_drift_alert：连续两次余量<2 才判告警；单次越线仅「观察中」
  - rank_guard_verdict：漂移告警 / 探针未检出 / 池内缺失 / 超硬上限各自判红
  - _ts_assert 阈值校准 red→green：旧带（20–80 / 0.4–1.4）放过的漂移样本新带必须拒
  - L2 单源：live smoke 分布期望字面量游离扫描（双向改坏必红）+ 断言真实消费常量

运行：python3 -m unittest discover -s tests
"""
from __future__ import annotations

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SELFTEST = os.path.join(ROOT, "scripts", "selftest.py")


def _load_selftest():
    spec = importlib.util.spec_from_file_location("selftest_under_test_wp10", SELFTEST)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


st = _load_selftest()


class RankGuardStateLinkageTest(unittest.TestCase):
    """WP-10.2：Top-N 与末位排名连动——N 变化自动重算告警线与余量（禁止写死）。"""

    def test_alert_line_and_margin_recompute_for_each_top_n(self):
        for top_n in (60, 30, 20):
            for last in (1, top_n - 2, top_n, top_n + 5):
                state = st.rank_guard_state(top_n, last)
                self.assertEqual(state["top_n"], top_n)
                self.assertEqual(state["alert_line"], top_n - st.GUARD_MARGIN_MIN,
                                 f"N={top_n} 告警线未连动重算")
                self.assertEqual(state["margin"], top_n - last)
                self.assertEqual(state["margin_ok"], (top_n - last) >= st.GUARD_MARGIN_MIN)
                self.assertEqual(state["within_hard_limit"], last <= top_n)

    def test_margin_boundary_semantics(self):
        # 余量恰为 GUARD_MARGIN_MIN（末位=告警线）→ 达标；再掉一名（余量 1）→ 越线
        at_line = st.rank_guard_state(60, 60 - st.GUARD_MARGIN_MIN)
        self.assertTrue(at_line["margin_ok"])
        self.assertEqual(at_line["margin"], st.GUARD_MARGIN_MIN)
        beyond = st.rank_guard_state(60, 61 - st.GUARD_MARGIN_MIN)
        self.assertFalse(beyond["margin_ok"])

    def test_none_last_rank_not_within_limit(self):
        state = st.rank_guard_state(60, None)
        self.assertFalse(state["within_hard_limit"])
        self.assertFalse(state["margin_ok"])

    def test_rank_history_prefix_partition_naming(self):
        self.assertEqual(st.rank_history_path("real_120k").name,
                         "rank_history_real_120k.jsonl")


class RankDriftAlertTest(unittest.TestCase):
    """WP-10.1：漂移记录告警语义——连续两次余量<2 才告警，单次只观察中。"""

    @staticmethod
    def _entry(margin_ok: bool, margin: int) -> dict:
        return {"margin_ok": margin_ok, "margin": margin, "last_rank": 60 - margin}

    def test_two_consecutive_breaches_alert(self):
        drift = st.rank_drift_alert([self._entry(True, 24), self._entry(False, 1),
                                     self._entry(False, 0)])
        self.assertTrue(drift["alert"], "连续两次越线必须告警")
        self.assertIn("连续两次", drift["reason"])

    def test_single_breach_only_watching(self):
        drift = st.rank_drift_alert([self._entry(True, 24), self._entry(False, 1)])
        self.assertFalse(drift["alert"], "单次越线不得直接告警")
        self.assertTrue(drift["watching"])

    def test_clean_history_no_alert(self):
        drift = st.rank_drift_alert([self._entry(True, 24), self._entry(True, 10)])
        self.assertFalse(drift["alert"])
        self.assertFalse(drift["watching"])

    def test_history_roundtrip_and_corrupt_line_tolerance(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rank_history_probe.jsonl"
            st.record_rank_history(self._entry(True, 10), path)
            st.record_rank_history(self._entry(False, 1), path)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write("{broken json\n")
            hist = st.read_rank_history(path)
            self.assertEqual(len(hist), 2, "坏行必须被容忍跳过")
            self.assertTrue(st.rank_drift_alert(hist)["watching"])


class RankGuardVerdictTest(unittest.TestCase):
    """护栏判定合成：漂移告警/探针未检出/池内缺失/超硬上限各自必须判红。"""

    def setUp(self):
        self.state = st.rank_guard_state(60, 36)
        self.clean = {"alert": False, "reason": "", "watching": False}

    def _verdict(self, **over):
        base = dict(true_in_pool=30, expected_true=30, state=self.state,
                    drift=self.clean, probe_detected=True)
        base.update(over)
        return st.rank_guard_verdict(**base)

    def test_all_green(self):
        self.assertTrue(self._verdict())

    def test_drift_alert_forces_fail(self):
        self.assertFalse(self._verdict(
            drift={"alert": True, "reason": "连续两次余量 < 2", "watching": False}))

    def test_undetected_probe_forces_fail(self):
        self.assertFalse(self._verdict(probe_detected=False))

    def test_missing_true_suspect_forces_fail(self):
        self.assertFalse(self._verdict(true_in_pool=29))

    def test_over_hard_limit_forces_fail(self):
        self.assertFalse(self._verdict(state=st.rank_guard_state(60, 61)))


class TsThresholdCalibrationTest(unittest.TestCase):
    """WP-10.4 阈值校准 red→green：旧带放过的漂移样本必须被新带拒（禁止放宽迁就测试）。"""

    ATOM_OK = {"samples": 8000, "truncation_atom_hits": 20}

    @staticmethod
    def _stats(median: float, ln_sd: float, gaps: int = 500, distinct: int = 150) -> dict:
        return {"window_gaps": gaps, "median_min": median, "distinct_minutes": distinct,
                "ln_sd": ln_sd, "max_gap_min": 240.0}

    def test_multiseed_sample_range_within_tightened_bands(self):
        # 8 seed 实测样本统计量区间（2026-11-29：中位 60.0–61.2、ln_sd 0.899–0.994）落带内
        for median in (60.0, 61.2):
            for ln_sd in (0.899, 0.994):
                self.assertTrue(st._ts_assert(self._stats(median, ln_sd), self.ATOM_OK),
                                f"实测样本 ({median}, {ln_sd}) 被新带拒——阈值校准错")

    def test_old_band_would_pass_but_new_band_rejects_drifted_sample(self):
        # red→green 证据：中位 75 / ln_sd 1.2 旧带（20–80、0.4–1.4）判过，新带必须拒
        drifted = self._stats(75.0, 1.2)
        old_band = (20 <= drifted["median_min"] <= 80 and 0.4 <= drifted["ln_sd"] <= 1.4)
        self.assertTrue(old_band, "旧带基线（证明该漂移样本曾被放过）")
        self.assertFalse(st._ts_assert(drifted, self.ATOM_OK),
                         "收紧后的阈值必须拒掉旧带放过的漂移样本")

    def test_missing_truncation_atom_rejected(self):
        self.assertFalse(st._ts_assert(self._stats(60.0, 0.95),
                                       {"samples": 8000, "truncation_atom_hits": 0}))


class LiveSmokeSingleSourceTest(unittest.TestCase):
    """WP-10.5 L2 断言连动治理：分布期望单一常量源，游离字面量改坏必红。"""

    def test_weights_description_derives_from_constant(self):
        desc = st.WEIGHTS["skill_copy_sync"][2]
        self.assertIn(st.live_smoke_expectation_text(), desc,
                      "WEIGHTS 描述必须由常量现算，不得写死")
        self.assertEqual(st.live_smoke_expectation(), st.LIVE_SMOKE_EXPECTED)

    def test_no_stray_literals_in_selftest_source(self):
        with open(SELFTEST, encoding="utf-8") as fh:
            stray = st.find_stray_live_literals(fh.read())
        self.assertEqual(stray, [],
                         f"分布期望字面量游离：{stray}（应只在 LIVE_SMOKE_EXPECTED 定义处）")

    def test_scanner_flags_reintroduced_literal(self):
        # 负向探针：重新写死分布字面量 → 扫描器必须报出（改坏必红）
        self.assertTrue(st.find_stray_live_literals(
            'def f():\n    want = {"alerts": 9, "高": 5, "中": 2, "低": 2}\n'))
        self.assertTrue(st.find_stray_live_literals(
            'detail = "9 告警（高5/中2/低2）"\n'))

    def test_expectation_helper_follows_constant(self):
        patched = {"alerts": 10, "高": 6, "中": 2, "低": 2}
        with mock.patch.dict(st.LIVE_SMOKE_EXPECTED, patched, clear=True):
            self.assertEqual(st.live_smoke_expectation(), patched)

    def test_smoke_assertion_consumes_constant(self):
        """行为级负向探针：常量被改坏 → check_skill_copy_sync 必须判 fail
        （证明 smoke 断言真实消费单一常量源；还原后判过由 selftest 全量验收覆盖）。"""
        before = len(st.CHECKS)
        with mock.patch.dict(st.LIVE_SMOKE_EXPECTED,
                             {"alerts": 99, "高": 99, "中": 0, "低": 0}, clear=True), \
             mock.patch("builtins.print"):
            st.check_skill_copy_sync()  # 吞掉输出：负向探针不得向绿灯日志喷 [FAIL] 留痕
        self.assertEqual(len(st.CHECKS), before + 1)
        rec = st.CHECKS[-1]
        self.assertEqual(rec["status"], "fail", "期望被改坏时 smoke 断言必须判红")
        self.assertEqual(rec["evidence"]["smoke"]["expected"],
                         {"alerts": 99, "高": 99, "中": 0, "低": 0},
                         "expected 必须来自 LIVE_SMOKE_EXPECTED（单一常量源）")
        self.assertEqual(rec["evidence"]["smoke"]["got"],
                         {"alerts": 9, "高": 5, "中": 2, "低": 2})


if __name__ == "__main__":
    unittest.main()
