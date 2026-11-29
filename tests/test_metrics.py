"""指标契约测试（WP01：账户 / 角色 / 交易三档口径不得混算）。

复评指出的核心问题是「把不同分母的指标拼成一个数」。本文件把这条纪律固化为断言：

覆盖：
  - 账户级 P / R / F1 由同一组 tp / fp / fn 推出，公式自洽
  - 误报率 FPR 的分母是负样本账户数（603-171=432），不是全部账户
  - 已删除的混合指标（f1_core、0.846、R_any_role）不得重新出现
  - 跨角色覆盖比显式标注 is_rate=False，允许 >1，命名不得回到「召回」
  - 交易级指标分「完整证据」与「展示样本」两档，且展示档必须带不可引用限定
  - 无监督通道结论只能是「未观察到最终集合增益」，不得写成「提升」或「无效」
  - 阈值提高时入选账户数单调不增

运行：python3 -m unittest discover -s tests
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "eval" / "results" / "eval_results.json"
REPORT = ROOT / "eval" / "results" / "eval_report.md"
ACTOR_SRC = ROOT / "eval" / "eval_actor.py"

NEGATIVE_ACCOUNTS = 603 - 171


def _load():
    if not RESULTS.exists():
        raise unittest.SkipTest(f"评测快照不存在：{RESULTS}")
    return json.loads(RESULTS.read_text(encoding="utf-8"))


class TestAccountLevelMetrics(unittest.TestCase):
    """账户级指标必须同源：分子分母都来自 603 户口径。"""

    def test_precision_recall_f1_are_self_consistent(self):
        r = _load()
        e = r["experiments"]["E2_rules_plus_model"]
        self.assertEqual(e["tp"] + e["fp"], e["alerts"], "TP+FP 必须等于告警数")
        self.assertEqual(e["tp"] + e["fn"], 171, "TP+FN 必须等于正样本账户数")
        self.assertAlmostEqual(e["precision"], round(e["tp"] / e["alerts"], 4), places=4)
        self.assertAlmostEqual(
            e["recall"], round(e["tp"] / (e["tp"] + e["fn"]), 4), places=4
        )
        # f1 自洽走计数口径 2tp/(2tp+fp+fn)，与 evaluate.prf 同源；用已舍入 P/R 反推会双舍入脆断（0.9367≠0.9366）
        f1 = 2 * e["tp"] / (2 * e["tp"] + e["fp"] + e["fn"])
        self.assertAlmostEqual(e["f1"], round(f1, 4), places=4)

    def test_fpr_denominator_is_negative_accounts(self):
        r = _load()
        e = r["experiments"]["E2_rules_plus_model"]
        self.assertAlmostEqual(e["fpr"], round(e["fp"] / NEGATIVE_ACCOUNTS, 4), places=4)
        # 用全部账户当分母会把 5.09% 稀释成 3.65%，这是必须防住的错
        self.assertNotAlmostEqual(e["fpr"], round(e["fp"] / 603, 4), places=4)


class TestRemovedMixedMetrics(unittest.TestCase):
    """跨口径拼出来的数必须从产物里彻底消失，而不只是改名。"""

    def test_actor_source_has_no_hybrid_f1(self):
        self.assertNotIn("f1_core", ACTOR_SRC.read_text(encoding="utf-8"))

    def test_results_and_report_have_no_hybrid_values(self):
        raw = RESULTS.read_text(encoding="utf-8")
        self.assertNotIn("f1_core", raw)
        self.assertNotIn("R_any_role", raw)
        if REPORT.exists():
            md = REPORT.read_text(encoding="utf-8")
            self.assertNotIn("0.846", md)
            self.assertNotIn("R_any_role", md)


class TestRoleLevelContract(unittest.TestCase):
    """角色口径：分子分母必须同源；不同源的比值要显式承认为「不是率」。"""

    def setUp(self):
        self.actor = _load()["supplementary"]["actor_level"]

    def test_actor_and_scene_recalls_share_denominator(self):
        ra, rs = self.actor["R_actor"], self.actor["R_scene"]
        self.assertAlmostEqual(ra["value"], round(ra["numerator"] / ra["denominator"], 4), places=4)
        self.assertAlmostEqual(rs["value"], round(rs["numerator"] / rs["denominator"], 4), places=4)
        self.assertLessEqual(ra["value"], 1.0)
        self.assertLessEqual(rs["value"], 1.0)

    def test_core_coverage_ratio_declares_not_a_rate(self):
        c = self.actor["core_coverage_ratio"]
        self.assertIs(c["is_rate"], False)
        self.assertIn("不是召回率", c["note"])
        self.assertGreater(c["value"], 1.0, "该比值天然可大于 1，这正是它不能叫召回的原因")


class TestTransactionLevelTiers(unittest.TestCase):
    """交易级必须两档分开：完整证据档可引用，展示样本档不可引用。"""

    def setUp(self):
        self.tl = _load()["supplementary"]["transaction_level"]

    def test_both_tiers_exist_and_differ(self):
        full, samp = self.tl["main_full"], self.tl["main"]
        self.assertGreater(full["predicted"], samp["predicted"], "完整证据档应覆盖更多交易")
        for key in ("precision", "recall", "f1"):
            self.assertIn(key, full)
            self.assertIn(key, samp)
        self.assertEqual(full["positive"], samp["positive"], "两档的正样本总数必须相同")

    def test_report_marks_sample_tier_unusable(self):
        md = REPORT.read_text(encoding="utf-8")
        self.assertIn("两档口径", md)
        self.assertIn("不得作为交易级识别性能引用", md)


class TestChannelConclusionWording(unittest.TestCase):
    """无监督通道的结论措辞红线：只能说「未观察到增益」。"""

    def test_wording_is_neutral(self):
        text = _load()["supplementary"]["conclusion_wording"]
        self.assertIn("未观察到最终集合增益", text)
        self.assertNotIn("提升", text)
        self.assertNotIn("无效", text)


class TestThresholdMonotonicity(unittest.TestCase):
    def test_higher_threshold_never_increases_alerts(self):
        thr = _load()["supplementary"]["threshold_sensitivity"]
        ordered = sorted(thr.items(), key=lambda kv: int(kv[0]))
        alerts = [v["alerts"] for _, v in ordered]
        self.assertEqual(alerts, sorted(alerts, reverse=True), f"阈值提高时告警数应单调不增：{alerts}")


if __name__ == "__main__":
    unittest.main()
