#!/usr/bin/env python3
"""重建基线指纹清单 eval/baseline/manifest.json（WP-7 基线指纹治理配套工具）。

基线清单是「603 户 / 171 正样本」这两个数字的单一事实源（替代 evaluate.py 里的硬编码）。
只有显式 --accept 才落盘，否则只预览 diff；每次落盘都向 eval/baseline/rebuild_audit.log
追加一条审计记录（含旧值/新值/原因/时间），避免重建命令被随意使用而拆掉回归网。

用法：
    python3 scripts/rebuild_baseline.py                # 只预览 diff，不写盘
    python3 scripts/rebuild_baseline.py --accept --reason "数据快照更新"
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

EVAL = os.path.join(ROOT, "eval", "evaluate.py")
MANIFEST = os.path.join(ROOT, "eval", "baseline", "manifest.json")
AUDIT = os.path.join(ROOT, "eval", "baseline", "rebuild_audit.log")
DATA = os.path.join(ROOT, "data", "zh_retail.csv")
LABELS = os.path.join(ROOT, "data", "zh_retail_account_labels.csv")


def _load_eval():
    """加载 eval/evaluate.py，复用其 validate_labels / _sha256_file，保证与断言同源。"""
    spec = importlib.util.spec_from_file_location("evaluate_for_rebuild", EVAL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    ap = argparse.ArgumentParser(description="重建基线指纹清单（需 --accept 落盘）")
    ap.add_argument("--accept", action="store_true",
                    help="确认落盘；不加只预览 diff，不写任何文件")
    ap.add_argument("--reason", default="", help="重建原因，写入审计日志")
    args = ap.parse_args()

    mod = _load_eval()
    labels, report = mod.validate_labels(DATA, LABELS)
    new = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "data_file": os.path.relpath(DATA, ROOT),
        "labels_file": os.path.relpath(LABELS, ROOT),
        "data_sha256": mod._sha256_file(DATA),
        "labels_sha256": mod._sha256_file(LABELS),
        "accounts": len(labels),
        "positive_accounts": report["positive_accounts"],
    }

    old = None
    if os.path.isfile(MANIFEST):
        with open(MANIFEST, encoding="utf-8") as fh:
            old = json.load(fh)

    keys = ("data_sha256", "labels_sha256", "accounts", "positive_accounts")
    print("=== 基线清单 diff（old → new）===")
    for k in keys:
        o = (old or {}).get(k)
        n = new[k]
        print(f"  {k}: {o} → {n}" + ("   [changed]" if o != n else ""))

    if not args.accept:
        print("\n[dry-run] 未写盘。确认无误后加 --accept 落盘。")
        return 0

    os.makedirs(os.path.dirname(MANIFEST), exist_ok=True)
    with open(MANIFEST, "w", encoding="utf-8") as fh:
        json.dump(new, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    with open(AUDIT, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": new["generated_at"], "reason": args.reason,
                             "old": old, "new": new}, ensure_ascii=False) + "\n")
    print(f"\n[accept] 已写入 {MANIFEST}\n[accept] 审计追加 {AUDIT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
