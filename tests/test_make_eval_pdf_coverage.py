"""scripts/make_eval_pdf.py 行为测试（M4 补真实测试）。

原则：
- 只断言真实行为（解析产物、PDF 文本层、返回码），不 mock 排版内部；
  随机性相关教训同 test_gen_live_case_coverage.py：禁止 patch random.Random.random
  （rng.gauss 内部 `random.py:583 _log(1.0 - random())`，mock 成常量会炸 math domain error）。
- SRC/DST 是模块常量，用 mock.patch.object 指到 tempfile，
  绝不直跑脚本入口（那会把 PDF 写进仓库 docs/，违硬约束）。
- 产物一律写 tempfile，秒级、不联网。
"""
import importlib.util
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "make_eval_pdf.py"


def _load():
    """用 importlib 把脚本当模块导入（顶层只建字体对象，无写文件副作用）。"""
    name = "scripts_make_eval_pdf"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SCRIPT)
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


m = _load()


class TestTextUtils(unittest.TestCase):
    """width_of / inline_runs / plain 纯函数。"""

    def test_width_of_positive_and_mono_wider(self):
        w = m.width_of("abc", 10)
        self.assertGreater(w, 0)
        self.assertGreater(m.width_of("abc", 10, mono=True), w)  # 等宽字体更宽

    def test_width_of_scales_with_size(self):
        self.assertGreater(m.width_of("abc", 20), m.width_of("abc", 10))

    def test_width_of_empty_text_zero(self):
        self.assertEqual(m.width_of("", 10), 0.0)  # 空串守卫 :42

    def test_inline_runs_marks_bold_and_code(self):
        # 探针实测：**粗** → (text, True, False)；`码` → (text, False, True)
        runs = m.inline_runs("**粗** `码` 普通")
        self.assertEqual(runs[0], ("粗", True, False))
        self.assertIn(("码", False, True), runs)
        self.assertEqual(runs[-1], (" 普通", False, False))

    def test_inline_runs_plain_text(self):
        self.assertEqual(m.inline_runs("无标记"), [("无标记", False, False)])

    def test_plain_strips_markers(self):
        self.assertEqual(m.plain("**粗** `码`"), "粗 码")


class TestParse(unittest.TestCase):
    """parse()：Markdown → (title, blocks)，逐类断言。"""

    def test_title_from_h1_without_block(self):
        title, blocks = m.parse("# 我的标题\n\n正文")
        self.assertEqual(title, "我的标题")
        self.assertEqual(blocks, [("p", "正文")])

    def test_default_title(self):
        title, blocks = m.parse("只有正文")
        self.assertEqual(title, "aml-comp 说明")

    def test_headings(self):
        _, blocks = m.parse("## 二级\n\n### 三级")
        self.assertEqual(blocks, [("h2", "二级"), ("h3", "三级")])

    def test_bullets_and_ordered(self):
        _, blocks = m.parse("- 项一\n* 项二\n\n1. 甲\n2. 乙")
        self.assertEqual(blocks[0], ("bullet", "项一"))
        self.assertEqual(blocks[1], ("bullet", "项二"))
        self.assertEqual(blocks[2], ("ordered", ("1", "甲")))
        self.assertEqual(blocks[3], ("ordered", ("2", "乙")))

    def test_table_drops_separator_row(self):
        _, blocks = m.parse("| A | B |\n| --- | --- |\n| 1 | 2 |")
        self.assertEqual(blocks, [("table", [["A", "B"], ["1", "2"]])])

    def test_code_fence(self):
        _, blocks = m.parse("```\nx = 1\ny = 2\n```")
        self.assertEqual(blocks, [("code", ["x = 1", "y = 2"])])

    def test_paragraph_join_and_flush(self):
        _, blocks = m.parse("第一行\n第二行\n\n段后")
        self.assertEqual(blocks, [("p", "第一行第二行"), ("p", "段后")])


class TestDocLayout(unittest.TestCase):
    """Doc 排版：折行、表格跨页重画表头、字体注册幂等、单元格折行。"""

    def test_wrap_cell_edge_cases(self):
        self.assertEqual(m.Doc._wrap_cell("", 100, 9), [""])  # 空 → 空串一项
        # 折行断点依赖 width_of 的字体度量，而字体回退链随平台变
        # （macOS 命中 Arial Unicode，Linux 走 china-s/Noto）——
        # mock 掉度量（1 字符 = 1 单位宽）钉住折行逻辑本身，跨平台确定。
        with mock.patch.object(m, "width_of", side_effect=lambda t, size, **kw: len(t)):
            self.assertEqual(m.Doc._wrap_cell("a b c", 2, 9), ["a ", "b ", "c"])
            self.assertEqual(m.Doc._wrap_cell("abcd", 2, 9), ["ab", "cd"])
            self.assertEqual(m.Doc._wrap_cell("Q-01", 2, 9), ["Q-01"])
            self.assertEqual(m.Doc._wrap_cell("v1.4.0", 3, 9), ["v1.4.0"])
        # 真实字体路径只断言不变量：折行不丢字符（与具体字体度量无关）
        for txt in ("hello world", "中文 混排 text"):
            self.assertEqual("".join(m.Doc._wrap_cell(txt, 12, 9)), txt)

    def test_register_font_idempotent(self):
        d = m.Doc()
        d._register_font()
        d._register_font()  # 二次调用不抛异常即幂等

    def test_put_empty_and_table_empty_noop(self):
        # 空串/空表守卫（_put :88、table :158）：直接跳过，不画任何内容
        d = m.Doc()
        d.page = d.d.new_page(width=m.PAGE_W, height=m.PAGE_H)
        d.y = m.MARGIN_T
        d._put(m.MARGIN_L, 100, "", 10)
        d.table([])
        self.assertEqual(d.d[-1].get_text(), "")

    def test_paragraph_wraps_long_cjk(self):
        d = m.Doc()
        d.page = d.d.new_page(width=m.PAGE_W, height=m.PAGE_H)
        d.y = m.MARGIN_T
        text = "长文本" * 200  # 无空格超长 → 逐字折行
        d.paragraph(text)
        shown = "".join(d.d[-1].get_text().split())
        self.assertIn(text[:50], shown)

    def test_paragraph_bullet(self):
        d = m.Doc()
        d.page = d.d.new_page(width=m.PAGE_W, height=m.PAGE_H)
        d.y = m.MARGIN_T
        d.paragraph("要点", size=10.0, leading=15.6, indent=16, bullet="•")
        self.assertIn("要点", d.d[-1].get_text())

    def test_heading_levels(self):
        d = m.Doc()
        d.page = d.d.new_page(width=m.PAGE_W, height=m.PAGE_H)
        d.y = m.MARGIN_T
        d.heading("二级标题", 2)  # h2 带横线
        d.heading("三级标题", 3)
        t = d.d[-1].get_text()
        self.assertIn("二级标题", t)
        self.assertIn("三级标题", t)

    def test_table_reprints_header_after_page_break(self):
        # 长表跨页后重画表头（:194-202）：每张内容页都应能读到表头单元格
        d = m.Doc()
        d.page = d.d.new_page(width=m.PAGE_W, height=m.PAGE_H)
        d.y = m.MARGIN_T
        rows = [["表头甲", "表头乙"]] + [[f"r{i}", f"v{i}"] for i in range(60)]
        d.table(rows)
        self.assertGreater(d.d.page_count, 2)  # 封面 + 至少 2 内容页
        content_pages = [p.get_text() for p in list(d.d)[1:]]
        for t in content_pages:
            self.assertIn("表头甲", t)

    def test_code_renders_mono(self):
        d = m.Doc()
        d.page = d.d.new_page(width=m.PAGE_W, height=m.PAGE_H)
        d.y = m.MARGIN_T
        d.code(["x = 1", "y = 2"])
        t = d.d[-1].get_text()
        self.assertIn("x = 1", t)
        self.assertIn("y = 2", t)


class TestCoverFootersSave(unittest.TestCase):
    """cover 硬编码文案、footers 跳首页、save 产物。"""

    def test_cover_hardcoded_meta(self):
        d = m.Doc()
        d.cover("测试标题")
        t = d.d[0].get_text()
        self.assertIn("测试标题", t)
        self.assertIn("问题清单 · 自测方案 · 评价细则", t)   # 副标题 :263
        self.assertIn("反洗钱甄别引擎 aml-comp（v1.4.0）", t)  # :270-275
        self.assertIn("按《修改意见与分发指南》实施 T1–T7", t)
        self.assertIn("评价 agent、人工复核者", t)
        self.assertIn("python3 scripts/selftest.py", t)
        self.assertIn("附录 A 为复现命令，附录 B 为文件索引", t)  # :282-284

    def test_footers_skip_cover(self):
        d = m.Doc()
        d.cover("封面")
        d.page = d.d.new_page(width=m.PAGE_W, height=m.PAGE_H)
        d.y = m.MARGIN_T
        d.paragraph("内容")
        d.footers()
        self.assertNotIn("aml-comp · 问题清单与自测方案", d.d[0].get_text())  # 跳首页 :289-290
        t2 = d.d[1].get_text()
        self.assertIn("aml-comp · 问题清单与自测方案", t2)   # :294
        self.assertIn("第 2 / 2 页", t2)                      # :296

    def test_save_writes_readable_pdf(self):
        d = m.Doc()
        d.cover("封面")
        d.page = d.d.new_page(width=m.PAGE_W, height=m.PAGE_H)
        d.y = m.MARGIN_T
        d.paragraph("正文内容")
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "o.pdf"
            d.save(out)  # 内部画 footers + subset_fonts + 压缩
            self.assertTrue(out.exists())
            self.assertGreater(out.stat().st_size, 1000)
            import pymupdf
            pages = pymupdf.open(str(out))
            try:
                self.assertEqual(len(pages), 2)
                self.assertIn("第 2 / 2 页", pages[1].get_text())
            finally:
                pages.close()


class TestMain(unittest.TestCase):
    """main()：缺源 return 2；正常渲染 return 0 + 产物。"""

    MD = "# 评价方案\n\n## 背景\n\n段落 **粗** `码`。\n\n- 要点\n\n1. 步骤\n\n| A | B |\n| --- | --- |\n| 1 | 2 |\n\n```\ncode line\n```\n\n### 小节\n\n收尾段。\n"

    def test_missing_source_returns_2(self):
        with tempfile.TemporaryDirectory() as td:
            fake_src = Path(td) / "nope.md"
            buf, err = io.StringIO(), io.StringIO()
            with mock.patch.object(m, "SRC", fake_src), \
                 mock.patch.object(m, "DST", Path(td) / "o.pdf"), \
                 mock.patch.object(sys, "argv", ["make_eval_pdf.py", str(fake_src), str(Path(td) / "o.pdf")]), \
                 redirect_stdout(buf), redirect_stderr(err):
                rc = m.main()
            self.assertEqual(rc, 2)
            self.assertIn("缺少源文件", err.getvalue())

    def test_renders_pdf_from_markdown(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "doc.md"
            src.write_text(self.MD, encoding="utf-8")
            dst = Path(td) / "doc.pdf"
            buf = io.StringIO()
            with mock.patch.object(m, "SRC", src), \
                 mock.patch.object(m, "DST", dst), \
                 mock.patch.object(sys, "argv", ["make_eval_pdf.py", str(src), str(dst)]), \
                 redirect_stdout(buf):
                rc = m.main()
            self.assertEqual(rc, 0)
            self.assertTrue(dst.exists())
            self.assertIn("已生成", buf.getvalue())
            import pymupdf
            pages = pymupdf.open(str(dst))
            try:
                text = "".join(p.get_text() for p in pages)
                for frag in ("评价方案", "背景", "小节", "要点", "步骤", "code line", "收尾段"):
                    self.assertIn(frag, text)
                self.assertIn("第 2 / 2 页", pages[1].get_text())
            finally:
                pages.close()

    # 脚本入口 418-419（sys.exit(main())）不测：
    # 直跑会把 PDF 写进仓库 docs/（硬约束禁止），行为已由 main() 直调 + 产物断言覆盖。


if __name__ == "__main__":
    unittest.main()
