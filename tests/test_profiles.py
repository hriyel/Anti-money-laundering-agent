# -*- coding: utf-8 -*-
"""WP-P1D：「疑似正常经营」降分与结构类规则（R06/R07/R09）的互斥回归。

背景（第四轮独立复评）：家庭群画像会把双向互转的小圈子降分，
而 R09「固定群组对倒」打击的正是这种形态。若两者同时作用于同一账户，
就会一边告警一边降分，出现自相矛盾的输出。

v1.1.1 起 fusion.py 已实现豁免：命中结构类规则的账户不降分、不标注。
但此前没有测试锁定该行为，改动阈值或调整判据顺序时可能被无声破坏。
本文件补上回归，并额外验证「豁免不是假开关」——非结构规则上降分必须真实生效。

测试用 mock.patch 替换 profile_accounts，使断言只针对 fusion 的豁免分支，
不受 baseline.py 判据调整影响。
"""
from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aml_lib.baseline import KIND_FAMILY, MIN_CONFIDENCE  # noqa: E402
from aml_lib.dataio import Txn  # noqa: E402
from aml_lib.fusion import CYCLE_MEMBER_BONUS, STRUCTURAL_RULE_IDS, fuse  # noqa: E402
from aml_lib.params import PATTERN_NAMES, Params  # noqa: E402
from aml_lib.rules import Evidence  # noqa: E402

ACCT = "AC900001"
CP = "AC900002"
BASE_SCORE = Params().min_alert_score   # 恰好进入告警，随默认门槛联动（T3: 55）
ADJUSTMENT = 16          # 家庭群画像的典型降分值
FLOOR = 40               # fusion.py 的降分下限


def _txn(i: int, acct: str, direction: str, amount: float, cp: str) -> Txn:
    return Txn(
        idx=i, txn_id=f"T{i:04d}", ts=datetime(2026, 3, 1, 12, 0), acct=acct,
        direction=direction, amount=amount, balance_after=None, cp_acct=cp,
        channel="手机银行", txn_type="转账", ccy="CNY", bank_src="本行",
        bank_cp="本行", cust_id="CU900001",
    )


def _evidence(rule_id: str, score: int = BASE_SCORE) -> Evidence:
    return Evidence(
        rule_id=rule_id, rule_name=f"测试用 {rule_id}",
        pattern=PATTERN_NAMES.get(rule_id, ""), account=ACCT, score=score,
        facts=[f"{rule_id} 测试事实"], txn_ids=[], txns=[], path=[], metrics={},
    )


class TestStructuralRuleExemption(unittest.TestCase):
    """命中结构类规则的账户：画像成立也不得降分、不得标注疑似正常经营。"""

    def _fuse(self, rule_ids, confidence: float = MIN_CONFIDENCE + 0.2):
        evs = [_evidence(rid) for rid in rule_ids]
        bundle = SimpleNamespace(anomaly={ACCT: 0.0})
        ds = SimpleNamespace(accounts={ACCT: [_txn(0, ACCT, "out", 2000.0, CP)]})
        rule_run = SimpleNamespace(by_account=lambda: {ACCT: evs})
        prof = SimpleNamespace(
            kind=KIND_FAMILY, confidence=confidence,
            reasons=["测试用画像，不参与断言"], suggested_adjustment=ADJUSTMENT,
        )
        with mock.patch("aml_lib.fusion.profile_accounts",
                        return_value={ACCT: prof}):
            alerts = fuse(ds, bundle, rule_run, Params())
        self.assertEqual(len(alerts), 1, "账户应进入告警列表")
        return alerts[0]

    def test_r06_cycle_not_discounted(self):
        a = self._fuse(["R06"])
        self.assertIsNone(a.normal_context, "R06 环状回流命中时不得标注疑似正常经营")
        # T4：闭环成员加成 +CYCLE_MEMBER_BONUS，除此之外不得再有扣减
        self.assertEqual(a.risk_score, min(100, BASE_SCORE + CYCLE_MEMBER_BONUS),
                         "R06 命中时只允许闭环成员加成，不得降分")

    def test_r07_multilayer_chain_not_discounted(self):
        a = self._fuse(["R07"])
        self.assertIsNone(a.normal_context, "R07 多层接力命中时不得标注疑似正常经营")
        self.assertEqual(a.risk_score, BASE_SCORE)

    def test_r09_group_roundtrip_not_discounted(self):
        a = self._fuse(["R09"])
        self.assertIsNone(a.normal_context, "R09 群组对倒命中时不得标注疑似正常经营")
        self.assertEqual(a.risk_score, BASE_SCORE, "R09 命中时不得降分")
        self.assertEqual(a.rank_score, BASE_SCORE, "截断排序分也不应被下调")

    def test_r09_takes_precedence_over_family_profile(self):
        """R09 与家庭群画像是同一形态的两种解释，冲突时必须按打击对象处理。"""
        a = self._fuse(["R09"])
        self.assertEqual(a.risk_level, "低")   # 50 分仍属低风险档，但分数未被下调
        self.assertEqual(len(a.evidences), 1)
        self.assertEqual(a.evidences[0].rule_id, "R09")


class TestExemptionIsNotDeadSwitch(unittest.TestCase):
    """反向验证：非结构规则上降分必须真实生效，否则上面的豁免毫无意义。"""

    def _fuse(self, rule_ids):
        evs = [_evidence(rid) for rid in rule_ids]
        bundle = SimpleNamespace(anomaly={ACCT: 0.0})
        ds = SimpleNamespace(accounts={ACCT: [_txn(0, ACCT, "out", 2000.0, CP)]})
        rule_run = SimpleNamespace(by_account=lambda: {ACCT: evs})
        prof = SimpleNamespace(
            kind=KIND_FAMILY, confidence=MIN_CONFIDENCE + 0.2,
            reasons=["测试用画像"], suggested_adjustment=ADJUSTMENT,
        )
        with mock.patch("aml_lib.fusion.profile_accounts",
                        return_value={ACCT: prof}):
            alerts = fuse(ds, bundle, rule_run, Params())
        return alerts[0]

    def test_non_structural_rule_is_discounted(self):
        a = self._fuse(["R01"])
        self.assertIsNotNone(a.normal_context, "非结构规则上画像应生效")
        self.assertEqual(a.risk_score, FLOOR, "50-16=34 应被 40 分下限兜住")
        self.assertEqual(a.rank_score, BASE_SCORE, "截断排序仍用降分前的原始分")
        self.assertEqual(a.normal_context["adjustment"], ADJUSTMENT)

    def test_low_confidence_profile_neither_discounts_nor_labels(self):
        """置信度低于门槛时：不降分，也不标注（两侧都不触发）。"""
        evs = [_evidence("R01")]
        bundle = SimpleNamespace(anomaly={ACCT: 0.0})
        ds = SimpleNamespace(accounts={ACCT: [_txn(0, ACCT, "out", 2000.0, CP)]})
        rule_run = SimpleNamespace(by_account=lambda: {ACCT: evs})
        prof = SimpleNamespace(
            kind=KIND_FAMILY, confidence=MIN_CONFIDENCE - 0.05,
            reasons=["低置信度"], suggested_adjustment=ADJUSTMENT,
        )
        with mock.patch("aml_lib.fusion.profile_accounts",
                        return_value={ACCT: prof}):
            alerts = fuse(ds, bundle, rule_run, Params())
        a = alerts[0]
        self.assertIsNone(a.normal_context)
        self.assertEqual(a.risk_score, BASE_SCORE)


class TestMutexConstraint(unittest.TestCase):
    """T1：结构类组合命中时禁止降分（不止单条结构规则，组合形态同样禁止）。"""

    def _fuse(self, rule_ids):
        evs = [_evidence(rid) for rid in rule_ids]
        bundle = SimpleNamespace(anomaly={ACCT: 0.0})
        ds = SimpleNamespace(accounts={ACCT: [_txn(0, ACCT, "out", 2000.0, CP)]})
        rule_run = SimpleNamespace(by_account=lambda: {ACCT: evs})
        prof = SimpleNamespace(
            kind=KIND_FAMILY, confidence=MIN_CONFIDENCE + 0.2,
            reasons=["测试用画像"], suggested_adjustment=ADJUSTMENT,
        )
        with mock.patch("aml_lib.fusion.profile_accounts",
                        return_value={ACCT: prof}):
            return fuse(ds, bundle, rule_run, Params())[0]

    def test_r01_plus_r05_not_discounted(self):
        """报告 4.B 节的硬伤：工资代发户同时命中分散转出 + 快进快出，不得再降分。"""
        a = self._fuse(["R01", "R05"])
        self.assertIsNone(a.normal_context, "R01+R05 双命中时禁止标注疑似正常经营")
        self.assertEqual(a.risk_score, a.rank_score, "R01+R05 双命中时禁止任何降分")

    def test_high_fast_out_ratio_blocks_discount(self):
        """单条 R05 但窗口快出比例 ≥90% 时同样禁止降分。"""
        ev = _evidence("R05")
        ev.metrics = {"ratio": 0.95}
        bundle = SimpleNamespace(anomaly={ACCT: 0.0})
        ds = SimpleNamespace(accounts={ACCT: [_txn(0, ACCT, "out", 2000.0, CP)]})
        rule_run = SimpleNamespace(by_account=lambda: {ACCT: [ev]})
        prof = SimpleNamespace(kind=KIND_FAMILY, confidence=MIN_CONFIDENCE + 0.2,
                               reasons=["测试用画像"], suggested_adjustment=ADJUSTMENT)
        with mock.patch("aml_lib.fusion.profile_accounts", return_value={ACCT: prof}):
            a = fuse(ds, bundle, rule_run, Params())[0]
        self.assertIsNone(a.normal_context)
        self.assertEqual(a.risk_score, a.rank_score)


class TestStructuralRuleSetContract(unittest.TestCase):
    """豁免集合是接口的一部分，变更必须同步文档与测试。"""

    def test_structural_rules_are_exactly_graph_structure_rules(self):
        # R13 集群接力过账（2026-11 WP-8 新增）：微型户团伙接力的结构证据，
        # 与 R06/R07/R09 同性质。同步登记见 docs/监管映射.md 与问题台账。
        self.assertEqual(STRUCTURAL_RULE_IDS, frozenset({"R06", "R07", "R09", "R13"}),
                         "结构类规则集合变更需同步 docs/监管映射.md 与问题台账")

    def test_constant_is_immutable(self):
        self.assertIsInstance(STRUCTURAL_RULE_IDS, frozenset)

    def test_r08_not_in_structural_set(self):
        """R08 是分散归集（组合加成 +20），与画像不构成同一形态，不在豁免集。"""
        self.assertNotIn("R08", STRUCTURAL_RULE_IDS)


if __name__ == "__main__":
    unittest.main()
