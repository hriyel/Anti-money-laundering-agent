#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据自检：结构/余额/资金图/规则复核/12 场景证据复算/demo 与 stress 比率/角色分布。

只用标准库。用法：python3 data/verify_zh.py
退出码 0 表示全部通过，1 表示存在失败项。
"""

import csv
import os
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
F_ALL = os.path.join(HERE, "zh_retail.csv")
F_TL = os.path.join(HERE, "zh_retail_labels.csv")
F_AL = os.path.join(HERE, "zh_retail_account_labels.csv")
F_ACT = os.path.join(HERE, "zh_retail_actor_labels.csv")
F_HN = os.path.join(HERE, "hard_negatives.csv")

HEADER = ["交易编号", "交易时间", "客户编号", "账号", "交易方向", "交易金额",
          "交易后余额", "对手账号", "交易渠道", "交易类型", "币种", "本方银行", "对手银行"]
DIRS = {"转入", "转出"}
CHANNELS = {"手机银行", "网银", "柜面", "ATM", "第三方支付"}
TYPES = {"转账", "现金存取", "消费", "工资", "理财"}
BANKS = {"农业银行", "工商银行", "建设银行", "中国银行", "招商银行", "支付宝", "微信支付"}
CURS = {"CNY", "USD"}
FAIL = []


def bad(msg):
    FAIL.append(msg)


def load(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def cents(s):
    a, b = s.split(".")
    return int(a) * 100 + int(b)


def parse_t(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S")


class Tx:
    __slots__ = ("id", "t", "cust", "acct", "dir", "amt", "bal", "cp",
                 "ch", "typ", "cur", "bank", "cpb")

    def __init__(self, r):
        self.id, self.t, self.cust = r["交易编号"], parse_t(r["交易时间"]), r["客户编号"]
        self.acct, self.dir = r["账号"], r["交易方向"]
        self.amt, self.bal = cents(r["交易金额"]), cents(r["交易后余额"])
        self.cp, self.ch, self.typ = r["对手账号"], r["交易渠道"], r["交易类型"]
        self.cur, self.bank, self.cpb = r["币种"], r["本方银行"], r["对手银行"]


# ---------------------------------------------------------------- 结构检查
def check_structure(txs):
    if list(load(F_ALL)[0].keys()) != HEADER:
        bad("表头与规格不一致")
    if len(txs) < 25000 or len(txs) > 35000:
        bad("全量交易笔数 %d 不在 25000-35000" % len(txs))
    bad_cnt = Counter()
    for t in txs:
        if t.dir not in DIRS:
            bad_cnt["方向"] += 1
        if t.ch not in CHANNELS:
            bad_cnt["渠道"] += 1
        if t.typ not in TYPES:
            bad_cnt["类型"] += 1
        if t.bank not in BANKS or t.cpb not in BANKS:
            bad_cnt["银行"] += 1
        if t.cur not in CURS:
            bad_cnt["币种"] += 1
        if not (len(t.acct) == 8 and t.acct.startswith("AC")) or not t.acct[2:].isdigit():
            bad_cnt["账号格式"] += 1
        if not (t.cp.startswith("AC") or t.cp.startswith("MC")):
            bad_cnt["对手格式"] += 1
        if not (len(t.cust) == 7 and t.cust.startswith("CU")) or not t.cust[2:].isdigit():
            bad_cnt["客户格式"] += 1
        if not (len(t.id) == 9 and t.id.startswith("TX")) or not t.id[2:].isdigit():
            bad_cnt["编号格式"] += 1
        if t.amt < 0 or t.bal < 0:
            bad_cnt["负金额"] += 1
    for k, v in bad_cnt.items():
        bad("%s 异常 %d 行" % (k, v))
    empties = sum(1 for t in txs if not all((t.id, t.acct, t.cp, t.ch, t.typ)))
    if empties:
        bad("空值 %d 行" % empties)


# ---------------------------------------------------------------- 余额 / 转账镜像
def check_balance(txs):
    grp = defaultdict(list)
    for t in txs:
        grp[(t.acct, t.cur)].append(t)
    bad_delta = bad_neg = 0
    for lst in grp.values():
        lst.sort(key=lambda x: (x.t, x.id))
        prev = None
        for t in lst:
            if t.bal < 0:
                bad_neg += 1
            if prev is not None:
                delta = t.bal - prev.bal
                want = t.amt if t.dir == "转入" else -t.amt
                if delta != want:
                    bad_delta += 1
            prev = t
    if bad_delta:
        bad("余额不连续 %d 处" % bad_delta)
    if bad_neg:
        bad("余额为负 %d 行" % bad_neg)
    return bad_delta


def check_transfer_mirror(txs):
    idx = defaultdict(list)
    for t in txs:
        idx[(t.t, t.amt)].append(t)
    missing = 0
    for t in txs:
        if t.typ != "转账" or not t.cp.startswith("AC"):
            continue
        want_dir = "转入" if t.dir == "转出" else "转出"
        if not any(o.acct == t.cp and o.cp == t.acct and o.dir == want_dir
                   and o.cur == t.cur for o in idx[(t.t, t.amt)]):
            missing += 1
    if missing:
        bad("转账未成对（缺镜像）%d 行" % missing)
    return missing


# ---------------------------------------------------------------- 正常账户规则
def check_normals(txs, susp, hn):
    normal = {t.acct for t in txs} - susp - hn
    out_tr = defaultdict(list)
    daily = defaultdict(int)
    for t in txs:
        if t.acct not in normal:
            continue
        if t.typ == "转账" and t.dir == "转出":
            out_tr[t.acct].append(t)
        if t.dir == "转出":
            daily[(t.acct, t.t.date())] += t.amt
    worst = (0, None)
    worst_day = (0, None)
    for a, lst in out_tr.items():
        lst.sort(key=lambda x: x.t)
        j = 0
        for i in range(len(lst)):
            while j < len(lst) and lst[j].t < lst[i].t + timedelta(hours=24):
                j += 1
            n = len({x.cp for x in lst[i:j]})
            if n > worst[0]:
                worst = (n, a)
    for (a, d), v in daily.items():
        if v > worst_day[0]:
            worst_day = (v, (a, d))
    if worst[0] > 3:
        bad("正常账户 24h 转账对手 >3：%s 达到 %d" % (worst[1], worst[0]))
    if worst_day[0] >= 8000000:
        bad("正常账户单日转出 >=8 万：%s %s" % (worst_day[1], worst_day[0] / 100.0))

    # 静默 ≥90 天后突增
    by_acc = defaultdict(list)
    for t in txs:
        if t.acct in normal:
            by_acc[t.acct].append(t)
    spike = 0
    for a, lst in by_acc.items():
        lst.sort(key=lambda x: x.t)
        for i in range(1, len(lst)):
            if (lst[i].t - lst[i - 1].t).days >= 90:
                day = lst[i].t.date()
                tot = sum(x.amt for x in lst[i:]
                          if x.t.date() == day and x.dir == "转入")
                if tot >= 30000000:
                    spike += 1
    if spike:
        bad("正常账户静默 90 天后单日进账 ≥30 万：%d 例" % spike)

    # 正常账户 3 环（≥2 万边）
    adj = defaultdict(set)
    for a, lst in out_tr.items():
        for t in lst:
            if t.amt >= 2000000 and t.cp.startswith("AC"):
                adj[a].add(t.cp)
    cyc = 0
    for a, nxt in adj.items():
        for b in nxt:
            for c in adj.get(b, ()):
                if a in adj.get(c, ()):
                    cyc += 1
    if cyc:
        bad("正常账户存在 3 环资金链 %d 处" % cyc)
    return normal, worst, worst_day


# ---------------------------------------------------------------- 场景证据复算
def scene_accounts():
    actor = load(F_ACT)
    main, chan, opp = defaultdict(list), defaultdict(list), defaultdict(list)
    for r in actor:
        sid = r["场景编号"]
        if r["角色"] == "主控":
            main[sid].append(r["账号"])
        elif r["角色"] == "通道":
            chan[sid].append(r["账号"])
        else:
            opp[sid].append(r["账号"])
    return main, chan, opp


def recompute(txs):
    main, chan, opp = scene_accounts()
    by_acc = defaultdict(list)
    for t in txs:
        by_acc[t.acct].append(t)
    for a in by_acc:
        by_acc[a].sort(key=lambda x: x.t)
    res = {}
    tr = [t for t in txs if t.typ == "转账" and t.cp.startswith("AC")]

    # S01 fan_out：24h 内最多向几个不同对手转出
    a = main["S01-A"][0]
    lst = [t for t in by_acc[a] if t.typ == "转账" and t.dir == "转出"]
    best = (0, 0)
    for i, t in enumerate(lst):
        win = [x for x in lst if timedelta(0) <= x.t - t.t < timedelta(hours=24)]
        cps = {x.cp for x in win}
        if len(cps) > best[0]:
            best = (len(cps), sum(x.amt for x in win))
    res["S01"] = ("fan_out", a, "24h 不同对手 %d 个，合计 %.2f 万" % (best[0], best[1] / 1e6))

    # S02 fan_in：24h 内向 hub 转账的对手数与金额
    hub = main["S02-A"][0]
    lst = [t for t in by_acc[hub] if t.typ == "转账" and t.dir == "转入"]
    best = (0, 0)
    for i, t in enumerate(lst):
        win = [x for x in lst if timedelta(0) <= x.t - t.t < timedelta(hours=24)]
        cps = {x.cp for x in win}
        if len(cps) > best[0]:
            best = (len(cps), sum(x.amt for x in win))
    res["S02"] = ("fan_in", hub, "24h 进账对手 %d 个、合计 %.2f 万" % (best[0], best[1] / 1e6))

    # S03 threshold_evasion：5 天内近阈值现金存入
    x = main["S03-A"][0]
    dep = [t for t in by_acc[x] if t.typ == "现金存取" and t.dir == "转入"]
    best = (0, 0)
    for i, t in enumerate(dep):
        win = [d for d in dep if timedelta(0) <= d.t - t.t <= timedelta(days=5)
               and 4600000 <= d.amt <= 4950000]
        tot = sum(d.amt for d in win)
        if len(win) > best[0] or (len(win) == best[0] and tot > best[1]):
            best = (len(win), tot)
    res["S03"] = ("threshold_evasion", x,
                  "5 天内 %d 笔 4.6-4.95 万现金存入，合计 %.2f 万" % (best[0], best[1] / 1e6))

    # S04 dormant：静默天数与激活日
    x = main["S04-A"][0]
    lst = by_acc[x]
    gap = max((lst[i].t - lst[i - 1].t).days for i in range(1, len(lst)))
    act = lst[-1].t.date()
    in_day = sum(t.amt for t in lst if t.t.date() == act and t.dir == "转入")
    res["S04"] = ("dormant_activation", x,
                  "最长静默 %d 天，激活日 %s 进账 %.2f 万" % (gap, act, in_day / 1e6))

    # S05 fast_in_out：大额转入后 6h 内转出
    x = main["S05-A"][0]
    lst = by_acc[x]
    ins = [t for t in lst if t.dir == "转入" and t.amt >= 20000000]
    ev = "无 20 万转入"
    for t in ins:
        outs = [o for o in lst if o.dir == "转出" and t.t <= o.t <= t.t + timedelta(hours=6)]
        if outs:
            ev = "%.2f 万转入后 %.2f 万转出（留存 %.0f%%）" % (
                t.amt / 1e6, sum(o.amt for o in outs) / 1e6,
                100.0 * (t.amt - sum(o.amt for o in outs)) / t.amt)
            break
    res["S05"] = ("fast_in_out", x, ev)

    # S06 cycle：闭环金额
    accts = main["S06-A"]
    edges = {}
    for t in tr:
        if t.acct in accts and t.cp in accts and t.dir == "转出":
            edges[(t.acct, t.cp)] = t
    loop = []
    for i in accts:
        for j in accts:
            for k in accts:
                if len({i, j, k}) < 3:
                    continue
                if (i, j) in edges and (j, k) in edges and (k, i) in edges:
                    loop = [edges[(i, j)], edges[(j, k)], edges[(k, i)]]
    if loop:
        times = [x.t for x in loop]
        res["S06"] = ("cycle", accts[0], "3 环金额 %s，跨度 %d 分钟" % (
            "/".join("%.1f万" % (x.amt / 1e6) for x in loop),
            (max(times) - min(times)).seconds // 60))
    else:
        res["S06"] = ("cycle", accts[0], "未找到 3 环")

    # S07 stack：四层 80% 接力
    cur = main["S07-A"][0]
    hops = []
    for _ in range(3):
        cand = [t for t in tr if t.acct == cur and t.dir == "转出"]
        if not cand:
            break
        pick = max(cand, key=lambda x: x.amt)
        hops.append(pick)
        cur = pick.cp
    if len(hops) == 3:
        amts = [h.amt / 1e6 for h in hops]
        gaps = [(hops[i + 1].t - hops[i].t).total_seconds() / 3600 for i in range(2)]
        res["S07"] = ("stack", main["S07-A"][0], "四层金额 %s 万，层间隔 %s h，留存 %.0f%%" % (
            "/".join("%.1f" % a for a in amts),
            "/".join("%.1f" % g for g in gaps), 100.0 * amts[1] / amts[0]))
    else:
        res["S07"] = ("stack", main["S07-A"][0], "未找到完整四层链路")

    # S08 scatter_gather：5 进 → 5 出（新对手）
    hub = main["S08-A"][0]
    ins = [t for t in by_acc[hub] if t.dir == "转入" and t.typ == "转账"]
    outs = [t for t in by_acc[hub] if t.dir == "转出" and t.typ == "转账"]
    t0 = ins[0].t if ins else None
    in_win = [t for t in ins if t0 and t.t < t0 + timedelta(hours=24)]
    out_win = [t for t in outs if t0 and t0 <= t.t < t0 + timedelta(hours=24)]
    new_out = [t for t in out_win if t.cp not in {i.cp for i in ins}]
    res["S08"] = ("scatter_gather", hub,
                  "24h 集入 %d 笔 %.2f 万 → 转出 %d 笔 %.2f 万（%d 个新对手）" % (
                      len(in_win), sum(t.amt for t in in_win) / 1e6,
                      len(out_win), sum(t.amt for t in out_win) / 1e6, len(new_out)))

    # S09 bipartite：两组间对倒笔数
    groups = set(main["S09-A"]) | set(opp["S09-A"])
    inner = [t for t in tr if t.acct in groups and t.cp in groups
             and t.amt >= 4700000 and t.dir == "转出"]
    pairs = {(t.acct, t.cp) for t in inner if (t.t, t.amt) and True}
    both = {(a, b) for (a, b) in pairs if (b, a) in pairs}
    res["S09"] = ("bipartite", sorted(groups)[0],
                  "组间 ≥4.7 万对倒 %d 笔、双向对 %d 组、跨 %d 个账户" % (
                      len(inner), len(both) // 2, len(groups)))

    # S10 cash_anomaly：连续 8 天存款 + 大额取现
    x = main["S10-A"][0]
    lst = by_acc[x]
    dep = {t.t.date() for t in lst if t.typ == "现金存取" and t.dir == "转入"
           and 4800000 <= t.amt <= 4980000}
    run = best_run = 0
    day = None
    for d in sorted(dep):
        if day and (d - day).days == 1:
            run += 1
        else:
            run = 1
        day = d
        best_run = max(best_run, run)
    big = max((t.amt for t in lst if t.typ == "现金存取" and t.dir == "转出"), default=0)
    res["S10"] = ("cash_anomaly", x,
                  "连续 %d 天存入 4.8-4.98 万，随后取现 %.1f 万" % (best_run, big / 1e6))

    # S11 cross_bank_fx：银行/币种/保值
    accts = [main["S11-A"][0]] + opp["S11-A"]
    sub = [t for t in txs if t.acct in accts]
    banks = {t.bank for t in sub}
    cur = {t.cur for t in sub}
    cny_out = [t for t in sub if t.acct == main["S11-A"][0] and t.dir == "转出"]
    cny_in = [t for t in sub if t.acct == main["S11-A"][0] and t.dir == "转入"]
    ret = 100.0 * sum(t.amt for t in cny_in) / sum(t.amt for t in cny_out) if cny_out else 0
    res["S11"] = ("cross_bank_fx", main["S11-A"][0],
                  "跨 %d 家银行 %s、币种 %s，CNY 保值 %.1f%%" % (
                      len(banks), "/".join(sorted(banks)), "/".join(sorted(cur)), ret))

    # S12 behavior_drift：偏离周笔数与金额
    x = main["S12-A"][0]
    lst = by_acc[x]
    best = (0, 0)
    for t in lst:
        win = [y for y in lst if timedelta(0) <= y.t - t.t < timedelta(days=7)]
        tot = sum(y.amt for y in win)
        if tot > best[1]:
            best = (len(win), tot)
    res["S12"] = ("behavior_drift", x,
                  "偏离周 %d 笔、合计 %.2f 万" % (best[0], best[1] / 1e6))
    return res


# ---------------------------------------------------------------- demo / stress
def check_subsets():
    tl = load(F_TL)
    al = load(F_AL)
    act = load(F_ACT)
    susp_tx = {r["交易编号"] for r in tl if r["是否可疑"] == "1"}
    susp_acc = {r["账号"] for r in al if r["是否可疑"] == "1"}
    hn = {r["账号"] for r in load(F_HN)}
    if {r["角色"] for r in act} - {"主控", "通道", "对手"}:
        bad("角色取值超出 主控/通道/对手")
    if {r["账号"] for r in act} != susp_acc:
        bad("角色表账户集合 != 账户级可疑账户集合")
    rc = Counter(r["角色"] for r in act)
    out = ["角色分布 主控 %d / 通道 %d / 对手 %d" % (rc["主控"], rc["通道"], rc["对手"])]
    if len(tl) != len(load(F_ALL)):
        bad("交易级答案表行数 != 全量交易数")
    for name, target, lo, hi in (("demo", 8000, 0.10, 0.15),
                                 ("stress", 30000, 0.02, 0.03)):
        rows = load(os.path.join(HERE, name + ".csv"))
        labels = load(os.path.join(HERE, name + "_labels.csv"))
        ids = {r["交易编号"] for r in rows}
        if len(rows) != target:
            bad("%s 行数 %d != %d" % (name, len(rows), target))
        if len(labels) != len(rows):
            bad("%s labels 行数 != 交易行数" % name)
        if not susp_tx <= ids:
            bad("%s 丢失可疑交易 %d 笔" % (name, len(susp_tx - ids)))
        ratio = sum(1 for r in rows if r["交易编号"] in susp_tx) / len(rows)
        if not lo <= ratio <= hi:
            bad("%s 可疑交易占比 %.3f 不在 [%.2f, %.2f]" % (name, ratio, lo, hi))
        pats = {r["异常模式"] for r in labels if r["是否可疑"] == "1"}
        if len(pats) != 12:
            bad("%s 场景覆盖 %d 类" % (name, len(pats)))
        if name == "demo":
            arows = load(os.path.join(HERE, "demo_actor_labels.csv"))
            if {r["账号"] for r in arows} - {r["账号"] for r in rows}:
                bad("demo_actor_labels 含 demo 外账户")
            if hn and not hn <= {r["账号"] for r in rows}:
                bad("demo 未完整保留难分样本账户")
            out.append("demo 交易 %d / 可疑 %d (%.2f%%) / 账户 %d / 场景账户 %d"
                       % (len(rows), round(ratio * len(rows)), ratio * 100,
                          len({r["账号"] for r in rows}),
                          len({r["账号"] for r in rows} & susp_acc)))
        else:
            out.append("stress 交易 %d / 可疑 %d (%.2f%%)"
                       % (len(rows), round(ratio * len(rows)), ratio * 100))
    return out


# ---------------------------------------------------------------- 规则引擎实测
def check_engine():
    sys.path.insert(0, os.path.dirname(HERE))
    try:
        from aml_lib.params import Params
        from aml_lib.screen import aml_screen
    except Exception as exc:            # aml_lib 不在时跳过
        return ["规则引擎实测：跳过（%s）" % exc]
    al = {r["账号"]: r["是否可疑"] for r in load(F_AL)}
    t0 = time.time()
    res = aml_screen(data=os.path.join(HERE, "demo.csv"),
                     params=Params(max_alerts=100000), write_files=False)
    dt = time.time() - t0
    alerts = res["alerts"]
    tp = sum(1 for a in alerts if al.get(a["account"]) == "1")
    prec = tp / len(alerts) if alerts else 0.0
    susp = {k for k, v in al.items() if v == "1"}
    rec = len({a["account"] for a in alerts if al.get(a["account"]) == "1"}) / len(susp)
    if dt > 3.0:
        bad("demo 筛查耗时 %.2fs 超过 3s" % dt)
    if not 0.75 <= prec <= 0.90:
        bad("demo 精确率 %.3f 不在 0.75-0.90" % prec)
    hi = [a for a in alerts if a["risk_level"] == "高"]
    return ["demo 筛查 %.2fs / 告警 %d 个 / 精确率 %.3f / 召回 %.3f / 高风险 %d（其中真可疑 %d）"
            % (dt, len(alerts), prec, rec, len(hi),
               sum(1 for a in hi if al.get(a["account"]) == "1"))]


def main():
    txs = [Tx(r) for r in load(F_ALL)]
    check_structure(txs)
    check_balance(txs)
    check_transfer_mirror(txs)

    susp = {r["账号"] for r in load(F_AL) if r["是否可疑"] == "1"}
    hn = {r["账号"] for r in load(F_HN)}
    normal, worst, worst_day = check_normals(txs, susp, hn)

    res = recompute(txs)
    print("=== 12 类场景证据复算（每类取 A 实例）===")
    for code in sorted(res):
        pat, acct, ev = res[code]
        print("  %s %-18s %s  %s" % (code, pat, acct, ev))

    print("=== demo / stress ===")
    for line in check_subsets():
        print("  " + line)

    print("=== 规则引擎实测（aml_lib）===")
    for line in check_engine():
        print("  " + line)

    n_susp = sum(1 for t in txs if t.acct in susp)
    print("=== 汇总 ===")
    print("  交易 %d 笔 / 账户 %d（正常 %d = 常规 %d + 难分样本及配套 %d / 可疑 %d）/ 客户 %d"
          % (len(txs), len({t.acct for t in txs}), len(normal) + len(hn),
             len(normal), len(hn), len(susp), len({t.cust for t in txs})))
    print("  可疑交易 %d 笔（%.2f%%）/ 时间 %s ~ %s"
          % (n_susp, 100.0 * n_susp / len(txs), txs[0].t, txs[-1].t))
    print("  正常账户最坏值：24h 转账对手 %d 个（%s）、单日转出 %.2f 万（%s %s）"
          % (worst[0], worst[1], worst_day[0] / 1e6, worst_day[1][0], worst_day[1][1]))
    if FAIL:
        print("=== 失败 %d 项 ===" % len(FAIL))
        for m in FAIL:
            print("  ✗ " + m)
        return 1
    print("  全部检查通过 ✓")
    return 0


if __name__ == "__main__":
    sys.exit(main())
