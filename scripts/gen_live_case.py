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

用法：
    python3 scripts/gen_live_case.py --seed 20261229 --out data/live.csv
    python3 -m aml_lib.cli --input data/live.csv --out out --no-files
"""
from __future__ import annotations

import argparse
import csv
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
        self.base = datetime(2026, 3, 1, 8, 0, 0)

    # ---------- 底层写入 ----------
    def _txn(self, ts: datetime, acct: str, direction: str, amount: float,
             cp: str, balance: float, channel: str, txn_type: str) -> None:
        self.seq += 1
        self.rows.append([
            f"TX{self.seq:07d}", ts.strftime("%Y-%m-%d %H:%M:%S"),
            "CU" + acct[2:], acct, direction, f"{amount:.2f}", f"{max(balance, 0):.2f}",
            cp, channel, txn_type, "CNY", "农业银行", self.rng.choice(BANKS),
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
    def case_cycle(self) -> None:
        """A→B→C→A，各 30 万，一天内闭环。"""
        a, b, c = self._acct(901), self._acct(902), self._acct(903)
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
    args = ap.parse_args()

    g = build(args.seed, args.normal)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(HEADER)
        w.writerows(g.rows)

    n_acct = len({r[3] for r in g.rows})
    print(f"已生成 {len(g.rows):,} 笔交易 / {n_acct} 户 → {out}")
    print(f"种子 {args.seed}（换种子即换数据，同一 seed 可复现）")
    if not args.quiet:
        print("\n本次埋入的可疑账户（演示时不展示，筛查后再对照）：")
        for acct, kind in g.truth:
            print(f"  {acct}  {kind}")
        print("\n提示：还有 6 户形态相似的正常账户（小微商户/工资代发/家庭互转），用于解释误报。")


if __name__ == "__main__":
    main()
