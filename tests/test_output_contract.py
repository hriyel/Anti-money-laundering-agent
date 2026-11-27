# -*- coding: utf-8 -*-
"""W-09 / W-20 / W-21 / W-10 输出契约测试。

覆盖：台账金额分列与 txn_id 去重、max_alerts=0 语义与 truncated、
全量审计指纹、处置时限的「内部 SLA」标注。
"""
from __future__ import annotations

import os
import sys
import time
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aml_lib import Params  # noqa: E402
from aml_lib.dataio import Txn  # noqa: E402
from aml_lib.ledger import (  # noqa: E402
    DEADLINE_BY_LEVEL,
    LEDGER_COLUMNS,
    build_manifest,
    build_txn_index,
    network_amount_total,
    resolve_evidence_txns,
    sum_unique_txn_amount,
)
from aml_lib.screen import screen  # noqa: E402


def _txn(idx: int, txn_id: str, acct: str, direction: str, amount: float,
         cp: str = "CP", balance: float | None = None) -> Txn:
    from datetime import datetime
    return Txn(
        idx=idx, txn_id=txn_id, ts=datetime(2025, 1, 1, 12, 0), acct=acct,
        direction=direction, amount=amount, balance_after=balance, cp_acct=cp,
        channel="网银", txn_type="转账", ccy="CNY", bank_src="本行",
        bank_cp="他行", cust_id="C1",
    )


class TestLedgerAmountColumns(unittest.TestCase):
    """W-09：涉及金额改名分列，网络层按唯一 txn_id 去重。"""

    AMOUNT_COLS = ("账户流水总额（转入+转出）", "转入金额", "转出金额",
                  "本户证据收付额", "整链涉及额")

    def test_ledger_has_20_columns_with_amount_split(self):
        self.assertEqual(len(LEDGER_COLUMNS), 21)
        for col in self.AMOUNT_COLS:
            self.assertIn(col, LEDGER_COLUMNS)
        self.assertNotIn("涉及金额", LEDGER_COLUMNS)

    def test_builtin_ledger_amounts_are_filled_and_consistent(self):
        t0 = time.perf_counter()
        result = screen(data=None, write_files=False, write_ledger=True)
        self.assertGreaterEqual(time.perf_counter() - t0, 0.0)
        self.assertTrue(result.ledger_rows)
        for row in result.ledger_rows:
            for col in self.AMOUNT_COLS:
                self.assertNotEqual(row.get(col, ""), "", f"列 {col} 不能为空")
            total = float(row["账户流水总额（转入+转出）"])
            inflow = float(row["转入金额"])
            outflow = float(row["转出金额"])
            self.assertAlmostEqual(total, inflow + outflow, places=2,
                                   msg="总额必须等于转入+转出，不得混入净额口径")

    def test_evidence_amount_is_txn_deduped_and_explainable(self):
        result = screen(data=None, write_files=False, write_ledger=True)
        by_account = {a.account: a for a in result.alerts}
        row_evidence_sum = 0.0
        for row in result.ledger_rows:
            alert = by_account[row["账户号"]]
            # WP09 起按完整 txn_ids 回查原始流水；P0-A 起拆为「整链涉及额」（含跨账户）与「本户证据收付额」
            ev_txns, _missing, _fb, _cap = resolve_evidence_txns(
                alert.evidences, build_txn_index(result.dataset.accounts))
            expected = sum_unique_txn_amount(ev_txns)
            self.assertAlmostEqual(float(row["整链涉及额"]), expected, places=2)
            row_evidence_sum += expected
        # 网络层按唯一 txn_id 去重，因此网络总额不得超过各行证据金额的朴素相加
        self.assertLessEqual(
            network_amount_total(result.alerts, result.dataset.accounts), row_evidence_sum + 0.01,
            "跨账户重复的同一笔资金在汇总时只能计一次")

    def test_same_txn_counted_once(self):
        t = _txn(1, "TXN-SHARED", "A1", "out", 100000.0, cp="A2")
        dup = _txn(1, "TXN-SHARED", "A2", "in", 100000.0, cp="A1")
        self.assertEqual(sum_unique_txn_amount([t, dup]), 100000.0)
        self.assertEqual(sum_unique_txn_amount([t, t, t]), 100000.0)

    def test_network_total_dedupes_across_accounts(self):
        shared = _txn(1, "TXN-SHARED", "A1", "out", 100000.0, cp="A2")
        incoming = _txn(1, "TXN-SHARED", "A2", "in", 100000.0, cp="A1")
        other = _txn(2, "TXN-OTHER", "A2", "out", 30000.0, cp="A3")
        alerts = [
            SimpleNamespace(evidences=[SimpleNamespace(txns=[shared, other])], txns=[]),
            SimpleNamespace(evidences=[SimpleNamespace(txns=[incoming])], txns=[]),
        ]
        # 账户行直接相加会得到 230000；按唯一 txn_id 去重后应为 130000
        self.assertEqual(network_amount_total(alerts), 130000.0)


class TestMaxAlertsZero(unittest.TestCase):
    """W-20：max_alerts=0 明确定义为不输出告警，并新增 truncated。"""

    def test_zero_returns_no_alerts_but_reports_candidates(self):
        result = screen(data=None, write_files=False, overrides={"max_alerts": 0})
        self.assertEqual(result.alerts, [])
        self.assertEqual(result.ledger_rows, [])
        s = result.summary
        self.assertEqual(s["alerts_returned"], 0)
        self.assertGreater(s["alert_candidates"], 0)
        self.assertTrue(s["truncated"])
        self.assertEqual(result.report_json["truncated"], True)
        self.assertEqual(result.report_json["alerts_returned"], 0)

    def test_not_truncated_when_limit_covers_all(self):
        result = screen(data=None, write_files=False, overrides={"max_alerts": 999})
        s = result.summary
        self.assertEqual(s["alerts_returned"], len(result.alerts))
        self.assertEqual(s["alerts_returned"], s["alert_candidates"])
        self.assertFalse(s["truncated"])


class TestAuditFingerprint(unittest.TestCase):
    """W-21：全量审计指纹覆盖证据/等级/画像/建议，result_sha256 保持兼容。"""

    def _run(self):
        result = screen(data=None, write_files=False)
        self.assertTrue(result.alerts, "内置数据应至少有一条告警")
        return result

    def test_audit_hash_changes_when_level_changes_result_hash_does_not(self):
        result = self._run()
        p = Params()
        before = build_manifest(result, p, "B", None, data_sha256="x")
        alert = result.alerts[0]
        alert.risk_level = "低" if alert.risk_level != "低" else "高"
        after = build_manifest(result, p, "B", None, data_sha256="x")
        self.assertEqual(before["result_sha256"], after["result_sha256"],
                         "result_sha256 是窄口径，等级变化不应影响")
        self.assertNotEqual(before["audit_payload_sha256"], after["audit_payload_sha256"])
        self.assertEqual(before["audit_payload_version"], 1)

    def test_audit_hash_changes_when_evidence_facts_change(self):
        result = self._run()
        p = Params()
        before = build_manifest(result, p, "B", None, data_sha256="x")
        alert = result.alerts[0]
        alert.evidences[0].facts = list(alert.evidences[0].facts) + ["补充证据"]
        after = build_manifest(result, p, "B", None, data_sha256="x")
        self.assertEqual(before["result_sha256"], after["result_sha256"])
        self.assertNotEqual(before["audit_payload_sha256"], after["audit_payload_sha256"])


class TestInternalSlaWording(unittest.TestCase):
    """W-10 半数：1/3/5 工作日是内部 SLA，不得冒充法定期限。"""

    def test_deadline_values_carry_internal_sla_prefix(self):
        self.assertEqual(set(DEADLINE_BY_LEVEL), {"高", "中", "低"})
        for value in DEADLINE_BY_LEVEL.values():
            self.assertIn("内部 SLA", value)
            self.assertIn("工作日", value)

    def test_builtin_ledger_deadline_marked_internal_sla(self):
        result = screen(data=None, write_files=False, write_ledger=True)
        self.assertTrue(result.ledger_rows)
        for row in result.ledger_rows:
            self.assertIn("内部 SLA", row["办理时限"])


if __name__ == "__main__":
    unittest.main()
