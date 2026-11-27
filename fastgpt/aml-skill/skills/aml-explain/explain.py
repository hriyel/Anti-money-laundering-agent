"""Skill CLI：展开单个账户的资金路径与证据链，供人工复核与现场演示。"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)


def _download(url: str) -> str:
    fd, path = tempfile.mkstemp(suffix=".csv")
    os.close(fd)
    req = urllib.request.Request(url, headers={"User-Agent": "aml-skill/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(path, "wb") as fh:
        fh.write(resp.read())
    return path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="单账户证据链与资金路径展开")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--builtin", action="store_true")
    src.add_argument("--input")
    src.add_argument("--url")
    ap.add_argument("--account", required=True, help="要展开的账号，例如 AC000029")
    ap.add_argument("--window-hours", type=int)
    ap.add_argument("--max-rows", type=int, default=40)
    ap.add_argument("--out", default="out/explain.md")
    args = ap.parse_args(argv)

    data = None
    if args.input:
        data = args.input
    elif args.url:
        try:
            data = _download(args.url)
        except Exception as exc:                      # noqa: BLE001
            print(f"下载输入文件失败：{exc}")
            return 2
    if data is None:
        builtin = os.path.join(ROOT, "data", "demo.csv")
        if not os.path.exists(builtin):
            print("未提供输入，且内置演示数据 data/demo.csv 不存在")
            return 2
        data = builtin

    from aml_lib.explain import explain_account

    overrides = {}
    if args.window_hours:
        overrides["window_hours"] = args.window_hours
    try:
        md = explain_account(data, args.account, overrides=overrides, max_rows=args.max_rows)
    except Exception as exc:                          # noqa: BLE001
        print(f"展开失败：{exc}")
        return 2

    print(md)
    try:
        os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(md)
        print(f"\n已写入：{args.out}")
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
