"""命令行入口：python3 -m aml_lib.cli --input data/demo.csv --out out"""

from __future__ import annotations

import argparse
import json
import sys
from typing import List

from .params import Params
from .screen import aml_screen


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="零售客户反洗钱异常行为甄别（规则+图+无监督）")
    # 兼容分发指南中的写法：`python3 -m aml_lib.cli screen --data ...`，
    # 子命令位与 --data 别名均可省略（等价旧写法 --input）。
    ap.add_argument("subcommand", nargs="?", help=argparse.SUPPRESS)
    ap.add_argument("--input", "--data", dest="input",
                    help="CSV/TSV 交易流水路径；省略则使用内置演示数据")
    ap.add_argument("--builtin", action="store_true", help="显式使用内置演示数据（等价于省略 --input）")
    ap.add_argument("--out", default="out", help="报告输出目录（默认 out/）")
    ap.add_argument("--max-alerts", type=int, default=None,
                    help=f"最多输出账户数（默认 {Params().max_alerts}）")
    ap.add_argument("--sensitivity", default="medium", choices=["low", "medium", "high"])
    ap.add_argument("--window-hours", type=int, help="观察窗口（小时），现场调参用，如 48")
    ap.add_argument("--amount-threshold", type=float, help="金额阈值 M（元）")
    ap.add_argument("--min-score", type=int, help=f"告警分数下限（默认 {Params().min_alert_score}；调高可降误报）")
    ap.add_argument("--params", help='JSON 参数覆盖，如 {"window_hours":48}')
    ap.add_argument("--no-files", action="store_true", help="不写报告文件，仅打印摘要")
    ap.add_argument("--batch-id", help="筛查批次号（默认按运行时间自动生成 B<YYYYMMDDHHMMSS>）")
    ap.add_argument("--no-ledger", action="store_true", help="不生成合规台账 CSV 与审计清单 JSON")
    ap.add_argument("--show-alerts", type=int, default=0, help="终端打印前 N 条告警摘要")
    ap.add_argument("--labels", help="账户级标签 CSV（列：账号,是否可疑）；提供后报告内并列 P/R 两套口径")
    ap.add_argument("--json", action="store_true", help="以 JSON 输出完整结果")
    args = ap.parse_args(argv)

    overrides = {}
    if args.window_hours:
        overrides["window_hours"] = args.window_hours
    if args.amount_threshold:
        overrides["amount_threshold"] = args.amount_threshold
    if args.min_score is not None:
        overrides["min_alert_score"] = args.min_score
    if args.params:
        overrides.update(json.loads(args.params))

    result = aml_screen(
        data=args.input,
        overrides=overrides,
        params=(Params(sensitivity=args.sensitivity, max_alerts=args.max_alerts)
                if args.max_alerts is not None else Params(sensitivity=args.sensitivity)),
        out_dir=args.out,
        write_files=not args.no_files,
        batch_id=args.batch_id,
        write_ledger=not args.no_ledger,
        labels=args.labels,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok") else 2

    s = result["summary"]
    print("=" * 68)
    print("零售客户反洗钱异常行为甄别　筛查结果")
    print("=" * 68)
    print(f"交易笔数 {s['total_transactions']:,}　账户数 {s['screened_accounts']:,}　"
          f"高风险 {s['high_risk_accounts']}　中风险 {s['medium_risk_accounts']}　低风险 {s.get('low_risk_accounts', 0)}")
    if s.get("rule_hit_counts"):
        print("规则命中：" + "，".join(f"{k}×{v}" for k, v in s["rule_hit_counts"].items()))
    normal_n = s.get("normal_context_accounts", 0)
    print(f"疑似正常经营 {normal_n} 户（按规则命中保留在告警中，仅降分标注，复核时优先排除）")
    if result["warnings"]:
        print("数据提示：" + "；".join(result["warnings"]))
    for a in result["alerts"][: args.show_alerts]:
        print(f"\n[{a['risk_level']}] {a['account']}  {a['risk_score']} 分  规则 {'/'.join(a['rules'])}")
        nc = a.get("normal_context")
        if nc:
            print(f"  ◆ 疑似正常经营：{nc.get('kind', '')}"
                  f"（置信度 {float(nc.get('confidence', 0)):.2f}，降 {nc.get('adjustment', 0)} 分）")
            if nc.get("reasons"):
                print(f"    理由：{nc['reasons'][0]}")
        for ev in a["evidence"][:2]:
            print(f"  · {ev['rule_id']} {ev['rule_name']}: {ev['facts'][0]}")
        if a.get("suggestion"):
            print(f"  建议：{a['suggestion'][0]}")
    if result.get("report_uri"):
        print(f"\n报告已写入：{result['report_uri']}")
        print(f"机器可读结果：{result.get('report_json_uri')}")
    print(f"耗时 {result['timings']['total_seconds']} 秒")
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    sys.exit(main())
