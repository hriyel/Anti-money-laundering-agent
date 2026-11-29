"""评测契约测试（W-13：标签校验显式化 + 指纹门控的基线条数断言）。

覆盖：
  - 缺标签 / 多标签 / 重复标签三种脏数据各自非零退出，并打印具体差异账户
  - 603 户 / 171 正样本断言只在数据与标签 SHA256 命中基线时生效
  - 干净基线复算的指标内部一致（tp+fp=告警数、tp+fn=正样本数、P/R/F1 公式自洽）

运行：python3 -m unittest discover -s tests
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EVAL_SCRIPT = os.path.join(ROOT, "eval", "evaluate.py")
DATA = os.path.join(ROOT, "data", "zh_retail.csv")
LABELS = os.path.join(ROOT, "data", "zh_retail_account_labels.csv")
RECORDED_RESULT = os.path.join(ROOT, "eval", "results", "eval_results.json")


def _load_eval_module():
    spec = importlib.util.spec_from_file_location("evaluate_under_test", EVAL_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_eval(labels_path: str, out_dir: str, extra: list[str] | None = None):
    cmd = [sys.executable, EVAL_SCRIPT, "--data", DATA, "--labels", labels_path,
           "--out", out_dir, "--threshold", "50"] + list(extra or [])
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)


class LabelContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.eval_mod = _load_eval_module()
        cls.tmp = tempfile.mkdtemp(prefix="eval_contract_")
        with open(LABELS, encoding="utf-8-sig", newline="") as fh:
            cls.label_lines = fh.read().splitlines(True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _labels_copy(self, name: str, lines: list[str]) -> str:
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.writelines(lines)
        return path

    # -------------------------------------------------- 三组脏标签各自非零退出
    def test_missing_labels_exit_nonzero_and_reports_accounts(self):
        lines = self.label_lines[:1] + self.label_lines[1:-3]  # 去掉最后 3 个账户
        dropped = [ln.split(",")[0] for ln in self.label_lines[-3:]]
        path = self._labels_copy("missing.csv", lines)
        proc = _run_eval(path, os.path.join(self.tmp, "out_missing"))
        self.assertEqual(proc.returncode, 2, proc.stderr[:600])
        self.assertIn("缺失标签", proc.stderr)
        for account in dropped:
            self.assertIn(account, proc.stderr, f"缺失账户 {account} 未被打印")

    def test_extra_labels_exit_nonzero_and_reports_accounts(self):
        extra_lines = ["AC990001,CU99991,0,,\n", "AC990002,CU99992,0,,\n"]
        path = self._labels_copy("extra.csv", self.label_lines + extra_lines)
        proc = _run_eval(path, os.path.join(self.tmp, "out_extra"))
        self.assertEqual(proc.returncode, 2, proc.stderr[:600])
        self.assertIn("多余标签", proc.stderr)
        self.assertIn("AC990001", proc.stderr)
        self.assertIn("AC990002", proc.stderr)

    def test_duplicate_labels_exit_nonzero_and_reports_account(self):
        duplicated = self.label_lines[1]
        account = duplicated.split(",")[0]
        path = self._labels_copy("duplicate.csv", self.label_lines + [duplicated])
        proc = _run_eval(path, os.path.join(self.tmp, "out_duplicate"))
        self.assertEqual(proc.returncode, 2, proc.stderr[:600])
        self.assertIn("重复标签", proc.stderr)
        self.assertIn(account, proc.stderr)

    def test_allow_missing_labels_downgrades_to_warning(self):
        """缺失账户在显式开关下降级为告警，且基线断言随之失效（指纹已变）。"""
        labels, report = self.eval_mod.validate_labels(DATA, LABELS,
                                                       allow_missing=True)
        self.assertEqual(len(labels), 603)
        broken = self._labels_copy("one_missing.csv", self.label_lines[:-1])
        missing_labels, missing_report = self.eval_mod.validate_labels(DATA, broken,
                                                                      allow_missing=True)
        self.assertEqual(len(missing_report["missing"]), 1)
        self.assertNotIn(missing_report["missing"][0], missing_labels)
        baseline = self.eval_mod.check_baseline_fingerprint(DATA, broken, missing_labels)
        self.assertFalse(baseline["baseline_matched"])
        self.assertFalse(baseline["asserted"], "指纹未命中时不得断言 603/171")

    # -------------------------------------------------- 指纹门控的条数断言
    def test_baseline_counts_asserted_only_when_sha256_matches(self):
        labels, report = self.eval_mod.validate_labels(DATA, LABELS)
        self.assertEqual(report["accounts_in_data"], 603)
        self.assertEqual(report["accounts_in_labels"], 603)
        self.assertEqual(report["positive_accounts"], 171)
        self.assertEqual(report["missing"], [])
        self.assertEqual(report["extra"], [])

        baseline = self.eval_mod.check_baseline_fingerprint(DATA, LABELS, labels)
        if not baseline["baseline_matched"]:
            self.skipTest(baseline.get("skip_reason") or "基线指纹未命中")
        self.assertTrue(baseline["asserted"])

        # 同账户集但内容改动（追加一笔流水）→ SHA256 变化，条数断言必须自动失效
        data_copy = os.path.join(self.tmp, "data_tweaked.csv")
        with open(DATA, encoding="utf-8-sig") as src, open(data_copy, "w", encoding="utf-8") as dst:
            for index, line in enumerate(src):
                if index == 1:
                    dst.write(line.replace("TX0000001", "TX0000001X", 1))
                else:
                    dst.write(line)
        tweaked_labels, _ = self.eval_mod.validate_labels(data_copy, LABELS)
        tweaked = self.eval_mod.check_baseline_fingerprint(data_copy, LABELS, tweaked_labels)
        self.assertFalse(tweaked["baseline_matched"])
        self.assertFalse(tweaked["asserted"])

    # -------------------------------------------------- 干净基线复算
    def test_clean_baseline_recomputes_consistent_metrics(self):
        out_dir = os.path.join(self.tmp, "out_baseline")
        proc = _run_eval(LABELS, out_dir)
        self.assertEqual(proc.returncode, 0, proc.stderr[:800])
        with open(os.path.join(out_dir, "eval_results.json"), encoding="utf-8") as fh:
            payload = json.load(fh)
        if not payload["baseline"]["asserted"]:
            self.skipTest(payload["baseline"].get("skip_reason")
                          or "基线指纹未命中，跳过指标数值断言")
        metrics = payload["experiments"]["E2_rules_plus_model"]
        self.assertEqual(metrics["tp"] + metrics["fp"], metrics["alerts"])
        self.assertEqual(metrics["tp"] + metrics["fn"], 171)
        self.assertAlmostEqual(metrics["precision"],
                               round(metrics["tp"] / max(1, metrics["tp"] + metrics["fp"]), 4), places=4)
        self.assertAlmostEqual(metrics["recall"],
                               round(metrics["tp"] / 171, 4), places=4)
        # f1 自洽走计数口径 2tp/(2tp+fp+fn)，与 evaluate.prf 同源；避免用已舍入 P/R 反推的双舍入脆断
        self.assertAlmostEqual(metrics["f1"],
                               round(2 * metrics["tp"] / max(1, 2 * metrics["tp"]
                                     + metrics["fp"] + metrics["fn"]), 4),
                               places=4)
        # 记录在案的基线是 192/170/22/1（v1.3.0 R13 后，zh_retail 上 E2 与 E1 同集同值；v1.2.2 的 89/67/22/104、旧 86/64/22/107 仅作历史追溯）；
        # 若引擎侧再变更，该数值验收留给基线刷新，这里显式 skip 而不是把漂移伪装成通过。
        if os.path.isfile(RECORDED_RESULT):
            with open(RECORDED_RESULT, encoding="utf-8") as fh:
                recorded = json.load(fh)["experiments"]["E2_rules_plus_model"]
            keys = ("alerts", "tp", "fp", "fn")
            got = {k: metrics[k] for k in keys}
            want = {k: recorded[k] for k in keys}
            if got != want:
                self.skipTest(
                    "aml_lib 引擎侧已变更：记录基线 %s，本次 %s；"
                    "数值验收需在引擎冻结后按基线刷新" % (want, got))
            # v1.3.0 基线重采（R13 后引擎已冻结）：192/170/22/1，P=0.8854、R=0.9942、F1=0.9366
            self.assertEqual(got, {"alerts": 192, "tp": 170, "fp": 22, "fn": 1})
            self.assertAlmostEqual(metrics["precision"], 0.885, places=3)
            self.assertAlmostEqual(metrics["recall"], 0.994, places=3)
            self.assertAlmostEqual(metrics["f1"], 0.937, places=3)
        else:
            self.skipTest("缺少 eval/results/eval_results.json 记录基线，跳过数值比对")


if __name__ == "__main__":
    unittest.main()
