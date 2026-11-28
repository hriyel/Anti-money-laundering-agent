"""证据链报告渲染（Markdown，面向人工复核）。"""
from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Optional

from .dataio import DataSet
from .features import FeatureBundle
from .fusion import AccountAlert
from .ledger import format_ts, render_ledger_markdown
from .params import PATTERN_NAMES, Params
from .rules import Evidence, RuleRun

RULE_TITLES = {
    "R01": "R01 分散转出（Fan-Out）",
    "R02": "R02 集中转入（Fan-In）",
    "R03": "R03 阈值规避（Structured）",
    "R04": "R04 睡眠户激活（Dormant）",
    "R05": "R05 快进快出（Fast-In-Out）",
    "R06": "R06 循环转账（Cycle）",
    "R07": "R07 多层接力（Stack）",
    "R08": "R08 集散组合（Scatter-Gather）",
    "R09": "R09 固定群组对倒（Bipartite）",
    "R10": "R10 现金通道异常（Cash）",
    "R11": "R11 跨行跨币种异常（FX）",
    "R12": "R12 行为基线偏离（Baseline）",
}


def _money(v: float) -> str:
    return f"{v / 10000:,.2f} 万元" if v >= 10000 else f"{v:,.2f} 元"


def build_report(ds: DataSet, bundle: FeatureBundle, rule_run: RuleRun,
                 alerts: List[AccountAlert], model_only: List[Dict[str, object]],
                 p: Params, generated_at: Optional[datetime] = None,
                 title: str = "零售客户反洗钱异常行为甄别报告",
                 batch_id: Optional[str] = None,
                 audit: Optional[Dict[str, str]] = None,
                 ledger_rows: Optional[List[dict]] = None,
                 caliber: Optional[Dict[str, object]] = None) -> str:
    generated_at = generated_at or datetime.now()
    st = ds.stats
    lines: List[str] = []
    add = lines.append

    add(f"# {title}")
    add("")
    add(f"> 生成时间：{format_ts(generated_at)}　｜　规则引擎 R01–R12 + 图分析 + 无监督异常分融合")
    audit = audit or {}
    add(f"> 批次号：{batch_id or '—'}　｜　数据指纹（SHA-256 前 8 位）："
        f"{(audit.get('data_sha256') or '—')[:8]}　｜　引擎版本：{audit.get('engine_version') or '—'}"
        f"　｜　参数摘要：{audit.get('params_summary') or '—'}")
    add("> 本报告为机器初筛结果，所有结论需人工复核后使用；报告中的每条结论均可回溯到具体交易。")
    add("")

    # 1. 数据概况
    start = st.get("start")
    end = st.get("end")
    add("## 1. 数据概况")
    add("")
    add("| 项目 | 数值 |")
    add("|---|---|")
    add(f"| 输入交易笔数 | {st.get('valid', 0):,} 笔 |")
    add(f"| 涉及账户数 | {st.get('accounts', 0):,} 户 |")
    add(f"| 涉及客户数 | {st.get('customers', 0):,} 人 |")
    if start and end:
        add(f"| 数据时间范围 | {start:%Y-%m-%d} 至 {end:%Y-%m-%d} |")
    add(f"| 交易总金额 | {_money(float(st.get('total_amount', 0.0)))} |")
    add(f"| 筛查耗时（解析） | {st.get('parse_seconds', 0)} 秒 |")
    add("")

    # 2. 参数
    add("## 2. 本次筛查参数")
    add("")
    add("| 参数 | 取值 | 说明 |")
    add("|---|---|---|")
    add(f"| 观察窗口 W | {p.window_hours} 小时 | 分散转出/集中转入/快进快出的时间窗 |")
    add(f"| 对手数阈值 N | {p.min_counterparties} 个 | 窗口内不同对手数下限 |")
    add(f"| 金额阈值 M | {_money(p.amount_threshold)} | 窗口内累计金额下限 |")
    add(f"| 大额阈值 θ | 现金 {_money(p.cash_threshold)} / 划转 {_money(p.transfer_threshold)} | 阈值规避规则的参照线 |")
    add(f"| 静默天数 D | {p.dormant_days} 天 | 睡眠户激活判定 |")
    add(f"| 快出窗口 T / 比例 ρ | {p.fast_out_hours} 小时 / {p.fast_out_ratio:.0%} | 入账后转出比例 |")
    add(f"| 突变倍数 K | {p.spike_multiple} 倍 | 相对自身历史日均 |")
    add(f"| 灵敏度 | {p.sensitivity} | low/medium/high 影响 N、M、ρ、K |")
    add("")

    # 3. 总体结果
    high = [a for a in alerts if a.risk_level == "高"]
    medium = [a for a in alerts if a.risk_level == "中"]
    low = [a for a in alerts if a.risk_level == "低"]
    add("## 3. 筛查结论")
    add("")
    add("| 风险等级 | 账户数 | 处置建议 |")
    add("|---|---|---|")
    add(f"| 高（≥80 分） | {len(high)} | 立即人工复核，必要时提交可疑交易报告 |")
    add(f"| 中（60–79 分） | {len(medium)} | 补充资料后复核，纳入重点监测 |")
    add(f"| 低（40–59 分） | {len(low)} | 记录留痕，持续观察 |")
    add(f"| 仅模型提示（不计入告警） | {len(model_only)} | 仅作线索，无规则证据不单独处置 |")
    add("")
    if rule_run.hit_counts:
        add("**规则命中分布**")
        add("")
        add("| 规则 | 模式 | 命中账户数 |")
        add("|---|---|---|")
        for rid in sorted(rule_run.hit_counts):
            add(f"| {RULE_TITLES.get(rid, rid)} | {PATTERN_NAMES.get(rid, '-')} | {rule_run.hit_counts[rid]} |")
        add("")
    if rule_run.notes:
        add("**筛查过程提示**")
        add("")
        for n in rule_run.notes:
            add(f"- {n}")
        add("")

    # 3.1 指标口径声明（T2）：队列口径与全量口径必须并列，避免读者把 Top-N 截断误读为引擎上限
    cal = caliber or {}
    if cal:
        queue = cal.get("queue") or {}
        full = cal.get("full") or {}
        labels = cal.get("labels") or {}
        add("### 3.1 指标口径声明")
        add("")
        add("> 同一批次存在两套口径：**人工队列口径**（按风险分降序截取 Top-N，即本次报告实际输出）"
            "与**全量口径**（阈值 1、不截断，即引擎实际抓到的全部账户）。两者差异来自队列截断，"
            "不是规则能力的差异；对外引用必须并列，不得只取其一。")
        add("")
        add("| 口径 | 门槛/截断 | 告警数 | TP | FP | FN | 精确率 | 召回 |")
        add("|---|---|---|---|---|---|---|---|")
        def _row(name, spec, count, d):
            m = d or {}
            if labels.get("available") and m:
                return (f"| {name} | {spec} | {m.get('alerts', count)} | {m.get('tp', 0)} | "
                        f"{m.get('fp', 0)} | {m.get('fn', 0)} | {m.get('precision', 0):.3f} | "
                        f"{m.get('recall', 0):.3f} |")
            return f"| {name} | {spec} | {count} | — | — | — | 需标签 | 需标签 |"
        add(_row("人工队列（本次报告）",
                 f"Top-N={queue.get('top_n', p.max_alerts)}、门槛 {queue.get('min_score', p.min_alert_score)} 分",
                 queue.get("alerts", 0), queue.get("metrics")))
        add(_row("全量（阈值 1、不截断）", "无截断、全部规则命中",
                 full.get("alerts", 0), full.get("metrics")))
        add("")
        if queue.get("truncated"):
            add(f"- 本次候选 {queue.get('candidates', 0)} 户，按 Top-N 截断后输出 "
                f"{queue.get('alerts', 0)} 户（被截断 {queue.get('candidates', 0) - queue.get('alerts', 0)} 户，"
                f"可能包含未进队列的真可疑账户）。")
        else:
            add(f"- 本次候选 {queue.get('candidates', 0)} 户，未触发 Top-N 截断。")
        if labels.get("available"):
            add(f"- 本批次可疑占比 {labels.get('prevalence', 0):.3%}（标签口径，"
                f"{labels.get('suspicious', 0)}/{labels.get('total', 0)} 户）。在此量级下"
                f"「整体准确率」不具参考价值（全判正常也可达 "
                f"{1 - float(labels.get('prevalence', 0)):.2%}），只看精确率/召回。")
            add(f"- 该占比落在真实零售业务常见区间（0.1%–1%）"
                f"{'内' if 0.001 <= float(labels.get('prevalence', 0)) <= 0.01 else '外'}；"
                "合成主集（占比约 28%）的任何指标都不可外推到本批次。")
        else:
            add("- 本批次未提供标签，精确率/召回无法在本报告内计算：请用 "
                "`eval/evaluate.py --labels ...` 复跑后并列引用两套口径；"
                "未标注数据的「整体准确率」不具参考价值，只看精确率/召回。")
            add("- 真实零售业务可疑占比通常 <1%（0.1%–1%）；无脱敏真实数据前，"
                "一切「贴近真实」只能写「已声明」，不能写「已验证」。")
            add("- 禁止性说明：本表不含质量指标，告警数不得单独对外引用。")
        add("")

    # 4. 证据链：A 段为正式告警；B 段为降分至门槛以下、按"机器不销案"原则保留的账户
    add("## 4. 高风险账户证据链")
    add("")
    preferred = [a for a in alerts
                 if a.normal_context and a.risk_score < p.min_alert_score]
    formal = [a for a in alerts
              if not (a.normal_context and a.risk_score < p.min_alert_score)]

    def render_alert(i: int, a: AccountAlert) -> None:
        add(f"#### 4.{i} 账户 {a.account}　风险分 {a.risk_score}（{a.risk_level}）")
        add("")
        add(f"- 客户编号：{a.cust_id or '—'}　｜　命中规则：{'、'.join(e.rule_id for e in a.evidences)}"
            f"　｜　异常模式：{'、'.join(a.patterns)}")
        add(f"- 无监督异常分：{a.model_percentile:.0f} 分位（模型加成 +{a.model_bonus}）"
            f"　｜　组合加成 +{a.combo_bonus}")
        if a.normal_context:
            ctx = a.normal_context
            add(f"- ◆ 疑似正常经营：{ctx.get('kind', '')}（降 {int(ctx.get('adjustment', 0))} 分）")
        add("")
        for e in a.evidences:
            add(f"**{RULE_TITLES.get(e.rule_id, e.rule_id)}　（本规则贡献 {e.score} 分）**")
            add("")
            for fact in e.facts:
                add(f"- {fact}")
            if e.path:
                add(f"- 资金路径：{' → '.join(e.path)}")
            add("")
            if e.txns:
                add("| 时间 | 方向 | 金额 | 对手 | 渠道/类型 |")
                add("|---|---|---|---|---|")
                for t in e.txns[:6]:
                    add(f"| {t.ts:%Y-%m-%d %H:%M} | {'转出' if t.direction == 'out' else '转入'} | "
                        f"{t.amount:,.2f} | {t.cp_acct} | {t.channel}/{t.txn_type} |")
                add("")
        if a.suggestions:
            add("**核查建议**")
            add("")
            for s in a.suggestions:
                add(f"1. {s}")
            add("")

    idx = 0
    if not alerts:
        add("本次筛查未发现达到输出阈值的可疑账户。")
        add("")
    else:
        add(f"### A. 正式告警（风险分 ≥ {p.min_alert_score}）")
        add("")
        if not formal:
            add("本次无风险分仍达到正式告警门槛的账户。")
            add("")
        for a in formal:
            idx += 1
            render_alert(idx, a)
        if preferred:
            add(f"### B. 建议优先排除（风险分 < {p.min_alert_score}，均标注疑似正常经营）")
            add("")
            add("以下账户的原始分数达到告警门槛，因识别出正常经营特征而下调至阈值以下，"
                "按\"机器不销案\"原则保留，供复核时优先排除。")
            add("")
            for a in preferred:
                idx += 1
                render_alert(idx, a)

    # 5. 说明
    add("## 5. 方法与局限")
    add("")
    add("- 规则引擎以监管口径（大额与可疑交易标准）为锚，阈值可配置；图分析识别循环、多层接力与群组对倒；"
        "无监督异常分仅作排序参考与补充线索，单独命中封顶 69 分、不计入正式告警。")
    add("- 本报告基于脱敏/合成数据，不包含任何真实客户信息；真实环境落地需按行内数据重新校准阈值并完成合规审批。")
    add("- 规则命中不等于可疑交易结论，需人工结合客户身份、职业、经营背景与资金来源用途核实后判断。")
    add("- 金额口径：台账「账户流水总额（转入+转出）」是该账户全部流水，不等于可疑金额；"
        "「本户证据收付额」只累计证据交易中本账户自身的收付，恒不超过本行流水总额；"
        "「整链涉及额」含环状/对倒/多层接力链上他户交易并按 txn_id 去重，"
        "单行可能大于本行流水总额，跨账户求和会重复放大，不得直接相加作为涉案金额。")
    add("")
    if ds.warnings:
        add("## 6. 数据质量提示")
        add("")
        for w in ds.warnings:
            add(f"- {w}")
        add("")

    # 7. 正常经营识别与误判抑制（附录章节号顺延）
    sec = 7 if ds.warnings else 6
    normal_alerts = [a for a in alerts if getattr(a, "normal_context", None)]
    add(f"## {sec}. 正常经营识别与误判抑制")
    add("")
    if alerts:
        ratio = f"{len(normal_alerts) / len(alerts):.0%}"
    else:
        ratio = "0%"
    add(f"本次共识别 {len(normal_alerts)} 户疑似正常经营（占告警账户 {ratio}）。"
        "这类账户仍按规则命中保留在告警列表中，只下调风险分并加注画像理由，不做删除处理。")
    if not normal_alerts:
        add("")
        add("（告警按风险分降序截取；若账户已命中规则但排序落在输出条数之外，"
            "可用 `--max-alerts` 放大输出条数，复核其正常经营画像与降分情况。）")
    add("")
    if normal_alerts:
        add("| # | 账号 | 类别 | 置信度 | 降分 | 主要理由 |")
        add("|---|---|---|---|---|---|")
        top = sorted(
            normal_alerts,
            key=lambda a: (
                -int((a.normal_context or {}).get("adjustment", 0)),
                -float((a.normal_context or {}).get("confidence", 0.0)),
                a.account,
            ),
        )[:5]
        for i, a in enumerate(top, 1):
            ctx = a.normal_context or {}
            reason = ((ctx.get("reasons") or ["—"])[0]).replace("|", "／")
            add(f"| {i} | {a.account} | {ctx.get('kind', '')} | "
                f"{float(ctx.get('confidence', 0.0)):.2f} | -{int(ctx.get('adjustment', 0))} | {reason} |")
        add("")
    add("> 这类账户按规则命中输出，但标注为疑似正常经营，建议复核时优先排除：先核对工资代发、"
        "经营收支、熟人互助等真实背景，确认资金性质正常后即可结案，避免无效外呼与二次核查。")
    add("")

    # 8. 合规风控台账（附录）
    add(f"## {sec + 1}. 合规风控台账（附录）")
    add("")
    if ledger_rows:
        add(render_ledger_markdown(ledger_rows))
        add("")
        add("> **金额口径提示**：`本户证据收付额` 只累计证据交易中本账户自身的收付，"
            "恒不超过同一行的 `账户流水总额（转入+转出）`；`整链涉及额` 包含环状/对倒交易"
            "在链上他户的交易（按 `txn_id` 去重），单行可能大于本行流水总额。"
            "两者含义不同，跨账户汇总请按 `txn_id` 去重后再累计，不要逐行求和。")
    elif ledger_rows is not None:
        add("本次筛查无告警账户，台账为空。")
    else:
        add("本次运行未生成台账（已关闭台账输出）。")
    add("")

    return "\n".join(lines)


def alert_to_dict(a: AccountAlert) -> Dict[str, object]:
    return {
        "account": a.account,
        "cust_id": a.cust_id,
        "risk_score": a.risk_score,
        "risk_level": a.risk_level,
        "rules": a.rule_ids,
        "patterns": a.patterns,
        "model_percentile": a.model_percentile,
        "model_bonus": a.model_bonus,
        "combo_bonus": a.combo_bonus,
        "normal_context": a.normal_context,
        "evidence": [
            {
                "rule_id": e.rule_id,
                "rule_name": e.rule_name,
                "pattern": e.pattern,
                "score": e.score,
                "facts": e.facts,
                "txn_ids": list(e.txn_ids or []),
                "metrics": e.metrics,
                "path": e.path,
                "start": e.start_ts.isoformat(sep=" ") if e.start_ts else None,
                "end": e.end_ts.isoformat(sep=" ") if e.end_ts else None,
            }
            for e in a.evidences
        ],
        "transactions": [
            {
                "txn_id": t.txn_id,
                "time": t.ts.isoformat(sep=" "),
                "direction": t.direction,
                "amount": round(t.amount, 2),
                "counterparty": t.cp_acct,
                "channel": t.channel,
                "type": t.txn_type,
            }
            for t in a.txns[:12]
        ],
        "suggestion": a.suggestions,
    }
