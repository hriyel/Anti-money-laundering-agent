#!/usr/bin/env python3
"""WP-10 收尾：副本比对忽略 OS 元数据（.DS_Store）的行为级探针。

红→绿证据：修复前 snapshot() 把 .DS_Store 计入比对——真实探针输出
「[FAIL] skill_copy_sync 仅主库有：['.DS_Store']」（2026-11-29 12:28 自测探针），
即改前红；修复后 source_snapshot() 仅 .DS_Store 差异不判漂移（正向用例），
真实源码漂移仍必须判出（负向探针）。只加新用例，不动 WP-7 指纹断言。
"""
from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SELFTEST = ROOT / "scripts" / "selftest.py"


def _load_selftest():
    spec = importlib.util.spec_from_file_location("selftest_under_test_parity", SELFTEST)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


st = _load_selftest()


class SourceParityIgnoreTest(unittest.TestCase):
    def _mk(self, root: Path, files):
        for rel, content in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")

    def test_ds_store_only_difference_is_not_drift(self):
        """正向：仅 .DS_Store（OS 元数据）不同 → 比对结果必须一致（改前红）。"""
        with tempfile.TemporaryDirectory() as td:
            src, dst = Path(td) / "src", Path(td) / "dst"
            self._mk(src, {"a.py": "x = 1\n", ".DS_Store": "junk"})
            self._mk(dst, {"a.py": "x = 1\n"})
            self.assertEqual(st.source_snapshot(src), st.source_snapshot(dst))

    def test_real_source_drift_is_detected(self):
        """负向探针：真实源码漂移必须判出——内容不同、文件集不同都要红。"""
        with tempfile.TemporaryDirectory() as td:
            src, dst = Path(td) / "src", Path(td) / "dst"
            self._mk(src, {"a.py": "x = 1\n"})
            self._mk(dst, {"a.py": "x = 2\n"})
            self.assertNotEqual(st.source_snapshot(src), st.source_snapshot(dst))
            self._mk(dst, {"b.py": "x = 1\n"})
            self.assertNotEqual(st.source_snapshot(src), st.source_snapshot(dst))

    def test_pycache_still_ignored(self):
        """回归：__pycache__ 忽略语义保持不变。"""
        with tempfile.TemporaryDirectory() as td:
            src, dst = Path(td) / "src", Path(td) / "dst"
            self._mk(src, {"a.py": "x = 1\n", "__pycache__/a.cpython-312.pyc": "m"})
            self._mk(dst, {"a.py": "x = 1\n"})
            self.assertEqual(st.source_snapshot(src), st.source_snapshot(dst))


if __name__ == "__main__":
    unittest.main()
