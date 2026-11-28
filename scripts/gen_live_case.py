#!/usr/bin/env python3
"""现场演示用「即时生成」数据集生成器。

用途：答辩现场当着评委的面生成一份全新的、此前不存在的交易流水，
     然后立刻用 aml-screen 筛查，证明系统不是对预置数据做了硬编码。

设计原则：
1. 速度快 —— 约 1,000 笔，筛查耗时 0.05 秒级，不拖累演示节奏。
2. 案情清晰 —— 只埋 3 个典型案件，每个都对应一条可讲清楚的规则，
   评委听完能立刻理解"为什么这户可疑"。
3. 有对照 —— 埋若干形态相似的正常账户（小微商户大额流水、工资代发、
   家庭互转群），用来回答"误报怎么办"。
4. 可复现 —— --seed 固定即可重放；换 seed 就是全新数据。

--real 模式（真实分布拟真）：默认模式是"每户都活跃"的演示数据，可疑占比约 16%，
与真实零售业务（可疑账户 0.1%–1%、大量沉睡卡、金额重尾）差得太远，指标无法代表
上线后的表现。--real 把背景户换成真实人群结构（工薪/消费/小微经营/退休/沉睡），
金额走对数正态，并按 --prevalence 精确控制可疑占比，同时输出标签文件供 evaluate.py
直接打分。12 类手法的典型案例与"形似正常户"误报源全部保留。

用法：
    python3 scripts/gen_live_case.py --seed 20261229 --out data/live.csv
    python3 scripts/gen_live_case.py --real --prevalence 0.01 --out data/real_like/real.csv \
        --labels-dir data/real_like
    python3 -m aml_lib.cli --input data/live.csv --out out --no-files
"""
from __future__ import annotations

import argparse
import csv
import math
import random
from datetime import datetime, timedelta
from pathlib import Path

HEADER = ["交易编号", "交易时间", "客户编号", "账号", "交易方向", "交易金额",
          "交易后余额", "对手账号", "交易渠道", "交易类型", "币种", "本方银行", "对手银行"]

BANKS = ["农业银行", "农业银行", "农业银行", "工商银行", "建设银行", "招商银行", "中国银行"]
CHANNELS_OUT = ["手机银行", "网银", "柜面", "ATM"]
CHANNELS_IN = ["手机银行", "网银", "柜面", "代发", "POS"]


class Gen:
    def __init__(self, seed: int):
        self.rng = random.Random(seed)
        self.rows: list[list] = []
        self.seq = 0
        self.truth: list[tuple[str, str]] = []   # (账号, 埋的案件类型)
        self.scene: dict[str, tuple[str, str]] = {}   # 账号 -> (场景编号, 案件类型)
        self.base = datetime(2026, 3, 1, 8, 0, 0)

    # ---------- 底层写入 ----------
    def _txn(self, ts: datetime, acct: str, direction: str, amount: float,
             cp: str, balance: float, channel: str, txn_type: str,
             cur: str = "CNY") -> None:
        self.seq += 1
        self.rows.append([
            f"TX{self.seq:07d}", ts.strftime("%Y-%m-%d %H:%M:%S"),
            "CU" + acct[2:], acct, direction, f"{amount:.2f}", f"{max(balance, 0):.2f}",
            cp, channel, txn_type, cur, "农业银行", self.rng.choice(BANKS),
        ])

    def _acct(self, i: int) -> str:
        return f"AC{200000 + i:06d}"

    # ---------- 正常账户 ----------
    def normal_customer(self, idx: int, days: int = 120) -> None:
        acct = self._acct(idx)
        bal = self.rng.uniform(3_000, 80_000)
        t = self.base + timedelta(days=self.rng.randint(0, days))
        for _ in range(self.rng.randint(12, 26)):
            t += timedelta(hours=self.rng.uniform(6, 60))
            if self.rng.random() < 0.45:  # 收入：工资/经营款/转入
                amt = self.rng.choice([self.rng.uniform(300, 3_000), self.rng.uniform(4_000, 15_000)])
                bal += amt
                self._txn(t, acct, "转入", amt, self.rng.choice(["MC000101", "MC000102", "AC300001"]),
                          bal, self.rng.choice(CHANNELS_IN), self.rng.choice(["转账", "代发工资", "消费"]))
            else:                        # 支出：消费/取现/缴费
                amt = min(self.rng.uniform(50, 2_500), bal * 0.6)
                bal -= amt
                kind = self.rng.choice(["消费", "转账", "现金存取", "缴费"])
                ch = "POS" if kind == "消费" else self.rng.choice(CHANNELS_OUT)
                self._txn(t, acct, "转出", amt, self.rng.choice(["MC000201", "MC000202", "MC000203"]),
                          bal, ch, kind)

    # ---------- 证据 1：快进快出（R05） ----------
    def case_fast_in_out(self, idx: int) -> None:
        """5 笔共 30 万转入，2 小时内 4 笔转出 29.2 万，余额归零。"""
        acct = self._acct(idx)
        self.truth.append((acct, "R05 快进快出"))
        day = self.base + timedelta(days=self.rng.randint(10, 100))
        bal = 0.0
        ups = [f"CU{i:05d}" for i in range(90001, 90006)]
        for k, up in enumerate(ups):
            t = day + timedelta(minutes=11 * k)
            amt = 60_000.0
            bal += amt
            self._txn(t, acct, "转入", amt, f"AC{int(up[2:]):06d}", bal,
                      self.rng.choice(CHANNELS_IN), "转账")
        for k in range(4):
            t = day + timedelta(hours=1, minutes=23 * k)
            amt = 73_000.0
            bal -= amt
            self._txn(t, acct, "转出", amt, f"AC{200900 + k:06d}", bal,
                      self.rng.choice(CHANNELS_OUT), "转账")

    # ---------- 证据 2：一对多分散转出（R01） ----------
    def case_fan_out(self, idx: int) -> None:
        """1 笔 50 万转入，24 小时内向 8 个新对手各转 6 万。"""
        acct = self._acct(idx)
        self.truth.append((acct, "R01 分散转出"))
        day = self.base + timedelta(days=self.rng.randint(10, 100))
        bal = 0.0
        t = day + timedelta(hours=8)
        bal += 500_000.0
        self._txn(t, acct, "转入", 500_000.0, "AC209001", bal, "柜面", "转账")
        for k in range(8):
            t = day + timedelta(hours=9, minutes=37 * k)
            amt = 60_000.0
            bal -= amt
            self._txn(t, acct, "转出", amt, f"AC{201000 + k:06d}", bal,
                      self.rng.choice(CHANNELS_OUT), "转账")

    # ---------- 证据 3：环形转账（R06） ----------
    def case_cycle(self, base: int = 901) -> None:
        """A→B→C→A，各 30 万，一天内闭环。"""
        a, b, c = self._acct(base), self._acct(base + 1), self._acct(base + 2)
        for x in (a, b, c):
            self.truth.append((x, "R06 环形转账"))
        day = self.base + timedelta(days=self.rng.randint(10, 100))
        ring = [(a, b), (b, c), (c, a)]
        for k, (src, dst) in enumerate(ring):
            t = day + timedelta(hours=2 * k)
            self._txn(t, src, "转出", 300_000.0, dst, 12_000.0, "柜面", "转账")
            self._txn(t + timedelta(minutes=3), dst, "转入", 300_000.0, src, 312_000.0, "柜面", "转账")

    # ---------- 对照：形态相似的正常户 ----------
    def look_alike_merchant(self, idx: int) -> None:
        """小微商户：单日大额流水多、对手多，但长期经营、留存为正。"""
        acct = self._acct(idx)
        bal = 120_000.0
        t = self.base + timedelta(days=self.rng.randint(0, 40))
        for _ in range(40):
            t += timedelta(hours=self.rng.uniform(4, 22))
            amt = self.rng.uniform(8_000, 60_000)
            bal += amt
            self._txn(t, acct, "转入", amt, f"MC{self.rng.randint(300000, 300099):06d}", bal, "POS", "消费")
            if self.rng.random() < 0.7:
                out = amt * self.rng.uniform(0.5, 0.85)
                bal -= out
                self._txn(t + timedelta(minutes=30), acct, "转出", out,
                          f"MC{self.rng.randint(310000, 310099):06d}", bal, "网银", "转账")

    def look_alike_payroll(self, idx: int) -> None:
        """工资代发户：每月固定一笔大额进、多笔小额出。"""
        acct = self._acct(idx)
        bal = 0.0
        for m in range(4):
            t = self.base + timedelta(days=30 * m + 5, hours=9)
            bal += 380_000.0
            self._txn(t, acct, "转入", 380_000.0, "AC300001", bal, "代发", "代发工资")
            for k in range(12):
                tt = t + timedelta(hours=2 + k)
                amt = self.rng.uniform(18_000, 32_000)
                bal -= amt
                self._txn(tt, acct, "转出", amt, f"AC{202000 + k:06d}", bal, "手机银行", "转账")

    def look_alike_family(self, idx: int) -> None:
        """家庭互转群：三方互转频繁、金额中等、无归零。"""
        a, b, c = self._acct(idx), self._acct(idx + 1), self._acct(idx + 2)
        bal = {a: 60_000.0, b: 40_000.0, c: 25_000.0}
        t = self.base + timedelta(days=self.rng.randint(0, 40))
        for _ in range(18):
            t += timedelta(hours=self.rng.uniform(10, 40))
            src, dst = self.rng.sample([a, b, c], 2)
            amt = self.rng.uniform(2_000, 12_000)
            if bal[src] < amt:
                continue
            bal[src] -= amt
            bal[dst] += amt
            self._txn(t, src, "转出", amt, dst, bal[src], "手机银行", "转账")
            self._txn(t + timedelta(minutes=1), dst, "转入", amt, src, bal[dst], "手机银行", "转账")

    # ---------- 真实分布背景户（--real 模式） ----------
    def _amt(self, median: float, sigma: float, lo: float = 1.0) -> float:
        """对数正态金额：真实零售金额重尾，均匀分布会同时低估小额笔数与大额长尾。"""
        return max(lo, median * math.exp(self.rng.gauss(0.0, sigma)))

    def _t(self, m0: datetime, span: int = 30) -> datetime:
        """交易时刻 = 日课基准点 + 对数正态抖动（T5）。

        真实零售流水在日课点附近有尖峰、尾部拖很长；均匀分布（原实现）把分钟抹平，
        会让「短窗口密集」类规则误判。抖动取中位数 40 分钟、σ≈0.6 的对数正态，
        截断到 1 分钟–4 小时，保证不跨日、也不把深夜流水推到凌晨。
        """
        base = m0 + timedelta(days=self.rng.randint(0, max(0, span - 1)),
                              hours=self.rng.randint(7, 21))
        jitter = math.exp(self.rng.gauss(math.log(40.0), 0.6))
        return base + timedelta(minutes=min(240.0, max(1.0, jitter)))

    def _out(self, acct: str, t: datetime, bal: float, amt: float, cp: str,
             ch: str, typ: str, cur: str = "CNY") -> float:
        amt = min(amt, bal * 0.8)
        if amt < 1:
            return bal
        bal -= amt
        self._txn(t, acct, "转出", amt, cp, bal, ch, typ, cur=cur)
        return bal

    def _in(self, acct: str, t: datetime, bal: float, amt: float, cp: str,
            ch: str, typ: str, cur: str = "CNY") -> float:
        bal += amt
        self._txn(t, acct, "转入", amt, cp, bal, ch, typ, cur=cur)
        return bal

    def real_customer(self, idx: int, kind: str = "salary", days: int = 120) -> None:
        """按真实账户活跃度分型：工薪 / 消费 / 小微经营 / 退休 / 沉睡。

        真实借记卡里沉睡户占比最大（几个月只有 1–2 笔），而演示数据里每户都活跃，
        这是"人均交易数"与"账户活跃度分布"失真的主要来源。
        """
        acct = self._acct(idx)
        bal = self.rng.uniform(800, 40_000)
        months = max(1, days // 30)

        if kind == "dormant":
            for _ in range(self.rng.choice((1, 1, 2))):
                t = self.base + timedelta(days=self.rng.randint(0, max(0, days - 1)),
                                          hours=self.rng.randint(7, 21))
                bal = self._out(acct, t, bal, self._amt(60, 0.8),
                                f"MC{self.rng.randint(200000, 200999):06d}",
                                "第三方支付", "消费")
            return

        for m in range(months):
            m0 = self.base + timedelta(days=30 * m)
            if kind in ("salary", "retired"):
                pay = self._amt(9_000 if kind == "salary" else 4_200, 0.25, 1_500)
                bal = self._in(acct, m0 + timedelta(days=self.rng.randint(4, 12), hours=9),
                               bal, pay, "AC300001",
                               "代发" if kind == "salary" else "柜面",
                               "代发工资" if kind == "salary" else "代发养老金")
                if kind == "salary" and self.rng.random() < 0.75:      # 房租
                    bal = self._out(acct, self._t(m0, 8), bal, self._amt(4_000, 0.3, 800),
                                    "AC300002", "手机银行", "转账")

            if kind == "merchant":                                     # 收款码进、进货出
                for _ in range(self.rng.randint(18, 40)):
                    bal = self._in(acct, self._t(m0), bal, self._amt(55, 1.1, 3),
                                   f"MC{self.rng.randint(200000, 200999):06d}",
                                   self.rng.choice(["POS", "手机银行"]), "消费")
                for _ in range(self.rng.randint(2, 4)):
                    bal = self._out(acct, self._t(m0), bal, self._amt(9_000, 0.8, 1_000),
                                    f"MC{self.rng.randint(300000, 300999):06d}",
                                    "网银", "转账")
                bal = self._out(acct, self._t(m0, 6), bal, self._amt(3_500, 0.3, 800),
                                "AC300003", "手机银行", "转账")
                continue

            med = {"salary": 120, "retired": 45, "consumer": 70}[kind]
            n_spend = {"salary": self.rng.randint(6, 12),
                       "retired": self.rng.randint(3, 7),
                       "consumer": self.rng.randint(10, 20)}[kind]
            for _ in range(n_spend):
                bal = self._out(acct, self._t(m0), bal, self._amt(med, 0.9),
                                f"MC{self.rng.randint(200000, 200999):06d}",
                                self.rng.choice(["POS", "第三方支付", "手机银行"]), "消费")
            if kind == "consumer" and self.rng.random() < 0.3:         # 偶有大额
                bal = self._out(acct, self._t(m0), bal, self._amt(2_500, 0.7),
                                f"MC{self.rng.randint(200000, 200999):06d}", "POS", "消费")
            if self.rng.random() < 0.8:                                # 取现
                bal = self._out(acct, self._t(m0), bal, self._amt(800, 0.6, 100),
                                "AC300004", self.rng.choice(["ATM", "柜面"]), "现金存取")

    # ---------- 真实场景下的额外误报源 ----------
    def look_alike_split_cash(self, idx: int) -> None:
        """临柜分存：短窗口多笔 9,3xx–9,9xx 存现，贴近 1 万但未达阈值（合法但形似拆分）。"""
        acct = self._acct(idx)
        bal = 5_000.0
        d0 = self.base + timedelta(days=self.rng.randint(10, 90))
        for k in range(self.rng.randint(4, 6)):
            t = d0 + timedelta(days=self.rng.randint(0, 10), hours=9 + k)
            bal = self._in(acct, t, bal, self.rng.uniform(9_300, 9_980), "AC300005",
                           "柜面", "现金存取")

    def look_alike_refund(self, idx: int) -> None:
        """消费退款冲正：同额出/入 1–3 天成对，容易被当成资金回流。"""
        acct = self._acct(idx)
        bal = self.rng.uniform(5_000, 60_000)
        for _ in range(self.rng.randint(2, 4)):
            d0 = self.base + timedelta(days=self.rng.randint(5, 105))
            amt = self._amt(2_200, 0.5, 300)
            bal = self._out(acct, d0 + timedelta(hours=10), bal, amt,
                            "MC000777", "第三方支付", "消费")
            bal = self._in(acct, d0 + timedelta(days=self.rng.randint(1, 3), hours=15),
                           bal, amt, "MC000777", "第三方支付", "转账")


    # ---------- T6：其余 9 类手法（--scenes 可扩到 12 类） ----------
    def case_fan_in(self, idx: int) -> int:
        """S02 分散转入：多个上游账户在数日内向同一账户打款，单笔金额接近。"""
        acct = self._acct(idx)
        bal = self.rng.uniform(2_000, 15_000)
        d0 = self.base + timedelta(days=self.rng.randint(10, 95))
        for k in range(self.rng.randint(5, 7)):
            src = f"AC{300100 + k:06d}"
            t = self._t(d0 + timedelta(days=k % 3), 2)
            bal = self._in(acct, t, bal, self._amt(42_000, 0.4, 8_000), src, "手机银行", "转账")
        self.truth.append((acct, "S02 分散转入"))
        return 1

    def case_threshold(self, idx: int) -> int:
        """S03 临界拆单：连续多笔 4.6–4.98 万存现，单笔卡在 5 万上报线下。"""
        acct = self._acct(idx)
        bal = self.rng.uniform(3_000, 20_000)
        d0 = self.base + timedelta(days=self.rng.randint(10, 95))
        for k in range(self.rng.randint(4, 6)):
            t = self._t(d0 + timedelta(days=k // 2), 2) + timedelta(hours=2 * k)
            bal = self._in(acct, t, bal, self.rng.uniform(46_000, 49_800), "AC300006",
                           "柜面", "现金存取")
        self.truth.append((acct, "S03 临界拆单"))
        return 1

    def case_dormant(self, idx: int) -> int:
        """S04 沉睡激活：长期小额不动户在数日内突然高频大额进出。"""
        acct = self._acct(idx)
        bal = self.rng.uniform(500, 3_000)
        mc = f"MC{self.rng.randint(200000, 200999):06d}"
        for m in range(3):
            if self.rng.random() < 0.6:
                t = self.base + timedelta(days=30 * m + self.rng.randint(3, 20), hours=10)
                bal = self._out(acct, t, bal, self._amt(90, 0.6, 20), mc, "第三方支付", "消费")
        d0 = self.base + timedelta(days=self.rng.randint(60, 110))
        for k in range(8):
            t = d0 + timedelta(hours=5 * k, minutes=self.rng.randint(0, 50))
            bal = self._in(acct, t, bal, self._amt(58_000, 0.35, 12_000),
                           f"AC{300200 + k % 4:06d}", "手机银行", "转账")
            if k % 2:
                bal = self._out(acct, t + timedelta(minutes=20), bal,
                                self._amt(55_000, 0.35, 10_000),
                                f"AC{300300 + k % 3:06d}", "手机银行", "转账")
        self.truth.append((acct, "S04 沉睡激活"))
        return 1

    def case_stack(self, idx: int) -> int:
        """S07 分层归集：两个中间层账户逐级上收，最后一次性大额转出。"""
        top = self._acct(idx)
        mids = [self._acct(idx + 1), self._acct(idx + 2)]
        d0 = self.base + timedelta(days=self.rng.randint(10, 90))
        bal = self.rng.uniform(1_000, 5_000)
        for j, mid in enumerate(mids):
            mbal = self.rng.uniform(1_000, 5_000)
            for k in range(2):
                t = self._t(d0 + timedelta(days=j), 2) + timedelta(hours=3 * k)
                mbal = self._in(mid, t, mbal, self._amt(46_000, 0.3, 15_000),
                                f"AC{300400 + k:06d}", "网银", "转账")
            t2 = d0 + timedelta(days=j + 1, hours=11 + j)
            bal = self._in(top, t2, bal, mbal * 0.85, mid, "网银", "转账")
            mbal = self._out(mid, t2, mbal, mbal * 0.85, top, "网银", "转账")
        bal = self._out(top, d0 + timedelta(days=3, hours=14), bal, bal * 0.9,
                        "AC300009", "柜面", "现金存取")
        for x in [top] + mids:
            self.truth.append((x, "S07 分层归集"))
        return 3

    def case_scatter_gather(self, idx: int) -> int:
        """S08 分散归集：多笔小额分散转入，随后 1–2 笔大额集中转出。"""
        acct = self._acct(idx)
        bal = self.rng.uniform(2_000, 8_000)
        d0 = self.base + timedelta(days=self.rng.randint(10, 95))
        for k in range(6):
            t = self._t(d0 + timedelta(days=k % 3), 2)
            bal = self._in(acct, t, bal, self._amt(9_000, 0.3, 3_000),
                           f"AC{300500 + k:06d}", "手机银行", "转账")
        for k in range(2):
            t = d0 + timedelta(days=3 + k, hours=10)
            bal = self._out(acct, t, bal, self._amt(26_000, 0.2, 18_000),
                            f"AC{300510 + k:06d}", "网银", "转账")
        self.truth.append((acct, "S08 分散归集"))
        return 1

    def case_bipartite(self, idx: int) -> int:
        """S09 双边对倒：两账户多轮等额互转，资金空转、金额对称。"""
        a, b = self._acct(idx), self._acct(idx + 1)
        bal_a = bal_b = self.rng.uniform(20_000, 60_000)
        d0 = self.base + timedelta(days=self.rng.randint(10, 90))
        for k in range(3):
            amt = self._amt(45_000, 0.05, 30_000)
            t = d0 + timedelta(days=2 * k, hours=10)
            bal_a = self._out(a, t, bal_a, amt, b, "网银", "转账")
            bal_b = self._in(b, t + timedelta(minutes=12), bal_b, amt, a, "网银", "转账")
            amt2 = amt * self.rng.uniform(0.97, 1.03)
            t2 = t + timedelta(days=1, hours=2)
            bal_b = self._out(b, t2, bal_b, amt2, a, "网银", "转账")
            bal_a = self._in(a, t2 + timedelta(minutes=9), bal_a, amt2, b, "网银", "转账")
        for x in (a, b):
            self.truth.append((x, "S09 双边对倒"))
        return 2

    def case_cash(self, idx: int) -> int:
        """S10 密集现金：数日内多笔 2–4.9 万柜面现金存取，进出穿插。"""
        acct = self._acct(idx)
        bal = self.rng.uniform(5_000, 30_000)
        d0 = self.base + timedelta(days=self.rng.randint(10, 95))
        for k in range(8):
            t = self._t(d0 + timedelta(days=k // 2), 4) + timedelta(hours=k)
            amt = self.rng.uniform(20_000, 49_000)
            if k % 2:
                bal = self._out(acct, t, bal, amt, "AC300008", "柜面", "现金存取")
            else:
                bal = self._in(acct, t, bal, amt, "AC300008", "柜面", "现金存取")
        self.truth.append((acct, "S10 密集现金"))
        return 1

    def case_fx(self, idx: int) -> int:
        """S11 换汇对敲：人民币转出买汇、外币回流、再折人民币汇出（余额按折人民币记）。"""
        acct = self._acct(idx)
        bal = self.rng.uniform(30_000, 120_000)
        d0 = self.base + timedelta(days=self.rng.randint(10, 90))
        t1 = d0 + timedelta(hours=10)
        bal = self._out(acct, t1, bal, 100_000.0, "AC300700", "网银", "转账")
        bal = self._in(acct, t1 + timedelta(hours=2), bal, 14_000 * 7.15,
                       "AC300701", "网银", "转账", cur="USD")
        bal = self._out(acct, d0 + timedelta(days=1, hours=14), bal, 14_000 * 6.95,
                        "AC300702", "网银", "转账", cur="USD")
        bal = self._in(acct, d0 + timedelta(days=2, hours=9), bal, 99_000.0,
                       "AC300703", "网银", "转账")
        self.truth.append((acct, "S11 换汇对敲"))
        return 1

    def case_drift(self, idx: int) -> int:
        """S12 基线偏离：前 3 个月平稳，随后一周流水规模突增数量级。"""
        acct = self._acct(idx)
        bal = self.rng.uniform(3_000, 20_000)
        mc = f"MC{self.rng.randint(200000, 200999):06d}"
        for m in range(3):
            bal = self._in(acct, self.base + timedelta(days=30 * m + 8, hours=9),
                           bal, self.rng.choice((9_000, 10_000, 11_000)), mc, "网银", "工资")
            for _ in range(8):
                t = self.base + timedelta(days=30 * m + self.rng.randint(1, 28),
                                          hours=self.rng.randint(7, 22))
                bal = self._out(acct, t, bal, self._amt(80, 1.0, 5), mc,
                                "第三方支付", "消费")
        d0 = self.base + timedelta(days=self.rng.randint(60, 110))
        for k in range(6):
            bal = self._in(acct, self._t(d0, 6), bal, self.rng.uniform(20_000, 30_000),
                           f"AC{300800 + k % 4:06d}", "手机银行", "转账")
        for k in range(10):
            bal = self._out(acct, self._t(d0, 6), bal, self.rng.uniform(11_000, 15_000),
                            f"AC{300810 + k % 4:06d}", "手机银行", "转账")
        self.truth.append((acct, "S12 基线偏离"))
        return 1


SCENE_NAMES = {
    "S01": "分散转出", "S02": "分散转入", "S03": "临界拆单", "S04": "沉睡激活",
    "S05": "快进快出", "S06": "环形转账", "S07": "分层归集", "S08": "分散归集",
    "S09": "双边对倒", "S10": "密集现金", "S11": "换汇对敲", "S12": "基线偏离",
}
SCENE_BUILDERS = {
    "S02": "case_fan_in", "S03": "case_threshold", "S04": "case_dormant",
    "S07": "case_stack", "S08": "case_scatter_gather", "S09": "case_bipartite",
    "S10": "case_cash", "S11": "case_fx", "S12": "case_drift",
}
# 每轮每类投放的可疑账户数（S06 三户闭环、S07 三层、S09 双边）
SCENE_ACCOUNTS = {"S06": 3, "S07": 3, "S09": 2}
DEFAULT_SCENES = ("S05", "S01", "S06")   # 顺序与旧 CASE_CYCLE 一致，保证默认输出逐字节不变

CASE_CYCLE = (("S05", "快进快出"), ("S01", "分散转出"), ("S06", "环形转账"))


LOOK_RATIO = 0.36   # 形似正常户账户数 / 背景账户数的实测比例（初值，构建后按实测校准）


def _assemble(seed: int, n_normal: int, rounds: int, days: int,
              scenes: tuple = DEFAULT_SCENES) -> Gen:
    """按给定规模组装：背景户 + 每轮按 scenes 投放可疑账户 + 形似正常户。"""
    g = Gen(seed)
    kinds = ["salary", "consumer", "retired", "merchant", "dormant"]
    weights = [0.34, 0.27, 0.09, 0.05, 0.25]
    idx = 1
    for _ in range(n_normal):
        g.real_customer(idx, g.rng.choices(kinds, weights)[0], days)
        idx += 1
    for _ in range(rounds):
        for code in scenes:
            before = len(g.truth)
            if code == "S06":
                g.case_cycle(idx)
                idx += 3
            elif code == "S05":
                g.case_fast_in_out(idx)
                idx += 1
            elif code == "S01":
                g.case_fan_out(idx)
                idx += 1
            else:
                idx += getattr(g, SCENE_BUILDERS[code])(idx)
            for a, _k in g.truth[before:]:
                g.scene[a] = (code, SCENE_NAMES[code])
    # 形似正常户：按背景规模等比投放，占比与真实业务里的"易混人群"相当
    for _ in range(max(1, int(n_normal * 0.03))):
        g.look_alike_merchant(idx)
        idx += 4
    for _ in range(max(1, int(n_normal * 0.01))):
        g.look_alike_payroll(idx)
        idx += 4
    for _ in range(max(1, int(n_normal * 0.02))):
        g.look_alike_family(idx)
        idx += 4
    for _ in range(max(1, int(n_normal * 0.02))):
        g.look_alike_split_cash(idx)
        idx += 1
        g.look_alike_refund(idx)
        idx += 1
    g.rows.sort(key=lambda r: r[1])
    return g


def build_real(seed: int, prevalence: float = 0.01, rounds: int = 0,
               scale: float = 1.0, days: int = 120,
               target_rows: int = 0, scenes: tuple = DEFAULT_SCENES) -> Gen:
    """真实分布模式。

    两种调用方式：
    - 给 --rows：背景户规模由目标笔数反推（每户笔数实测校准），可疑轮数由占比反推；
      受"每轮 5 个可疑账户"取整限制，笔数与占比只能同时落在约 ±1% / ±5% 内。
    - 不给 --rows：规模由 --prevalence 反推，占比按实测账户数迭代校准到 ±1%。
    rounds>0 时固定轮数。同一 seed 结果确定可复现。
    """
    p = prevalence
    scenes = tuple(scenes) or DEFAULT_SCENES
    per_round = sum(SCENE_ACCOUNTS.get(c, 1) for c in scenes)   # 每轮投放的可疑账户数随手法变化
    g = _assemble(seed, 200, 1, days, scenes)

    if not target_rows:                                  # 占比优先：规模由 p 反推 + 实测校准
        n_rounds = max(1, rounds) if rounds > 0 else 6
        n_susp = per_round * n_rounds
        n_norm = max(20, int(round(n_susp * (1.0 - p) / (p * (1.0 + LOOK_RATIO)) * scale)))
        for _ in range(4):
            g = _assemble(seed, n_norm, n_rounds, days, scenes)
            n_acct = len({r[3] for r in g.rows})
            actual = n_susp / n_acct if n_acct else p
            if abs(actual - p) <= p * 0.01:
                break
            extra = n_acct - n_susp
            if extra <= 0:
                break
            n_norm = max(20, int(round(n_norm * (n_susp * (1.0 - p) / p) / extra)))
        return g

    e = 54.0                                             # 每背景户平均笔数（初值，构建后实测修正）
    for _ in range(12):                                  # 笔数优先：规模定笔数、轮数定占比
        n_norm = max(20, int(round(target_rows / e * scale)))
        if rounds > 0:
            n_rounds = rounds
        else:
            n_rounds = max(1, int(round(
                p * n_norm * (1.0 + LOOK_RATIO) / (per_round * (1.0 - p)))))
        g = _assemble(seed, n_norm, n_rounds, days, scenes)
        rows = len(g.rows)
        if abs(rows - target_rows) <= max(target_rows * 0.001, 100):
            break
        e = max(1.0, rows / max(n_norm, 1))
    return g


def write_labels(g: Gen, out_dir: str, prefix: str = "real") -> tuple[str, str]:
    """输出评估用标签（交易级 + 账户级），列名与 evaluate.py 的约定一致。"""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    susp = {a: g.scene.get(a, ("", "")) for a, _k in g.truth}
    txn_path = out / f"{prefix}_labels.csv"
    with open(txn_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["交易编号", "账号", "是否可疑", "异常模式", "场景编号"])
        for r in g.rows:
            code, name = susp.get(r[3], ("", ""))
            w.writerow([r[0], r[3], 1 if code else 0, name, code])
    cust = {}
    for r in g.rows:
        cust.setdefault(r[3], r[2])
    acc_path = out / f"{prefix}_account_labels.csv"
    with open(acc_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["账号", "客户编号", "是否可疑", "异常模式", "场景编号"])
        for a in sorted(cust):
            code, name = susp.get(a, ("", ""))
            w.writerow([a, cust[a], 1 if code else 0, name, code])
    return str(txn_path), str(acc_path)


def build(seed: int, n_normal: int = 44) -> Gen:
    g = Gen(seed)
    idx = 1
    for _ in range(n_normal):
        g.normal_customer(idx)
        idx += 1
    g.case_fast_in_out(idx); idx += 1
    g.case_fan_out(idx); idx += 1
    g.case_cycle()
    for _ in range(4):
        g.look_alike_merchant(idx); idx += 4
    g.look_alike_payroll(idx); idx += 4
    g.look_alike_family(idx)
    g.rows.sort(key=lambda r: r[1])
    return g


def main() -> None:
    ap = argparse.ArgumentParser(description="生成现场演示用的全新交易流水")
    ap.add_argument("--seed", type=int, default=20261229, help="随机种子（换一个就是全新数据）")
    ap.add_argument("--out", default="data/live.csv", help="输出 CSV 路径")
    ap.add_argument("--normal", type=int, default=44, help="正常客户数")
    ap.add_argument("--quiet", action="store_true", help="不打印埋点答案")
    ap.add_argument("--real", action="store_true",
                    help="真实分布模式：低可疑占比 + 重尾金额 + 沉睡户（供上线前评估用）")
    ap.add_argument("--prevalence", type=float, default=0.01,
                    help="真实模式的可疑账户占比（真实零售 0.1%%–1%%，默认 1%%）")
    ap.add_argument("--rounds", type=int, default=6, help="真实模式每类案例重复轮数（每轮 5 户）")
    ap.add_argument("--days", type=int, default=120, help="真实模式覆盖天数")
    ap.add_argument("--labels-dir", default="", help="真实模式额外输出标签文件到该目录")
    ap.add_argument("--rows", type=int, default=0,
                    help="真实模式目标交易笔数（0=按 --prevalence 自动定规模）")
    ap.add_argument("--scenes", default="",
                    help="真实模式手法清单，逗号分隔（S01–S12，默认 S01,S05,S06）")
    args = ap.parse_args()

    if args.real:
        scenes = tuple(x.strip().upper() for x in args.scenes.split(",") if x.strip()) \
            or DEFAULT_SCENES
        unknown = [c for c in scenes if c not in SCENE_NAMES]
        if unknown:
            raise SystemExit(f"未知场景编号：{','.join(unknown)}（可用 S01–S12）")
        g = build_real(args.seed, args.prevalence, args.rounds, days=args.days,
                       target_rows=args.rows, scenes=scenes)
    else:
        g = build(args.seed, args.normal)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(HEADER)
        w.writerows(g.rows)

    n_acct = len({r[3] for r in g.rows})
    print(f"已生成 {len(g.rows):,} 笔交易 / {n_acct} 户 → {out}")
    if args.real:
        n_susp = len({a for a, _k in g.truth})
        print(f"真实分布模式：可疑账户 {n_susp} 户（{n_susp / n_acct:.3%}）、"
              f"可疑交易 {sum(1 for r in g.rows if r[3] in {a for a, _k in g.truth}):,} 笔、"
              f"覆盖 {args.days} 天")
        if args.labels_dir:
            txn_lab, acc_lab = write_labels(g, args.labels_dir, prefix=out.stem)
            print(f"标签：{txn_lab} / {acc_lab}")
    print(f"种子 {args.seed}（换种子即换数据，同一 seed 可复现）")
    if not args.quiet:
        print("\n本次埋入的可疑账户（演示时不展示，筛查后再对照）：")
        for acct, kind in g.truth:
            print(f"  {acct}  {kind}")
        print("\n提示：还有 6 户形态相似的正常账户（小微商户/工资代发/家庭互转），用于解释误报。")


if __name__ == "__main__":
    main()
