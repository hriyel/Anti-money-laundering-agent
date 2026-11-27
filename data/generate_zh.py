#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""零售客户反洗钱异常行为甄别 Skill —— 合成数据生成器。

100% 程序合成，不含任何真实客户/账户/交易信息。
随机种子固定为 20261120，重复运行结果完全一致（同 Python 版本）。

用法:
    python3 data/generate_zh.py

输出:
    data/zh_retail.csv                  交易明细（输入表，UTF-8 带 BOM）
    data/zh_retail_labels.csv           交易级答案表
    data/zh_retail_account_labels.csv   账户级答案表
    data/zh_retail_actor_labels.csv     角色级答案表（主控/通道/对手，含正常账户外的角色划分）
    data/hard_negatives.csv             难分样本账户清单（辅助审计文件，不属于答案表）

说明：数据中另有 30 个"难分样本"正常账户（小微商户/现金型商户/工资户/家庭互转群/代付账户），
其标签仍为正常、不写入任何答案表，仅用于让规则产生合理误报（精确率不再是 100%）。
"""

import csv
import os
import random
from collections import defaultdict
from datetime import date, datetime, timedelta

SEED = 20261120
HERE = os.path.dirname(os.path.abspath(__file__))

BANKS = ("农业银行", "工商银行", "建设银行", "中国银行", "招商银行")
PAY_BANKS = ("支付宝", "微信支付")
MONTH_LEN = {1: 31, 2: 28, 3: 31, 4: 30, 5: 31, 6: 30, 7: 31, 8: 31, 9: 30}
START_DATE = date(2026, 1, 1)
END_DATE = date(2026, 9, 30)

HEADER = ("交易编号", "交易时间", "客户编号", "账号", "交易方向", "交易金额",
          "交易后余额", "对手账号", "交易渠道", "交易类型", "币种", "本方银行", "对手银行")
LABEL_HEADER = ("交易编号", "账号", "是否可疑", "异常模式", "场景编号")
ACC_LABEL_HEADER = ("账号", "客户编号", "是否可疑", "异常模式", "场景编号")
ACTOR_HEADER = ("账号", "客户编号", "角色", "异常模式", "场景编号")
HN_HEADER = ("账号", "客户编号", "类型", "说明")


# ----------------------------------------------------------------------------
# 通用小工具
# ----------------------------------------------------------------------------
def pick_bank(rng):
    return rng.choices(BANKS, weights=(38, 22, 16, 12, 12), k=1)[0]


def other_bank(rng, own):
    for _ in range(20):
        b = pick_bank(rng)
        if b != own:
            return b
    return "工商银行" if own != "工商银行" else "农业银行"


def mc_id(rng, hi):
    return "MC%06d" % rng.randint(1, hi)


def rand_time(rng, day, h0, h1):
    return datetime(day.year, day.month, day.day,
                    rng.randint(h0, h1), rng.randint(0, 59), rng.randint(0, 59))


def rand_day(rng, lo, hi, dmin=1, dmax=28):
    """在 [lo, hi] 内随机取日期，并限制“日”落在 [dmin, dmax]。"""
    span = (hi - lo).days
    for _ in range(2000):
        d = lo + timedelta(days=rng.randint(0, span))
        if dmin <= d.day <= dmax:
            return d
    return lo


def in_ranges(d, ranges):
    for a, z in ranges:
        if a <= d <= z:
            return True
    return False


# ----------------------------------------------------------------------------
# Builder：账户 / 交易的最小容器
# ----------------------------------------------------------------------------
class Builder:
    def __init__(self, rng):
        self.rng = rng
        self.accounts = []      # dict(cust, bank, susp, pattern, sno, label)
        self.txs = []           # dict(a, t, dir, amt, cp, ch, typ, cur, cpb, seq, pair)
        self.n_customers = 0

    def customer(self):
        c = self.n_customers
        self.n_customers += 1
        return c

    def account(self, cust, bank=None, susp=False, pattern="", sno="", label="",
                role="", hn=""):
        if bank is None:
            bank = pick_bank(self.rng)
        self.accounts.append({"cust": cust, "bank": bank, "susp": susp,
                              "pattern": pattern, "sno": sno, "label": label,
                              "role": role, "hn": hn})
        return len(self.accounts) - 1

    def tx(self, a, t, direction, amt, cp, ch, typ, cur="CNY", cpb=None):
        assert direction in ("转入", "转出")
        assert isinstance(amt, int) and amt >= 0
        self.txs.append({"a": a, "t": t, "dir": direction, "amt": amt,
                         "cp": cp, "ch": ch, "typ": typ, "cur": cur,
                         "cpb": cpb, "seq": len(self.txs)})
        return len(self.txs) - 1

    def transfer(self, src, dst, t, amt, ch="手机银行", typ="转账", cur="CNY"):
        i1 = self.tx(src, t, "转出", amt, dst, ch, typ, cur, self.accounts[dst]["bank"])
        i2 = self.tx(dst, t, "转入", amt, src, ch, typ, cur, self.accounts[src]["bank"])
        self.txs[i1]["pair"] = i2
        self.txs[i2]["pair"] = i1


def new_scenario_account(b, rng, pattern, sno, bank=None, label="", role="对手"):
    c = b.customer()
    return b.account(c, bank=bank or pick_bank(rng), susp=True,
                     pattern=pattern, sno=sno, label=label, role=role)


def new_hn_account(b, rng, hn, label=""):
    """难分样本账户：正常账户（不进答案表），但会命中部分弱规则。"""
    c = b.customer()
    return b.account(c, bank=pick_bank(rng), hn=hn, label=label)


# ----------------------------------------------------------------------------
# 正常客户交易（380 人）
# ----------------------------------------------------------------------------
def gen_normal(b, rng):
    custs = [b.customer() for _ in range(380)]
    prim = [b.account(c, bank=pick_bank(rng)) for c in custs]

    # 少数客户（16 人）另有一个只做储蓄/理财的账户
    multi = rng.sample(range(380), 16)
    second = {}
    for c in multi:
        second[c] = b.account(custs[c], bank=b.accounts[prim[c]]["bank"], label="second")

    # 好友圈：每 12 人一组，组内按随机秩只允许向秩更高者转账；
    # 组内无更高秩时向更后面的组转账 —— 保证正常资金图无环。
    blocks = [list(range(i, min(i + 12, 380))) for i in range(0, 380, 12)]
    rank = {}
    for blk in blocks:
        perm = blk[:]
        rng.shuffle(perm)
        for r, c in enumerate(perm):
            rank[c] = r

    def friend_of(c):
        blk = blocks[c // 12]
        cand = [x for x in blk if rank[x] > rank[c]]
        if cand:
            return rng.choice(cand)
        later = [x for x in range(c + 1, 380) if x // 12 > c // 12]
        return rng.choice(later) if later else None

    for c in range(380):
        a = prim[c]
        for m in range(1, 10):
            # 工资：每月 5-15 日
            d = date(2026, m, rng.randint(5, 15))
            amt = rng.choice((5000, 6000, 7000, 8000, 9000, 10000, 12000, 15000)) * 100
            b.tx(a, rand_time(rng, d, 8, 10), "转入", amt, mc_id(rng, 80),
                 "网银", "工资", cpb=pick_bank(rng))

            # 日常消费 3-5 笔，单笔 20-800 元
            for dd in rng.sample(range(1, 29), rng.randint(2, 4)):
                d = date(2026, m, dd)
                cents = int((20 + 780 * rng.random() ** 2.2) * 100)
                ch = rng.choices(("第三方支付", "手机银行", "网银"),
                                 weights=(58, 27, 15))[0]
                cpb = rng.choice(PAY_BANKS) if ch == "第三方支付" else pick_bank(rng)
                b.tx(a, rand_time(rng, d, 7, 22), "转出", cents, mc_id(rng, 300),
                     ch, "消费", cpb=cpb)

            # 小额转账 1-3 笔（每天最多 1 笔对外转账）
            for dd in rng.sample(range(1, 29), 3)[:rng.randint(1, 2)]:
                f = friend_of(c)
                if f is None:
                    continue
                d = date(2026, m, dd)
                cents = int((100 + 2400 * rng.random() ** 2) * 100)
                b.transfer(a, prim[f], rand_time(rng, d, 8, 21), cents,
                           ch=rng.choice(("手机银行", "网银", "柜面")))

            # 现金存取 0-2 笔
            for _ in range(rng.randint(0, 2)):
                d = date(2026, m, rng.randint(1, 28))
                cents = int((100 + 2900 * rng.random() ** 2) * 100)
                direc = rng.choices(("转入", "转出"), weights=(60, 40))[0]
                b.tx(a, rand_time(rng, d, 7, 21), direc, cents, mc_id(rng, 120),
                     rng.choice(("ATM", "柜面")), "现金存取",
                     cpb=b.accounts[a]["bank"])

            # 理财 0-1 笔
            if rng.random() < 0.35:
                d = date(2026, m, rng.randint(1, 28))
                cents = int((1000 + 19000 * rng.random()) * 100)
                direc = "转出" if rng.random() < 0.7 else "转入"
                b.tx(a, rand_time(rng, d, 8, 20), direc, cents, mc_id(rng, 60),
                     rng.choice(("手机银行", "网银")), "理财", cpb=pick_bank(rng))

            # 偶发一笔小额第三方消费
            if rng.random() < 0.5:
                d = date(2026, m, rng.randint(1, 28))
                b.tx(a, rand_time(rng, d, 8, 22), "转出",
                     int((20 + 180 * rng.random()) * 100), mc_id(rng, 300),
                     "第三方支付", "消费", cpb=rng.choice(PAY_BANKS))

    # 第二账户：储蓄、理财、少量自转
    for c, a2 in second.items():
        for _ in range(rng.randint(4, 8)):
            m = rng.randint(1, 9)
            d = date(2026, m, rng.randint(1, 28))
            t = rand_time(rng, d, 8, 20)
            kind = rng.choice(("转账", "现金存取", "理财", "现金存取"))
            if kind == "转账":
                b.transfer(prim[c], a2, t, int((500 + 9500 * rng.random()) * 100),
                           ch="手机银行")
            elif kind == "现金存取":
                b.tx(a2, t, "转入", int((1000 + 20000 * rng.random()) * 100),
                     mc_id(rng, 120), "柜面", "现金存取",
                     cpb=b.accounts[a2]["bank"])
            else:
                b.tx(a2, t, "转出", int((1000 + 20000 * rng.random()) * 100),
                     mc_id(rng, 60), "手机银行", "理财", cpb=pick_bank(rng))

    return prim, second


# ----------------------------------------------------------------------------
# 场景账户的背景活动（只用商户/工资/现金，不产生额外对手账户关系）
# ----------------------------------------------------------------------------
def add_baseline(b, rng, acc, exclude, n=None):
    if n is None:
        n = rng.randint(1, 2)
    lo, hi = date(2026, 3, 1), date(2026, 9, 20)
    made = 0
    for _ in range(n * 8):
        if made >= n:
            break
        d = rand_day(rng, lo, hi)
        if in_ranges(d, exclude):
            continue
        t = rand_time(rng, d, 8, 21)
        kind = rng.choices(("消费", "工资", "现金"), weights=(60, 20, 20))[0]
        if kind == "消费":
            b.tx(acc, t, "转出", int((20 + 780 * rng.random() ** 2.2) * 100),
                 mc_id(rng, 300), rng.choice(("第三方支付", "手机银行")), "消费",
                 cpb=rng.choice(PAY_BANKS))
        elif kind == "工资":
            b.tx(acc, t, "转入", rng.choice((5000, 6000, 8000, 9000)) * 100,
                 mc_id(rng, 80), "网银", "工资", cpb=pick_bank(rng))
        else:
            b.tx(acc, t, rng.choice(("转入", "转出")),
                 int((100 + 2000 * rng.random()) * 100), mc_id(rng, 120),
                 rng.choice(("ATM", "柜面")), "现金存取",
                 cpb=b.accounts[acc]["bank"])
        made += 1


# ----------------------------------------------------------------------------
# 12 类植入场景（每类 A/B/C 三个独立实例）
# ----------------------------------------------------------------------------
def scen_fan_out(b, rng, name, sno):
    src = new_scenario_account(b, rng, name, sno, label="主账户", role="主控")
    mules = [new_scenario_account(b, rng, name, sno, label="接收账户") for _ in range(8)]
    day = rand_day(rng, date(2026, 3, 1), date(2026, 9, 20), 16, 28)
    t = rand_time(rng, day, 9, 14)
    for m in mules:
        t = t + timedelta(minutes=rng.randint(40, 130))
        b.transfer(src, m, t, rng.randint(30000, 60000) * 100,
                   ch=rng.choice(("手机银行", "网银")))
    add_baseline(b, rng, src, [(day, day)])
    for m in mules:
        add_baseline(b, rng, m, [(day - timedelta(days=1), day + timedelta(days=1))])


def scen_fan_in(b, rng, name, sno):
    hub = new_scenario_account(b, rng, name, sno, label="归集账户", role="主控")
    senders = [new_scenario_account(b, rng, name, sno, label="上游账户") for _ in range(6)]
    out = new_scenario_account(b, rng, name, sno, label="下游账户")
    day = rand_day(rng, date(2026, 3, 1), date(2026, 9, 20), 16, 28)
    t0 = rand_time(rng, day, 9, 12)
    t = t0
    total = 0
    for s in senders:
        t = t + timedelta(minutes=rng.randint(25, 80))
        amt = rng.randint(52000, 78000) * 100
        b.transfer(s, hub, t, amt, ch=rng.choice(("手机银行", "网银")))
        total += amt
    out_total = int(total * rng.uniform(0.85, 0.92))
    part1 = int(out_total * rng.uniform(0.4, 0.6))
    part2 = out_total - part1
    b.transfer(hub, out, t0 + timedelta(hours=rng.randint(3, 6)), part1)
    b.transfer(hub, out, t0 + timedelta(hours=rng.randint(20, 40)), part2)
    add_baseline(b, rng, hub, [(day, day + timedelta(days=2))])
    add_baseline(b, rng, out, [(day, day + timedelta(days=2))])
    for s in senders:
        add_baseline(b, rng, s, [(day, day)])


def scen_threshold(b, rng, name, sno):
    x = new_scenario_account(b, rng, name, sno, label="主账户", role="主控")
    day = rand_day(rng, date(2026, 3, 1), date(2026, 9, 20), 16, 24)
    for off in (0, 1, 1, 2, 3, 4):
        d = day + timedelta(days=off)
        b.tx(x, rand_time(rng, d, 9, 16), "转入", rng.randint(46000, 49500) * 100,
             mc_id(rng, 120), rng.choice(("柜面", "柜面", "ATM")), "现金存取",
             cpb=b.accounts[x]["bank"])
    add_baseline(b, rng, x, [(day, day + timedelta(days=5))])


def scen_dormant(b, rng, name, sno):
    x = new_scenario_account(b, rng, name, sno, label="睡眠户", role="主控")
    src = new_scenario_account(b, rng, name, sno, label="上游账户")
    dst = new_scenario_account(b, rng, name, sno, label="下游账户")
    jan = [date(2026, 1, 6), date(2026, 1, 13), date(2026, 1, 21)]
    b.tx(x, rand_time(rng, jan[0], 9, 12), "转入", 8000 * 100, mc_id(rng, 80),
         "网银", "工资", cpb=pick_bank(rng))
    b.tx(x, rand_time(rng, jan[1], 14, 20), "转出", 12800, mc_id(rng, 300),
         "第三方支付", "消费", cpb=rng.choice(PAY_BANKS))
    b.tx(x, rand_time(rng, jan[2], 9, 12), "转出", 50000, mc_id(rng, 120),
         "ATM", "现金存取", cpb=b.accounts[x]["bank"])
    day = rand_day(rng, date(2026, 5, 1), date(2026, 9, 20), 16, 28)
    amt = rng.randint(350000, 450000) * 100
    b.transfer(src, x, rand_time(rng, day, 9, 11), amt)
    b.transfer(x, dst, rand_time(rng, day, 14, 18), amt)
    add_baseline(b, rng, src, [(day, day)])
    add_baseline(b, rng, dst, [(day, day)])


def scen_fast(b, rng, name, sno):
    x = new_scenario_account(b, rng, name, sno, label="过渡账户", role="主控")
    src = new_scenario_account(b, rng, name, sno, label="上游账户")
    dst = new_scenario_account(b, rng, name, sno, label="下游账户")
    day = rand_day(rng, date(2026, 3, 1), date(2026, 9, 20), 16, 28)
    t_in = rand_time(rng, day, 9, 11)
    b.transfer(src, x, t_in, 200000 * 100)
    t_out = t_in + timedelta(hours=rng.randint(3, 5), minutes=rng.randint(0, 55))
    b.transfer(x, dst, t_out, 190000 * 100)
    add_baseline(b, rng, x, [(day, day)])
    add_baseline(b, rng, src, [(day, day)])
    add_baseline(b, rng, dst, [(day, day)])


def scen_cycle(b, rng, name, sno):
    a = new_scenario_account(b, rng, name, sno, label="环-A", role="主控")
    bb = new_scenario_account(b, rng, name, sno, label="环-B", role="主控")
    c = new_scenario_account(b, rng, name, sno, label="环-C", role="主控")
    day = rand_day(rng, date(2026, 3, 1), date(2026, 9, 20), 16, 28)
    t0 = rand_time(rng, day, 9, 12)
    t1 = t0 + timedelta(minutes=rng.randint(10, 30))
    t2 = t1 + timedelta(minutes=rng.randint(10, 30))
    b.transfer(a, bb, t0, 120000 * 100)
    b.transfer(bb, c, t1, 115000 * 100)
    b.transfer(c, a, t2, 110000 * 100)
    for acc in (a, bb, c):
        add_baseline(b, rng, acc, [(day, day)])


def scen_stack(b, rng, name, sno):
    a = new_scenario_account(b, rng, name, sno, label="层1", role="主控")
    bb = new_scenario_account(b, rng, name, sno, label="层2", role="通道")
    c = new_scenario_account(b, rng, name, sno, label="层3", role="通道")
    d = new_scenario_account(b, rng, name, sno, label="层4")
    day = rand_day(rng, date(2026, 3, 1), date(2026, 9, 20), 16, 28)
    t0 = rand_time(rng, day, 8, 9)
    t1 = t0 + timedelta(hours=rng.randint(2, 6))
    t2 = t1 + timedelta(hours=rng.randint(2, 6))
    b.transfer(a, bb, t0, 300000 * 100)
    b.transfer(bb, c, t1, 240000 * 100)
    b.transfer(c, d, t2, 192000 * 100)
    for acc in (a, bb, c, d):
        add_baseline(b, rng, acc, [(day, day)])


def scen_scatter(b, rng, name, sno):
    hub = new_scenario_account(b, rng, name, sno, label="集散账户", role="主控")
    senders = [new_scenario_account(b, rng, name, sno, label="分散方") for _ in range(5)]
    receivers = [new_scenario_account(b, rng, name, sno, label="接收方") for _ in range(5)]
    day = rand_day(rng, date(2026, 3, 1), date(2026, 9, 20), 16, 28)
    t0 = rand_time(rng, day, 8, 10)
    t = t0
    for s in senders:
        t = t + timedelta(minutes=rng.randint(45, 120))
        b.transfer(s, hub, t, 60000 * 100)
    t1 = t0 + timedelta(hours=rng.randint(4, 10))
    t = t1
    for r in receivers:
        t = t + timedelta(minutes=rng.randint(40, 100))
        b.transfer(hub, r, t, 55000 * 100)
    add_baseline(b, rng, hub, [(day, day + timedelta(days=1))])
    for s in senders:
        add_baseline(b, rng, s, [(day, day)])
    for r in receivers:
        add_baseline(b, rng, r, [(day, day + timedelta(days=1))])


def scen_bipartite(b, rng, name, sno):
    ga = [new_scenario_account(b, rng, name, sno, label="甲组", role="主控") for _ in range(3)]
    gb = [new_scenario_account(b, rng, name, sno, label="乙组", role="主控") for _ in range(3)]
    day = rand_day(rng, date(2026, 3, 1), date(2026, 9, 20), 16, 26)
    for r in range(10):
        dd = day + timedelta(days=r // 5)
        t = datetime(dd.year, dd.month, dd.day, 9 + (r % 5) * 2,
                     rng.randint(0, 59), rng.randint(0, 59))
        i = rng.randrange(3)
        j = rng.randrange(3)
        fwd = int(50000 * 100 * rng.uniform(0.95, 1.05))
        back = int(fwd * rng.uniform(0.995, 1.005))
        t_back = t + timedelta(minutes=rng.randint(20, 55))
        if r % 2 == 0:
            b.transfer(ga[i], gb[j], t, fwd)
            b.transfer(gb[j], ga[i], t_back, back)
        else:
            b.transfer(gb[j], ga[i], t, fwd)
            b.transfer(ga[i], gb[j], t_back, back)
    for acc in ga + gb:
        add_baseline(b, rng, acc, [(day, day + timedelta(days=1))])


def scen_cash(b, rng, name, sno):
    x = new_scenario_account(b, rng, name, sno, label="现金通道账户", role="主控")
    day = rand_day(rng, date(2026, 3, 1), date(2026, 9, 18), 15, 22)
    for k in range(8):
        d = day + timedelta(days=k)
        b.tx(x, rand_time(rng, d, 9, 15), "转入", rng.randint(48000, 49800) * 100,
             mc_id(rng, 120), rng.choice(("柜面", "柜面", "ATM")), "现金存取",
             cpb=b.accounts[x]["bank"])
    d9 = day + timedelta(days=rng.randint(9, 10))
    b.tx(x, rand_time(rng, d9, 9, 15), "转出", 380000 * 100, mc_id(rng, 120),
         "柜面", "现金存取", cpb=other_bank(rng, b.accounts[x]["bank"]))
    add_baseline(b, rng, x, [(day, d9)])


def scen_fx(b, rng, name, sno):
    x = new_scenario_account(b, rng, name, sno, bank="农业银行", label="换汇账户", role="主控")
    seller = new_scenario_account(b, rng, name, sno, bank="中国银行", label="售汇方")
    buyer = new_scenario_account(b, rng, name, sno, bank="招商银行", label="购汇方")
    day = rand_day(rng, date(2026, 3, 1), date(2026, 9, 20), 16, 25)
    t1 = rand_time(rng, day, 9, 10)
    b.transfer(x, seller, t1, 100000 * 100, ch="网银", cur="CNY")
    t2 = t1 + timedelta(hours=rng.randint(1, 3))
    b.transfer(seller, x, t2, 14000 * 100, ch="网银", cur="USD")
    b.transfer(x, buyer, rand_time(rng, day + timedelta(days=1), 14, 16),
               14000 * 100, ch="网银", cur="USD")
    b.transfer(buyer, x, rand_time(rng, day + timedelta(days=2), 9, 11),
               99000 * 100, ch="网银", cur="CNY")
    add_baseline(b, rng, x, [(day, day + timedelta(days=2))])
    add_baseline(b, rng, seller, [(day, day + timedelta(days=1))])
    add_baseline(b, rng, buyer, [(day + timedelta(days=1), day + timedelta(days=2))])


def scen_drift(b, rng, name, sno):
    x = new_scenario_account(b, rng, name, sno, label="基线偏离账户", role="主控")
    cps = [new_scenario_account(b, rng, name, sno, label="往来对手") for _ in range(4)]
    day = rand_day(rng, date(2026, 6, 1), date(2026, 9, 20), 16, 23)
    # 事件之前每个月：工资 + 消费 + 小额转账 + 现金，流水约 2 万
    for m in range(max(3, day.month - 2), day.month):
        b.tx(x, rand_time(rng, date(2026, m, rng.randint(5, 15)), 8, 10), "转入",
             rng.choice((9000, 10000, 11000)) * 100, mc_id(rng, 80), "网银", "工资",
             cpb=pick_bank(rng))
        for dd in rng.sample(range(1, 29), 8):
            b.tx(x, rand_time(rng, date(2026, m, dd), 7, 22), "转出",
                 int((20 + 780 * rng.random() ** 2.2) * 100), mc_id(rng, 300),
                 rng.choice(("第三方支付", "手机银行")), "消费",
                 cpb=rng.choice(PAY_BANKS))
        for _ in range(2):
            b.tx(x, rand_time(rng, date(2026, m, rng.randint(1, 28)), 9, 20), "转出",
                 rng.randint(1000, 3000) * 100, mc_id(rng, 120),
                 rng.choice(("ATM", "柜面")), "现金存取", cpb=b.accounts[x]["bank"])
    # 偏离周：20 笔、总额约 30 万（转账 + 消费混合）
    for _ in range(6):
        d = day + timedelta(days=rng.randint(0, 6))
        b.transfer(rng.choice(cps), x, rand_time(rng, d, 9, 20),
                   rng.randint(20000, 30000) * 100, ch="手机银行")
    for _ in range(10):
        d = day + timedelta(days=rng.randint(0, 6))
        b.transfer(x, rng.choice(cps), rand_time(rng, d, 9, 20),
                   rng.randint(11000, 15000) * 100, ch="手机银行")
    for _ in range(4):
        d = day + timedelta(days=rng.randint(0, 6))
        b.tx(x, rand_time(rng, d, 9, 22), "转出", rng.randint(1000, 3000) * 100,
             mc_id(rng, 300), rng.choice(("第三方支付", "手机银行")), "消费",
             cpb=rng.choice(PAY_BANKS))
    for cp in cps:
        add_baseline(b, rng, cp, [(day, day + timedelta(days=6))])


SCENARIO_DEFS = (
    ("S01", "fan_out", scen_fan_out),
    ("S02", "fan_in", scen_fan_in),
    ("S03", "threshold_evasion", scen_threshold),
    ("S04", "dormant_activation", scen_dormant),
    ("S05", "fast_in_out", scen_fast),
    ("S06", "cycle", scen_cycle),
    ("S07", "stack", scen_stack),
    ("S08", "scatter_gather", scen_scatter),
    ("S09", "bipartite", scen_bipartite),
    ("S10", "cash_anomaly", scen_cash),
    ("S11", "cross_bank_fx", scen_fx),
    ("S12", "behavior_drift", scen_drift),
)


# ----------------------------------------------------------------------------
# 难分样本（hard negatives）：正常账户，标签仍为 0，不进任何答案表
#   目的：让 R01/R02/R03/R05/R10 等弱规则出现"合理误报"，精确率不再天然 100%。
#   约束：不制造 R06 环与 R07 多层接力证据（家庭互转单笔 < 2 万，低于成图阈值）
# ----------------------------------------------------------------------------
def gen_hard_neg(b, rng):
    """返回 (hn_accounts, aux_accounts)。说明文本写入对应账户的 hn_note。"""
    hn = []
    def note(acc, typ, text):
        b.accounts[acc]["hn_note"] = text

    # 配套对手账户：5 家固定供应商 + 1 个代发客户（本身也是正常账户）
    suppliers = [new_hn_account(b, rng, "aux", label="固定供应商") for _ in range(5)]
    client = new_hn_account(b, rng, "aux", label="代发客户")
    aux = suppliers + [client]

    # 1) 小微商户 ×6：忙日 8-11 个稳定客户收款（消费 MC），同日付 5 家固定供应商
    for i in range(6):
        m = new_hn_account(b, rng, "micro", label="小微商户")
        hn.append(m)
        custs = ["MC%06d" % (600000 + i * 40 + j) for j in range(12)]
        for off in rng.sample(range(25, 258), 4):
            d = START_DATE + timedelta(days=off)
            for cpid in rng.sample(custs, rng.randint(8, 11)):
                amt = int((20000 + 25000 * rng.random()) * 100) + rng.randint(1, 97)
                b.tx(m, rand_time(rng, d, 9, 19), "转入", amt, cpid,
                     rng.choices(("第三方支付", "手机银行"), weights=(70, 30))[0],
                     "消费", cpb=rng.choice(PAY_BANKS))
            for s in rng.sample(suppliers, 5):
                amt = int((20000 + 40000 * rng.random()) * 100) + rng.randint(1, 89)
                b.transfer(m, s, rand_time(rng, d, 10, 20), amt, ch="网银")
        for _ in range(8):
            d = rand_day(rng, date(2026, 2, 1), date(2026, 9, 25))
            b.tx(m, rand_time(rng, d, 8, 21), "转出",
                 int((300 + 1200 * rng.random()) * 100), mc_id(rng, 300),
                 "第三方支付", "消费", cpb=rng.choice(PAY_BANKS))
        note(m, "micro", "小微商户：忙日 8-11 个稳定客户收款 + 5 家固定供应商付款")

    # 2) 现金型商户 ×5：多笔大额现金存入，日均 4.2-4.92 万，无当日转出
    for _ in range(5):
        m = new_hn_account(b, rng, "cash", label="现金型商户")
        hn.append(m)
        for w in range(30):
            for k in range(rng.choice((2, 3, 3, 4))):
                d = START_DATE + timedelta(days=w * 9 + k * 2 + rng.randint(0, 1))
                if d > END_DATE:
                    continue
                amt = int((42000 + 7200 * rng.random()) * 100) + rng.randint(1, 79)
                b.tx(m, rand_time(rng, d, 9, 16), "转入", amt, mc_id(rng, 120),
                     rng.choice(("柜面", "ATM")), "现金存取",
                     cpb=b.accounts[m]["bank"])
        for w in range(1, 39, 3):
            d = START_DATE + timedelta(days=w * 7)
            if d > END_DATE:
                continue
            b.tx(m, rand_time(rng, d, 9, 17), "转出",
                 int((20000 + 40000 * rng.random()) * 100), mc_id(rng, 120),
                 "柜面", "现金存取", cpb=other_bank(rng, b.accounts[m]["bank"]))
        note(m, "cash", "现金型商户：每周 2-4 笔 4.2-4.92 万现金存入，无当日转出")

    # 3) 工资户 ×6：发薪日集中转入，随后 2-3 天正常消费与取现
    for _ in range(6):
        m = new_hn_account(b, rng, "payroll", label="工资户")
        hn.append(m)
        for month in range(1, 10):
            d = date(2026, month, rng.randint(9, 12))
            b.tx(m, rand_time(rng, d, 9, 10), "转入",
                 int((11000 + 5000 * rng.random()) * 100), mc_id(rng, 80),
                 "网银", "工资", cpb=pick_bank(rng))
            for _ in range(rng.randint(3, 5)):
                d2 = d + timedelta(days=rng.randint(1, 3))
                if d2 > END_DATE:
                    continue
                b.tx(m, rand_time(rng, d2, 7, 22), "转出",
                     int((30 + 1400 * rng.random() ** 2) * 100), mc_id(rng, 300),
                     "第三方支付", "消费", cpb=rng.choice(PAY_BANKS))
            d3 = d + timedelta(days=2)
            if d3 <= END_DATE:
                b.tx(m, rand_time(rng, d3, 8, 20), "转出",
                     int((2000 + 3000 * rng.random()) * 100), mc_id(rng, 120),
                     "ATM", "现金存取", cpb=b.accounts[m]["bank"])
        note(m, "payroll", "工资户：每月集中发薪后 2-3 天消费与取现")

    # 4) 家庭互转群 ×8（2 组 × 4 人）：每周双向小额互转，金额差异大、无对称回流
    for _ in range(2):
        grp = []
        for _ in range(4):
            m = new_hn_account(b, rng, "family", label="家庭互转群")
            hn.append(m)
            grp.append(m)
        for w in range(39):
            d = START_DATE + timedelta(days=w * 7 + rng.randint(0, 6))
            if d > END_DATE:
                continue
            for _ in range(2):
                i, j = rng.sample(grp, 2)
                amt = int((600 + 4000 * rng.random()) * 100) + rng.randint(1, 99)
                b.transfer(i, j, rand_time(rng, d, 8, 21), amt,
                           ch=rng.choice(("手机银行", "网银")))
        for m in grp:
            for _ in range(6):
                d = rand_day(rng, date(2026, 2, 1), date(2026, 9, 25))
                b.tx(m, rand_time(rng, d, 8, 21), "转出",
                     int((30 + 600 * rng.random()) * 100), mc_id(rng, 300),
                     "第三方支付", "消费", cpb=rng.choice(PAY_BANKS))
            note(m, "family", "家庭互转群：每周双向小额互转，金额与方向均不对称")

    # 5) 代付账户 ×5：按合同定期向固定供应商群体付款（入账后 24h 内 6 笔付款）
    #    同一"代发日"集中付款 → 代发客户与供应商会命中 R01/R02（合理的集中付款误报）
    agent_accs = [new_hn_account(b, rng, "agent", label="代付账户") for _ in range(5)]
    for m in agent_accs:
        hn.append(m)
        note(m, "agent", "代付账户：合同款入账后 24h 内向 5 家固定供应商付款约 85-90%")
    for month in range(1, 10):
        d = date(2026, month, rng.randint(7, 12))
        for m in agent_accs:
            tot = int((320000 + 100000 * rng.random()) * 100)
            b.transfer(client, m, rand_time(rng, d, 9, 11), tot, ch="网银")
            pay = int(tot * rng.uniform(0.85, 0.9))
            ws = [rng.uniform(0.8, 1.2) for _ in range(6)]
            sw = sum(ws)
            tgt = rng.sample(suppliers, 5) + [rng.choice(suppliers)]
            for k, s in enumerate(tgt):
                amt = int(pay * ws[k] / sw)
                b.transfer(m, s, rand_time(rng, d, 10, 18), amt, ch="网银")

    return hn, aux


# ----------------------------------------------------------------------------
# 正常账户规则修复：24 小时内不同转账对手 ≤ 3
# ----------------------------------------------------------------------------
def _window_violation(lst):
    if len(lst) < 4:
        return None
    cnt = {}
    j = 0
    n = len(lst)
    for i in range(n):
        limit = lst[i]["t"] + timedelta(hours=24)
        while j < n and lst[j]["t"] < limit:
            cp = lst[j]["cp"]
            if isinstance(cp, int):
                cnt[cp] = cnt.get(cp, 0) + 1
            j += 1
        if len(cnt) > 3:
            return lst[j - 1]
        cp = lst[i]["cp"]
        if isinstance(cp, int):
            cnt[cp] -= 1
            if cnt[cp] == 0:
                del cnt[cp]
    return None


def repair_normal(b, rng, normal_accounts):
    by_acc = defaultdict(list)
    for tx in b.txs:
        by_acc[tx["a"]].append(tx)
    shifted = 0
    for _ in range(4):
        dirty = False
        for acc in normal_accounts:
            for _ in range(40):
                lst = sorted(by_acc[acc], key=lambda x: (x["t"], x["seq"]))
                bad = _window_violation(lst)
                if bad is None:
                    break
                delta = timedelta(days=3, hours=rng.randint(0, 6))
                newt = bad["t"] + delta
                if newt.date() > END_DATE:
                    newt = bad["t"] - timedelta(days=4)
                bad["t"] = newt
                other = bad.get("pair")
                if other is not None:
                    b.txs[other]["t"] = newt
                shifted += 1
                dirty = True
        if not dirty:
            break
    return shifted


# ----------------------------------------------------------------------------
# 主流程
# ----------------------------------------------------------------------------
def assign_ids_and_balances(b, rng):
    n_acc = len(b.accounts)
    ids = ["AC%06d" % i for i in range(1, n_acc + 1)]
    rng.shuffle(ids)
    for acc, aid in zip(b.accounts, ids):
        acc["id"] = aid
    cust_ids = ["CU%05d" % i for i in range(1, b.n_customers + 1)]
    rng.shuffle(cust_ids)
    for acc in b.accounts:
        acc["cust_id"] = cust_ids[acc["cust"]]

    buckets = defaultdict(list)
    for tx in b.txs:
        buckets[(tx["a"], tx["cur"])].append(tx)
    for (a, cur), lst in buckets.items():
        lst.sort(key=lambda x: (x["t"], x["seq"]))
        s = 0
        mn = 0
        for tx in lst:
            s += tx["amt"] if tx["dir"] == "转入" else -tx["amt"]
            if s < mn:
                mn = s
        if cur == "CNY":
            buf = rng.randint(2000, 30000) * 100
        else:
            buf = rng.randint(300, 3000) * 100
        bal = -mn + buf
        for tx in lst:
            bal += tx["amt"] if tx["dir"] == "转入" else -tx["amt"]
            tx["bal"] = bal
            tx["init"] = -mn + buf

    b.txs.sort(key=lambda x: (x["t"], x["a"], x["seq"]))
    for i, tx in enumerate(b.txs):
        tx["id"] = "TX%07d" % (i + 1)


def write_csvs(b):
    rows = []
    for tx in b.txs:
        acc = b.accounts[tx["a"]]
        cp = b.accounts[tx["cp"]]["id"] if isinstance(tx["cp"], int) else tx["cp"]
        rows.append([
            tx["id"], tx["t"].strftime("%Y-%m-%d %H:%M:%S"), acc["cust_id"],
            acc["id"], tx["dir"], "%.2f" % (tx["amt"] / 100.0),
            "%.2f" % (tx["bal"] / 100.0), cp, tx["ch"], tx["typ"], tx["cur"],
            acc["bank"], tx["cpb"],
        ])
    with open(os.path.join(HERE, "zh_retail.csv"), "w", newline="",
              encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(HEADER)
        w.writerows(rows)

    with open(os.path.join(HERE, "zh_retail_labels.csv"), "w", newline="",
              encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(LABEL_HEADER)
        for tx in b.txs:
            acc = b.accounts[tx["a"]]
            if acc["susp"]:
                w.writerow([tx["id"], acc["id"], 1, acc["pattern"], acc["sno"]])
            else:
                w.writerow([tx["id"], acc["id"], 0, "", ""])

    with open(os.path.join(HERE, "zh_retail_account_labels.csv"), "w", newline="",
              encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(ACC_LABEL_HEADER)
        for acc in sorted(b.accounts, key=lambda x: x["id"]):
            if acc["susp"]:
                w.writerow([acc["id"], acc["cust_id"], 1, acc["pattern"], acc["sno"]])
            else:
                w.writerow([acc["id"], acc["cust_id"], 0, "", ""])

    with open(os.path.join(HERE, "zh_retail_actor_labels.csv"), "w", newline="",
              encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(ACTOR_HEADER)
        for acc in sorted(b.accounts, key=lambda x: x["id"]):
            if acc["susp"]:
                w.writerow([acc["id"], acc["cust_id"], acc["role"],
                            acc["pattern"], acc["sno"]])

    with open(os.path.join(HERE, "hard_negatives.csv"), "w", newline="",
              encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(HN_HEADER)
        for acc in sorted(b.accounts, key=lambda x: x["id"]):
            if acc["hn"]:
                w.writerow([acc["id"], acc["cust_id"], acc["hn"],
                            acc.get("hn_note", acc["label"])])
    return len(rows)


def main():
    rng = random.Random(SEED)
    b = Builder(rng)
    prim, second = gen_normal(b, rng)
    for code, name, fn in SCENARIO_DEFS:
        for tag in ("A", "B", "C"):
            fn(b, rng, name, "%s-%s" % (code, tag))

    hn, aux = gen_hard_neg(b, rng)
    normal_accounts = list(prim) + list(second.values())
    shifted = repair_normal(b, rng, normal_accounts)
    assign_ids_and_balances(b, rng)
    n_rows = write_csvs(b)

    n_acc = len(b.accounts)
    n_susp_acc = sum(1 for a in b.accounts if a["susp"])
    n_susp_tx = sum(1 for tx in b.txs if b.accounts[tx["a"]]["susp"])
    t0 = b.txs[0]["t"].strftime("%Y-%m-%d %H:%M:%S")
    t1 = b.txs[-1]["t"].strftime("%Y-%m-%d %H:%M:%S")

    print("=== 全量数据生成完成 ===")
    print("交易笔数      : %d" % n_rows)
    print("账户数        : %d（正常 %d / 可疑 %d）"
          % (n_acc, n_acc - n_susp_acc, n_susp_acc))
    print("客户数        : %d" % b.n_customers)
    print("可疑交易      : %d（%.2f%%）" % (n_susp_tx, 100.0 * n_susp_tx / n_rows))
    print("时间范围      : %s ~ %s" % (t0, t1))
    print("余额修复平移  : %d 笔" % shifted)
    n_hn = sum(1 for a in b.accounts if a["hn"] and a["hn"] != "aux")
    n_aux = sum(1 for a in b.accounts if a["hn"] == "aux")
    print("难分样本      : %d 个正常账户（另配套对手账户 %d 个）" % (n_hn, n_aux))
    role = {"主控": 0, "通道": 0, "对手": 0}
    for a in b.accounts:
        if a["susp"]:
            role[a["role"]] = role.get(a["role"], 0) + 1
    print("角色分布      : 主控 %d / 通道 %d / 对手 %d"
          % (role.get("主控", 0), role.get("通道", 0), role.get("对手", 0)))
    print("按场景分布    :")
    for code, name, _ in SCENARIO_DEFS:
        cnt = sum(1 for tx in b.txs if b.accounts[tx["a"]]["pattern"] == name)
        accs = sum(1 for a in b.accounts if a["pattern"] == name)
        print("  %s %-18s 账户 %3d  交易 %4d" % (code, name, accs, cnt))


if __name__ == "__main__":
    main()
