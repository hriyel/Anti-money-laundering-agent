# -*- coding: utf-8 -*-
"""W-22 三类已知误报模式的最小正/反/边界样本与误报计数。

三类模式：单靠余额识别小微、家庭互转伪装、金额双边重复。
本文件只补测试与计数，不修改任何规则权重或判据数值。
"""
from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aml_lib.baseline import (  # noqa: E402
    KIND_BUSINESS,
    KIND_FAMILY,
    _business_profile,
    _family_groups,
    _family_profile,
)
from aml_lib.dataio import Txn  # noqa: E402
from aml_lib.ledger import network_amount_total, sum_unique_txn_amount  # noqa: E402


def _txn(i: int, acct: str, direction: str, amount: float, cp: str,
         balance: float | None = None) -> Txn:
    return Txn(
        idx=i, txn_id=f"T{i:04d}", ts=datetime(2025, 1, 1, 12, 0), acct=acct,
        direction=direction, amount=amount, balance_after=balance, cp_acct=cp,
        channel="网银", txn_type="转账", ccy="CNY", bank_src="本行",
        bank_cp="他行", cust_id="C1",
    )


def _feat(n_in: int, distinct_cp_out: int, amt_out: float = 40000.0, n_out: int = 40):
    return SimpleNamespace(n_in=n_in, distinct_cp_out=distinct_cp_out,
                           amt_out=amt_out, n_out=n_out)


class TestBalanceOnlyBusinessFalsePositive(unittest.TestCase):
    """模式一：仅凭余额不得判定小微经营户（余额高但经营流水不足）。"""

    def test_positive_many_in_flows_and_stable_balance(self):
        acct = "BIZ1"
        bundle = SimpleNamespace(
            feats={acct: _feat(40, 30)},
            accounts={acct: [_txn(i, acct, "in" if i % 2 else "out",
                                   2000.0, f"CP{i}", balance=15000.0) for i in range(40)]},
        )
        prof = _business_profile(acct, bundle)
        self.assertIsNotNone(prof)
        self.assertEqual(prof.kind, KIND_BUSINESS)

    def test_negative_high_balance_but_no_business_flow(self):
        acct = "RICH"
        bundle = SimpleNamespace(
            feats={acct: _feat(2, 1)},
            accounts={acct: [_txn(0, acct, "in", 10_000_000.0, "CP0", balance=10_000_000.0)]},
        )
        self.assertIsNone(_business_profile(acct, bundle),
                          "余额再高也不能单独构成小微经营画像")

    def test_boundary_activity_threshold_and_zero_day_rule(self):
        acct = "EDGE"
        # 恰好 20 笔转入 / 15 个转出对手：达到下限即成立
        txns = [_txn(i, acct, "in", 1000.0, f"CP{i}", balance=1000.0) for i in range(19)]
        txns += [_txn(19, acct, "out", 900.0, "CP0", balance=0.0)]  # 仅 1 笔归零，允许
        bundle = SimpleNamespace(feats={acct: _feat(20, 15)}, accounts={acct: txns})
        self.assertIsNotNone(_business_profile(acct, bundle))
        # 第 2 笔当日归零则反例
        txns2 = txns + [_txn(20, acct, "out", 1.0, "CP1", balance=0.0)]
        bundle2 = SimpleNamespace(feats={acct: _feat(20, 15)}, accounts={acct: txns2})
        self.assertIsNone(_business_profile(acct, bundle2))

    def test_false_positive_count_for_balance_only_accounts(self):
        accounts, feats = {}, {}
        for i in range(10):
            acct = f"RICH{i}"
            feats[acct] = _feat(3, 1)
            accounts[acct] = [_txn(0, acct, "in", 5_000_000.0, "CP", balance=5_000_000.0)]
        bundle = SimpleNamespace(feats=feats, accounts=accounts)
        fp = sum(1 for acct in accounts
                 if (p := _business_profile(acct, bundle)) is not None
                 and p.kind == KIND_BUSINESS)
        self.assertEqual(fp, 0, "仅高余额账户的小微误报数必须为 0")


class TestFamilyTransferDisguise(unittest.TestCase):
    """模式二：家庭互转伪装——4～6 户小额双向互助才算正常家庭；2 户属对倒打击对象，
    3 户群体过小（易把对倒/互转洗钱放进正常），大额不算。T1 起最小群体规模为 4 户。"""

    def _bundle(self, members, amount: float):
        accounts = {m: [] for m in members}
        i = 0
        for a in members:
            for b in members:
                if a == b:
                    continue
                accounts[a].append(_txn(i, a, "out", amount, b))
                i += 1
        return SimpleNamespace(accounts=accounts)

    def test_positive_four_small_bidirectional_members(self):
        members = ["F1", "F2", "F3", "F4"]
        groups = _family_groups(self._bundle(members, 2000.0))
        self.assertEqual(set(groups), set(members))
        prof = _family_profile("F1", groups["F1"])
        self.assertEqual(prof.kind, KIND_FAMILY)
        # WP04 起：画像只描述交易形态，不得暗示已确认亲属关系，须提示外部核实
        text = "".join(prof.reasons)
        self.assertIn("疑似熟人", text)
        self.assertNotIn("家庭", text)
        self.assertIn("核实", text)

    def test_negative_three_members_not_family(self):
        groups = _family_groups(self._bundle(["T1", "T2", "T3"], 2000.0))
        self.assertEqual(groups, {}, "3 户样本过小，且易与双向对倒混淆，不能标家庭群")

    def test_negative_two_accounts_bidirectional_not_family(self):
        groups = _family_groups(self._bundle(["P1", "P2"], 2000.0))
        self.assertEqual(groups, {}, "2 户双向互转属对倒打击对象，不能标家庭群")

    def test_negative_large_amount_family_like_group(self):
        groups = _family_groups(self._bundle(["L1", "L2", "L3", "L4"], 200_000.0))
        self.assertEqual(groups, {}, "单笔中位数达到 5 万即不得按家庭互助放行")

    def test_boundary_median_amount(self):
        just_below = _family_groups(self._bundle(["B1", "B2", "B3", "B4"], 49_999.0))
        self.assertEqual(set(just_below), {"B1", "B2", "B3", "B4"})
        at_limit = _family_groups(self._bundle(["B1", "B2", "B3", "B4"], 50_000.0))
        self.assertEqual(at_limit, {})

    def test_false_positive_count_for_disguised_family(self):
        fp = 0
        for amount in (50_000.0, 200_000.0, 1_000_000.0):
            groups = _family_groups(self._bundle(["X1", "X2", "X3", "X4"], amount))
            fp += len(groups)
        self.assertEqual(fp, 0, "大额家庭互转伪装的家庭画像误报数必须为 0")


class TestDoubleSidedAmountDuplicate(unittest.TestCase):
    """模式三：同一笔资金双边出现（A 转出/B 转入）在汇总时只计一次。"""

    def test_positive_same_txn_on_both_sides_counted_once(self):
        out = _txn(1, "A", "out", 80_000.0, "B")
        inc = _txn(1, "A", "in", 80_000.0, "B")
        alerts = [
            SimpleNamespace(evidences=[SimpleNamespace(txns=[out])], txns=[]),
            SimpleNamespace(evidences=[SimpleNamespace(txns=[inc])], txns=[]),
        ]
        self.assertEqual(network_amount_total(alerts), 80_000.0)

    def test_negative_distinct_txns_add_up(self):
        t1 = _txn(1, "A", "out", 80_000.0, "B")
        t2 = _txn(2, "A", "out", 20_000.0, "B")
        self.assertEqual(sum_unique_txn_amount([t1, t2]), 100_000.0)

    def test_boundary_same_id_different_amounts_uses_first(self):
        t1 = _txn(1, "A", "out", 80_000.0, "B")
        t1_dup = _txn(1, "A", "out", 80_000.0, "B")
        t1_dup.amount = 1.0  # 同一 txn_id 的异常副本不得再次计入
        self.assertEqual(sum_unique_txn_amount([t1, t1_dup]), 80_000.0)

    def test_false_positive_count_naive_sum_vs_deduped(self):
        out = _txn(1, "A", "out", 80_000.0, "B")
        inc = _txn(1, "A", "in", 80_000.0, "B")
        naive = out.amount + inc.amount
        deduped = sum_unique_txn_amount([out, inc])
        self.assertEqual(naive - deduped, 80_000.0, "重复计数金额应可被解释")
        self.assertEqual(deduped, 80_000.0)


if __name__ == "__main__":
    unittest.main()
