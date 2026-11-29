"""WP-11 摘要层透明度的行为级单测（skip/断言未执行 → 警告 + score_hint 不完整）。

覆盖：
  - summary_counters 三行计数（检查通过数 / skip 数 / 指标断言实际执行数）与「不完整」判定
  - render_summary 全绿保持 score_hint=100/100 裸展示；skip 态顶部警告 + 「不完整」且不裸展示 100
  - skip 制造走 WP-7 探针套路：/tmp 夹具副本翻数据（TX0000001→TX0000001X），
    指纹未命中 → skip 态 → 摘要必须显式告警（跑完销毁）

运行：python3 -m unittest discover -s tests
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SELFTEST = os.path.join(ROOT, "scripts", "selftest.py")
EVAL_SCRIPT = os.path.join(ROOT, "eval", "evaluate.py")
DATA = os.path.join(ROOT, "data", "zh_retail.csv")
LABELS = os.path.join(ROOT, "data", "zh_retail_account_labels.csv")


def _load(path: str, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


st = _load(SELFTEST, "selftest_under_test_wp11")


def _checks(statuses: dict) -> list:
    out = []
    for cid, status in statuses.items():
        weight, required, name = st.WEIGHTS[cid]
        out.append({"id": cid, "name": name, "weight": weight, "required": required,
                    "status": status, "detail": "", "evidence": {}})
    return out


def _all_pass_checks() -> list:
    return _checks({cid: "pass" for cid in st.WEIGHTS})


class SummaryCountersTest(unittest.TestCase):
    def test_all_green_counts(self):
        counters = st.summary_counters(_all_pass_checks())
        self.assertEqual(counters["passed"], 13)
        self.assertEqual(counters["total"], 13)
        self.assertEqual(counters["skip_total"], 0)
        self.assertEqual((counters["metric_executed"], counters["metric_total"]), (7, 7))
        self.assertFalse(counters["incomplete"])

    def test_check_skip_marks_incomplete(self):
        checks = _all_pass_checks()
        for c in checks:
            if c["id"] == "zh_retail":
                c["status"] = "skip"
        counters = st.summary_counters(checks)
        self.assertEqual(counters["skip_checks"], 1)
        self.assertEqual(counters["metric_executed"], 6)
        self.assertTrue(counters["incomplete"], "任一 skip 必须判不完整")

    def test_unit_test_skip_marks_incomplete(self):
        checks = _all_pass_checks()
        for c in checks:
            if c["id"] == "unit_tests":
                c["evidence"] = {"skipped": 2}
        counters = st.summary_counters(checks)
        self.assertEqual(counters["skip_unit_tests"], 2)
        self.assertEqual(counters["skip_total"], 2)
        self.assertTrue(counters["incomplete"])


class RenderSummaryTest(unittest.TestCase):
    def setUp(self):
        self.checks = _all_pass_checks()

    def _render(self, checks, score=100):
        return st.render_summary(score=score, gate=True, runtime=15.0,
                                 generated_at="2026-11-29T00:00:00",
                                 git_rev="deadbee", checks=checks)

    def test_green_keeps_bare_score_hint(self):
        s = self._render(self.checks)
        self.assertFalse(s["incomplete"])
        text = "\n".join(s["stdout"])
        self.assertIn("score_hint=100/100", text)
        self.assertNotIn("不完整", text)
        self.assertNotIn("⚠", text)
        self.assertEqual(s["warnings"], [])
        for line in ("检查通过数：13/13", "skip 数：0（检查级 0 + 单元测试级 0）",
                     "指标断言实际执行数：7/7"):
            self.assertIn(line, text, f"摘要三行计数缺失：{line}")
        md = "\n".join(s["md"])
        self.assertIn("得分（证据层）：100/100", md)
        self.assertNotIn("⚠", md)

    def test_skip_state_warns_and_is_not_bare_100(self):
        checks = list(self.checks)
        for c in checks:
            if c["id"] == "zh_retail":
                c["status"] = "skip"
        s = self._render(checks)
        self.assertTrue(s["incomplete"])
        self.assertTrue(s["warnings"], "json warnings 必须非空")
        text = "\n".join(s["stdout"])
        self.assertTrue(text.splitlines()[0].startswith("⚠"),
                        "警告行必须在摘要顶部")
        self.assertIn("不完整", text)
        self.assertIn("score_hint=100/100（不完整）", text)
        self.assertNotIn("score_hint=100/100  用时", text,
                         "score_hint 不得再裸展示 100")
        md = "\n".join(s["md"])
        self.assertTrue(md.splitlines()[2].startswith("> ⚠"),
                        "Markdown 摘要顶部必须有警告行")
        self.assertIn("得分（证据层）：100/100（不完整）", md)


class SkipProbeAcceptanceTest(unittest.TestCase):
    """验收：制造一次 skip（WP-7 探针套路：/tmp 夹具副本翻数据，跑完销毁），
    摘要必须显示警告且 score_hint 不再裸展示 100。"""

    def test_fingerprint_flip_skip_renders_incomplete_summary(self):
        eval_mod = _load(EVAL_SCRIPT, "evaluate_under_test_wp11")
        tmp = tempfile.mkdtemp(prefix="wp11_skip_probe_")
        try:
            data_copy = os.path.join(tmp, "data_tweaked.csv")
            with open(DATA, encoding="utf-8-sig") as src, \
                    open(data_copy, "w", encoding="utf-8") as dst:
                for index, line in enumerate(src):
                    if index == 1:
                        dst.write(line.replace("TX0000001", "TX0000001X", 1))
                    else:
                        dst.write(line)
            labels, _ = eval_mod.validate_labels(data_copy, LABELS)
            baseline = eval_mod.check_baseline_fingerprint(data_copy, LABELS, labels)
            self.assertFalse(baseline["baseline_matched"],
                             "翻数据后指纹必须未命中（skip 制造成功）")
            # 指纹未命中 → 基线断言显式 skip（WP-7 语义）→ 摘要层必须显式不完整
            checks = _all_pass_checks()
            for c in checks:
                if c["id"] == "unit_tests":
                    c["evidence"] = {"skipped": 1}
            s = st.render_summary(score=100, gate=True, runtime=1.0,
                                  generated_at="t", git_rev="t", checks=checks)
            self.assertTrue(s["incomplete"])
            text = "\n".join(s["stdout"])
            self.assertTrue(text.splitlines()[0].startswith("⚠"))
            self.assertIn("不完整", text)
            self.assertNotIn("score_hint=100/100  用时", text,
                             "score_hint 不得再裸展示 100")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
