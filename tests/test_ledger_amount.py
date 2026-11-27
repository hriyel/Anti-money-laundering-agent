"""P0-A：台账证据金额按「本户」与「整链」两个口径分列。

背景：环状、对倒、多层接力场景下，证据交易按整链采集，同一批资金同时归属链上各账户。
此前单列「证据涉及金额（含跨账户）」直接累加整链金额，导致单账户台账金额大于该户
自身流水总额（live 批次三户环状场景实测放大 3.7 倍），复核人易读作算错。

本测试锁死两条不变量：
1. 本户证据收付额 ≤ 账户流水总额（数学恒等，防回归）；
2. 整链涉及额 ≥ 本户证据收付额（拆列后不得颠倒语义）。
"""

import unittest

from aml_lib.ledger import LEDGER_COLUMNS, build_ledger
from aml_lib.screen import screen

DEMO = "data/demo.csv"


class TestEvidenceAmountSplit(unittest.TestCase):
    def test_columns_split_and_counted(self):
        """旧混合列已拆为两列，列数 20 → 21。"""
        self.assertEqual(len(LEDGER_COLUMNS), 21)
        self.assertIn("本户证据收付额", LEDGER_COLUMNS)
        self.assertIn("整链涉及额", LEDGER_COLUMNS)
        self.assertNotIn("证据涉及金额（含跨账户）", LEDGER_COLUMNS)
        self.assertLess(
            LEDGER_COLUMNS.index("本户证据收付额"),
            LEDGER_COLUMNS.index("整链涉及额"))

    def test_own_amount_never_exceeds_account_total(self):
        """单户证据收付额不得大于该户全部流水，且不得大于整链涉及额。"""
        result = screen(data=DEMO, write_ledger=False)
        rows = build_ledger(result, result.params, "BTEST")
        self.assertTrue(rows, "演示数据集应产出告警行")
        for r in rows:
            acct = r["账户号"]
            total = float(r["账户流水总额（转入+转出）"])
            own = float(r["本户证据收付额"])
            chain = float(r["整链涉及额"])
            self.assertLessEqual(own, total + 1e-6, "%s 本户证据额超过流水总额" % acct)
            self.assertLessEqual(own, chain + 1e-6, "%s 本户证据额超过整链额" % acct)
            self.assertGreaterEqual(own, 0.0, acct)


if __name__ == "__main__":
    unittest.main()
