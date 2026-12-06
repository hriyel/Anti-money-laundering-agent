"""组装并打包 FastGPT Skill 资源包。

把 aml_lib/ 与 data/demo.csv 复制进 fastgpt/aml-skill/，再打成 dist/fastgpt-skill-aml-screen-<ver>.zip。
FastGPT 工作台 → 技能 → 导入 ZIP 即可使用。

用法：
    python3 scripts/build_skill.py            # 组装 + 打包
    python3 scripts/build_skill.py --no-zip   # 只组装，便于本地调试
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import zipfile
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILL_DIR = os.path.join(ROOT, "fastgpt", "aml-skill")


def read_version() -> str:
    """从 aml_lib.__version__ 读取版本号（不硬编码），失败则回落到源码正则。"""
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    try:
        import aml_lib  # noqa: F401

        return aml_lib.__version__
    except Exception:  # pragma: no cover - 仅在库无法导入时兜底
        init = os.path.join(ROOT, "aml_lib", "__init__.py")
        with open(init, encoding="utf-8") as fh:
            m = re.search(r'__version__\s*=\s*"([^"]+)"', fh.read())
        if not m:
            raise SystemExit("[error] 无法从 aml_lib 读取版本号")
        return m.group(1)


VERSION = read_version()
EXCLUDE_DIRS = {"__pycache__", ".git", "out", "dist", ".cache"}
EXCLUDE_EXT = {".pyc", ".pyo"}


def copy_lib() -> None:
    src = os.path.join(ROOT, "aml_lib")
    dst = os.path.join(SKILL_DIR, "aml_lib")
    if os.path.exists(dst):
        shutil.rmtree(dst)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))


def copy_data(prefer: str = "demo.csv") -> None:
    src_dir = os.path.join(ROOT, "data")
    dst_dir = os.path.join(SKILL_DIR, "data")
    os.makedirs(dst_dir, exist_ok=True)
    src = os.path.join(src_dir, prefer)
    if not os.path.exists(src):
        print(f"[warn] 缺少 {src}，技能包将不带内置演示数据")
        return
    shutil.copy2(src, os.path.join(dst_dir, prefer))
    # 演示用答案表不随包分发（标签隔离红线）
    print(f"[ok] 内置演示数据：{prefer}（{os.path.getsize(src) / 1024:.0f} KB）")


def make_zip() -> str:
    os.makedirs(os.path.join(ROOT, "dist"), exist_ok=True)
    out = os.path.join(ROOT, "dist", f"fastgpt-skill-aml-screen-v{VERSION}.zip")
    if os.path.exists(out):
        os.remove(out)
    count = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for base, dirs, files in os.walk(SKILL_DIR):
            dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]
            for name in files:
                if name == ".DS_Store":
                    continue
                if os.path.splitext(name)[1] in EXCLUDE_EXT:
                    continue
                full = os.path.join(base, name)
                rel = os.path.relpath(full, SKILL_DIR)
                zf.write(full, rel)
                count += 1
    print(f"[ok] 技能包：{out}（{count} 个文件，{os.path.getsize(out) / 1024:.0f} KB，"
          f"构建于 {datetime.now():%Y-%m-%d %H:%M}）")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-zip", action="store_true")
    ap.add_argument("--data", default="demo.csv", help="内置演示数据文件名（data/ 下）")
    args = ap.parse_args(argv)

    if not os.path.isdir(SKILL_DIR):
        print(f"技能包目录不存在：{SKILL_DIR}")
        return 2
    copy_lib()
    copy_data(args.data)
    # 校验结构
    for required in ("skills/aml-screen/SKILL.md", "skills/aml-screen/run.py", "entrypoint.sh"):
        if not os.path.exists(os.path.join(SKILL_DIR, required)):
            print(f"[error] 缺少必需文件：{required}")
            return 2
    if not args.no_zip:
        make_zip()
    return 0


if __name__ == "__main__":
    sys.exit(main())
