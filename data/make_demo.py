#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从全量合成数据生成两套演示/评测抽样集（固定种子，可重复运行）。

- data/demo.csv       异常富集版（现场演示用，约 8000 笔，可疑交易占比约 10-15%）
- data/stress.csv     低信噪比压力版（约 30000 笔，可疑交易占比约 2-3%）
- 两套均保留全部涉案账户及其全部交易，另保留 4 个"难分样本"正常账户的全部交易；
  正常交易按比例抽样补齐，总笔数精确等于目标值。
- 对应答案表：demo_labels.csv / stress_labels.csv（列结构与全量答案表一致），
  以及 demo_actor_labels.csv（角色级答案，仅 demo 用）。

用法:
    python3 data/make_demo.py
"""

import csv
import os
import random
from collections import Counter, defaultdict

SEED = 20261120
HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "zh_retail.csv")
SRC_LABELS = os.path.join(HERE, "zh_retail_labels.csv")
SRC_ACTORS = os.path.join(HERE, "zh_retail_actor_labels.csv")
SRC_HN = os.path.join(HERE, "hard_negatives.csv")

DEMO_TARGET = 8000
STRESS_TARGET = 30000
SUSP_LABEL_COL = "是否可疑"

# demo 中额外保留的难分样本类型（每类取 1-2 个实例，其余仍在 stress 内）
DEMO_HN_TYPES = ("micro", "micro", "cash", "agent")


def read_csv(path):
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, header, rows):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        for r in rows:
            w.writerow([r[h] for h in header])


def pick_demo_hard_negatives(hn_rows):
    """按类型确定性挑选 demo 里要完整保留的难分样本账户（含其配套对手账户）。"""
    by_type = defaultdict(list)
    for r in hn_rows:
        (by_type["aux"] if r["类型"] == "aux" else by_type[r["类型"]]).append(r["账号"])
    picked = []
    for typ in DEMO_HN_TYPES:
        if by_type[typ]:
            picked.append(by_type[typ].pop(0))
    picked.extend(by_type["aux"])   # 供应商/代发客户也完整保留，保证误报可复现
    return picked


def sample(rows, keep_ids, target, seed):
    """保留 keep_ids 全部交易，正常交易按比例抽样并使总数精确等于 target。"""
    keep = [r for r in rows if r["交易编号"] in keep_ids]
    norm = [r for r in rows if r["交易编号"] not in keep_ids]
    need = target - len(keep)
    if need >= len(norm):
        return keep + norm
    if need <= 0:
        return keep

    rng = random.Random(seed)
    rate = need / len(norm)
    picked = [r for r in norm if rng.random() < rate]

    # 账户覆盖：正常账户至少保留 1 笔，避免演示集缺户
    by_acct = defaultdict(list)
    for r in norm:
        by_acct[r["账号"]].append(r)
    covered = {r["账号"] for r in keep} | {r["账号"] for r in picked}
    picked_ids = {r["交易编号"] for r in picked}
    for acct in sorted(by_acct):
        if acct in covered:
            continue
        cand = [r for r in by_acct[acct] if r["交易编号"] not in picked_ids]
        if cand:
            r = cand[rng.randrange(len(cand))]
            picked.append(r)
            picked_ids.add(r["交易编号"])

    # 数量校准（保证可复现地精确等于 target）
    counts = Counter(r["账号"] for r in picked)
    while len(picked) > need:
        cand = [i for i, r in enumerate(picked)
                if counts[r["账号"]] >= 2]
        if not cand:
            break
        i = cand[rng.randrange(len(cand))]
        counts[picked[i]["账号"]] -= 1
        picked_ids.discard(picked[i]["交易编号"])
        picked.pop(i)
    while len(picked) < need:
        pool = [r for r in norm if r["交易编号"] not in picked_ids]
        if not pool:
            break
        r = pool[rng.randrange(len(pool))]
        picked.append(r)
        picked_ids.add(r["交易编号"])

    out = keep + picked
    out.sort(key=lambda r: (r["交易时间"], r["交易编号"]))
    return out


def main():
    rows = read_csv(SRC)
    labels = read_csv(SRC_LABELS)
    actors = read_csv(SRC_ACTORS)
    hn_rows = read_csv(SRC_HN) if os.path.exists(SRC_HN) else []
    header = list(rows[0].keys())
    label_header = list(labels[0].keys())
    actor_header = list(actors[0].keys())
    label_by_id = {r["交易编号"]: r for r in labels}
    susp_ids = {r["交易编号"] for r in labels if r[SUSP_LABEL_COL] == "1"}
    pattern_by_acc = {r["账号"]: r["异常模式"] for r in labels}

    demo_hn = pick_demo_hard_negatives(hn_rows)
    demo_hn_set = set(demo_hn)
    hn_ids = {r["交易编号"] for r in rows if r["账号"] in demo_hn_set}

    print("demo 额外完整保留的难分样本/配套账户 %d 个：%s" % (len(demo_hn), "、".join(demo_hn)))

    for name, target, seed_off in (("demo", DEMO_TARGET, 1),
                                   ("stress", STRESS_TARGET, 2)):
        picked = sample(rows, susp_ids | hn_ids, target, SEED + seed_off)
        picked_ids = {r["交易编号"] for r in picked}
        out_labels = [label_by_id[r["交易编号"]] for r in picked
                      if r["交易编号"] in label_by_id]
        write_csv(os.path.join(HERE, name + ".csv"), header, picked)
        write_csv(os.path.join(HERE, name + "_labels.csv"), label_header, out_labels)

        accts = {r["账号"] for r in picked}
        if name == "demo":
            keep_actors = [a for a in actors if a["账号"] in accts]
            write_csv(os.path.join(HERE, "demo_actor_labels.csv"),
                      actor_header, keep_actors)

        n_susp = sum(1 for r in picked if r["交易编号"] in susp_ids)
        susp_accts = {r["账号"] for r in picked if r["交易编号"] in susp_ids}
        print("%-6s 交易 %5d  可疑交易 %4d (%.2f%%)  账户 %3d  可疑账户 %3d (%.1f%%)"
              % (name, len(picked), n_susp, 100.0 * n_susp / len(picked),
                 len(accts), len(susp_accts), 100.0 * len(susp_accts) / len(accts)))
        assert picked_ids >= susp_ids, "%s 丢失了可疑交易" % name
        if name == "demo":
            assert hn_ids <= picked_ids, "demo 丢失了难分样本交易"
            # 每类场景至少一个完整案例
            scen = Counter(pattern_by_acc[r["账号"]] for r in picked
                           if r["交易编号"] in susp_ids)
            print("       demo 场景覆盖：%d 类，样例账户/交易 %s"
                  % (len(scen), "  ".join("%s:%d" % (k, v)
                                          for k, v in sorted(scen.items()))))

    print("全量可疑交易 %d 笔，demo/stress 均已全部保留。" % len(susp_ids))


if __name__ == "__main__":
    main()
