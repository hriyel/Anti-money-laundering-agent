#!/usr/bin/env python3
"""把 docs/评价方案与自测说明.md 渲染为 PDF（无需 LaTeX / 浏览器）。

只支持这份文档用到的 Markdown 子集：一级标题（作封面）、二级/三级标题、
段落、无序/有序列表、管道表格、围栏代码块、行内 **加粗** 与 `代码`。

依赖 PyMuPDF 内置简体中文字体（china-s），因此不引入外部字体与第三方排版库。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import List, Tuple

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "docs" / "评价方案与自测说明.md"
DST = ROOT / "docs" / "评价方案与自测说明.pdf"

PAGE_W, PAGE_H = pymupdf.paper_size("a4")
MARGIN_L, MARGIN_R, MARGIN_T, MARGIN_B = 62.0, 62.0, 64.0, 58.0
BODY_W = PAGE_W - MARGIN_L - MARGIN_R

INK = (0.10, 0.10, 0.11)
INK_SOFT = (0.33, 0.35, 0.38)
ACCENT = (0.08, 0.22, 0.36)
RULE = (0.78, 0.82, 0.86)
TABLE_HEAD_BG = (0.91, 0.94, 0.97)
CODE_BG = (0.96, 0.97, 0.98)


# 用单文件且覆盖 CJK + 拉丁的字体，避免内置 china-s 把 ASCII 也按全角渲染；
# 候选都不存在时（如 Linux）回退 MuPDF 内置 china-s：ASCII 会按全角渲染，但模块可导入、CJK 内容可用
_FONT_CANDIDATES = (
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
)
FONT_FILE = next((p for p in _FONT_CANDIDATES if Path(p).is_file()), None)
FONT_NAME = "CJK" if FONT_FILE else "china-s"
CJK = pymupdf.Font(fontfile=FONT_FILE) if FONT_FILE else pymupdf.Font("china-s")


def width_of(text: str, size: float, bold: bool = False, mono: bool = False) -> float:
    if not text:
        return 0.0
    if mono and text.isascii():
        return pymupdf.get_text_length(text, fontname="cour", fontsize=size)
    return CJK.text_length(text, fontsize=size)


def inline_runs(text: str) -> List[Tuple[str, bool, bool]]:
    """拆出行内样式：返回 (文本, 是否加粗, 是否等宽)。"""
    runs: List[Tuple[str, bool, bool]] = []
    for part in re.split(r"(\*\*.+?\*\*|`.+?`)", text):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            runs.append((part[2:-2], True, False))
        elif part.startswith("`") and part.endswith("`") and len(part) > 2:
            runs.append((part[1:-1], False, True))
        else:
            runs.append((part, False, False))
    return runs


def plain(text: str) -> str:
    return re.sub(r"\*\*(.+?)\*\*|`(.+?)`", lambda m: m.group(1) or m.group(2), text)


class Doc:
    def __init__(self) -> None:
        self.d = pymupdf.open()
        self.page = self.d.new_page(width=PAGE_W, height=PAGE_H)
        self.y = MARGIN_T

    # ---------------------------------------------------------------- 基础绘制
    def _need(self, h: float) -> None:
        if self.y + h > PAGE_H - MARGIN_B:
            self.page = self.d.new_page(width=PAGE_W, height=PAGE_H)
            self.y = MARGIN_T

    def _register_font(self) -> None:
        if getattr(self.page, "_aml_font", False):
            return
        self.page.insert_font(fontname=FONT_NAME, fontfile=FONT_FILE)
        setattr(self.page, "_aml_font", True)

    def _put(self, x: float, y: float, text: str, size: float, color=INK,
             bold: bool = False, mono: bool = False) -> None:
        if not text:
            return
        # Courier 无中文字形：含非 ASCII 的代码片段必须降级用 CJK 字体，否则整段渲染成 “·”
        if mono and text.isascii():
            self.page.insert_text((x, y), text, fontsize=size, color=color, fontname="cour")
            return
        self._register_font()
        # Arial Unicode 无粗体字重；描边或重绘都会让 CJK 笔画糊成团，改用深色区分强调
        fill = (0.06, 0.18, 0.31) if (bold and color == INK) else color
        self.page.insert_text((x, y), text, fontsize=size, color=fill, fontname=FONT_NAME)

    def draw_runs(self, x: float, y: float, runs: List[Tuple[str, bool, bool]], size: float,
                  color=INK) -> float:
        for text, bold, mono in runs:
            fs = size - 1.1 if mono else size
            self._put(x, y, text, fs, color, bold=bold, mono=mono)
            x += width_of(text, fs, bold=bold, mono=mono)
        return x

    # ---------------------------------------------------------------- 段落
    def paragraph(self, text: str, size: float = 10.2, leading: float = 16.2,
                  indent: float = 0.0, bullet: str = "") -> None:
        runs = inline_runs(text)
        # 预留安全边距：get_text_length 对 CJK 字宽的估算略小于实际渲染宽度
        avail = BODY_W - indent - 16
        lines: List[List[Tuple[str, bool, bool]]] = [[]]
        cur_w = 0.0
        for run_text, bold, mono in runs:
            fs = size - 1.1 if mono else size
            for ch in run_text:
                w = width_of(ch, fs, bold=bold, mono=mono) * 1.02
                if cur_w + w > avail and lines[-1]:
                    # 不在字母/数字串中间断行，否则「40」会被拆成「4」/「0」
                    moved: List[Tuple[str, bool, bool]] = []
                    if ch.isalnum() and lines[-1][-1][0].isalnum():
                        while (lines[-1] and lines[-1][-1][0].isalnum()
                               and len(moved) < 8):
                            moved.append(lines[-1].pop())
                    if moved and lines[-1]:
                        lines.append(moved[::-1])
                    else:
                        if moved:
                            lines[-1].extend(moved[::-1])
                        lines.append([])
                    cur_w = 0.0
                    for c2, b2, m2 in lines[-1]:
                        cur_w += width_of(c2, size - 1.1 if m2 else size,
                                          bold=b2, mono=m2) * 1.02
                lines[-1].append((ch, bold, mono))
                cur_w += w
        for i, line in enumerate(lines):
            self._need(leading)
            x = MARGIN_L + indent
            if i == 0 and bullet:
                self._put(x, self.y + size, bullet, size, ACCENT)
                x += width_of(bullet + " ", size) + 2
            # 合并同一样式的连续字符，减少 insert_text 调用
            merged: List[Tuple[str, bool, bool]] = []
            for ch, bold, mono in line:
                if merged and merged[-1][1] == bold and merged[-1][2] == mono:
                    merged[-1] = (merged[-1][0] + ch, bold, mono)
                else:
                    merged.append((ch, bold, mono))
            self.draw_runs(x, self.y + size, merged, size)
            self.y += leading
        self.y += 4.0

    def heading(self, text: str, level: int) -> None:
        if level == 2:
            self._need(46)
            self.y += 8
            self.page.draw_line((MARGIN_L, self.y - 6), (PAGE_W - MARGIN_R, self.y - 6),
                                color=RULE, width=0.7)
            self.y += 8
            self._put(MARGIN_L, self.y + 4, plain(text), 14.5, ACCENT, bold=True)
            self.y += 26
        else:
            self._need(34)
            self.y += 6
            self._put(MARGIN_L, self.y + 3, plain(text), 11.6, ACCENT, bold=True)
            self.y += 21
        self._need(24)

    # ---------------------------------------------------------------- 表格
    def table(self, rows: List[List[str]]) -> None:
        if not rows:
            return
        size = 8.7
        pad_x, pad_y = 5.0, 4.2
        ncol = max(len(r) for r in rows)
        rows = [r + [""] * (ncol - len(r)) for r in rows]
        natural = []
        for c in range(ncol):
            natural.append(max(width_of(plain(r[c]), size) for r in rows) + pad_x * 2)
        # 每列保底宽度，避免窄列被长路径挤成竖排；再按比例摊满正文宽度
        min_w = 54.0
        weights = [max(w, min_w) for w in natural]
        total = sum(weights)
        widths = [w * BODY_W / total for w in weights]

        head = rows[0]
        body = rows[1:]
        self._need(30)
        y = self.y
        # 表头
        self.page.draw_rect(pymupdf.Rect(MARGIN_L, y, MARGIN_L + sum(widths), y + 21),
                            color=None, fill=TABLE_HEAD_BG)
        x = MARGIN_L
        for c, cell in enumerate(head):
            self._put(x + pad_x, y + 13.5, plain(cell), size, ACCENT, bold=True)
            x += widths[c]
        y += 21
        # 数据行
        for row in body:
            wrapped: List[List[str]] = []
            line_counts = []
            for c, cell in enumerate(row):
                lines = self._wrap_cell(plain(cell), widths[c] - pad_x * 2, size)
                wrapped.append(lines)
                line_counts.append(len(lines))
            h = max(line_counts) * (size + 2.6) + pad_y * 2
            self._need(h)
            if y + h > PAGE_H - MARGIN_B:  # 换页后重画
                y = self.y
                self.page.draw_rect(pymupdf.Rect(MARGIN_L, y, MARGIN_L + sum(widths), y + 21),
                                    color=None, fill=TABLE_HEAD_BG)
                x = MARGIN_L
                for c, cell in enumerate(head):
                    self._put(x + pad_x, y + 13.5, plain(cell), size, ACCENT, bold=True)
                    x += widths[c]
                y += 21
            x = MARGIN_L
            for c, lines in enumerate(wrapped):
                ty = y + pad_y + size
                for ln in lines:
                    self._put(x + pad_x, ty, ln, size)
                    ty += size + 2.6
                x += widths[c]
            self.page.draw_line((MARGIN_L, y + h), (MARGIN_L + sum(widths), y + h),
                                color=RULE, width=0.5)
            y += h
            self.y = y
        self.y += 8

    @staticmethod
    def _wrap_cell(text: str, width: float, size: float) -> List[str]:
        if not text:
            return [""]
        # 表格按中文逐字折行，但 ASCII 单词、数字、编号和版本号必须作为整体，
        # 否则窄列会把 Q-01 拆成 Q-0 / 1。斜杠仍允许作为长路径的折行点。
        tokens = re.findall(r"[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*|\s+|.", text)
        lines, cur = [], ""
        for token in tokens:
            if width_of(cur + token, size) > width and cur:
                lines.append(cur)
                cur = ""
            if width_of(token, size) > width and token.isascii() and token.isalpha():
                # 极端窄列中的超长普通英文词仍须折行，避免越出单元格；
                # 含数字、连字符或小数点的业务编号则宁可保留完整 token。
                for ch in token:
                    if width_of(cur + ch, size) > width and cur:
                        lines.append(cur)
                        cur = ch
                    else:
                        cur += ch
            else:
                cur += token
        if cur:
            lines.append(cur)
        return lines

    # ---------------------------------------------------------------- 代码块
    def code(self, lines: List[str]) -> None:
        size = 8.4
        lead = 12.2
        h = len(lines) * lead + 12
        self._need(h)
        y = self.y
        self.page.draw_rect(pymupdf.Rect(MARGIN_L, y, PAGE_W - MARGIN_R, y + h),
                            color=None, fill=CODE_BG)
        self.page.draw_rect(pymupdf.Rect(MARGIN_L, y, MARGIN_L + 2, y + h),
                            color=None, fill=(0.55, 0.66, 0.76))
        ty = y + 12
        for ln in lines:
            self._put(MARGIN_L + 10, ty, ln, size, mono=True)
            ty += lead
        self.y = y + h + 8

    # ---------------------------------------------------------------- 封面与页脚
    def cover(self, title: str) -> None:
        size = 20.0
        title_lines, cur = [], ""
        for ch in title:
            if width_of(cur + ch, size, bold=True) > BODY_W - 6 and cur:
                title_lines.append(cur)
                cur = ch
            else:
                cur += ch
        if cur:
            title_lines.append(cur)
        self.page.draw_rect(pymupdf.Rect(MARGIN_L, 138, MARGIN_L + 54, 142),
                            color=None, fill=ACCENT)
        self.y = 200
        sub = "问题清单 · 自测方案 · 评价细则"
        for ln in title_lines:
            self._put(MARGIN_L, self.y, ln, size, ACCENT, bold=True)
            self.y += 30
        self.y += 12
        self._put(MARGIN_L, self.y, sub, 12.5, INK_SOFT)
        self.y += 60
        meta = [
            ("交付物", "反洗钱甄别引擎 aml-comp（v1.4.0）"),
            ("本轮工作", "按《修改意见与分发指南》实施 T1–T7"),
            ("读者", "评价 agent、人工复核者"),
            ("自测入口", "python3 scripts/selftest.py"),
        ]
        for k, v in meta:
            self._put(MARGIN_L, self.y, k, 9.6, INK_SOFT)
            self._put(MARGIN_L + 74, self.y, v, 10.6, INK)
            self.y += 22
        self.page.draw_line((MARGIN_L, PAGE_H - 120), (PAGE_W - MARGIN_R, PAGE_H - 120),
                            color=RULE, width=0.7)
        self._put(MARGIN_L, PAGE_H - 100,
                  "本文所有数字均可在仓库内复现；附录 A 为复现命令，附录 B 为文件索引。",
                  9.0, INK_SOFT)

    def footers(self) -> None:
        total = len(self.d)
        for i, page in enumerate(self.d):
            if i == 0:
                continue
            page.draw_line((MARGIN_L, PAGE_H - 40), (PAGE_W - MARGIN_R, PAGE_H - 40),
                           color=RULE, width=0.5)
            page.insert_font(fontname=FONT_NAME, fontfile=FONT_FILE)
            page.insert_text((MARGIN_L, PAGE_H - 26), "aml-comp · 问题清单与自测方案",
                             fontsize=7.8, color=INK_SOFT, fontname=FONT_NAME)
            label = f"第 {i + 1} / {total} 页"
            w = width_of(label, 7.8)
            page.insert_text((PAGE_W - MARGIN_R - w, PAGE_H - 26), label,
                             fontsize=7.8, color=INK_SOFT, fontname=FONT_NAME)

    def save(self, path: Path) -> None:
        self.footers()
        self.d.subset_fonts()  # 只嵌入用到的字形，否则 Arial Unicode 会让 PDF 膨胀到十几 MB
        self.d.save(str(path), deflate=True, garbage=4)
        self.d.close()


def parse(md: str) -> Tuple[str, List[Tuple[str, object]]]:
    lines = md.splitlines()
    title = "aml-comp 说明"
    blocks: List[Tuple[str, object]] = []
    i = 0
    in_code = False
    code_buf: List[str] = []
    table_buf: List[str] = []
    para_buf: List[str] = []

    def flush_para() -> None:
        nonlocal para_buf
        if para_buf:
            blocks.append(("p", "".join(para_buf).strip()))
            para_buf = []

    def flush_table() -> None:
        nonlocal table_buf
        if table_buf:
            rows = []
            for ln in table_buf:
                cells = [c.strip() for c in ln.strip().strip("|").split("|")]
                if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                    continue
                rows.append(cells)
            if rows:
                blocks.append(("table", rows))
            table_buf = []

    while i < len(lines):
        ln = lines[i]
        if in_code:
            if ln.strip().startswith("```"):
                blocks.append(("code", code_buf))
                code_buf = []
                in_code = False
            else:
                code_buf.append(ln)
            i += 1
            continue
        if ln.strip().startswith("```"):
            flush_para()
            flush_table()
            in_code = True
            i += 1
            continue
        if ln.startswith("|"):
            flush_para()
            table_buf.append(ln)
            i += 1
            continue
        flush_table()
        if ln.startswith("# "):
            title = ln[2:].strip()
            flush_para()
        elif ln.startswith("## "):
            flush_para()
            blocks.append(("h2", ln[3:].strip()))
        elif ln.startswith("### "):
            flush_para()
            blocks.append(("h3", ln[4:].strip()))
        elif re.match(r"^\s*[-*] ", ln):
            flush_para()
            blocks.append(("bullet", re.sub(r"^\s*[-*] ", "", ln).strip()))
        elif re.match(r"^\s*\d+\. ", ln):
            flush_para()
            m = re.match(r"^\s*(\d+)\. (.*)$", ln)
            blocks.append(("ordered", (m.group(1), m.group(2).strip())))
        elif not ln.strip():
            flush_para()
        else:
            para_buf.append(ln.strip())
        i += 1
    flush_para()
    flush_table()
    return title, blocks


def main() -> int:
    # 可选参数：<src.md> [dst.pdf]；不传则渲染默认的评价方案与自测说明
    P = type(SRC)
    src = P(sys.argv[1]) if len(sys.argv) > 1 else SRC
    dst = P(sys.argv[2]) if len(sys.argv) > 2 else DST
    if not src.exists():
        print(f"缺少源文件：{src}", file=sys.stderr)
        return 2
    title, blocks = parse(src.read_text(encoding="utf-8"))
    doc = Doc()
    doc.cover(title)
    doc.page = doc.d.new_page(width=PAGE_W, height=PAGE_H)
    doc.y = MARGIN_T
    for kind, payload in blocks:
        if kind == "h2":
            doc.heading(str(payload), 2)
        elif kind == "h3":
            doc.heading(str(payload), 3)
        elif kind == "p":
            doc.paragraph(str(payload))
        elif kind == "bullet":
            doc.paragraph(str(payload), size=10.0, leading=15.6, indent=16, bullet="•")
        elif kind == "ordered":
            num, text = payload  # type: ignore[misc]
            doc.paragraph(text, size=10.0, leading=15.6, indent=16, bullet=f"{num}.")
        elif kind == "table":
            doc.table(payload)  # type: ignore[arg-type]
        elif kind == "code":
            doc.code(payload)  # type: ignore[arg-type]
    doc.save(dst)
    pages = pymupdf.open(str(dst))
    print(f"已生成 {dst}（{len(pages)} 页，{dst.stat().st_size / 1024:.0f} KB）")
    pages.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
