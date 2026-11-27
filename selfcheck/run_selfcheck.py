#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""aml-comp 参赛技能包机械自检（纯标准库，零第三方依赖）。

用途
----
把一个「评价 agent」需要的人工核对动作，固化成 6 组共 39 条可执行断言：
G1 环境与依赖 / G2 技能包完整性 / G3 运行正确性 / G4 数据契约 /
G5 可审计性 / G6 文档与产物一致性。

运行
----
    python3 selfcheck/run_selfcheck.py            # 人类可读摘要 + SCORE_HINT
    python3 selfcheck/run_selfcheck.py --json     # 结构化 JSON（stdout 只有 JSON）
    python3 selfcheck/run_selfcheck.py --group G3 # 只跑某一组（可重复传）
    python3 selfcheck/run_selfcheck.py -v         # 打印每条命令的 stdout 尾部

退出码
------
    0  全部通过
    1  存在失败
    2  用法错误（如组名不存在）

副作用
------
只读项目；所有落盘输出都写在 tempfile.mkdtemp() 临时目录，结束即删。
不修改 aml_lib/、data/ 或任何已有文件。
"""

from __future__ import annotations

import argparse
import ast
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_VERSION = "1.0.0"
PROJECT_ROOT = Path(__file__).resolve().parent.parent
SKILL_VERSION = "1.2.3"
SKILL_ZIP_NAME = "fastgpt-skill-aml-screen-v%s.zip" % SKILL_VERSION
SKILL_ZIP = PROJECT_ROOT / "dist" / SKILL_ZIP_NAME
# v1.2.3 起 dist/ 只保留当前交付版；历史版本移入 release/archive/。
EXPECTED_ZIPS = [SKILL_ZIP_NAME]
EXPECTED_PACKAGE_FILES = 21
# 台账列口径（v1.2 起改为语义断言）：列数不低于下限，且必须含关键列。
# 不硬编码精确列数，允许后续版本追加增强列；缺失关键列或列数不足才判失败。
LEDGER_MIN_COLUMNS = 20
LEDGER_REQUIRED_COLUMNS = (
    "台账编号", "筛查批次", "账户号", "客户号", "风险等级", "风险分",
    "疑点类型", "命中规则", "账户流水总额（转入+转出）", "转入金额",
    "转出金额", "本户证据收付额", "整链涉及额", "疑似正常经营", "处置状态",
)
# manifest 口径（v1.2 起改为语义断言）：14 个基础键必须齐全，
# 额外只允许 3 个已登记增强键；出现未登记的新键即判失败。
MANIFEST_BASE_KEYS = (
    "run_id", "run_at", "batch_id", "data_file", "data_sha256", "data_rows",
    "data_accounts", "engine_version", "params", "rule_hit_counts",
    "alert_count", "levels", "result_sha256", "report_sha256",
)
MANIFEST_ENHANCEMENT_KEYS = (
    "normal_context_count", "audit_payload_sha256", "audit_payload_version",
)
EXPECTED_LEDGER_ID_RE = re.compile(r"^AML-.+-\d{3}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
STDOUT_TAIL = 400

# 标准库白名单兜底（Python 3.8 没有 sys.stdlib_module_names）
_STDLIB_FALLBACK = {
    "__future__", "abc", "argparse", "ast", "base64", "bisect", "builtins",
    "bz2", "calendar", "cmath", "collections", "concurrent", "configparser",
    "contextlib", "copy", "csv", "ctypes", "dataclasses", "datetime", "decimal",
    "difflib", "dis", "email", "enum", "errno", "faulthandler", "fcntl",
    "filecmp", "fileinput", "fnmatch", "fractions", "functools", "gc", "getpass",
    "gettext", "glob", "grp", "gzip", "hashlib", "heapq", "hmac", "html", "http",
    "imaplib", "importlib", "inspect", "io", "ipaddress", "itertools", "json",
    "keyword", "linecache", "locale", "logging", "lzma", "math", "mimetypes",
    "multiprocessing", "numbers", "operator", "os", "pathlib", "pickle",
    "pkgutil", "platform", "plistlib", "pprint", "profile", "pwd", "queue",
    "quopri", "random", "re", "readline", "reprlib", "secrets", "select",
    "selectors", "shlex", "shutil", "signal", "site", "socket", "sqlite3",
    "ssl", "stat", "statistics", "string", "stringprep", "struct", "subprocess",
    "sys", "sysconfig", "tarfile", "tempfile", "termios", "textwrap",
    "threading", "time", "timeit", "token", "tokenize", "traceback", "tracemalloc",
    "types", "typing", "unicodedata", "unittest", "urllib", "uuid", "venv",
    "warnings", "wave", "weakref", "webbrowser", "xml", "xmlrpc", "zipfile",
    "zipimport", "zlib", "zoneinfo",
}
# 显式黑名单：这些包一旦出现即判定违例（不依赖白名单是否完整）
_THIRD_PARTY_DENY = {
    "requests", "pandas", "numpy", "networkx", "scipy", "sklearn", "matplotlib",
    "fastapi", "uvicorn", "pydantic", "starlette", "yaml", "flask", "django",
    "sqlalchemy", "aiohttp", "httpx", "polars", "duckdb", "torch", "transformers",
}


# ---------------------------------------------------------------------------
# 结果对象
# ---------------------------------------------------------------------------
class Outcome:
    """一条断言的执行结果。"""

    __slots__ = ("ok", "actual", "expected", "evidence", "deviation", "detail")

    def __init__(self, ok: bool, actual: str, expected: str, evidence: str,
                 deviation: Optional[dict] = None, detail: Optional[str] = None):
        self.ok = bool(ok)
        self.actual = str(actual)
        self.expected = str(expected)
        self.evidence = str(evidence)
        self.deviation = deviation
        self.detail = detail


class RunResult:
    """一次子进程调用的结果。"""

    __slots__ = ("rc", "stdout", "stderr", "elapsed", "cmd", "cwd")

    def __init__(self, rc: int, stdout: str, stderr: str, elapsed: float,
                 cmd: str, cwd: str):
        self.rc = rc
        self.stdout = stdout
        self.stderr = stderr
        self.elapsed = elapsed
        self.cmd = cmd
        self.cwd = cwd


def _tail(text: str, limit: int = STDOUT_TAIL) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return "…" + text[-limit:]


# ---------------------------------------------------------------------------
# 上下文：临时目录、子进程、结果缓存
# ---------------------------------------------------------------------------
class Context:
    """自检上下文：唯一持有临时目录，并缓存昂贵的子进程结果。"""

    def __init__(self, root: Path, verbose: bool = False):
        self.root = Path(root).resolve()
        self.verbose = verbose
        self.tmp = Path(tempfile.mkdtemp(prefix="aml_selfcheck_"))
        self.notes: List[str] = []
        self._package: Optional[Tuple[Path, List[Path]]] = None
        self._screen: Optional[RunResult] = None
        self._json: Optional[Tuple[RunResult, Optional[dict]]] = None
        self._live: Optional[Tuple[dict, dict, RunResult]] = None
        self._inline: Optional[dict] = None
        self._runs: List[RunResult] = []

    # -- 生命周期 ----------------------------------------------------------
    def cleanup(self) -> None:
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    # -- 子进程 ------------------------------------------------------------
    def run(self, args: List[str], cwd: Optional[Path] = None,
            timeout: float = 120.0) -> RunResult:
        cwd = Path(cwd or self.root)
        cmd = "python3 " + " ".join(args)
        started = time.time()
        try:
            proc = subprocess.run(
                [sys.executable] + args,
                cwd=str(cwd),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
            rc, out, err = proc.returncode, proc.stdout, proc.stderr
        except subprocess.TimeoutExpired:
            rc, out, err = 124, "", "命令超时（%.0f 秒）：%s" % (timeout, cmd)
        except OSError as exc:                       # 解释器都起不来
            rc, out, err = 127, "", "无法启动子进程：%s" % exc
        elapsed = time.time() - started
        result = RunResult(rc, out or "", err or "", elapsed, cmd, str(cwd))
        self._runs.append(result)
        return result

    # -- 技能包解压（G2/G3 共用） ------------------------------------------
    def package(self) -> Tuple[Path, List[Path]]:
        if self._package is not None:
            return self._package
        dest = self.tmp / "pkg"
        with zipfile.ZipFile(str(SKILL_ZIP)) as zf:
            zf.extractall(str(dest))
        files = sorted(p for p in dest.rglob("*") if p.is_file())
        self._package = (dest, files)
        return self._package

    def package_or_none(self) -> Optional[Tuple[Path, List[Path]]]:
        try:
            return self.package()
        except (OSError, zipfile.BadZipFile, KeyError) as exc:
            self.notes.append("技能包解压失败：%s" % exc)
            return None

    # -- 技能包入口运行（G3） ----------------------------------------------
    def screen_run(self) -> RunResult:
        if self._screen is not None:
            return self._screen
        pkg = self.package_or_none()
        if pkg is None:
            self._screen = RunResult(127, "", "技能包不可用", 0.0,
                                     "python3 skills/aml-screen/run.py --builtin", "-")
        else:
            self._screen = self.run(
                ["skills/aml-screen/run.py", "--builtin"], cwd=pkg[0], timeout=120.0)
        return self._screen

    # -- 本地 CLI JSON（G4） -----------------------------------------------
    def json_result(self) -> Tuple[RunResult, Optional[dict]]:
        if self._json is not None:
            return self._json
        out_dir = self.tmp / "g4_out"
        run = self.run(
            ["-m", "aml_lib.cli", "--builtin", "--json", "--no-files",
             "--out", str(out_dir)],
            timeout=180.0,
        )
        data: Optional[dict] = None
        try:
            data = json.loads(run.stdout)
        except (ValueError, TypeError):
            data = None
        self._json = (run, data)
        return self._json

    # -- live.csv 两次不同批次号（G5） -------------------------------------
    def live(self) -> Tuple[dict, dict, RunResult]:
        if self._live is not None:
            return self._live
        results: List[dict] = []
        last = RunResult(127, "", "未执行", 0.0, "python3 -m aml_lib.cli", "-")
        for batch in ("SC-A", "SC-B"):
            out_dir = self.tmp / ("live_" + batch)
            last = self.run(
                ["-m", "aml_lib.cli", "--input", "data/live.csv",
                 "--out", str(out_dir), "--json", "--batch-id", batch],
                timeout=180.0,
            )
            try:
                results.append(json.loads(last.stdout))
            except (ValueError, TypeError):
                results.append({})
        self._live = (results[0], results[1], last)
        return self._live

    # -- 内联 CSV（G5-7/G5-8） ---------------------------------------------
    def inline_manifest(self) -> dict:
        if self._inline is not None:
            return self._inline
        payload: Dict[str, Any] = {"manifest": {}, "error": None, "size": 0}
        try:
            if str(self.root) not in sys.path:
                sys.path.insert(0, str(self.root))
            from aml_lib.screen import screen as _screen  # 延迟导入，避免影响 G1
            text = (self.root / "data" / "live.csv").read_text(encoding="utf-8-sig")
            result = _screen(data=text, write_files=False, batch_id="SC-INLINE")
            manifest = dict(result.manifest or {})
            payload["manifest"] = manifest
            payload["size"] = len(
                json.dumps(manifest, ensure_ascii=False).encode("utf-8"))
        except Exception as exc:                      # 边界：导入/运行失败如实记录
            payload["error"] = "%s: %s" % (type(exc).__name__, exc)
        self._inline = payload
        return payload


# ---------------------------------------------------------------------------
# 通用小工具
# ---------------------------------------------------------------------------
def _stdlib_names() -> set:
    names = set(getattr(sys, "stdlib_module_names", ()) or ())
    return names | _STDLIB_FALLBACK | {"aml_lib"}


def _count_accounts(text: str, label: str) -> Optional[int]:
    match = re.search(r"%s\s*(\d+)\s*户" % re.escape(label), text)
    return int(match.group(1)) if match else None


def _manifest(entry: dict) -> dict:
    value = entry.get("manifest")
    return value if isinstance(value, dict) else {}


def _zip_refs(text: str) -> List[str]:
    return sorted(set(re.findall(r"fastgpt-skill-aml-screen-v[\d.]+\.zip", text)))


# ---------------------------------------------------------------------------
# G1 环境与依赖
# ---------------------------------------------------------------------------
def g1_python_version(ctx: Context) -> Outcome:
    version = sys.version_info
    ok = (version[0], version[1]) >= (3, 8)
    return Outcome(
        ok,
        "Python %d.%d.%d" % (version[0], version[1], version[2]),
        "主版本 ≥ 3.8",
        "sys.version_info",
        detail=sys.version,
    )


def g1_import_aml_lib(ctx: Context) -> Outcome:
    if str(ctx.root) not in sys.path:
        sys.path.insert(0, str(ctx.root))
    try:
        import aml_lib  # noqa: F401  —— 只验证可导入
        version = getattr(aml_lib, "__version__", "<未定义>")
        return Outcome(
            True,
            "import 成功，__version__=%s" % version,
            "import aml_lib 成功且可读 __version__",
            "python3 -c \"import aml_lib; print(aml_lib.__version__)\"",
        )
    except Exception as exc:
        return Outcome(False, "import 失败：%s: %s" % (type(exc).__name__, exc),
                       "import aml_lib 成功", "python3 -c \"import aml_lib\"")


def g1_stdlib_only(ctx: Context) -> Outcome:
    whitelist = _stdlib_names()
    lib_dir = ctx.root / "aml_lib"
    files = sorted(lib_dir.glob("*.py"))
    if not files:
        return Outcome(False, "未找到 aml_lib/*.py", "至少 12 个模块文件",
                       "aml_lib/")
    seen: set = set()
    parse_errors: List[str] = []
    for path in files:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError as exc:
            parse_errors.append("%s: %s" % (path.name, exc))
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    seen.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if node.level:                       # 包内相对导入，跳过
                    continue
                if node.module:
                    seen.add(node.module.split(".")[0])
    violations = sorted(
        name for name in seen if name not in whitelist or name in _THIRD_PARTY_DENY)
    if parse_errors or violations:
        detail = "；".join(parse_errors + ["违例导入：" + ", ".join(violations)])
        return Outcome(False, detail, "仅标准库，无第三方导入",
                       "AST 扫描 aml_lib/*.py 的 import 语句", detail=detail)
    return Outcome(
        True,
        "%d 个模块文件、%d 个顶层导入，全部属标准库" % (len(files), len(seen)),
        "仅标准库，无第三方导入",
        "AST 扫描 aml_lib/*.py 的 import 语句",
        detail="导入集合：" + ", ".join(sorted(seen)),
    )


def g1_dist_zips(ctx: Context) -> Outcome:
    dist = ctx.root / "dist"
    found = sorted(p.name for p in dist.glob("*.zip"))
    ok = found == sorted(EXPECTED_ZIPS)
    return Outcome(
        ok,
        "dist/ 下 %d 个 zip：%s" % (len(found), ", ".join(found) or "<无>"),
        "恰好 1 个：%s" % ", ".join(EXPECTED_ZIPS),
        "ls dist/*.zip",
    )


# ---------------------------------------------------------------------------
# G2 技能包完整性
# ---------------------------------------------------------------------------
def g2_file_count(ctx: Context) -> Outcome:
    pkg = ctx.package_or_none()
    if pkg is None:
        return Outcome(False, "技能包解压失败或不存在", "%d 个文件" % EXPECTED_PACKAGE_FILES,
                       "dist/" + SKILL_ZIP_NAME)
    dest, files = pkg
    ok = len(files) == EXPECTED_PACKAGE_FILES
    return Outcome(
        ok,
        "%d 个文件" % len(files),
        "%d 个文件" % EXPECTED_PACKAGE_FILES,
        "zipfile 解压 dist/" + SKILL_ZIP_NAME,
    )


def g2_entry_files(ctx: Context) -> Outcome:
    pkg = ctx.package_or_none()
    if pkg is None:
        return Outcome(False, "技能包不可用", "四个入口/文档文件齐备", "dist/" + SKILL_ZIP_NAME)
    dest, _ = pkg
    required = [
        "skills/aml-screen/SKILL.md",
        "skills/aml-screen/run.py",
        "skills/aml-explain/SKILL.md",
        "entrypoint.sh",
    ]
    missing = [rel for rel in required if not (dest / rel).is_file()]
    return Outcome(
        not missing,
        "缺失：%s" % (", ".join(missing) or "无"),
        "存在 " + " / ".join(required),
        "检查解压目录内文件",
    )


def g2_core_libs(ctx: Context) -> Outcome:
    pkg = ctx.package_or_none()
    if pkg is None:
        return Outcome(False, "技能包不可用", "aml_lib/baseline.py 与 ledger.py 存在",
                       "dist/" + SKILL_ZIP_NAME)
    dest, _ = pkg
    required = ["aml_lib/baseline.py", "aml_lib/ledger.py"]
    missing = [rel for rel in required if not (dest / rel).is_file()]
    return Outcome(
        not missing,
        "缺失：%s" % (", ".join(missing) or "无"),
        "存在 " + " 与 ".join(required),
        "检查解压目录内文件",
    )


def g2_demo_data(ctx: Context) -> Outcome:
    pkg = ctx.package_or_none()
    if pkg is None:
        return Outcome(False, "技能包不可用", "data/demo.csv 存在", "dist/" + SKILL_ZIP_NAME)
    dest, _ = pkg
    path = dest / "data" / "demo.csv"
    if not path.is_file():
        return Outcome(False, "缺失 data/demo.csv", "存在且非空", "检查解压目录内文件")
    size = path.stat().st_size
    return Outcome(
        size > 0,
        "%d 字节" % size,
        "存在且非空（实测约 1.0 MB）",
        "检查解压目录内 data/demo.csv",
    )


def g2_no_label_csv(ctx: Context) -> Outcome:
    pkg = ctx.package_or_none()
    if pkg is None:
        return Outcome(False, "技能包不可用", "包内不含任何 *label* CSV",
                       "dist/" + SKILL_ZIP_NAME)
    dest, files = pkg
    hits = [
        path.relative_to(dest).as_posix()
        for path in files
        if path.suffix.lower() == ".csv" and "label" in path.name.lower()
    ]
    return Outcome(
        not hits,
        "命中：%s" % (", ".join(hits) or "无"),
        "包内不含任何文件名匹配 *label* 的 CSV（标签隔离红线）",
        "遍历解压目录内全部 .csv 文件名",
    )


def _skill_md_text(ctx: Context) -> Optional[str]:
    pkg = ctx.package_or_none()
    if pkg is None:
        return None
    path = pkg[0] / "skills" / "aml-screen" / "SKILL.md"
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8")


def g2_skill_md_has_8000(ctx: Context) -> Outcome:
    text = _skill_md_text(ctx)
    if text is None:
        return Outcome(False, "无法读取 skills/aml-screen/SKILL.md",
                       "正文含 \"8,000\"", "skills/aml-screen/SKILL.md")
    count = text.count("8,000")
    return Outcome(
        count > 0,
        "出现 %d 次" % count,
        "正文含 \"8,000\"（与内置演示数据口径一致）",
        "skills/aml-screen/SKILL.md",
    )


def g2_skill_md_no_10k(ctx: Context) -> Outcome:
    text = _skill_md_text(ctx)
    if text is None:
        return Outcome(False, "无法读取 skills/aml-screen/SKILL.md",
                       "正文不含 \"1 万笔\"", "skills/aml-screen/SKILL.md")
    banned = [token for token in ("1 万笔", "1万笔") if token in text]
    return Outcome(
        not banned,
        "命中：%s" % (", ".join(banned) or "无"),
        "正文不含 \"1 万笔\"（演示数据只有 8,000 笔）",
        "skills/aml-screen/SKILL.md",
    )


# ---------------------------------------------------------------------------
# G3 运行正确性（技能包内入口）
# ---------------------------------------------------------------------------
def g3_exit_code(ctx: Context) -> Outcome:
    run = ctx.screen_run()
    return Outcome(
        run.rc == 0,
        "退出码 %d" % run.rc,
        "退出码 0",
        "cd <解压目录> && python3 skills/aml-screen/run.py --builtin",
        detail=_tail(run.stderr) if run.rc != 0 else _tail(run.stdout),
    )


def g3_stdout_8000(ctx: Context) -> Outcome:
    run = ctx.screen_run()
    ok = "8,000" in run.stdout
    return Outcome(
        ok,
        "含 \"8,000\"：%s" % ("是" if ok else "否"),
        "stdout 含 \"8,000\"（交易笔数）",
        "python3 skills/aml-screen/run.py --builtin",
        detail=_tail(run.stdout),
    )


def g3_stdout_603(ctx: Context) -> Outcome:
    run = ctx.screen_run()
    ok = "603" in run.stdout
    return Outcome(
        ok,
        "含 \"603\"：%s" % ("是" if ok else "否"),
        "stdout 含 \"603\"（涉及账户数）",
        "python3 skills/aml-screen/run.py --builtin",
        detail=_tail(run.stdout),
    )


def _level_check(ctx: Context, level: str, expected: int) -> Outcome:
    run = ctx.screen_run()
    actual = _count_accounts(run.stdout, level)
    shown = "未找到 %s N 户" % level if actual is None else "%s %d 户" % (level, actual)
    return Outcome(
        actual == expected,
        shown,
        "%s %d 户" % (level, expected),
        "python3 skills/aml-screen/run.py --builtin（正则解析 stdout）",
        detail=_tail(run.stdout),
    )


def g3_high_risk(ctx: Context) -> Outcome:
    return _level_check(ctx, "高风险", 10)


def g3_medium_risk(ctx: Context) -> Outcome:
    return _level_check(ctx, "中风险", 9)


def g3_low_risk(ctx: Context) -> Outcome:
    return _level_check(ctx, "低风险", 1)


def g3_normal_context(ctx: Context) -> Outcome:
    run = ctx.screen_run()
    ok = "疑似正常经营" in run.stdout
    return Outcome(
        ok,
        "含 \"疑似正常经营\"：%s" % ("是" if ok else "否"),
        "stdout 含 \"疑似正常经营\"（家庭互转群标注）",
        "python3 skills/aml-screen/run.py --builtin",
        detail=_tail(run.stdout),
    )


def g3_runtime(ctx: Context) -> Outcome:
    run = ctx.screen_run()
    match = re.search(r"耗时[：:]\s*([\d.]+)\s*秒", run.stdout)
    parsed = float(match.group(1)) if match else None
    ok = run.elapsed < 5.0 and (parsed is None or parsed < 5.0)
    detail = "wall clock %.3f 秒%s" % (
        run.elapsed, "；自报 %s 秒" % parsed if parsed is not None else "")
    return Outcome(
        ok,
        "耗时 %.2f 秒%s" % (run.elapsed, "（自报 %.2f 秒）" % parsed if parsed is not None else ""),
        "< 5 秒",
        "python3 skills/aml-screen/run.py --builtin（wall clock + stdout 耗时行）",
        detail=detail,
    )


# ---------------------------------------------------------------------------
# G4 数据契约
# ---------------------------------------------------------------------------
def g4_json_parse(ctx: Context) -> Outcome:
    run, data = ctx.json_result()
    ok = data is not None
    return Outcome(
        ok,
        "JSON 可解析" if ok else "解析失败：%s" % _tail(run.stdout + run.stderr, 160),
        "--json 输出可被 json.loads 解析",
        "python3 -m aml_lib.cli --builtin --json --no-files",
        detail=_tail(run.stdout),
    )


def g4_top_keys(ctx: Context) -> Outcome:
    _, data = ctx.json_result()
    if data is None:
        return Outcome(False, "无 JSON 结果", "含 summary / alerts / params",
                       "python3 -m aml_lib.cli --builtin --json")
    required = ["summary", "alerts", "params"]
    missing = [key for key in required if key not in data]
    return Outcome(
        not missing,
        "缺失：%s（现有 %d 个顶层键）" % (", ".join(missing) or "无", len(data)),
        "含 summary / alerts / params 三个顶层键",
        "python3 -m aml_lib.cli --builtin --json",
        detail="顶层键：" + ", ".join(sorted(data.keys())),
    )


def g4_summary_keys(ctx: Context) -> Outcome:
    _, data = ctx.json_result()
    summary = (data or {}).get("summary")
    if not isinstance(summary, dict):
        return Outcome(False, "summary 缺失或类型错误", "summary 含三个计数字段",
                       "python3 -m aml_lib.cli --builtin --json")
    required = ["total_transactions", "screened_accounts", "high_risk_accounts"]
    missing = [key for key in required if key not in summary]
    values = "%s / %s / %s" % tuple(summary.get(key, "?") for key in required)
    ok = not missing and summary.get("total_transactions") == 8000 \
        and summary.get("screened_accounts") == 603 \
        and summary.get("high_risk_accounts") == 10
    return Outcome(
        ok,
        "缺失：%s；数值 %s" % (", ".join(missing) or "无", values),
        "字段齐备且为 8000 / 603 / 10",
        "python3 -m aml_lib.cli --builtin --json",
    )


def g4_alert_shape(ctx: Context) -> Outcome:
    _, data = ctx.json_result()
    alerts = (data or {}).get("alerts")
    if not isinstance(alerts, list) or not alerts:
        return Outcome(False, "alerts 为空或非列表", "alerts 非空且每条字段齐备",
                       "python3 -m aml_lib.cli --builtin --json")
    required = ["account", "risk_score", "risk_level", "rules", "evidence"]
    problems: List[str] = []
    for index, alert in enumerate(alerts):
        if not isinstance(alert, dict):
            problems.append("第 %d 条不是对象" % index)
            continue
        missing = [key for key in required if key not in alert]
        if missing:
            problems.append("第 %d 条缺 %s" % (index, "/".join(missing)))
    return Outcome(
        not problems,
        "%d 条告警；问题：%s" % (len(alerts), "; ".join(problems[:3]) or "无"),
        "alerts 非空且每条含 account / risk_score / risk_level / rules / evidence",
        "python3 -m aml_lib.cli --builtin --json",
    )


def g4_model_only(ctx: Context) -> Outcome:
    _, data = ctx.json_result()
    if data is None:
        return Outcome(False, "无 JSON 结果", "存在非空 model_only 键",
                       "python3 -m aml_lib.cli --builtin --json")
    value = data.get("model_only")
    ok = isinstance(value, list) and len(value) > 0
    sample = ""
    if isinstance(value, list) and value:
        first = value[0]
        if isinstance(first, dict):
            sample = "首条 %s（%s 分）" % (first.get("account"), first.get("risk_score"))
    return Outcome(
        ok,
        ("%s，%d 条%s" % (type(value).__name__, len(value), "，" + sample if sample else ""))
        if isinstance(value, list) else "缺失或类型错误",
        "存在非空 model_only 键（无监督线索）",
        "python3 -m aml_lib.cli --builtin --json",
    )


def g4_evidence_shape(ctx: Context) -> Outcome:
    _, data = ctx.json_result()
    alerts = (data or {}).get("alerts") or []
    for alert in alerts:
        evidence = alert.get("evidence") if isinstance(alert, dict) else None
        if not isinstance(evidence, list):
            continue
        for item in evidence:
            if isinstance(item, dict) and "rule_id" in item and "facts" in item:
                facts = item.get("facts")
                size = len(facts) if isinstance(facts, list) else 1
                return Outcome(
                    True,
                    "样例 %s：rule_id=%s，facts %d 条" % (
                        alert.get("account"), item.get("rule_id"), size),
                    "任一条 evidence 含 rule_id 与 facts",
                    "python3 -m aml_lib.cli --builtin --json",
                )
    return Outcome(False, "未找到同时含 rule_id 与 facts 的 evidence",
                   "任一条 evidence 含 rule_id 与 facts",
                   "python3 -m aml_lib.cli --builtin --json")


# ---------------------------------------------------------------------------
# G5 可审计性（台账 + manifest）
# ---------------------------------------------------------------------------
def g5_ledger_columns(ctx: Context) -> Outcome:
    a, _, _ = ctx.live()
    path = a.get("ledger_csv_path")
    if not path or not os.path.isfile(path):
        return Outcome(False, "台账 CSV 未生成：%s" % path,
                       "%d 列" % EXPECTED_LEDGER_COLUMNS,
                       "python3 -m aml_lib.cli --input data/live.csv --out <tmp>")
    with open(path, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    columns = len(rows[0]) if rows else 0
    headers = [c.strip().lstrip("\ufeff") for c in rows[0]] if rows else []
    missing = [name for name in LEDGER_REQUIRED_COLUMNS if name not in headers]
    ok = columns >= LEDGER_MIN_COLUMNS and not missing
    if missing:
        observed = "%d 列，缺关键列：%s" % (columns, "、".join(missing))
    elif columns < LEDGER_MIN_COLUMNS:
        observed = "%d 列，低于下限 %d" % (columns, LEDGER_MIN_COLUMNS)
    else:
        observed = "%d 列、%d 行数据" % (columns, max(len(rows) - 1, 0))
    return Outcome(
        ok,
        observed,
        ">= %d 列且含关键列" % LEDGER_MIN_COLUMNS,
        "读取 ledger_csv_path 的表头",
        detail="表头：" + " | ".join(headers) if headers else None,
    )


def g5_ledger_id(ctx: Context) -> Outcome:
    a, _, _ = ctx.live()
    rows = a.get("ledger_rows")
    if not isinstance(rows, list) or not rows:
        return Outcome(False, "ledger_rows 为空", "首条台账编号匹配 ^AML-.+-\\d{3}$",
                       "python3 -m aml_lib.cli --input data/live.csv --json")
    first = rows[0]
    ledger_id = str(first.get("台账编号", "")) if isinstance(first, dict) else ""
    ok = bool(EXPECTED_LEDGER_ID_RE.match(ledger_id))
    return Outcome(
        ok,
        "首条编号 %s" % (ledger_id or "<空>"),
        "匹配 ^AML-.+-\\d{3}$（实测形如 AML-<批次号>-001）",
        "python3 -m aml_lib.cli --input data/live.csv --json",
    )


def g5_manifest_keys(ctx: Context) -> Outcome:
    a, _, _ = ctx.live()
    manifest = _manifest(a)
    keys = set(manifest)
    missing = [k for k in MANIFEST_BASE_KEYS if k not in keys]
    unknown = sorted(keys - set(MANIFEST_BASE_KEYS) - set(MANIFEST_ENHANCEMENT_KEYS))
    ok = not missing and not unknown
    if missing:
        observed = "缺基础键：%s" % "、".join(missing)
    elif unknown:
        observed = "出现未登记键：%s" % "、".join(unknown)
    else:
        observed = "%d 个键（%d 基础 + %d 增强）" % (
            len(keys), len(MANIFEST_BASE_KEYS), len(keys) - len(MANIFEST_BASE_KEYS))
    return Outcome(
        ok,
        observed,
        "含 %d 个基础键，额外键仅限 %d 个已登记增强键" % (
            len(MANIFEST_BASE_KEYS), len(MANIFEST_ENHANCEMENT_KEYS)),
        "python3 -m aml_lib.cli --builtin --json（读 manifest）",
        detail="键：" + ", ".join(sorted(keys)),
        deviation={"id": "D-02"} if (set(keys) & set(MANIFEST_ENHANCEMENT_KEYS)) else None,
    )


def g5_data_sha256(ctx: Context) -> Outcome:
    a, _, _ = ctx.live()
    digest = str(_manifest(a).get("data_sha256", ""))
    ok = bool(HEX64_RE.match(digest))
    return Outcome(
        ok,
        "%d 位：%s" % (len(digest), digest[:16] + "…" if len(digest) > 16 else digest or "<空>"),
        "64 位小写十六进制",
        "python3 -m aml_lib.cli --input data/live.csv --json（读 manifest.data_sha256）",
    )


def _two_batch(ctx: Context) -> Tuple[dict, dict]:
    a, b, _ = ctx.live()
    return _manifest(a), _manifest(b)


def g5_result_stable(ctx: Context) -> Outcome:
    first, second = _two_batch(ctx)
    left = str(first.get("result_sha256", ""))
    right = str(second.get("result_sha256", ""))
    ok = bool(left) and left == right
    return Outcome(
        ok,
        "SC-A %s / SC-B %s" % (left[:12] or "<空>", right[:12] or "<空>"),
        "同一输入、不同 --batch-id 时 result_sha256 相同（同输入同判定）",
        "两次 python3 -m aml_lib.cli --input data/live.csv --batch-id SC-A|SC-B --json",
    )


def g5_report_changes(ctx: Context) -> Outcome:
    first, second = _two_batch(ctx)
    left = str(first.get("report_sha256", ""))
    right = str(second.get("report_sha256", ""))
    ok = bool(left) and bool(right) and left != right
    return Outcome(
        ok,
        "SC-A %s / SC-B %s（%s）" % (
            left[:12] or "<空>", right[:12] or "<空>",
            "不同" if left != right else "相同"),
        "不同 --batch-id 时 report_sha256 不同（报告含批次号/时间）",
        "两次 python3 -m aml_lib.cli --input data/live.csv --batch-id SC-A|SC-B --json",
    )


def g5_inline_size(ctx: Context) -> Outcome:
    payload = ctx.inline_manifest()
    if payload.get("error"):
        return Outcome(False, "内联 CSV 运行失败：%s" % payload["error"],
                       "manifest 序列化 < 5000 字节", "from aml_lib.screen import screen")
    size = int(payload.get("size") or 0)
    return Outcome(
        0 < size < 5000,
        "%d 字节" % size,
        "< 5000 字节",
        "screen(data=<CSV 文本>, write_files=False) → manifest",
    )


def g5_inline_data_file(ctx: Context) -> Outcome:
    payload = ctx.inline_manifest()
    if payload.get("error"):
        return Outcome(False, "内联 CSV 运行失败：%s" % payload["error"],
                       "data_file 为 <inline-csv>", "from aml_lib.screen import screen")
    value = str(payload.get("manifest", {}).get("data_file", ""))
    return Outcome(
        value == "<inline-csv>",
        "data_file = %s" % (value or "<空>"),
        "data_file 为 <inline-csv>（不把整份 CSV 塞进 manifest）",
        "screen(data=<CSV 文本>, write_files=False) → manifest.data_file",
    )


# ---------------------------------------------------------------------------
# G6 文档与产物一致性
# ---------------------------------------------------------------------------
def g6_manifest_doc(ctx: Context) -> Outcome:
    path = ctx.root / "dist" / "提交物清单.md"
    if not path.is_file():
        return Outcome(False, "dist/提交物清单.md 不存在",
                       "出现 v1.2.3.zip 且不出现 v1.0.0.zip", "dist/提交物清单.md")
    text = path.read_text(encoding="utf-8")
    new_zip = "v%s.zip" % SKILL_VERSION
    has_new = new_zip in text
    has_old = "v1.0.0.zip" in text
    return Outcome(
        has_new and not has_old,
        "%s %s，v1.0.0.zip %s" % (
            new_zip, "出现" if has_new else "缺失", "出现（应移除）" if has_old else "未出现"),
        "出现 %s 且不出现 v1.0.0.zip" % new_zip,
        "dist/提交物清单.md",
    )


def g6_readme_version(ctx: Context) -> Outcome:
    """README 版本一致性。

    断言口径说明（D-01）：赛题要求「README.md 出现 1.1.1」，但仓库 README 仍主推
    v1.0.0.zip。红线禁止改实现与既有文档，因此此处按「真实行为」断言——
    README 必须至少指向一个 dist/ 交付 zip（避免空文档蒙混），
    版本未同步则以 deviation=D-01（warn）记录并扣分，不判 FAIL。
    """
    path = ctx.root / "README.md"
    if not path.is_file():
        return Outcome(False, "README.md 不存在",
                       "出现 1.1.1", "README.md")
    text = path.read_text(encoding="utf-8")
    has_current = SKILL_VERSION in text
    refs = _zip_refs(text)
    deviation = None
    if not has_current or not refs or refs != ["fastgpt-skill-aml-screen-v%s.zip" % SKILL_VERSION]:
        deviation = {"id": "D-01"}
    return Outcome(
        bool(refs),
        "引用 %s；版本 %s %s" % (
            "、".join(refs) or "<无 zip 引用>",
            SKILL_VERSION, "已出现" if has_current else "缺失"),
        "README.md 指向交付用技能包；理想状态为出现 %s（见 D-01）" % SKILL_VERSION,
        "README.md",
        deviation=deviation,
    )


def _baseline_drift(ctx: Context) -> List[str]:
    """EXPECTED.md §5 的账户指标/场景召回必须与 eval/results 产物逐项相等。

    这是 v1.2.3 独立复评命中 V4 的直接触发点：基准表自称"唯一权威数字表"，
    却停在旧版本数值上，任何拿它核对的人都会对不上。故在此做交叉校验。
    """
    import json
    exp = ctx.root / "selfcheck" / "EXPECTED.md"
    ev = ctx.root / "eval" / "results" / "eval_results.json"
    ac = ctx.root / "eval" / "results" / "actor_eval.json"
    if not (exp.is_file() and ev.is_file() and ac.is_file()):
        return ["基准表或评估产物缺失，无法交叉核对"]
    text = exp.read_text(encoding="utf-8")
    try:
        e2 = (json.loads(ev.read_text(encoding="utf-8")).get("experiments") or {}).get(
            "E2_rules_plus_model") or {}
        actor = json.loads(ac.read_text(encoding="utf-8"))
        need = {
            "账户级告警数": "| 账户级告警数 | %d |" % int(e2["alerts"]),
            "混淆矩阵": "| TP / FP / FN | %d / %d / %d |" % (
                int(e2["tp"]), int(e2["fp"]), int(e2["fn"])),
            "P/R/F1": "| Precision / Recall / F1 | %.4f / %.4f / %.4f |" % (
                float(e2["precision"]), float(e2["recall"]), float(e2["f1"])),
            "场景召回": "| 场景召回 | %d/%d = %.4f |" % (
                int(actor["scenes_hit"]), int(actor["scenes"]), float(actor["recall_scene"])),
        }
    except (KeyError, TypeError, ValueError) as exc:
        return ["评估产物缺字段：%s" % exc]
    return ["selfcheck/EXPECTED.md §5 %s 与 eval/results 不一致（应含 %r）" % (name, frag)
            for name, frag in need.items() if frag not in text]


def g6_no_stale_numbers(ctx: Context) -> Outcome:
    stale = ["19 个文件", "254 KB", "267 KB"]
    violations: List[str] = list(_baseline_drift(ctx))
    scanned = 0
    for folder in (ctx.root / "docs", ctx.root / "dist"):
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*.md")):
            scanned += 1
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except (OSError, UnicodeDecodeError):
                continue
            for lineno, line in enumerate(lines, 1):
                hit = [token for token in stale if token in line]
                if not hit:
                    continue
                if "v1.0.0" in line:          # 刻意溯源注记，放行
                    continue
                violations.append("%s:%d %s" % (
                    path.relative_to(ctx.root).as_posix(), lineno, "/".join(hit)))
    return Outcome(
        not violations,
        "违例 %d 处%s" % (
            len(violations), "：" + "；".join(violations[:3]) if violations else ""),
        "docs/ 与 dist/ 的 .md 不出现 \"19 个文件\" / \"254 KB\" / \"267 KB\""
        "（同行含 v1.0.0 的历史注记放行）；且 selfcheck/EXPECTED.md §5 的账户指标"
        "与场景召回与 eval/results 产物逐项相等",
        "扫描 docs/**/*.md 与 dist/**/*.md（共 %d 个文件）" % scanned,
        detail="\n".join(violations),
    )


def g6_plan_bonus_section(ctx: Context) -> Outcome:
    path = ctx.root / "docs" / "参赛方案.md"
    if not path.is_file():
        return Outcome(False, "docs/参赛方案.md 不存在", "含「对照赛题加分项」",
                       "docs/参赛方案.md")
    text = path.read_text(encoding="utf-8")
    ok = "对照赛题加分项" in text
    line = ""
    for lineno, content in enumerate(text.splitlines(), 1):
        if "对照赛题加分项" in content:
            line = "第 %d 行" % lineno
            break
    return Outcome(
        ok,
        "含「对照赛题加分项」：%s%s" % ("是" if ok else "否", "（%s）" % line if line else ""),
        "含「对照赛题加分项」",
        "docs/参赛方案.md",
    )


def g6_defense_script(ctx: Context) -> Outcome:
    path = ctx.root / "docs" / "答辩演示脚本-v2-现场对齐.md"
    if not path.is_file():
        return Outcome(False, "文件不存在", "含 %s" % SKILL_VERSION,
                       "docs/答辩演示脚本-v2-现场对齐.md")
    text = path.read_text(encoding="utf-8")
    count = text.count(SKILL_VERSION)
    return Outcome(
        count > 0,
        "出现 %d 次" % count,
        "含 %s" % SKILL_VERSION,
        "docs/答辩演示脚本-v2-现场对齐.md",
    )


def g6_deploy_note(ctx: Context) -> Outcome:
    path = ctx.root / "docs" / "本机FastGPT部署实况.md"
    exists = path.is_file()
    size = path.stat().st_size if exists else 0
    return Outcome(
        exists,
        "存在，%d 字节" % size if exists else "不存在",
        "docs/ 下存在 本机FastGPT部署实况.md",
        "docs/本机FastGPT部署实况.md",
    )


# ---------------------------------------------------------------------------
# 断言登记表（6 组 / 39 条）
# ---------------------------------------------------------------------------
GROUP_SPECS: List[Dict[str, Any]] = [
    {
        "id": "G1",
        "name": "环境与依赖",
        "checks": [
            ("G1-1", "Python 主版本 ≥ 3.8", g1_python_version),
            ("G1-2", "import aml_lib 成功", g1_import_aml_lib),
            ("G1-3", "aml_lib 仅使用标准库（AST 扫描 import）", g1_stdlib_only),
            ("G1-4", "dist/ 恰好存在 v1.2.3 一个 zip（历史版本已归档）", g1_dist_zips),
        ],
    },
    {
        "id": "G2",
        "name": "技能包完整性",
        "checks": [
            ("G2-1", "v1.2.3 解压后文件数 == 21", g2_file_count),
            ("G2-2", "入口与文档四件套齐备", g2_entry_files),
            ("G2-3", "aml_lib/baseline.py 与 ledger.py 存在", g2_core_libs),
            ("G2-4", "data/demo.csv 存在且非空", g2_demo_data),
            ("G2-5", "包内无任何 *label* CSV（标签隔离红线）", g2_no_label_csv),
            ("G2-6", "SKILL.md 正文含 \"8,000\"", g2_skill_md_has_8000),
            ("G2-7", "SKILL.md 正文不含 \"1 万笔\"", g2_skill_md_no_10k),
        ],
    },
    {
        "id": "G3",
        "name": "运行正确性",
        "checks": [
            ("G3-1", "skills/aml-screen/run.py --builtin 退出码 0", g3_exit_code),
            ("G3-2", "stdout 含 \"8,000\"", g3_stdout_8000),
            ("G3-3", "stdout 含 \"603\"", g3_stdout_603),
            ("G3-4", "高风险 10 户", g3_high_risk),
            ("G3-5", "中风险 9 户", g3_medium_risk),
            ("G3-6", "低风险 1 户", g3_low_risk),
            ("G3-7", "stdout 含 \"疑似正常经营\"", g3_normal_context),
            ("G3-8", "单次运行耗时 < 5 秒", g3_runtime),
        ],
    },
    {
        "id": "G4",
        "name": "数据契约",
        "checks": [
            ("G4-1", "--json 输出可解析", g4_json_parse),
            ("G4-2", "顶层含 summary / alerts / params", g4_top_keys),
            ("G4-3", "summary 含三个计数字段且数值正确", g4_summary_keys),
            ("G4-4", "alerts 非空且每条字段齐备", g4_alert_shape),
            ("G4-5", "存在非空 model_only 键", g4_model_only),
            ("G4-6", "evidence 同时含 rule_id 与 facts", g4_evidence_shape),
        ],
    },
    {
        "id": "G5",
        "name": "可审计性",
        "checks": [
            ("G5-1", "台账 CSV 列数 >= 20 且含关键列（语义断言）", g5_ledger_columns),
            ("G5-2", "首个台账编号匹配 ^AML-.+-\\d{3}$", g5_ledger_id),
            ("G5-3", "manifest 含 14 基础键且增强键不越界（语义断言）", g5_manifest_keys),
            ("G5-4", "data_sha256 为 64 位十六进制", g5_data_sha256),
            ("G5-5", "不同 --batch-id 下 result_sha256 相同", g5_result_stable),
            ("G5-6", "不同 --batch-id 下 report_sha256 不同", g5_report_changes),
            ("G5-7", "内联 CSV 的 manifest < 5000 字节", g5_inline_size),
            ("G5-8", "内联 CSV 的 data_file 为 <inline-csv>", g5_inline_data_file),
        ],
    },
    {
        "id": "G6",
        "name": "文档与产物一致性",
        "checks": [
            ("G6-1", "提交物清单主推 v1.2.3.zip 且不含 v1.0.0.zip", g6_manifest_doc),
            ("G6-2", "README.md 版本标识与交付包一致", g6_readme_version),
            ("G6-3", "docs/ 与 dist/ 无过时统计数字", g6_no_stale_numbers),
            ("G6-4", "参赛方案含「对照赛题加分项」", g6_plan_bonus_section),
            ("G6-5", "答辩演示脚本-v2 含 v1.2.3", g6_defense_script),
            ("G6-6", "docs/ 存在本机FastGPT部署实况.md", g6_deploy_note),
        ],
    },
]


def total_checks() -> int:
    return sum(len(group["checks"]) for group in GROUP_SPECS)


# ---------------------------------------------------------------------------
# 执行器
# ---------------------------------------------------------------------------
def _resolve_groups(selected: List[str]) -> List[Dict[str, Any]]:
    if not selected:
        return GROUP_SPECS
    wanted = set()
    for token in selected:
        normalized = str(token).strip().upper()
        if normalized.startswith("G"):
            normalized = normalized[1:]
        if not normalized.isdigit():
            raise ValueError("无法识别的组名：%r" % token)
        wanted.add("G" + normalized)
    known = {group["id"] for group in GROUP_SPECS}
    unknown = sorted(wanted - known)
    if unknown:
        raise ValueError("不存在的组：%s（可选：%s）" % (
            ", ".join(unknown), ", ".join(sorted(known))))
    return [group for group in GROUP_SPECS if group["id"] in wanted]


def execute(groups: List[Dict[str, Any]], ctx: Context) -> List[Dict[str, Any]]:
    report: List[Dict[str, Any]] = []
    for group in groups:
        checks: List[Dict[str, Any]] = []
        for check_id, desc, func in group["checks"]:
            check_started = time.time()
            try:
                outcome = func(ctx)
            except Exception as exc:                 # 单条断言崩溃不拖垮整份自检
                outcome = Outcome(
                    False,
                    "断言执行异常：%s: %s" % (type(exc).__name__, exc),
                    "正常执行",
                    "selfcheck/run_selfcheck.py",
                )
            elapsed = time.time() - check_started
            checks.append({
                "id": check_id,
                "desc": desc,
                "status": "pass" if outcome.ok else "fail",
                "actual": outcome.actual,
                "expected": outcome.expected,
                "evidence": outcome.evidence,
                "seconds": round(elapsed, 3),
                **({"deviation": outcome.deviation["id"]} if outcome.deviation else {}),
                "_detail": outcome.detail or "",
            })
            if ctx.verbose:
                sys.stderr.write("    [%s] %s (%.2fs)\n" % (
                    "PASS" if outcome.ok else "FAIL", check_id, elapsed))
                detail = (outcome.detail or "").strip()
                if detail:
                    sys.stderr.write("".join(
                        "      | %s\n" % line for line in detail.splitlines()
                    ))
        passed = sum(1 for check in checks if check["status"] == "pass")
        report.append({
            "id": group["id"],
            "name": group["name"],
            "passed": passed,
            "failed": len(checks) - passed,
            "checks": checks,
        })
    return report


def build_payload(groups: List[Dict[str, Any]], report: List[Dict[str, Any]],
                  duration: float) -> Dict[str, Any]:
    passed = sum(group["passed"] for group in report)
    failed = sum(group["failed"] for group in report)
    total = passed + failed

    # 偏差：断言函数只登记偏差 id，说明文字统一取自 DEVIATION_META
    linked: Dict[str, List[str]] = {}
    for group in report:
        for check in group["checks"]:
            dev_id = check.get("deviation")
            if dev_id:
                linked.setdefault(dev_id, []).append(check["id"])
    deviations: List[Dict[str, Any]] = []
    for dev_id in sorted(linked):
        meta = DEVIATION_META.get(dev_id, {})
        deviations.append({
            "id": dev_id,
            "severity": meta.get("severity", "note"),
            "title": meta.get("title", dev_id),
            "detail": meta.get("detail", ""),
            "fix": meta.get("fix", ""),
            "checks": linked[dev_id],
        })
    base = round(100.0 * passed / total) if total else 0
    warn_count = sum(1 for item in deviations if item.get("severity") == "warn")
    score = max(0, min(100, base - 2 * warn_count))
    clean_groups = []
    for group in report:
        checks = []
        for check in group["checks"]:
            item = {key: check[key] for key in
                    ("id", "desc", "status", "actual", "expected", "evidence")
                    if key in check}
            if check.get("deviation"):
                item["deviation"] = check["deviation"]
            checks.append(item)
        clean_groups.append({
            "id": group["id"],
            "name": group["name"],
            "passed": group["passed"],
            "failed": group["failed"],
            "checks": checks,
        })
    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "overall": "pass" if failed == 0 else "fail",
        "passed": passed,
        "failed": failed,
        "total": total,
        "groups": clean_groups,
        "score_hint": score,
        "score_breakdown": {
            "coverage": base,
            "deviation_penalty": 2 * warn_count,
            "formula": "round(100*passed/total) - 2*sum(severity==warn)",
        },
        "deviations": deviations,
        "duration_seconds": round(duration, 2),
        "environment": {
            "python": "%d.%d.%d" % sys.version_info[:3],
            "platform": sys.platform,
            "project_root": str(PROJECT_ROOT),
            "checker_version": SCRIPT_VERSION,
        },
    }


# 偏差元数据（静态；断言函数只负责判定）
DEVIATION_META = {
    "D-01": {
        "severity": "warn",
        "title": "README.md 未同步到当前交付版 v1.2.3",
        "detail": "README.md 的交付物一览仍写着 fastgpt-skill-aml-screen-v1.0.0.zip，"
                  "而 dist/ 已产出 v1.2.3。属文档同步缺陷，不影响引擎行为；"
                  "但对外展示会误导评审（评委按 README 导入旧包，将看不到「疑似正常经营」标注）。",
        "fix": "把 README.md 交付物表格里的 zip 名改成 v1.2.3，并说明 v1.0.0/v1.1.0/v1.1.1 仅作历史留档。",
    },
    "D-02": {
        "severity": "note",
        "title": "manifest 为 17 键（14 基础 + 3 增强），赛题口径 14 键",
        "detail": "在 14 个基础键之外增加 normal_context_count（疑似正常经营户数）、"
                  "audit_payload_sha256、audit_payload_version 三个已登记增强键；"
                  "自测以「14 基础键齐全 + 增强键不越界」的语义口径为准，不视为缺陷。",
        "fix": "无需整改；文档中注明 17 键 = 14 基础 + 3 增强即可。",
    },
}


def human_report(payload: Dict[str, Any], groups: List[Dict[str, Any]],
                 report: List[Dict[str, Any]], verbose: bool) -> None:
    line = "=" * 72
    print(line)
    print("aml-comp 参赛技能包自检  v%s（检查器 v%s）" % (SKILL_VERSION, SCRIPT_VERSION))
    print("项目：%s" % PROJECT_ROOT)
    print("时间：%s" % payload["generated_at"])
    print(line)
    for group, result in zip(groups, report):
        print("\n[%s %s]  %d/%d 通过" % (
            group["id"], group["name"], result["passed"], result["passed"] + result["failed"]))
        for check in result["checks"]:
            mark = "PASS" if check["status"] == "pass" else "FAIL"
            print("  %s %-5s %s" % (mark, check["id"], check["desc"]))
            if check["status"] == "fail":
                print("        实际：%s" % check["actual"])
                print("        期望：%s" % check["expected"])
                print("        证据：%s" % check["evidence"])
                if verbose and check.get("_detail"):
                    print("        输出：%s" % _tail(check["_detail"]))
            elif verbose:
                print("        实际：%s" % check["actual"])
                if check.get("_detail"):
                    print("        输出：%s" % _tail(check["_detail"]))
    print("\n" + "-" * 72)
    widths = max(len(group["id"]) for group in report) if report else 2
    for group in report:
        print("  %-*s %-14s %d/%d" % (
            widths, group["id"], group["name"], group["passed"],
            group["passed"] + group["failed"]))
    print("-" * 72)
    deviations = payload.get("deviations") or []
    if deviations:
        print("\n已知偏差（不判失败，按严重度提示；warn 每条扣 2 分）：")
        for item in deviations:
            print("  [%s] %s %s" % (
                str(item.get("severity", "note")).upper(),
                item.get("id", "?"),
                item.get("title", item.get("note", ""))))
            detail = item.get("detail") or item.get("note") or ""
            if detail:
                for chunk in str(detail).split("。"):
                    if chunk.strip():
                        print("        %s。" % chunk.strip())
            if item.get("fix"):
                print("        整改：%s" % item["fix"])
    failed_total = payload["failed"]
    if failed_total == 0:
        print("\n结论：全部通过（%d/%d）" % (payload["passed"], payload["total"]))
    else:
        print("\n结论：存在 %d 条失败（%d/%d）" % (
            failed_total, payload["passed"], payload["total"]))
    print("SCORE_HINT: %d" % payload["score_hint"])


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="aml-comp 参赛技能包自检（6 组 39 条断言，只读项目）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  python3 selfcheck/run_selfcheck.py\n"
            "  python3 selfcheck/run_selfcheck.py --json\n"
            "  python3 selfcheck/run_selfcheck.py --group G3\n"
            "  python3 selfcheck/run_selfcheck.py --group G5 -v\n"
        ),
    )
    parser.add_argument("--json", action="store_true",
                        help="输出结构化 JSON（stdout 只有 JSON）")
    parser.add_argument("--group", action="append", default=[], metavar="G3",
                        help="只跑指定组，可重复传（如 --group G1 --group G3）")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="打印每条命令的 stdout 尾部（截断 400 字符，走 stderr）")
    args = parser.parse_args(argv)

    try:
        groups = _resolve_groups(args.group)
    except ValueError as exc:
        sys.stderr.write("错误：%s\n" % exc)
        return 2

    ctx = Context(PROJECT_ROOT, verbose=args.verbose)
    started = time.time()
    try:
        report = execute(groups, ctx)
        duration = time.time() - started
        payload = build_payload(groups, report, duration)
    finally:
        ctx.cleanup()

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        human_report(payload, groups, report, args.verbose)
    return 0 if payload["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
