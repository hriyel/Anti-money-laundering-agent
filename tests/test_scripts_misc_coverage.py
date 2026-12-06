"""scripts/ 四个小脚本的真实行为补测（M4 补测，合写一个文件）。

覆盖目标（此前均 0%）：
  1. scripts/build_skill.py      —— 技能包组装与打包（zip 内容/排除目录/版本号）
  2. scripts/make_plan_pdf.py    —— 计划 PDF 渲染（封面/页脚/产物）
  3. scripts/rebuild_baseline.py —— 基线指纹清单（diff 预览 / --accept 落盘 + 审计）
  4. scripts/topn_sensitivity.py —— Top-N 敏感性网格（对拍护栏/契约闸门/产物）

约定：
  - scripts/ 无 __init__.py，统一用 importlib.util.spec_from_file_location 导入，
    模块名加 scripts_ 前缀并注册 sys.modules，便于 mock.patch.object 打模块级常量；
  - 一切产物写 tempfile，绝不落仓库目录；数据文件只读。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(REPO, "scripts")


def _load(script: str, module_name: str):
    """按文件路径加载 scripts/ 下脚本为独立模块（模块名全局唯一并注册）。"""
    spec = importlib.util.spec_from_file_location(module_name, os.path.join(SCRIPTS, script))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


bs = _load("build_skill.py", "scripts_build_skill")
rb = _load("rebuild_baseline.py", "scripts_rebuild_baseline")
topn = _load("topn_sensitivity.py", "scripts_topn_sensitivity")
try:
    mp = _load("make_plan_pdf.py", "scripts_make_plan_pdf")
    _PDF_IMPORT_ERROR = None
except Exception as exc:  # pymupdf / 字体环境缺失时该组跳过，不拖垮全量
    mp = None
    _PDF_IMPORT_ERROR = exc


# ============================================================ build_skill.py
class TestBuildSkill(unittest.TestCase):
    """技能包组装：版本读取、目录复制、zip 打包与排除规则。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tbs_")
        self.addCleanup(mock.patch.stopall)

    def test_read_version_与aml_lib一致(self):
        import aml_lib
        self.assertEqual(bs.read_version(), aml_lib.__version__)
        self.assertRegex(bs.VERSION, r"^\d+\.\d+\.\d+")  # 模块级 VERSION 同源

    def test_copy_lib_复制并支持二次覆盖(self):
        skill = os.path.join(self.tmp, "aml-skill")
        with mock.patch.object(bs, "SKILL_DIR", skill):
            bs.copy_lib()
            first = os.path.join(skill, "aml_lib", "__init__.py")
            self.assertTrue(os.path.isfile(first))
            with open(first, encoding="utf-8") as fh:
                self.assertIn("__version__", fh.read())
            # 二次调用走「dst 已存在先 rmtree」分支，结果仍正确
            bs.copy_lib()
            self.assertTrue(os.path.isfile(first))

    def test_copy_data_正常与缺失(self):
        skill = os.path.join(self.tmp, "aml-skill")
        with mock.patch.object(bs, "SKILL_DIR", skill):
            bs.copy_data("demo.csv")
            dst = os.path.join(skill, "data", "demo.csv")
            self.assertTrue(os.path.isfile(dst))
            self.assertEqual(os.path.getsize(dst),
                             os.path.getsize(os.path.join(REPO, "data", "demo.csv")))
            # 缺文件分支：只告警不落文件，不抛异常
            bs.copy_data("不存在的演示.csv")
            self.assertFalse(os.path.exists(os.path.join(skill, "data", "不存在的演示.csv")))

    def test_make_zip_内容与排除规则(self):
        skill = os.path.join(self.tmp, "aml-skill")
        os.makedirs(os.path.join(skill, "aml_lib"))
        os.makedirs(os.path.join(skill, "data"))
        os.makedirs(os.path.join(skill, "__pycache__"))       # EXCLUDE_DIRS 排除
        os.makedirs(os.path.join(skill, "sub", "out"))        # 目录名 out 排除
        with open(os.path.join(skill, "aml_lib", "x.py"), "w") as fh:
            fh.write("V=1\n")
        with open(os.path.join(skill, "data", "demo.csv"), "w") as fh:
            fh.write("a,b\n1,2\n")
        with open(os.path.join(skill, "__pycache__", "junk.pyc"), "w") as fh:
            fh.write("x")
        with open(os.path.join(skill, "sub", "out", "inner.txt"), "w") as fh:
            fh.write("x")
        with open(os.path.join(skill, "top.pyc"), "w") as fh:   # EXCLUDE_EXT 排除
            fh.write("x")
        with open(os.path.join(skill, ".DS_Store"), "w") as fh:  # 系统垃圾文件，应被排除
            fh.write("x")

        with mock.patch.object(bs, "ROOT", self.tmp), \
                mock.patch.object(bs, "SKILL_DIR", skill):
            out = bs.make_zip()
            self.assertEqual(out, os.path.join(
                self.tmp, "dist", f"fastgpt-skill-aml-screen-v{bs.VERSION}.zip"))
            self.assertTrue(os.path.isfile(out))
            self.assertGreater(os.path.getsize(out), 0)
            import zipfile
            with zipfile.ZipFile(out) as zf:
                names = zf.namelist()
            self.assertIn(os.path.join("aml_lib", "x.py"), names)
            self.assertIn(os.path.join("data", "demo.csv"), names)
            self.assertFalse([n for n in names if "__pycache__" in n])
            self.assertFalse([n for n in names if n.endswith(".pyc")])
            self.assertFalse([n for n in names if "out" in n.split(os.sep)])
            self.assertNotIn(".DS_Store", names)  # build_skill.py:77 显式跳过 macOS 垃圾文件
            # 二次调用走「旧包先删除」分支，产物仍是合法 zip
            out2 = bs.make_zip()
            self.assertEqual(out2, out)
            self.assertTrue(os.path.isfile(out2))

    def test_main_缺技能目录返回2(self):
        with mock.patch.object(bs, "SKILL_DIR", os.path.join(self.tmp, "nope")):
            self.assertEqual(bs.main(["--no-zip"]), 2)

    def test_main_缺必需文件返回2(self):
        skill = os.path.join(self.tmp, "aml-skill")
        os.makedirs(skill)  # 目录在但没有 skills/aml-screen/SKILL.md 等
        with mock.patch.object(bs, "SKILL_DIR", skill):
            self.assertEqual(bs.main(["--no-zip"]), 2)

    def test_main_no_zip_全流程(self):
        skill = os.path.join(self.tmp, "aml-skill")
        for rel in ("skills/aml-screen/SKILL.md", "skills/aml-screen/run.py", "entrypoint.sh"):
            p = os.path.join(skill, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as fh:
                fh.write("# stub\n")
        with mock.patch.object(bs, "SKILL_DIR", skill):
            self.assertEqual(bs.main(["--no-zip"]), 0)
            self.assertTrue(os.path.isfile(os.path.join(skill, "aml_lib", "__init__.py")))
            self.assertTrue(os.path.isfile(os.path.join(skill, "data", "demo.csv")))
            # --data 指向缺失文件：copy_data 告警但 main 不中断
            self.assertEqual(bs.main(["--no-zip", "--data", "缺失.csv"]), 0)

    def test_main_默认打包调用make_zip(self):
        skill = os.path.join(self.tmp, "aml-skill")
        for rel in ("skills/aml-screen/SKILL.md", "skills/aml-screen/run.py", "entrypoint.sh"):
            p = os.path.join(skill, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as fh:
                fh.write("# stub\n")
        with mock.patch.object(bs, "SKILL_DIR", skill), \
                mock.patch.object(bs, "make_zip", return_value="zip-path") as mz:
            self.assertEqual(bs.main([]), 0)
            mz.assert_called_once()

    def test_cli入口_help退出0且read_version回插路径(self):
        """runpy 以 __main__ 跑脚本：覆盖 __main__ guard 与 read_version 的 sys.path 回插。"""
        import runpy
        saved = list(sys.path)
        self.addCleanup(sys.path.__setitem__, slice(None), saved)
        # 把 REPO 的各种等价写法全部移出 sys.path，逼出「ROOT not in sys.path」分支
        sys.path[:] = [p for p in sys.path
                       if os.path.abspath(p or os.curdir) != REPO]
        with mock.patch.object(sys, "argv", ["build_skill.py", "--help"]):
            with self.assertRaises(SystemExit) as cm:
                runpy.run_path(os.path.join(SCRIPTS, "build_skill.py"), run_name="__main__")
        self.assertEqual(cm.exception.code, 0)  # argparse --help 正常退出
        self.assertIn(REPO, sys.path)           # read_version 真实回插


# ============================================================ rebuild_baseline.py
class TestRebuildBaseline(unittest.TestCase):
    """基线指纹清单：dry-run 预览 / --accept 落盘 + 审计日志。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="trb_")
        self.manifest = os.path.join(self.tmp, "manifest.json")
        self.audit = os.path.join(self.tmp, "rebuild_audit.log")
        self.addCleanup(mock.patch.stopall)

    def _run(self, argv):
        with mock.patch.object(rb, "MANIFEST", self.manifest), \
                mock.patch.object(rb, "AUDIT", self.audit), \
                mock.patch.object(sys, "argv", ["rebuild_baseline.py"] + argv):
            return rb.main()

    def test_load_eval_与断言同源(self):
        mod = rb._load_eval()
        self.assertTrue(hasattr(mod, "validate_labels"))
        self.assertTrue(hasattr(mod, "_sha256_file"))

    def test_dry_run_只预览不写盘(self):
        self.assertEqual(self._run([]), 0)
        self.assertFalse(os.path.exists(self.manifest))
        self.assertFalse(os.path.exists(self.audit))

    def test_accept_落盘字段齐全指纹一致并写审计(self):
        self.assertEqual(self._run(["--accept", "--reason", "测试重建"]), 0)
        with open(self.manifest, encoding="utf-8") as fh:
            man = json.load(fh)
        for key in ("schema_version", "generated_at", "data_file", "labels_file",
                    "data_sha256", "labels_sha256", "accounts", "positive_accounts"):
            self.assertIn(key, man)
        self.assertEqual(man["schema_version"], 1)
        self.assertEqual(man["data_file"], os.path.join("data", "zh_retail.csv"))
        # 指纹与 hashlib 直算一致（同源性可验证）
        for key, path in (("data_sha256", os.path.join(REPO, "data", "zh_retail.csv")),
                          ("labels_sha256", os.path.join(REPO, "data", "zh_retail_account_labels.csv"))):
            hasher = hashlib.sha256()
            with open(path, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    hasher.update(chunk)
            self.assertEqual(man[key], hasher.hexdigest())
        self.assertGreater(man["accounts"], 0)
        self.assertGreater(man["positive_accounts"], 0)
        self.assertLessEqual(man["positive_accounts"], man["accounts"])
        # 审计行：JSON 含 ts/reason/old/new
        with open(self.audit, encoding="utf-8") as fh:
            rows = [json.loads(line) for line in fh if line.strip()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["reason"], "测试重建")
        self.assertIsNone(rows[0]["old"])
        self.assertEqual(rows[0]["new"], man)

    def test_cli入口_help退出0且回插路径(self):
        """runpy 以 __main__ 跑脚本：覆盖顶层 sys.path 回插与 __main__ guard。"""
        import runpy
        saved = list(sys.path)
        self.addCleanup(sys.path.__setitem__, slice(None), saved)
        sys.path[:] = [p for p in sys.path
                       if os.path.abspath(p or os.curdir) != REPO]
        with mock.patch.object(sys, "argv", ["rebuild_baseline.py", "--help"]):
            with self.assertRaises(SystemExit) as cm:
                runpy.run_path(os.path.join(SCRIPTS, "rebuild_baseline.py"), run_name="__main__")
        self.assertEqual(cm.exception.code, 0)
        self.assertIn(REPO, sys.path)  # 模块顶层真实回插

    def test_旧清单存在时_diff标注changed且审计含old(self):
        stale = {"schema_version": 1, "generated_at": "2026-01-01T00:00:00+00:00",
                 "data_file": "data/zh_retail.csv", "labels_file": "data/zh_retail_account_labels.csv",
                 "data_sha256": "0" * 64, "labels_sha256": "0" * 64,
                 "accounts": 1, "positive_accounts": 1}
        with open(self.manifest, "w", encoding="utf-8") as fh:
            json.dump(stale, fh)
        self.assertEqual(self._run(["--accept", "--reason", "数据快照更新"]), 0)
        with open(self.audit, encoding="utf-8") as fh:
            row = json.loads(fh.readline())
        self.assertEqual(row["old"], stale)          # 审计保留旧值
        self.assertNotEqual(row["new"]["data_sha256"], "0" * 64)  # 新指纹已更新
        with open(self.manifest, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), row["new"])


# ============================================================ make_plan_pdf.py
@unittest.skipIf(_PDF_IMPORT_ERROR is not None,
                 f"make_plan_pdf 依赖缺失：{_PDF_IMPORT_ERROR}")
class TestMakePlanPdf(unittest.TestCase):
    """计划 PDF 渲染：封面换行、页脚页码、产物落盘。"""

    LONG_TITLE = "aml-comp 评价结论与第三轮分发计划（超长标题用于覆盖封面自动换行分支）"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tmp_")
        self.src = os.path.join(self.tmp, "plan.md")
        self.dst = os.path.join(self.tmp, "plan.pdf")
        paras = "\n\n".join(f"第{i}段：本地实跑复现的评价结论与分发说明，供子 agent 与人工复核者阅读。"
                            for i in range(40))
        with open(self.src, "w", encoding="utf-8") as fh:
            fh.write(f"# {self.LONG_TITLE}\n\n{paras}\n")
        self._orig_cover = mp.base.Doc.cover
        self._orig_footers = mp.base.Doc.footers
        self.addCleanup(self._restore_doc)

    def _restore_doc(self):
        mp.base.Doc.cover = self._orig_cover
        mp.base.Doc.footers = self._orig_footers

    def test_main_生成PDF产物真实(self):
        with mock.patch.object(mp, "SRC", Path(self.src)), \
                mock.patch.object(mp, "DST", Path(self.dst)), \
                mock.patch.object(sys, "argv", ["make_plan_pdf.py", self.src, self.dst]):
            self.assertEqual(mp.main(), 0)
        self.assertTrue(os.path.isfile(self.dst))
        self.assertGreater(os.path.getsize(self.dst), 0)
        import pymupdf
        with pymupdf.open(self.dst) as doc:
            self.assertGreaterEqual(len(doc), 2)  # 40 段必分页
            text = "".join(page.get_text() for page in doc)
        self.assertIn("评价结论", text)          # 封面副标题进 PDF
        self.assertIn("交付物", text)            # META 块进 PDF
        self.assertIn("第 2 /", text)            # 页脚页码（footers 真实执行）

    def test_cover_长标题换行与短标题(self):
        import pymupdf
        with pymupdf.open() as d:
            doc = mp.base.Doc()
            doc.cover(self.LONG_TITLE)  # 超宽标题走逐字换行分支
            self.assertGreater(doc.y, 200)
            doc.cover("短标题")  # 不换行分支
            self.assertGreater(doc.y, 200)
        self.assertIsInstance(d, pymupdf.Document)

    def test_main_缺源文件返回2(self):
        with mock.patch.object(mp, "SRC", Path(self.tmp) / "不存在.md"), \
                mock.patch.object(mp, "DST", Path(self.dst)), \
                mock.patch.object(sys, "argv", ["make_plan_pdf.py", str(Path(self.tmp) / "不存在.md"), self.dst]):
            self.assertEqual(mp.main(), 2)
        self.assertFalse(os.path.exists(self.dst))

    def test_cli入口_guard真实执行(self):
        """runpy 以 __main__ 跑脚本覆盖 guard 行；mock base.main 防止真写仓库 PDF。"""
        import runpy
        with mock.patch.object(mp.base, "main", return_value=0) as bm, \
                mock.patch.object(sys, "argv", ["make_plan_pdf.py"]):
            with self.assertRaises(SystemExit) as cm:
                runpy.run_path(os.path.join(SCRIPTS, "make_plan_pdf.py"), run_name="__main__")
        self.assertEqual(cm.exception.code, 0)
        bm.assert_called_once()


# ============================================================ topn_sensitivity.py
def _mk_alert(account, evidences, combo_bonus, model_bonus, rules):
    """构造 alert_to_dict 结构的合成告警（evidence/rule 字段与真实输出同名）。"""
    return {
        "account": account,
        "evidence": [{"rule_id": rid, "score": score} for rid, score in evidences],
        "rules": list(rules),
        "combo_bonus": combo_bonus,
        "model_bonus": model_bonus,
    }


def _good_pool():
    """自洽告警池：combo_bonus 与 recompute 口径一致（无 score_drift）。"""
    cy = 12  # 与 aml_lib.fusion.CYCLE_MEMBER_BONUS 一致（镜像检查真实复算校验）
    pool = [
        _mk_alert("A1", [("R06", 75)], cy, 5, ["R06"]),      # 75+12+5=92
        _mk_alert("A2", [("R08", 60)], 20, 0, ["R08"]),      # 80
        _mk_alert("A3", [("R01", 50), ("R02", 55), ("R03", 60)], 10, 0,
                  ["R01", "R02", "R03"]),                    # 70（3 条证据 +10）
        _mk_alert("A4", [("R09", 65)], 0, 0, ["R09"]),       # 65
        _mk_alert("A5", [("R09", 60)], 0, 0, ["R09"]),       # 60
    ]
    return sorted(pool, key=topn.rank_key)  # 预排成截断顺序，模拟真实引擎截断


class TestTopnSensitivity(unittest.TestCase):
    """Top-N 敏感性：排序键、对拍护栏、契约闸门、产物落盘。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ttn_")
        self.pool = _good_pool()
        self.labels = {a["account"]: (1 if a["account"] in ("A1", "A2", "A3") else 0, "")
                       for a in self.pool}
        self.labels.update({"B1": (0, ""), "B2": (0, ""), "B3": (0, "")})
        self.report = {"accounts_in_data": 8, "accounts_in_labels": 8,
                       "positive_accounts": 3}
        self.addCleanup(mock.patch.stopall)

    def _fake_validate(self):
        return mock.patch.object(
            sys.modules["evaluate"], "validate_labels",
            return_value=(dict(self.labels), dict(self.report)))

    def _fake_run_queue(self, pool=None, break_at=None):
        pool = self.pool if pool is None else pool

        def rq(data, max_alerts):
            if break_at is not None and max_alerts == break_at:
                return [dict(a) for a in pool[:max_alerts - 1]]  # 故意少截一个
            return [dict(a) for a in pool[:max_alerts]]

        return mock.patch.object(topn, "run_queue", side_effect=rq)

    def _run_main(self, argv, pool=None, break_at=None, grid=(3, 60), contract="synth"):
        # contract="synth" → 与合成池（5 告警/TP3/FP2/P0.6/R1.0）一致的契约向量；
        # 传 dict 则直接用作 CONTRACT_N60（测不匹配分支传错值）。
        if contract == "synth":
            contract = {"alerts": 5, "tp": 3, "fp": 2, "fn": 0,
                        "precision": 0.6, "recall": 1.0}
        with self._fake_validate(), self._fake_run_queue(pool, break_at), \
                mock.patch.object(topn, "TOPN_GRID", grid), \
                mock.patch.object(topn, "CONTRACT_N60", contract), \
                mock.patch.object(sys, "argv", ["topn_sensitivity.py"] + argv):
            return topn.main()

    # ---------- 纯函数 ----------
    def test_rank_key_按复算分降序(self):
        keys = [topn.rank_key(a) for a in self.pool]
        self.assertEqual(keys, sorted(keys))  # 池已按 rank_key 升序（负分升=分降）
        self.assertEqual(keys[0][0], -92)     # A1 复算分 92

    def test_check_recompute_mirror_自洽(self):
        m = topn.check_recompute_mirror(self.pool)
        self.assertEqual(m["score_drift"], [])
        self.assertEqual(m["r06_bonus_bad"], [])
        self.assertEqual(m["solo_r06_checked"], 1)  # A1 纯 R06 被检查

    def test_check_recompute_mirror_抓口径漂移(self):
        bad = [_mk_alert("X1", [("R09", 65)], 99, 0, ["R09"])]  # combo 与规则不符
        m = topn.check_recompute_mirror(bad)
        self.assertEqual([d["account"] for d in m["score_drift"]], ["X1"])

    def test_check_recompute_mirror_抓R06加成缺失(self):
        # 证据分打满 100 时 fused 恒等 100（无 drift），但 combo_bonus != CYCLE 仍须报
        bad = [_mk_alert("X2", [("R06", 100)], 0, 0, ["R06"])]
        m = topn.check_recompute_mirror(bad)
        self.assertEqual(m["score_drift"], [])
        self.assertEqual([d["account"] for d in m["r06_bonus_bad"]], ["X2"])

    def test_run_queue_参数透传与映射(self):
        marker = object()
        with mock.patch.object(topn, "screen", return_value=mock.Mock(alerts=[marker])) as scr, \
                mock.patch.object(topn, "alert_to_dict", return_value={"account": "A"}) as a2d:
            out = topn.run_queue("data/x.csv", 7)
        self.assertEqual(out, [{"account": "A"}])
        scr.assert_called_once_with(data="data/x.csv", out_dir=None, write_files=False,
                                    write_ledger=False, max_alerts=7)
        a2d.assert_called_once_with(marker)

    # ---------- main() 流程 ----------
    def test_main_产物与表结构(self):
        out = os.path.join(self.tmp, "res")
        code = self._run_main(["--out", out])
        self.assertEqual(code, 0)
        with open(os.path.join(out, "topn_sensitivity.json"), encoding="utf-8") as fh:
            payload = json.load(fh)
        for key in ("generated_at", "dataset", "labels", "queue_threshold_min_alert_score",
                    "grid", "pool_uncapped", "rows", "positive_rank_analysis",
                    "contract_n60_checked", "contract_n60_mismatch", "recompute_mirror",
                    "conclusion", "repro_command", "elapsed_seconds", "label_report"):
            self.assertIn(key, payload)
        self.assertEqual(payload["grid"], [3, 60])
        self.assertEqual([r["top_n"] for r in payload["rows"]], [3, 60])
        row60 = payload["rows"][1]
        self.assertEqual(row60["alerts"], 5)   # 全池 5 户
        self.assertEqual(row60["tp"], 3)       # 真可疑 A1-A3
        self.assertEqual(row60["fp"], 2)
        self.assertEqual(row60["fn"], 0)
        self.assertEqual(row60["precision"], 0.6)
        self.assertEqual(row60["recall"], 1.0)
        self.assertTrue(payload["contract_n60_checked"])
        self.assertEqual(payload["contract_n60_mismatch"], [])
        pra = payload["positive_rank_analysis"]
        self.assertEqual(pra["positive_count"], 3)
        self.assertEqual(pra["last_positive_rank"], 3)
        self.assertEqual(pra["margin_at_60"], 57)
        self.assertEqual(pra["last_five"][0]["account"], "A1")
        self.assertIn("max_alerts=60", payload["conclusion"])
        self.assertEqual(payload["repro_command"], "python3 scripts/topn_sensitivity.py")
        md = Path(out, "topn_sensitivity.md").read_text(encoding="utf-8")
        self.assertIn("| Top-N | 告警数 | TP | FP | FN |", md)
        self.assertIn("| 60 | 5 | 3 | 2 | 0 |", md)
        self.assertIn("## 结论", md)

    def test_main_非默认数据跳过契约(self):
        out = os.path.join(self.tmp, "res2")
        code = self._run_main(["--data", "data/other.csv", "--out", out])
        self.assertEqual(code, 0)
        with open(os.path.join(out, "topn_sensitivity.json"), encoding="utf-8") as fh:
            payload = json.load(fh)
        self.assertFalse(payload["contract_n60_checked"])

    def test_main_契约不匹配退出2(self):
        out = os.path.join(self.tmp, "res3")
        code = self._run_main(["--out", out],
                              contract={"alerts": 99, "tp": 0, "fp": 0, "fn": 0,
                                        "precision": 0.0, "recall": 0.0})
        self.assertEqual(code, 2)
        self.assertFalse(os.path.exists(os.path.join(out, "topn_sensitivity.json")))

    def test_main_对拍口径漂移退出2(self):
        bad_pool = [_mk_alert("X1", [("R09", 65)], 99, 0, ["R09"])]
        self.assertEqual(self._run_main(["--out", self.tmp], pool=bad_pool), 2)

    def test_main_截断集合不一致退出2(self):
        self.assertEqual(self._run_main(["--out", self.tmp], break_at=3), 2)

    def test_cli入口_help退出0(self):
        """runpy 以 __main__ 跑脚本：覆盖 __main__ guard（--help 不触发评估）。"""
        import runpy
        with mock.patch.object(sys, "argv", ["topn_sensitivity.py", "--help"]):
            with self.assertRaises(SystemExit) as cm:
                runpy.run_path(os.path.join(SCRIPTS, "topn_sensitivity.py"), run_name="__main__")
        self.assertEqual(cm.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
