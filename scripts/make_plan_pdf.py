#!/usr/bin/env python3
"""把第三轮评价与分发计划 Markdown 渲染为 PDF。

复用 make_eval_pdf.py 的解析与排版实现（PyMuPDF + 单一 CJK 字体），
只替换源文件、输出路径与封面文案，避免维护两套排版代码。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parent))

import make_eval_pdf as base  # noqa: E402

SRC = base.ROOT / "docs" / "requirements-and-design" / "2026-11-28-aml-comp-评价结论与第三轮分发计划-v3.md"
DST = base.ROOT / "docs" / "修改意见与分发计划-v3.pdf"

SUBTITLE = "评价结论 · 修改意见 · 第三轮分发计划"
META = [
    ("交付物", "aml-comp v1.3.0 评价与第三轮实施计划"),
    ("结论", "88/100 良好（上限档），score_hint=100 未封顶"),
    ("读者", "分发的子 agent、人工复核者"),
    ("基线", "上一轮 82/100；本轮工作包 WP-7 至 WP-12"),
    ("自测入口", "python3 scripts/selftest.py"),
]
NOTE = "本文数字均为本地实跑复现；各工作包自包含，可按写域直接分发执行。"


def cover(self, title: str) -> None:
    """封面：标题 + 副标题 + 元信息块。"""
    size = 20.0
    title_lines, cur = [], ""
    for ch in title:
        if base.width_of(cur + ch, size, bold=True) > base.BODY_W - 6 and cur:
            title_lines.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        title_lines.append(cur)
    self.page.draw_rect(
        pymupdf.Rect(base.MARGIN_L, 138, base.MARGIN_L + 54, 142),
        color=None,
        fill=base.ACCENT,
    )
    self.y = 200
    for ln in title_lines:
        self._put(base.MARGIN_L, self.y, ln, size, base.ACCENT, bold=True)
        self.y += 30
    self.y += 12
    self._put(base.MARGIN_L, self.y, SUBTITLE, 12.5, base.INK_SOFT)
    self.y += 60
    for k, v in META:
        self._put(base.MARGIN_L, self.y, k, 9.6, base.INK_SOFT)
        self._put(base.MARGIN_L + 74, self.y, v, 10.6, base.INK)
        self.y += 22
    self.page.draw_line(
        (base.MARGIN_L, base.PAGE_H - 120),
        (base.PAGE_W - base.MARGIN_R, base.PAGE_H - 120),
        color=base.RULE,
        width=0.7,
    )
    self._put(base.MARGIN_L, base.PAGE_H - 100, NOTE, 9.0, base.INK_SOFT)


def footers(self) -> None:
    """页脚：运行标题 + 页码（替换模板里的固定标题）。"""
    total = len(self.d)
    for i, page in enumerate(self.d):
        if i == 0:
            continue
        page.draw_line(
            (base.MARGIN_L, base.PAGE_H - 40),
            (base.PAGE_W - base.MARGIN_R, base.PAGE_H - 40),
            color=base.RULE,
            width=0.5,
        )
        page.insert_font(fontname=base.FONT_NAME, fontfile=base.FONT_FILE)
        page.insert_text(
            (base.MARGIN_L, base.PAGE_H - 26),
            "aml-comp · 评价结论与第三轮分发计划",
            fontsize=7.8,
            color=base.INK_SOFT,
            fontname=base.FONT_NAME,
        )
        label = f"第 {i + 1} / {total} 页"
        w = base.width_of(label, 7.8)
        page.insert_text(
            (base.PAGE_W - base.MARGIN_R - w, base.PAGE_H - 26),
            label,
            fontsize=7.8,
            color=base.INK_SOFT,
            fontname=base.FONT_NAME,
        )


def main() -> int:
    base.SRC = SRC
    base.DST = DST
    base.Doc.cover = cover
    base.Doc.footers = footers
    return base.main()


if __name__ == "__main__":
    sys.exit(main())
