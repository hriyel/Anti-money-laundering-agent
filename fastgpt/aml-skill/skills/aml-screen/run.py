"""Skill CLI：供 FastGPT 技能沙箱与本地命令行共用。

命令示例：
    python3 run.py --builtin --sensitivity medium
    python3 run.py --input /tmp/flows.csv --window-hours 48 --max-alerts 15
    python3 run.py --url "https://example.com/flows.csv" --out ./out
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))          # skills/aml-screen/ -> 技能包根目录
sys.path.insert(0, ROOT)

BUILTIN = os.path.join(ROOT, "data", "demo.csv")


def _download(url: str) -> str:
    suffix = ".csv"
    fd, path = tempfile.mkstemp(suffix=suffix)
    os.close(fd)
    req = urllib.request.Request(url, headers={"User-Agent": "aml-skill/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(path, "wb") as fh:
        fh.write(resp.read())
    return path


def _fmt_money(v: float) -> str:
    return f"{v / 10000:,.2f} 万元" if abs(v) >= 10000 else f"{v:,.2f} 元"


def render_text(result: dict) -> str:
    s = result["summary"]
    normal = [a for a in result.get("alerts", []) if a.get("normal_context")]
    lines = [
        "## 筛查完成",
        "",
        f"- 交易笔数：{s['total_transactions']:,} 笔；涉及账户：{s['screened_accounts']:,} 户",
        f"- 高风险 {s['high_risk_accounts']} 户 / 中风险 {s['medium_risk_accounts']} 户 / "
        f"低风险 {s.get('low_risk_accounts', 0)} 户",
    ]
    if normal:
        counts: dict = {}
        for a in normal:
            kind = (a.get("normal_context") or {}).get("kind", "")
            counts[kind] = counts.get(kind, 0) + 1
        detail = " / ".join(f"{kind} {n}" for kind, n in counts.items())
        lines.append(f"- 疑似正常经营 {len(normal)} 户（{detail}）")
    else:
        lines.append("- 疑似正常经营：本次未识别到")
    lines.append(f"- 耗时：{result['timings']['total_seconds']} 秒")
    if s.get("rule_hit_counts"):
        lines.append("- 规则命中：" + "，".join(f"{k}×{v}" for k, v in s["rule_hit_counts"].items()))
    if result.get("warnings"):
        lines.append("- 数据提示：" + "；".join(result["warnings"]))
    if result.get("report_uri"):
        lines.append(f"- 证据链报告：{result['report_uri']}")
    lines.append("")
    lines.append("### 告警账户")
    lines.append("")
    lines.append("| 排名 | 账号 | 风险分 | 等级 | 命中规则 | 疑似正常经营 | 主要证据 |")
    lines.append("|---|---|---|---|---|---|---|")
    for i, a in enumerate(result["alerts"], 1):
        ev = a["evidence"][0] if a["evidence"] else {}
        fact = (ev.get("facts") or [""])[0]
        if len(fact) > 60:
            fact = fact[:60] + "…"
        nc = a.get("normal_context")
        if nc:
            note = f"◆ 疑似正常经营：{nc.get('kind', '')}（降 {int(nc.get('adjustment', 0))} 分）"
        else:
            note = "—"
        lines.append(f"| {i} | {a['account']} | {a['risk_score']} | {a['risk_level']} | "
                     f"{'/'.join(a['rules'])} | {note} | {fact} |")
    if result.get("model_only"):
        lines.append("")
        lines.append("### 仅模型提示（未达告警阈值，建议人工抽查）")
        for m in result["model_only"][:10]:
            lines.append(f"- {m['account']}：无监督分位 {m['model_percentile']:.1f}")
    lines.append("")
    lines.append("> 以上为机器初筛结果，需人工复核；每条证据均可回溯到具体交易。")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="零售客户反洗钱异常行为甄别 Skill")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--builtin", action="store_true", help="使用内置演示数据集")
    src.add_argument("--input", help="本地 CSV 路径")
    src.add_argument("--url", help="CSV 下载链接（FastGPT 上传文件返回的链接）")
    ap.add_argument("--window-hours", type=int, help="观察窗口 W（小时）")
    ap.add_argument("--amount-threshold", type=float, help="金额阈值 M（元）")
    ap.add_argument("--sensitivity", choices=["low", "medium", "high"], default="medium")
    ap.add_argument("--max-alerts", type=int, default=20)
    ap.add_argument("--min-score", type=int, help="告警分数下限（默认 50）")
    ap.add_argument("--out", default="out", help="报告输出目录")
    ap.add_argument("--json", action="store_true", help="输出完整 JSON（供下游程序解析）")
    args = ap.parse_args(argv)

    overrides = {}
    if args.window_hours:
        overrides["window_hours"] = args.window_hours
    if args.amount_threshold:
        overrides["amount_threshold"] = args.amount_threshold
    if args.min_score:
        overrides["min_alert_score"] = args.min_score

    data = None
    if args.input:
        data = args.input
    elif args.url:
        try:
            data = _download(args.url)
        except Exception as exc:                      # noqa: BLE001 - 沙箱内网络异常需可读提示
            print(json.dumps({"ok": False, "error": f"下载输入文件失败：{exc}"}, ensure_ascii=False))
            return 2
    elif not os.path.exists(BUILTIN):
        print(json.dumps({"ok": False,
                          "error": "未提供输入，且内置演示数据 data/demo.csv 不存在"},
                         ensure_ascii=False))
        return 2

    from aml_lib.params import Params
    from aml_lib.screen import aml_screen

    try:
        result = aml_screen(data=data, overrides=overrides,
                            params=Params(sensitivity=args.sensitivity, max_alerts=args.max_alerts),
                            out_dir=args.out, write_files=True)
    except Exception as exc:                          # noqa: BLE001
        print(json.dumps({"ok": False, "error": f"筛查失败：{exc}"}, ensure_ascii=False))
        return 2

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(render_text(result))
        if result.get("report_uri"):
            print(f"\n完整报告（Markdown）：{result['report_uri']}")
            print(f"机器可读结果：{result.get('report_json_uri')}")
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    sys.exit(main())
