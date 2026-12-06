"""scripts/gen_live_case.py 行为测试（M4 补真实测试）。

原则：
- 只断言真实行为（行数/标签/金额区间/文件产物/退出码），不 mock 生成器内部逻辑。
- 随机性用固定 seed 多种子扫描驱动分支，禁止 patch random.Random.random：
  rng.gauss 内部调用 random()（random.py:583 `_log(1.0 - random())`），
  把 rng.random mock 成常量 0.0/1.0 会让 gauss 触发 ValueError: math domain error
  （本文件末尾有回归测试钉死这个坑）。
- 输出一律写 tempfile，不往仓库目录写文件。
"""
import csv
import importlib.util
import io
import runpy
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "gen_live_case.py"


def _load():
    """用 importlib 把脚本当模块导入（顶层无副作用，已人工确认）。"""
    name = "scripts_gen_live_case"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SCRIPT)
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


m = _load()


class TestConstants(unittest.TestCase):
    """常量健全性：字段清单与场景表是生成器/评估约定的接口。"""

    def test_header_13_columns(self):
        self.assertEqual(len(m.HEADER), 13)
        self.assertEqual(m.HEADER[0], "交易编号")
        self.assertEqual(m.HEADER[3], "账号")
        self.assertEqual(m.HEADER[10], "币种")

    def test_scene_names_12(self):
        self.assertEqual(len(m.SCENE_NAMES), 12)
        self.assertEqual(m.SCENE_NAMES["S05"], "快进快出")
        self.assertEqual(m.SCENE_NAMES["S12"], "基线偏离")

    def test_scene_builders_mapping(self):
        # 9 个 SCENE_BUILDERS 手法 + S01/S05/S06 走专用分派
        self.assertEqual(len(m.SCENE_BUILDERS), 9)
        self.assertEqual(m.SCENE_BUILDERS["S02"], "case_fan_in")
        self.assertEqual(m.SCENE_BUILDERS["S12"], "case_drift")
        self.assertNotIn("S01", m.SCENE_BUILDERS)

    def test_scene_accounts_and_defaults(self):
        self.assertEqual(m.SCENE_ACCOUNTS, {"S06": 3, "S07": 3, "S09": 2})
        self.assertEqual(m.DEFAULT_SCENES, ("S05", "S01", "S06"))
        self.assertEqual(m.LOOK_RATIO, 0.36)
        self.assertEqual([c for c, _ in m.CASE_CYCLE], ["S05", "S01", "S06"])

    def test_banks_and_channels_nonempty(self):
        self.assertTrue(m.BANKS and all(isinstance(b, str) for b in m.BANKS))
        self.assertIn("手机银行", m.CHANNELS_OUT)
        self.assertIn("代发", m.CHANNELS_IN)


class TestGenPrimitives(unittest.TestCase):
    """Gen 基础原语：账号/金额/时间/进出账。"""

    def test_acct_format(self):
        g = m.Gen(1)
        self.assertEqual(g._acct(1), "AC200001")
        self.assertEqual(g._acct(901), "AC200901")

    def test_txn_row_shape(self):
        g = m.Gen(1)
        t = m.datetime(2026, 1, 1, 10, 0)
        g._txn(t, "AC200001", "转出", 123.4, "AC300001", 888.0, "手机银行", "转账")
        r = g.rows[-1]
        self.assertEqual(len(r), 13)
        self.assertEqual(r[3], "AC200001")
        self.assertEqual(r[4], "转出")
        self.assertEqual(r[7], "AC300001")
        self.assertEqual(r[10], "CNY")

    def test_amt_respects_floor(self):
        g = m.Gen(2)
        for _ in range(30):
            self.assertGreaterEqual(g._amt(500.0, 0.7), 1.0)
            self.assertGreaterEqual(g._amt(500.0, 0.7, lo=100.0), 100.0)

    def test_t_jitter_clamped(self):
        # _t = m0 + randint 天 + randint(7,21) 时 + jitter（截断 1–240 分钟）。
        # 截断边界用注入 gauss/randint 精确驱动；禁止 patch random.Random.random
        # （会破坏 rng.gauss 内部取样触发 math domain error）。
        g = m.Gen(3)
        m0 = m.datetime(2026, 1, 1, 0, 0)
        with mock.patch.object(g.rng, "randint", return_value=0), \
             mock.patch.object(g.rng, "gauss", return_value=20.0):  # jitter 远超 240
            dt = g._t(m0, span=1)
        self.assertEqual(dt - m0, timedelta(minutes=240))   # 上限截断
        with mock.patch.object(g.rng, "randint", return_value=0), \
             mock.patch.object(g.rng, "gauss", return_value=-40.0):  # jitter 下溢
            dt = g._t(m0, span=1)
        self.assertEqual(dt - m0, timedelta(minutes=1))     # 下限截断
        # 无 mock 行为面：偏移 = 天(0..span-1) + 时(7..21) + jitter(1..240 分钟)
        for _ in range(50):
            dt = g._t(m0, span=30)
            self.assertGreaterEqual(dt - m0, timedelta(hours=7, minutes=1))
            self.assertLessEqual(dt - m0, timedelta(days=29, hours=21, minutes=240))

    def test_out_skips_tiny_amount(self):
        # _out 对 amt<1 跳过（脚本 :205-206）：余额不变、不追加行
        g = m.Gen(4)
        before = len(g.rows)
        bal = g._out("AC200001", m.datetime(2026, 1, 1), 100.0, 0.5, "x", "手机银行", "转账")
        self.assertEqual(bal, 100.0)
        self.assertEqual(len(g.rows), before)

    def test_out_in_update_balance(self):
        g = m.Gen(4)
        bal = g._out("AC200001", m.datetime(2026, 1, 1), 100.0, 30.0, "x", "手机银行", "转账")
        self.assertEqual(bal, 70.0)
        bal = g._in("AC200001", m.datetime(2026, 1, 2), bal, 20.0, "y", "手机银行", "转账")
        self.assertEqual(bal, 90.0)


class TestRealCustomer(unittest.TestCase):
    """real_customer 五型背景户：房租/取现/大额消费分支用多种子扫描驱动。"""

    def test_salary_pays_rent_to_fixed_cp(self):
        # 房租对手固定 AC300002（脚本 :244-246），条件 rng<0.75 → 多种子必有命中
        hit = False
        for seed in range(30):
            g = m.Gen(seed)
            g.real_customer(1, "salary", days=30)
            if any(r[7] == "AC300002" for r in g.rows):
                hit = True
                break
        self.assertTrue(hit, "30 个 seed 内应至少一户发出租金转账")

    def test_retired_draws_cash_to_fixed_cp(self):
        # 取现对手固定 AC300004（脚本 :272-274），条件 rng<0.8
        hit = False
        for seed in range(30):
            g = m.Gen(seed)
            g.real_customer(1, "retired", days=30)
            if any(r[7] == "AC300004" for r in g.rows):
                hit = True
                break
        self.assertTrue(hit)

    def test_consumer_big_pos_spend(self):
        # 消费偶发大额（:269-271，_amt(2500, 0.7)）：POS 渠道大额支出应在多种子内出现。
        # r[5] 金额是格式化字符串（_txn f"{amount:.2f}"），比较须 float()。
        hit = False
        for seed in range(200):
            g = m.Gen(seed)
            g.real_customer(1, "consumer", days=30)
            if any(r[4] == "转出" and r[8] == "POS" and float(r[5]) > 5000 for r in g.rows):
                hit = True
                break
        self.assertTrue(hit)

    def test_normal_customer_no_truth(self):
        g = m.Gen(5)
        g.normal_customer(1, days=30)
        self.assertTrue(g.rows)
        self.assertEqual(g.truth, [])


class TestCaseMethods(unittest.TestCase):
    """九手法 + 三个快进快出/分散转出/环形：行数、返回值、标签钉死（探针 seed=3 实测）。"""

    def _run(self, name, *args, seed=3):
        g = m.Gen(seed)
        before = len(g.rows)
        ret = getattr(g, name)(*args)
        return g, g.rows[before:], ret

    def test_case_fast_in_out(self):
        g, seg, ret = self._run("case_fast_in_out", 1)
        # 单笔 30 万转入 + 4 笔转出 = 5 笔（原为 5 入 + 4 出 = 9 笔）
        self.assertEqual(len(seg), 5)
        self.assertIsNone(ret)
        self.assertEqual(g.truth, [("AC200001", "R05 快进快出")])

    def test_case_fan_out(self):
        g, seg, ret = self._run("case_fan_out", 1)
        self.assertEqual(len(seg), 9)
        self.assertEqual(g.truth, [("AC200001", "R01 分散转出")])

    def test_case_cycle_three_accounts(self):
        g, seg, ret = self._run("case_cycle")
        self.assertEqual(len(seg), 6)
        accts = sorted(a for a, _ in g.truth)
        self.assertEqual(accts, ["AC200901", "AC200902", "AC200903"])
        self.assertTrue(all(lbl == "R06 环形转账" for _, lbl in g.truth))

    def test_case_fan_in(self):
        g, seg, ret = self._run("case_fan_in", 1)
        self.assertEqual((len(seg), ret), (5, 1))
        self.assertEqual(g.truth, [("AC200001", "S02 分散转入")])

    def test_case_threshold_all_below_50k(self):
        # S03 临界拆单是柜面存现（_in，方向"转入"），4–6 笔、单笔 46000–49800 全部 < 50000
        g, seg, ret = self._run("case_threshold", 1)
        self.assertEqual((len(seg), ret), (4, 1))
        self.assertTrue(all(r[4] == "转入" and r[8] == "柜面" for r in seg))
        amts = [float(r[5]) for r in seg]
        self.assertTrue(all(46000 <= a <= 49800 for a in amts), amts)
        self.assertTrue(all(a < 50000 for a in amts))
        self.assertEqual(g.truth, [("AC200001", "S03 临界拆单")])

    def test_case_dormant_shape(self):
        # seed=0 探针实测：ins=8 固定，早期小额转出 6 笔（0.6 概率分支走到）
        g = m.Gen(0)
        before = len(g.rows)
        ret = g.case_dormant(1)
        seg = g.rows[before:]
        ins = [r for r in seg if r[4] == "转入"]
        outs = [r for r in seg if r[4] == "转出"]
        self.assertEqual((ret, len(ins)), (1, 8))
        self.assertGreater(len(outs), 4)
        self.assertEqual(g.truth, [("AC200001", "S04 沉睡激活")])

    def test_case_stack_three_levels(self):
        g, seg, ret = self._run("case_stack", 1)
        self.assertEqual((len(seg), ret), (9, 3))
        self.assertEqual(len(g.truth), 3)
        self.assertTrue(all(lbl == "S07 分层归集" for _, lbl in g.truth))

    def test_case_scatter_gather(self):
        g, seg, ret = self._run("case_scatter_gather", 1)
        self.assertEqual((len(seg), ret), (8, 1))
        self.assertEqual(g.truth, [("AC200001", "S08 分散归集")])

    def test_case_bipartite_two_accounts(self):
        g, seg, ret = self._run("case_bipartite", 1)
        self.assertEqual((len(seg), ret), (12, 2))
        self.assertEqual(sorted(a for a, _ in g.truth), ["AC200001", "AC200002"])

    def test_case_cash(self):
        g, seg, ret = self._run("case_cash", 1)
        self.assertEqual((len(seg), ret), (8, 1))
        self.assertEqual(g.truth, [("AC200001", "S10 密集现金")])

    def test_case_fx_contains_usd_row(self):
        g, seg, ret = self._run("case_fx", 1)
        self.assertEqual((len(seg), ret), (4, 1))
        self.assertTrue(any(r[10] == "USD" for r in seg))
        self.assertEqual(g.truth, [("AC200001", "S11 换汇对敲")])

    def test_case_drift_many_rows(self):
        g, seg, ret = self._run("case_drift", 1)
        self.assertEqual(ret, 1)
        self.assertGreaterEqual(len(seg), 40)  # 探针 seed=3 实测 43 行
        self.assertEqual(g.truth, [("AC200001", "S12 基线偏离")])


class TestLookAlikes(unittest.TestCase):
    """形似户五种：用于解释误报，不应进 truth。"""

    def test_merchant_and_payroll_no_truth(self):
        g = m.Gen(3)
        g.look_alike_merchant(1)
        g.look_alike_payroll(5)
        self.assertTrue(g.rows)
        self.assertEqual(g.truth, [])

    def test_payroll_uses_daifa_channel(self):
        g = m.Gen(3)
        g.look_alike_payroll(1)
        self.assertTrue(any(r[8] == "代发" for r in g.rows))

    def test_family_skip_branch_seed1(self):
        # 余额不足 continue 分支（:178-179）：seed=1 探针实测 28 行 < 满额 36 行
        g = m.Gen(1)
        before = len(g.rows)
        g.look_alike_family(1)
        n = len(g.rows) - before
        self.assertLess(n, 36)
        self.assertEqual(n, 28)
        self.assertEqual(g.truth, [])

    def test_split_cash_amounts(self):
        # 分存：4–6 行、单笔 9300–9980（:277）
        g = m.Gen(3)
        before = len(g.rows)
        g.look_alike_split_cash(1)
        seg = g.rows[before:]
        self.assertTrue(4 <= len(seg) <= 6, len(seg))
        self.assertTrue(all(r[4] == "转入" for r in seg))
        self.assertTrue(all(9300 <= float(r[5]) <= 9980 for r in seg), [r[5] for r in seg])

    def test_refund_paired_equal_amounts(self):
        # 退款：MC000777 等额成对（:287）
        g = m.Gen(3)
        before = len(g.rows)
        g.look_alike_refund(1)
        seg = g.rows[before:]
        self.assertGreaterEqual(len(seg), 2)
        self.assertEqual(len(seg) % 2, 0)
        outs = sorted(r[5] for r in seg if r[4] == "转出")
        ins = sorted(r[5] for r in seg if r[4] == "转入")
        self.assertEqual(outs, ins)
        self.assertEqual(g.truth, [])


class TestAssembleAndBuild(unittest.TestCase):
    """_assemble / build_real / build 的规模与校准行为。"""

    def test_assemble_sorted_and_scenes(self):
        g = m._assemble(7, 12, 1, 25, m.DEFAULT_SCENES)
        times = [r[1] for r in g.rows]
        self.assertEqual(times, sorted(times))
        self.assertTrue(g.truth)

    def test_build_real_prevalence_calibration(self):
        # 探针 A：p=0.1 rounds=1 n_norm=38 → 可疑占比精确命中 0.1（±1%）
        p, rounds = 0.1, 1
        per_round = sum(m.SCENE_ACCOUNTS.get(c, 1) for c in m.DEFAULT_SCENES)
        n_susp = per_round * rounds
        K = n_susp * (1.0 - p) / (p * (1.0 + m.LOOK_RATIO))
        scale = 38 / K
        for seed in (7, 11, 23, 101):
            g = m.build_real(seed, p, rounds, scale=scale, days=35, scenes=m.DEFAULT_SCENES)
            n_acct = len({r[3] for r in g.rows})
            n_s = len({a for a, _ in g.truth})
            # 真实化后允许沉睡户整期无交易（真实流水里这类卡不出现），
            # 活跃账户数因此会有 1–2 户偏差；校准精度由下面的占比断言保证。
            self.assertLessEqual(abs(n_acct - 50), 2)
            self.assertEqual(n_s, 5)
            # 分母是活跃账户：个别沉睡户整期零交易不进流水，占比会有 <1 个百分点的波动
            self.assertLessEqual(abs(n_s / n_acct - p), 0.01)

    def test_build_real_target_rows_exact(self):
        # 探针 D1：target_rows 精确命中 break
        probe = m._assemble(7, 20, 2, 35, m.DEFAULT_SCENES)
        target = len(probe.rows)
        scale2 = 20 * 54.0 / target
        g = m.build_real(7, 0.1, rounds=2, scale=scale2, days=35,
                         target_rows=target, scenes=m.DEFAULT_SCENES)
        self.assertEqual(len(g.rows), target)

    def test_build_real_target_rows_auto_rounds(self):
        # 探针 D2：rounds=0 自动轮数，落点在容差内（±max(0.1%, 100)）
        g = m.build_real(7, 0.1, rounds=0, days=35, target_rows=1500, scenes=m.DEFAULT_SCENES)
        self.assertLessEqual(abs(len(g.rows) - 1500), 100)

    def test_build_demo(self):
        g = m.build(3, n_normal=3)
        self.assertTrue(g.rows)
        times = [r[1] for r in g.rows]
        self.assertEqual(times, sorted(times))
        self.assertTrue(g.truth)


class TestWriteLabels(unittest.TestCase):
    """write_labels：两个 UTF-8-sig CSV，表头与评估约定一致。"""

    def test_labels_files(self):
        g = m._assemble(3, 5, 1, 20, m.DEFAULT_SCENES)
        with tempfile.TemporaryDirectory() as td:
            txn, acc = m.write_labels(g, td, prefix="t")
            txn_p, acc_p = Path(txn), Path(acc)
            self.assertEqual(txn_p.name, "t_labels.csv")
            self.assertEqual(acc_p.name, "t_account_labels.csv")
            raw = txn_p.read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))  # utf-8-sig BOM
            with open(txn, encoding="utf-8-sig", newline="") as f:
                rows = list(csv.reader(f))
            self.assertEqual(rows[0], ["交易编号", "账号", "是否可疑", "异常模式", "场景编号"])
            self.assertEqual(len(rows) - 1, len(g.rows))
            susp = {a for a, _ in g.truth}
            for r in rows[1:]:
                self.assertEqual(r[2], "1" if r[1] in susp else "0")
            with open(acc, encoding="utf-8-sig", newline="") as f:
                arows = list(csv.reader(f))
            self.assertEqual(arows[0], ["账号", "客户编号", "是否可疑", "异常模式", "场景编号"])
            self.assertEqual(len(arows) - 1, len({r[3] for r in g.rows}))


class TestMainCli(unittest.TestCase):
    """main() CLI：demo/real 两种模式、场景解析、未知场景报错、标签输出。"""

    def _run_main(self, argv):
        buf = io.StringIO()
        with mock.patch.object(sys, "argv", ["gen_live_case.py"] + argv), redirect_stdout(buf):
            m.main()
        return buf.getvalue()

    def test_demo_mode_writes_csv(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "live.csv"
            text = self._run_main(["--seed", "3", "--normal", "3", "--out", str(out), "--quiet"])
            self.assertTrue(out.exists())
            with open(out, encoding="utf-8-sig", newline="") as f:
                rows = list(csv.reader(f))
            self.assertEqual(rows[0], m.HEADER)
            self.assertIn("已生成", text)
            self.assertNotIn("本次埋入的可疑账户", text)  # --quiet 不打印埋点

    def test_demo_mode_prints_answers_without_quiet(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "live.csv"
            text = self._run_main(["--seed", "3", "--normal", "3", "--out", str(out)])
            self.assertIn("本次埋入的可疑账户", text)
            self.assertIn("形态相似的正常账户", text)

    def test_real_mode_with_labels(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "x.csv"
            text = self._run_main([
                "--real", "--seed", "7", "--prevalence", "0.1", "--rounds", "1",
                "--days", "35", "--scenes", "s02, s03", "--labels-dir", td, "--out", str(out),
            ])
            self.assertIn("真实分布模式", text)
            self.assertIn("标签：", text)
            self.assertTrue((Path(td) / "x_labels.csv").exists())

    def test_unknown_scene_exits(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "x.csv"
            with self.assertRaises(SystemExit) as ctx:
                self._run_main(["--real", "--scenes", "S99", "--out", str(out)])
            self.assertIn("未知场景编号", str(ctx.exception))
            self.assertIn("S01–S12", str(ctx.exception))

    def test_script_entry_runpy(self):
        # 覆盖 __main__ 入口（:665-666）：输出全部走 --out 临时路径，安全直跑
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "e.csv"
            buf = io.StringIO()
            argv = ["gen_live_case.py", "--seed", "3", "--normal", "2",
                    "--out", str(out), "--quiet"]
            with mock.patch.object(sys, "argv", argv), redirect_stdout(buf):
                runpy.run_path(str(SCRIPT), run_name="__main__")
            self.assertTrue(out.exists())


class TestRandomPatchPitfall(unittest.TestCase):
    """回归钉死：禁止 patch random.Random.random（本会话实测踩坑）。"""

    def test_patching_rng_random_breaks_gauss(self):
        # rng.gauss 内部 `random()`（random.py:583 `_log(1.0 - random())`）；
        # mock 成常量 1.0 → log(0) → ValueError: math domain error
        g = m.Gen(5)
        with mock.patch.object(g.rng, "random", return_value=1.0):
            with self.assertRaises(ValueError):
                g.real_customer(1, "salary", days=30)


if __name__ == "__main__":
    unittest.main()
