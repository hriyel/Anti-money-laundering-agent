"""补 aml_lib/ledger.py 未覆盖分支的单元测试（coverage 实测 26 行未覆盖）。

目标分支：format_ts 空值/裸格式、_sha256_file 非文件路径、network_amount_total
两处兜底、resolve_evidence_txns 的缺失 ID / 展示样本回退 / 截断计数、_warn 幂等写入、
build_ledger 的证据兜底与三类口径告警、write_ledger_csv 落盘、render_ledger_markdown
空表、build_manifest 的数据指纹计算。

导入约定：aml_lib/__init__.py 的 re-export 会遮住同名子模块，取 ledger 模块对象
必须用 importlib.import_module，便于 mock.patch.object(st, ...) 打模块级常量。
"""

import csv
import hashlib
import importlib
import os
import tempfile
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest import mock

st = importlib.import_module("aml_lib.ledger")
dataio = importlib.import_module("aml_lib.dataio")
rules = importlib.import_module("aml_lib.rules")
fusion = importlib.import_module("aml_lib.fusion")
params_mod = importlib.import_module("aml_lib.params")


def make_txn(txn_id, acct="6222A", direction="out", amount=1000.0,
             cp_acct="6222B", idx=1):
    """构造一笔字段齐全的最小原始流水，时间固定便于断言。"""
    return dataio.Txn(
        idx=idx, txn_id=txn_id,
        ts=datetime(2026, 11, 1, 10, 0, 0),
        acct=acct, direction=direction, amount=amount,
        balance_after=None, cp_acct=cp_acct,
        channel="网银", txn_type="转账", ccy="CNY",
        bank_src="BANK-A", bank_cp="BANK-B", cust_id="CUST001",
    )


def make_evidence(rule_id="R05", account="6222A", txn_ids=None, txns=None):
    """构造一条最小证据；txn_ids/txns 默认空列表。"""
    return rules.Evidence(
        rule_id=rule_id, rule_name="测试规则", pattern="测试形态",
        account=account, score=60, facts=["测试事实"],
        txn_ids=list(txn_ids or []), txns=list(txns or []),
    )


def make_alert(account="6222A", evidences=None, txns=None,
               risk_level="高", risk_score=80):
    """构造一条最小告警。"""
    return fusion.AccountAlert(
        account=account, risk_score=risk_score, risk_level=risk_level,
        evidences=list(evidences or []), txns=list(txns or []),
        suggestions=["核实资金来源"], cust_id="CUST001",
    )


def make_result(alerts, accounts=None):
    """构造 build_ledger / build_manifest 需要的最小 ScreenResult 形态对象。"""
    ds = dataio.DataSet(txns=[], accounts=dict(accounts or {}))
    return SimpleNamespace(
        generated_at=datetime(2026, 11, 30, 12, 0, 0),
        dataset=ds,
        alerts=list(alerts),
        warnings=[],
        summary={"total_transactions": 5, "screened_accounts": 2,
                 "rule_hit_counts": {"R05": 1}},
        report_md="# 测试报告",
    )


class TestFormatTs(unittest.TestCase):
    def test_none_returns_empty_string(self):
        """dt 为 None 时返回空串（不抛错、不臆造时间）。"""
        self.assertEqual(st.format_ts(None), "")

    def test_naive_datetime_keeps_bare_format(self):
        """naive 时间不臆造偏移，退回裸格式。"""
        self.assertEqual(
            st.format_ts(datetime(2026, 11, 1, 10, 0, 0)),
            "2026-11-01 10:00:00")

    def test_aware_datetime_keeps_offset(self):
        """带时区的时间输出偏移，避免报告时间被误读。"""
        from datetime import timedelta, timezone
        out = st.format_ts(datetime(2026, 11, 27, 14, 21, 0,
                                    tzinfo=timezone(timedelta(hours=8))))
        self.assertEqual(out, "2026-11-27 14:21:00+08:00")


class TestSha256File(unittest.TestCase):
    def test_missing_or_empty_path_returns_empty(self):
        """路径为空或文件不存在时返回空串，不抛错。"""
        self.assertEqual(st._sha256_file(None), "")
        self.assertEqual(st._sha256_file(""), "")
        self.assertEqual(st._sha256_file("/nonexistent/never.csv"), "")

    def test_real_file_hash_matches_hashlib(self):
        """真实文件按内容分块取哈希，与 hashlib 直算一致。"""
        content = b"acct,amount\n6222,100\n"
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "data.csv")
            with open(p, "wb") as fh:
                fh.write(content)
            self.assertEqual(
                st._sha256_file(p), hashlib.sha256(content).hexdigest())


class TestNetworkAmountTotal(unittest.TestCase):
    def test_unresolved_evidence_falls_back_to_alert_txns(self):
        """证据 txn_ids 回查不到时退回告警展示样本，且不混入索引中无关流水。"""
        t_idx = make_txn("T-IN", amount=100.0)      # 索引里有但证据未引用
        t_show = make_txn("T-SHOW", amount=250.0)   # 告警展示样本
        alert = make_alert(evidences=[make_evidence(txn_ids=["NOPE"])],
                           txns=[t_show])
        total = st.network_amount_total([alert], {"6222A": [t_idx]})
        self.assertEqual(total, 250.0)

    def test_alert_txns_used_when_evidence_has_no_samples(self):
        """无 accounts 兜底路径：证据既无 txn_ids 又无展示样本时取告警自身流水。"""
        t_show = make_txn("T-A", amount=400.0)
        a1 = make_alert(evidences=[make_evidence(txn_ids=[], txns=[])],
                        txns=[t_show])
        t_ev = make_txn("T-B", amount=100.0, idx=2)
        a2 = make_alert(account="6222B",
                        evidences=[make_evidence(txn_ids=[], txns=[t_ev])],
                        txns=[])
        self.assertEqual(st.network_amount_total([a1, a2]), 500.0)


class TestResolveEvidenceTxns(unittest.TestCase):
    def test_missing_txn_ids_reported(self):
        """回查不到的 txn_id 进入 missing 列表，不允许静默丢弃。"""
        idx = st.build_txn_index({"6222A": [make_txn("T1", amount=10.0)]})
        out, missing, fallback, capped = st.resolve_evidence_txns(
            [make_evidence(txn_ids=["T1", "GONE"])], idx)
        self.assertEqual(missing, ["GONE"])
        self.assertEqual(fallback, 0)
        self.assertEqual(capped, 0)
        self.assertEqual([t.txn_id for t in out], ["T1"])

    def test_fallback_display_samples_deduped(self):
        """无 txn_ids 的证据退回展示样本：按 txn_id 去重，无 id 样本原样保留并计数。"""
        t2 = make_txn("T2", amount=20.0, idx=2)
        t2dup = make_txn("T2", amount=20.0, idx=3)   # 同一 txn_id，应去重
        t_noid = make_txn("", amount=30.0, idx=4)    # 无 txn_id，原样保留
        ev = make_evidence(txn_ids=[], txns=[t2, t2dup, t_noid])
        out, missing, fallback, capped = st.resolve_evidence_txns([ev], {})
        self.assertEqual(fallback, 1)
        self.assertEqual(missing, [])
        # 三条样本去重后剩 2 条：T2 一次 + 无 id 样本一次
        self.assertEqual([t.txn_id for t in out], ["T2", ""])
        # 汇总按唯一 txn_id：T2 只计一次 + 无 id 的 30 元
        self.assertEqual(st.sum_unique_txn_amount(out), 50.0)

    def test_capped_evidence_counted(self):
        """txn_ids 条数恰达记录上限（21/50）的证据被计数，供台账口径告警使用。"""
        idx = st.build_txn_index({"6222A": [
            make_txn("T1"), make_txn("T2", idx=2)]})
        with mock.patch.object(st, "EVIDENCE_ID_CAPS", (2,)):
            out, missing, fallback, capped = st.resolve_evidence_txns(
                [make_evidence(txn_ids=["T1", "T2"])], idx)
        self.assertEqual(capped, 1)
        self.assertEqual(len(out), 2)


class TestWarn(unittest.TestCase):
    def test_warn_idempotent_and_tolerant(self):
        """_warn 幂等（同一消息只写一次），且容忍无 warnings / 非列表的 result。"""
        res = SimpleNamespace(warnings=[])
        st._warn(res, "口径告警")
        st._warn(res, "口径告警")
        self.assertEqual(res.warnings, ["口径告警"])
        # 无 warnings 属性或非列表：静默忽略，不抛错
        st._warn(SimpleNamespace(), "不报错")
        st._warn(SimpleNamespace(warnings="不是列表"), "不报错")


class TestBuildLedgerFallback(unittest.TestCase):
    def test_evidence_fallback_to_alert_txns(self):
        """证据完全查不到交易时整链涉及额退回告警展示样本，行字段口径正确。"""
        t_show = make_txn("T9", amount=1234.5)
        alert = make_alert(
            evidences=[make_evidence(txn_ids=[], txns=[])], txns=[t_show])
        result = make_result([alert], accounts={})
        rows = st.build_ledger(result, params_mod.Params(), "COV01")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["台账编号"], "AML-COV01-001")
        self.assertEqual(row["账户流水总额（转入+转出）"], "1234.50")
        self.assertEqual(row["转出金额"], "1234.50")
        self.assertEqual(row["转入金额"], "0.00")
        self.assertEqual(row["整链涉及额"], "1234.50")
        self.assertEqual(row["本户证据收付额"], "1234.50")
        self.assertEqual(row["风险分"], "80")
        self.assertEqual(row["疑点类型"], fusion.PATTERN_TAG.get("R05", "R05"))
        self.assertEqual(row["处置状态"], "待核查")
        self.assertEqual(row["办理时限"], "内部 SLA：1 个工作日")
        # 同一批回退应留下口径告警（幂等去重）
        self.assertEqual(
            [w for w in result.warnings if "退回其展示样本金额" in w].__len__(), 1)


class TestBuildLedgerCaliberWarnings(unittest.TestCase):
    def test_missing_fallback_capped_warnings(self):
        """缺失 txn_id / 未记录 txn_ids / 达到截断上限三类情形各写一条口径告警。"""
        t1 = make_txn("X1", amount=100.0)
        t2 = make_txn("X2", amount=200.0, idx=2)
        t3 = make_txn("T3", amount=50.0, acct="6222C", idx=3)
        a_miss = make_alert(
            account="6222A",
            evidences=[make_evidence(txn_ids=["MISS-1"])],
            txns=[make_txn("T4", amount=10.0, idx=4)])
        a_fb = make_alert(
            account="6222C",
            evidences=[make_evidence(txn_ids=[], txns=[t3])], txns=[])
        a_cap = make_alert(
            account="6222B",
            evidences=[make_evidence(txn_ids=["X1", "X2"])], txns=[])
        result = make_result([a_miss, a_fb, a_cap], accounts={"6222B": [t1, t2]})
        with mock.patch.object(st, "EVIDENCE_ID_CAPS", (2,)):
            rows = st.build_ledger(result, params_mod.Params(), "COV02")
        warns = result.warnings
        self.assertEqual(len(warns), 3)
        self.assertTrue(any("1 个 txn_id 未在原始流水中找到" in w for w in warns))
        self.assertTrue(any("1 条证据未记录 txn_ids" in w for w in warns))
        self.assertTrue(any("1 条证据的 txn_ids 已达记录上限" in w for w in warns))
        # 回查成功的证据按原始流水计整链金额（X1+X2=300）
        by_acct = {r["账户号"]: r for r in rows}
        self.assertEqual(by_acct["6222B"]["整链涉及额"], "300.00")
        # 回退展示样本的证据金额也进整链涉及额（T3=50）
        self.assertEqual(by_acct["6222C"]["整链涉及额"], "50.00")


class TestWriteLedgerCsv(unittest.TestCase):
    def test_write_rows_and_read_back(self):
        """写出 UTF-8 BOM CSV，列顺序与 LEDGER_COLUMNS 一致，数值可回读。"""
        t_show = make_txn("T9", amount=1234.5)
        alert = make_alert(
            evidences=[make_evidence(txn_ids=[], txns=[])], txns=[t_show])
        result = make_result([alert], accounts={})
        rows = st.build_ledger(result, params_mod.Params(), "COV01")
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "sub", "ledger.csv")
            ret = st.write_ledger_csv(rows, path)
            self.assertEqual(ret, path)
            with open(path, "rb") as fh:
                self.assertEqual(fh.read(3), b"\xef\xbb\xbf")  # Excel 双击不乱码
            with open(path, encoding="utf-8-sig", newline="") as fh:
                reader = csv.DictReader(fh)
                self.assertEqual(reader.fieldnames, st.LEDGER_COLUMNS)
                got = list(reader)
            self.assertEqual(len(got), 1)
            self.assertEqual(got[0]["台账编号"], rows[0]["台账编号"])
            self.assertEqual(
                got[0]["账户流水总额（转入+转出）"],
                rows[0]["账户流水总额（转入+转出）"])
            self.assertEqual(got[0]["整链涉及额"], "1234.50")


class TestRenderLedgerMarkdown(unittest.TestCase):
    def test_empty_rows_message(self):
        """空台账渲染固定提示语，而不是空表头。"""
        self.assertEqual(
            st.render_ledger_markdown([]), "本次筛查无告警账户，台账为空。")


class TestBuildManifest(unittest.TestCase):
    def test_data_sha256_computed_from_file(self):
        """未显式传 data_sha256 时对数据文件现算指纹，data_file 为绝对路径。"""
        content = b"acct,amount\n6222,100\n"
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "data.csv")
            with open(p, "wb") as fh:
                fh.write(content)
            result = make_result([make_alert(evidences=[make_evidence()])])
            m = st.build_manifest(result, params_mod.Params(), "COV03", data_path=p)
        self.assertEqual(m["data_sha256"], hashlib.sha256(content).hexdigest())
        self.assertEqual(m["data_file"], os.path.abspath(p))
        self.assertEqual(m["alert_count"], 1)
        self.assertEqual(m["levels"], {"高": 1, "中": 0, "低": 0})
        self.assertEqual(m["audit_payload_version"], 1)
        self.assertEqual(len(m["result_sha256"]), 64)
        self.assertEqual(len(m["audit_payload_sha256"]), 64)
        self.assertEqual(
            m["report_sha256"],
            hashlib.sha256("# 测试报告".encode("utf-8")).hexdigest())

    def test_inline_csv_marked_not_inlined(self):
        """内联 CSV 文本不是文件名：data_file 标 <inline-csv>，不把整份数据灌进清单。"""
        result = make_result([])
        inline = "acct,amount\n6222,100"
        m = st.build_manifest(result, params_mod.Params(), "COV04", data_path=inline)
        self.assertEqual(m["data_file"], "<inline-csv>")
        self.assertEqual(m["data_sha256"], "")   # 非文件路径无文件指纹
        # 显式传入指纹时不重算、不覆盖
        m2 = st.build_manifest(result, params_mod.Params(), "COV04",
                               data_path=inline, data_sha256="deadbeef")
        self.assertEqual(m2["data_sha256"], "deadbeef")
        self.assertEqual(m2["data_file"], "<inline-csv>")


if __name__ == "__main__":
    unittest.main()
