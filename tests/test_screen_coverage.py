"""screen.py 核心逻辑补测（M4）：纯函数 + ScreenResult 落盘/转 dict 分支。

只测确定性逻辑，不重跑整条筛查流水线（流水线契约由 tests/test_eval_contract.py 把守）。
"""
from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime
from unittest import mock

import importlib

# aml_lib/__init__ 把 screen() 函数 re-export，遮住同名子模块；importlib 取真模块对象。
st = importlib.import_module("aml_lib.screen")
from aml_lib.params import Params


class PrfTest(unittest.TestCase):
    """_prf：精确率/召回率合成（含空集守卫）。"""

    def test_overlap_counts(self):
        pred = {"a", "b"}
        truth = {"b", "c"}
        universe = {"a", "b", "c", "d"}
        got = st._prf(pred, truth, universe)
        self.assertEqual(got["alerts"], 2)
        self.assertEqual(got["tp"], 1)
        self.assertEqual(got["fp"], 1)
        self.assertEqual(got["fn"], 1)
        self.assertEqual(got["precision"], 0.5)
        self.assertEqual(got["recall"], 0.5)

    def test_empty_pred_and_truth_guards(self):
        # tp+fp==0 且 tp+fn==0 → 精确率/召回率守卫返回 0.0，不抛 ZeroDivision
        got = st._prf(set(), set(), {"a"})
        self.assertEqual(got["alerts"], 0)
        self.assertEqual(got["precision"], 0.0)
        self.assertEqual(got["recall"], 0.0)

    def test_perfect_prediction(self):
        got = st._prf({"a", "b"}, {"a", "b"}, {"a", "b"})
        self.assertEqual(got["precision"], 1.0)
        self.assertEqual(got["recall"], 1.0)


class LoadLabelsTest(unittest.TestCase):
    """_load_labels：真值写法兼容 + 空文件抛错。"""

    def _write(self, content: str) -> str:
        fd, path = tempfile.mkstemp(suffix=".csv")
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as fh:
            fh.write(content)
        self.addCleanup(os.remove, path)
        return path

    def test_truth_variants(self):
        path = self._write(
            "账号,是否可疑\n"
            "A1,1\nA2,Y\nA3,yes\nA4,true\nA5,是\nA6,0\nA7,\n"
        )
        got = st._load_labels(path)
        self.assertTrue(got["A1"])
        self.assertTrue(got["A2"])
        self.assertTrue(got["A3"])
        self.assertTrue(got["A4"])
        self.assertTrue(got["A5"])
        self.assertFalse(got["A6"])
        self.assertFalse(got["A7"])

    def test_blank_account_skipped(self):
        path = self._write("账号,是否可疑\n,1\nB1,1\n")
        got = st._load_labels(path)
        self.assertNotIn("", got)
        self.assertIn("B1", got)

    def test_empty_raises(self):
        path = self._write("账号,是否可疑\n")
        with self.assertRaises(ValueError):
            st._load_labels(path)


class ResolveInputTest(unittest.TestCase):
    """_resolve_input：显式路径 / 内置 demo / zh_retail 回退 / 全缺失抛错。"""

    def test_explicit_data_wins(self):
        self.assertEqual(st._resolve_input("foo.csv"), "foo.csv")

    def test_builtin_demo_when_exists(self):
        with mock.patch.object(st, "BUILTIN_DEMO", __file__):
            self.assertEqual(st._resolve_input(None), __file__)

    def test_fallback_to_zh_retail(self):
        # _resolve_input 的回退是 PKG_DIR/../data/zh_retail.csv：data/ 在 PKG_DIR 的父目录。
        with tempfile.TemporaryDirectory() as d:
            sub = os.path.join(d, "pkg")
            os.makedirs(sub)
            data_dir = os.path.join(d, "data")
            os.makedirs(data_dir)
            zh = os.path.join(data_dir, "zh_retail.csv")
            with open(zh, "w", encoding="utf-8") as fh:
                fh.write("x")
            with mock.patch.object(st, "BUILTIN_DEMO", os.path.join(d, "no_demo.csv")), \
                 mock.patch.object(st, "PKG_DIR", sub):
                # _resolve_input 返回未折叠 ".." 的 join 结果，两边规范化再比。
                self.assertEqual(
                    os.path.normpath(st._resolve_input(None)), os.path.normpath(zh))

    def test_missing_everything_raises(self):
        with tempfile.TemporaryDirectory() as d:
            sub = os.path.join(d, "pkg")
            os.makedirs(sub)
            with mock.patch.object(st, "BUILTIN_DEMO", os.path.join(d, "no_demo.csv")), \
                 mock.patch.object(st, "PKG_DIR", sub):
                with self.assertRaises(FileNotFoundError):
                    st._resolve_input(None)


class HelpersTest(unittest.TestCase):
    """_new_batch_id / _params_summary。"""

    def test_batch_id_format(self):
        now = datetime(2026, 11, 30, 8, 30, 5)
        self.assertEqual(st._new_batch_id(now), "B20261130083005")

    def test_params_summary_mentions_key_fields(self):
        text = st._params_summary(Params())
        self.assertIn("窗口", text)
        self.assertIn("金额阈值", text)
        self.assertIn("灵敏度", text)
        self.assertIn("告警门槛", text)


def _minimal_result(**over) -> st.ScreenResult:
    base = dict(
        summary={"total_transactions": 0},
        alerts=[],
        warnings=[],
        params={},
        report_md="# r",
        report_json={"model_only": []},
        elapsed_seconds=0.1,
        batch_id="BTEST",
    )
    base.update(over)
    return st.ScreenResult(**base)


class SaveOutputsTest(unittest.TestCase):
    """ScreenResult.save_outputs：报告落盘 + 台账开关两分支。"""

    def test_writes_report_and_latest(self):
        with tempfile.TemporaryDirectory() as out:
            res = _minimal_result(write_ledger=False)
            res.save_outputs(out)
            self.assertTrue(os.path.exists(res.report_md_path))
            self.assertTrue(os.path.exists(res.report_json_path))
            self.assertTrue(os.path.exists(os.path.join(out, "latest.md")))
            self.assertTrue(os.path.exists(os.path.join(out, "latest.json")))
            self.assertIsNone(res.ledger_csv_path)

    def test_write_ledger_true_creates_ledger_and_manifest(self):
        with tempfile.TemporaryDirectory() as out:
            res = _minimal_result(write_ledger=True, ledger_rows=[], manifest={"k": 1})
            res.save_outputs(out)
            self.assertTrue(res.ledger_csv_path and os.path.exists(res.ledger_csv_path))
            self.assertTrue(res.manifest_path and os.path.exists(res.manifest_path))


class ToDictTest(unittest.TestCase):
    """ScreenResult.to_dict：profile / report_uri 两个可选分支。"""

    def test_without_optional_fields(self):
        d = _minimal_result().to_dict()
        self.assertTrue(d["ok"])
        self.assertEqual(d["batch_id"], "BTEST")
        self.assertNotIn("profile", d)
        self.assertNotIn("report_uri", d)

    def test_with_profile_and_paths(self):
        res = _minimal_result(
            profile_info={"transactions": 1, "accounts": 1, "edges": 0},
            report_md_path="/tmp/x.md",
            report_json_path="/tmp/x.json",
        )
        d = res.to_dict()
        self.assertEqual(d["profile"]["transactions"], 1)
        self.assertEqual(d["report_uri"], "/tmp/x.md")
        self.assertEqual(d["report_json_uri"], "/tmp/x.json")


if __name__ == "__main__":
    unittest.main()
