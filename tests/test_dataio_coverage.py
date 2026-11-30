"""dataio.py 未覆盖分支补测（M4）：解析/校验/边界/异常分支。

只测确定性行为：解析辅助纯函数 + load_transactions 的行级跳过、截断、告警分支。
导入遵循仓内约定：aml_lib/__init__ 的 re-export 会遮住同名子模块，
必须用 importlib 取真模块对象（对模块级名字做 mock.patch.object 时也依赖它）。
"""
from __future__ import annotations

import importlib
import os
import tempfile
import unittest
from datetime import datetime

# aml_lib/__init__ 把部分名字 re-export，遮住同名子模块；importlib 取真模块对象。
st = importlib.import_module("aml_lib.dataio")

# 合法 CSV 表头（覆盖全部必需字段 + 交易后余额）与行构造辅助
HEADER = "交易编号,交易时间,账号,交易方向,交易金额,对手账号,交易后余额"


def _row(txn_id="T1", ts="2026-01-01 08:00:00", acct="A1", direction="out",
         amount="100", cp="CP1", balance="1000"):
    """拼一行合法流水（字段顺序与 HEADER 一致）。"""
    return f"{txn_id},{ts},{acct},{direction},{amount},{cp},{balance}"


def _csv(*rows, header=HEADER):
    """表头 + 数据行拼成 CSV 文本。"""
    return "\n".join([header, *rows]) + "\n"


def _txn(idx, txn_id, ts, direction="out", amount=100.0, acct="A1"):
    """构造 Txn（非被测分支字段给固定默认值）。"""
    return st.Txn(
        idx=idx, txn_id=txn_id, ts=ts, acct=acct, direction=direction,
        amount=amount, balance_after=None, cp_acct="CP1", channel="网银",
        txn_type="转账", ccy="CNY", bank_src="未知", bank_cp="未知", cust_id="C1",
    )


class ParseAmountTest(unittest.TestCase):
    """_parse_amount：空值哨兵、括号负数、非法数值、负数取绝对值。"""

    def test_none_returns_none(self):
        self.assertIsNone(st._parse_amount(None))

    def test_sentinel_returns_none(self):
        for raw in ("", "-", "--", "null", "None", "NULL", "  "):
            self.assertIsNone(st._parse_amount(raw), raw)

    def test_paren_negative_treated_as_positive(self):
        # 括号负数是会计口径，按流出取绝对值
        self.assertEqual(st._parse_amount("(1234.56)"), 1234.56)

    def test_invalid_returns_none(self):
        self.assertIsNone(st._parse_amount("abc"))
        self.assertIsNone(st._parse_amount("12.3.4"))

    def test_negative_takes_abs(self):
        self.assertEqual(st._parse_amount("-500"), 500.0)

    def test_common_formats(self):
        self.assertEqual(st._parse_amount("1,234.56 元"), 1234.56)
        self.assertEqual(st._parse_amount("¥88"), 88.0)


class ParseTimeTest(unittest.TestCase):
    """_parse_time：空串与不可解析时间返回 None，标准格式正常解析。"""

    def test_empty_returns_none(self):
        self.assertIsNone(st._parse_time(""))
        self.assertIsNone(st._parse_time("   "))

    def test_valid_format(self):
        self.assertEqual(st._parse_time("2026-01-05 08:30:00"),
                         datetime(2026, 1, 5, 8, 30, 0))

    def test_unparseable_returns_none(self):
        self.assertIsNone(st._parse_time("garbage"))


class NormDirectionTest(unittest.TestCase):
    """_norm_direction：精确词表之外的子串推断、金额负号推断、无法识别。"""

    def test_substring_out_and_in(self):
        self.assertEqual(st._norm_direction("网银转出", "100"), "out")
        self.assertEqual(st._norm_direction("ATM转入", "100"), "in")

    def test_negative_amount_implies_out(self):
        self.assertEqual(st._norm_direction("未知", "-100"), "out")

    def test_unknown_returns_none(self):
        self.assertIsNone(st._norm_direction("xyz", "100"))


class SniffAndReadTest(unittest.TestCase):
    """_sniff_delimiter / _read_text：分隔符兜底、GBK 文件解码、文本直传。"""

    def test_sniff_delimiter_fallback_and_detection(self):
        self.assertEqual(st._sniff_delimiter("a,b"), ",")          # 无分隔符达标 → 兜底逗号
        self.assertEqual(st._sniff_delimiter("a,b,c,d"), ",")
        self.assertEqual(st._sniff_delimiter("a\tb\tc\td"), "\t")

    def test_read_text_gbk_file(self):
        # GBK 字节对 utf-8 非法 → 走 UnicodeDecodeError 回退，最终 gb18030 解出
        content = "交易编号,交易时间\nT1,2026-01-01"
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "gbk.csv")
            with open(path, "wb") as fh:
                fh.write(content.encode("gbk"))
            self.assertEqual(st._read_text(path), content)

    def test_read_text_text_passthrough(self):
        # 演示模式：非文件路径的字符串原样返回
        text = "a,b\n1,2"
        self.assertEqual(st._read_text(text), text)


class HeaderMapTest(unittest.TestCase):
    """_build_header_map：英文别名大小写不敏感匹配。"""

    def test_case_insensitive_alias(self):
        # 别名表里 ts/cp_acct 无自别名，取真实别名的大写形式验证大小写不敏感匹配
        header = ["TXN_ID", "TIMESTAMP", "ACCOUNT_ID", "DR_CR",
                  "TRANSACTION_AMOUNT", "COUNTERPARTY"]
        got = st._build_header_map(header)
        self.assertEqual(got, {
            "txn_id": "TXN_ID", "ts": "TIMESTAMP", "acct": "ACCOUNT_ID",
            "direction": "DR_CR", "amount": "TRANSACTION_AMOUNT",
            "cp_acct": "COUNTERPARTY",
        })


class TxnAndDataSetTest(unittest.TestCase):
    """Txn.brief / DataSet.sorted_by_time。"""

    def test_brief_out_and_in(self):
        ts = datetime(2026, 1, 5, 8, 30, 0)
        out = _txn(0, "T1", ts, direction="out", amount=1234.5)
        self.assertEqual(out.brief(),
                         "2026-01-05 08:30:00 转出 1,234.50 元 对手CP1 网银/转账")
        inn = _txn(1, "T2", ts, direction="in", amount=88.0)
        self.assertEqual(inn.brief(),
                         "2026-01-05 08:30:00 转入 88.00 元 对手CP1 网银/转账")

    def test_sorted_by_time_breaks_tie_by_idx(self):
        a = _txn(0, "A", datetime(2026, 1, 1, 10, 0, 0))
        b = _txn(1, "B", datetime(2026, 1, 1, 9, 0, 0))
        c = _txn(2, "C", datetime(2026, 1, 1, 9, 0, 0))
        ds = st.DataSet(txns=[a, c, b])
        self.assertEqual([t.txn_id for t in ds.sorted_by_time()], ["B", "C", "A"])


class LoadTransactionsTest(unittest.TestCase):
    """load_transactions：空输入、缺列告警、截断、行级跳过、去重、进度回调。"""

    def test_empty_input(self):
        ds = st.load_transactions("")
        self.assertEqual(ds.txns, [])
        self.assertEqual(ds.warnings, ["输入为空文件，未解析到任何交易"])
        self.assertEqual(ds.stats, {"rows": 0})

    def test_missing_required_fields_warning(self):
        ds = st.load_transactions("col1,col2\n1,2\n")
        self.assertIn(
            "缺少必需字段: 交易编号、交易时间、账号、交易方向、交易金额、对手账号，相关规则将无法执行",
            ds.warnings,
        )
        self.assertIn("缺少交易后余额字段，快进快出与留存率规则改用时间序推算", ds.warnings)

    def test_missing_balance_warning_only(self):
        header = "交易编号,交易时间,账号,交易方向,交易金额,对手账号"
        text = "\n".join([header, "T1,2026-01-01 08:00:00,A1,out,100,CP1"]) + "\n"
        ds = st.load_transactions(text)
        self.assertEqual(ds.warnings,
                         ["缺少交易后余额字段，快进快出与留存率规则改用时间序推算"])
        self.assertEqual(len(ds.txns), 1)

    def test_max_rows_truncation(self):
        text = _csv(_row("T1"), _row("T2"), _row("T3"))
        ds = st.load_transactions(text, max_rows=2)
        self.assertEqual(len(ds.txns), 2)
        self.assertIn("数据超过 2 行上限，已截断，建议分批筛查", ds.warnings)

    def test_bad_amount_skipped(self):
        text = _csv(_row("T1", amount="abc"), _row("T2"))
        ds = st.load_transactions(text)
        self.assertEqual([t.txn_id for t in ds.txns], ["T2"])
        self.assertIn("交易金额/账号缺失或非法 1 行，已跳过", ds.warnings)

    def test_bad_direction_skipped(self):
        text = _csv(_row("T1", direction="xyz"), _row("T2"))
        ds = st.load_transactions(text)
        self.assertEqual([t.txn_id for t in ds.txns], ["T2"])
        self.assertIn("交易方向无法识别 1 行，已跳过", ds.warnings)

    def test_empty_acct_skipped(self):
        text = _csv(_row("T1", acct=""), _row("T2"))
        ds = st.load_transactions(text)
        self.assertEqual([t.txn_id for t in ds.txns], ["T2"])
        self.assertIn("交易金额/账号缺失或非法 1 行，已跳过", ds.warnings)

    def test_duplicate_txn_id_dedup(self):
        text = _csv(_row("DUP1"), _row("DUP1", ts="2026-01-01 09:00:00"))
        ds = st.load_transactions(text)
        self.assertEqual([t.txn_id for t in ds.txns], ["DUP1", "DUP1-2"])

    def test_progress_callback_called(self):
        rows = (f"T{i:05d},2026-01-01 08:00:00,A1,out,10.0,CP1,100.0"
                for i in range(1, 20001))
        text = "\n".join([HEADER, *rows]) + "\n"
        calls = []
        ds = st.load_transactions(text, progress=lambda n: calls.append(n))
        self.assertEqual(calls, [20000])
        self.assertEqual(len(ds.txns), 20000)

    def test_no_valid_records_warning(self):
        # 表头齐全但没有数据行 → 未解析到有效交易记录
        ds = st.load_transactions(HEADER + "\n")
        self.assertEqual(ds.txns, [])
        self.assertEqual(ds.warnings, ["未解析到有效交易记录"])

    def test_account_labels(self):
        text = _csv(_row("T1", acct="A1"), _row("T2", acct="A2"))
        ds = st.load_transactions(text)
        self.assertEqual(st.account_labels(ds), {"A1": 0, "A2": 0})


if __name__ == "__main__":
    unittest.main()
