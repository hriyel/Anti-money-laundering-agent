"""规则回归测试（W-07 / W-08 / W-10 / W-11 / W-19）。

对应工单：`.dsh-switchman/整改工单.md` W-07、W-08、W-10、W-11、W-19。
运行：python3 -m unittest discover -s tests
"""
from __future__ import annotations

import inspect
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import aml_lib.fusion as fusion_mod  # noqa: E402
import aml_lib.rules as rules_mod  # noqa: E402
from aml_lib import Params, aml_screen  # noqa: E402
from aml_lib.dataio import load_transactions  # noqa: E402
from aml_lib.features import build_features  # noqa: E402
from aml_lib.rules import run_rules  # noqa: E402

HEADER = ("交易编号,交易时间,客户编号,账号,交易方向,交易金额,交易后余额,"
          "对手账号,交易渠道,交易类型,币种,本方银行,对手银行")

BASE = datetime(2026, 1, 1, 9, 0, 0)


def row(idx: int, ts: datetime, acct: str, direction: str, amount: float,
        cp: str = "CP1", channel: str = "手机银行", txn_type: str = "转账",
        balance: float = 1000.0) -> str:
    return (f"T{idx:05d},{ts:%Y-%m-%d %H:%M:%S},CU{idx:05d},{acct},{direction},"
            f"{amount:.2f},{balance:.2f},{cp},{channel},{txn_type},CNY,某银行,他行")


def write_csv(lines: list[str]) -> str:
    fd, path = tempfile.mkstemp(suffix=".csv")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(HEADER + "\n")
        f.write("\n".join(lines) + "\n")
    return path


def run_csv(lines: list[str], p: Params | None = None):
    path = write_csv(lines)
    ds = load_transactions(path)
    bundle = build_features(ds)
    return run_rules(ds, bundle, p or Params()), bundle


def evidences(run, rule_id: str, acct: str | None = None):
    return [e for e in run.evidences
            if e.rule_id == rule_id and (acct is None or e.account == acct)]


# ---------------------------------------------------------------- W-07 数据
# 历史：-200/-199/-198 天各转入 1 万（日均 1 万）；静默 198 天后于第 0 天激活，
# 24 小时内 2 笔共 12 万。追加的未来流水在第 +10 天，不得改变已激活事件的证据。
def r04_rows() -> list[str]:
    lines = [row(i + 1, BASE - timedelta(days=d), "A1", "in", amt)
             for i, (d, amt) in enumerate([(200, 10000.0), (199, 10000.0), (198, 10000.0)])]
    lines.append(row(4, BASE, "A1", "in", 60000.0))
    lines.append(row(5, BASE + timedelta(hours=2), "A1", "in", 60000.0))
    return lines


def r04_future_rows() -> list[str]:
    return [row(6, BASE + timedelta(days=10), "A1", "in", 300000.0),
            row(7, BASE + timedelta(days=11), "A1", "in", 200000.0)]


# ---------------------------------------------------------------- W-19 数据
# R1：7 天为一块，第 0/1/2/4 块各有 3 笔共约 1 万，第 3 块零交易（零周），
# 第 5 块出现 20 万突变。历史均值应只由非零块构成。
def r12_rows() -> list[str]:
    lines: list[str] = []
    idx = 0
    for block in (0, 1, 2, 4):
        for j in range(3):
            idx += 1
            lines.append(row(idx, BASE + timedelta(days=7 * block + 1, hours=j),
                             "R1", "in", 3333.33, cp=f"P{block}_{j}"))
    idx += 1
    lines.append(row(idx, BASE + timedelta(days=36), "R1", "in", 200000.0, cp="P5"))
    return lines


class TestW07Baseline(unittest.TestCase):
    def test_r04_baseline_uses_prefix_only(self):
        """基线只用激活前历史：前缀数据的日均应为 1 万，而不是全期的 5 万。"""
        run, _ = run_csv(r04_rows())
        evs = evidences(run, "R04", "A1")
        self.assertEqual(len(evs), 1, "A1 应只报首个激活点")
        self.assertAlmostEqual(evs[0].metrics["baseline_daily"], 10000.0, places=2)
        self.assertAlmostEqual(evs[0].metrics["multiple"], 12.0, places=1)

    def test_r04_evidence_unchanged_after_future_txns(self):
        """追加未来流水后，原激活事件的证据与判定完全一致（无前视污染）。"""
        prefix, _ = run_csv(r04_rows())
        appended, _ = run_csv(r04_rows() + r04_future_rows())

        before = evidences(prefix, "R04", "A1")
        after = evidences(appended, "R04", "A1")
        self.assertEqual(len(before), 1)
        self.assertEqual(len(after), 1, "追加未来流水不得改变激活事件数量")
        b, a = before[0], after[0]
        self.assertEqual(b.facts, a.facts, "追加未来流水后事实文案必须不变")
        self.assertEqual(b.metrics, a.metrics, "追加未来流水后度量必须不变")
        self.assertEqual(b.txn_ids, a.txn_ids, "追加未来流水后证据交易必须不变")
        self.assertEqual(b.score, a.score)
        self.assertEqual((b.start_ts, b.end_ts), (a.start_ts, a.end_ts))


class TestW08AccountAggregation(unittest.TestCase):
    def test_r05_uses_cumulative_window_inflows(self):
        """两笔 10 万转入 + 16 万转出：窗口口径比例为 80%，不是单笔口径 160%。"""
        lines = [
            row(1, BASE, "A9", "in", 100000.0, cp="C1"),
            row(2, BASE + timedelta(hours=1), "A9", "in", 100000.0, cp="C2"),
            row(3, BASE + timedelta(hours=3), "A9", "out", 160000.0, cp="D1"),
        ]
        run, _ = run_csv(lines, Params(fast_out_ratio=0.8))
        evs = evidences(run, "R05", "A9")
        self.assertEqual(len(evs), 1, "同一账户只能保留一个最佳证据（账户聚合）")
        ev = evs[0]
        self.assertAlmostEqual(ev.metrics["ratio"], 0.8, places=4)
        self.assertAlmostEqual(ev.metrics["out_amount"], 160000.0, places=2)
        self.assertAlmostEqual(ev.metrics["in_amount"], 200000.0, places=2)
        self.assertEqual(len(ev.txn_ids), 3, "证据必须覆盖窗口内全部转入与转出")

    def test_r05_does_not_blame_one_inflow_for_shared_window_outflow(self):
        """两笔 10 万转入 + 8 万转出仅为窗口流入的 40%，默认阈值下不得告警。"""
        lines = [
            row(1, BASE, "A9", "in", 100000.0, cp="C1"),
            row(2, BASE + timedelta(hours=1), "A9", "in", 100000.0, cp="C2"),
            row(3, BASE + timedelta(hours=3), "A9", "out", 80000.0, cp="D1"),
        ]
        run, _ = run_csv(lines)
        self.assertEqual(evidences(run, "R05", "A9"), [])

    def test_r05_ratio_is_capped_and_raw_ratio_is_disclosed(self):
        """期初余额可使转出大于窗口流入；判据比例封顶 100%，原始比例另行披露。"""
        lines = [
            row(1, BASE, "A9", "in", 100000.0, cp="C1"),
            row(2, BASE + timedelta(hours=3), "A9", "out", 150000.0, cp="D1"),
        ]
        run, _ = run_csv(lines)
        ev = evidences(run, "R05", "A9")[0]
        self.assertEqual(ev.metrics["ratio"], 1.0)
        self.assertEqual(ev.metrics["raw_ratio"], 1.5)
        self.assertEqual(ev.metrics["retention"], 0.0)

    def test_r05_excludes_inflows_outside_anchor_window(self):
        """窗口外流入不得进入分母，防止用无关资金稀释快出比例。"""
        lines = [
            row(1, BASE, "A9", "in", 100000.0, cp="C1"),
            row(2, BASE + timedelta(hours=3), "A9", "out", 80000.0, cp="D1"),
            row(3, BASE + timedelta(hours=25), "A9", "in", 1000000.0, cp="C2"),
        ]
        run, _ = run_csv(lines, Params(fast_out_ratio=0.8))
        ev = evidences(run, "R05", "A9")[0]
        self.assertEqual(ev.metrics["in_amount"], 100000.0)
        self.assertEqual(ev.metrics["ratio"], 0.8)


class TestW11MinAlertScore(unittest.TestCase):
    def test_min_alert_score_gradient_monotonic(self):
        """门槛梯度 0/50/65/80/90：入选户数单调不增，且高门槛确实减少输出。"""
        thresholds = (0, 50, 65, 80, 90)
        counts = {s: len(aml_screen(data=None, out_dir=None, write_files=False,
                                    overrides={"min_alert_score": s})["alerts"])
                  for s in thresholds}
        seq = [counts[s] for s in thresholds]
        for lo, hi in zip(seq, seq[1:]):
            self.assertGreaterEqual(lo, hi, f"门槛升高后入选户数不得增加：{counts}")
        self.assertGreater(counts[0], counts[80], f"门槛 0→80 应实际减少输出：{counts}")
        self.assertGreater(counts[80], counts[90], f"门槛 80→90 应继续减少输出：{counts}")


class TestW19SpikeMultiple(unittest.TestCase):
    def test_spike_multiple_text_follows_param(self):
        """facts 文案必须读 p.spike_multiple，不得写死「5 倍」。"""
        for k, expect in ((3.0, "3 倍"), (7.0, "7 倍")):
            p = Params().with_overrides({"spike_multiple": k})
            run, _ = run_csv(r12_rows(), p)
            evs = evidences(run, "R12", "R1")
            self.assertEqual(len(evs), 1, "R12 突变样本未命中")
            text = "".join(evs[0].facts)
            self.assertIn(expect, text, f"spike_multiple={k} 时文案应含「{expect}」：{text}")
            self.assertNotIn("5 倍", text, f"文案仍写死「5 倍」：{text}")

    def test_r12_zero_week_excluded_from_hist(self):
        """零交易块（第 3 块）排除在历史均值外；同时给出纳入 0 的对照值。"""
        run, _ = run_csv(r12_rows())
        evs = evidences(run, "R12", "R1")
        self.assertEqual(len(evs), 1, "R12 突变样本未命中")
        hist_mean = evs[0].metrics["hist_mean"]
        # 非零块：4 个 ≈9999.99 → 均值 9999.99；含零周：5 块 → 7999.99
        self.assertAlmostEqual(hist_mean, 9999.99, delta=1.0)
        zero_inclusive = (9999.99 * 4 + 0.0) / 5
        self.assertNotAlmostEqual(hist_mean, zero_inclusive, places=0,
                                  msg="零周似乎被计入历史均值，口径未披露一致")


class TestW10Wording(unittest.TestCase):
    def test_no_absolute_trade_background_claim(self):
        """R11 不得给出超出流水证据能力的绝对断言；改为可核实措辞。"""
        forbidden = "".join(["无对应", "贸易/消费", "背景"])
        src = inspect.getsource(rules_mod)
        self.assertNotIn(forbidden, src, "rules.py 仍存在超出流水证据能力的绝对断言")
        self.assertIn("仅凭流水无法验证", src)
        self.assertIn("需结合 KYC/合同/申报记录核实", src)

    def test_suggestion_has_compliance_precondition(self):
        """补报建议必须以合规核查为前提（R03 建议）。"""
        src = inspect.getsource(fusion_mod)
        self.assertIn("需以合规核查为前提", src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
