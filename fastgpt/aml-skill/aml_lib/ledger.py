"""标准化合规风控台账与审计清单。

- build_ledger：把告警列表转成监管/内控可直接归档的 20 列台账；
- write_ledger_csv：UTF-8 BOM 输出，Excel 双击可读不乱码；
- render_ledger_markdown：报告附录用的 Markdown 表格；
- build_manifest：留痕审计清单（数据指纹、参数、版本、结果指纹）。
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
from datetime import datetime
from typing import Dict, List, Optional

from .fusion import PATTERN_TAG
from .params import Params

def format_ts(dt: Optional[datetime]) -> str:
    """统一时间戳格式：带时区信息则输出偏移（如 2026-11-27 14:21:00+08:00）。

    沙箱容器通常为 UTC、本机为 +08:00，带偏移可避免报告时间被误读为凌晨；
    无时区信息的 naive 时间退回裸格式，不臆造偏移。
    """
    if dt is None:
        return ""
    if dt.tzinfo is not None:
        return dt.isoformat(sep=" ", timespec="seconds")
    return dt.strftime("%Y-%m-%d %H:%M:%S")


# 台账列顺序固定：下游系统按列序导入，不得随意调整
LEDGER_COLUMNS = [
    "台账编号",
    "筛查批次",
    "账户号",
    "客户号",
    "风险等级",
    "风险分",
    "疑点类型",
    "命中规则",
    "账户流水总额（转入+转出）",
    "转入金额",
    "转出金额",
    "本户证据收付额",
    "整链涉及额",
    "资金去向",
    "核查建议",
    "疑似正常经营",
    "处置状态",
    "经办人",
    "复核人",
    "登记时间",
    "办理时限",
]

# 下列时限是本系统内部约定的处置 SLA，不是法律/监管规定的法定期限；
# 台账中必须带「内部 SLA」前缀，避免被误读为监管要求。
DEADLINE_BY_LEVEL = {
    "高": "内部 SLA：1 个工作日",
    "中": "内部 SLA：3 个工作日",
    "低": "内部 SLA：5 个工作日",
}


# ---------------------------------------------------------------- 工具

def _sha256_file(path: Optional[str]) -> str:
    if not path or not os.path.isfile(path):
        return ""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _money_raw(v: float) -> str:
    """台账金额保留 2 位小数（纯数值，便于 Excel 汇总）。"""
    return f"{v:.2f}"


def _cp_stats(txns) -> tuple:
    """返回 (转出对手数, 最大下游账户, 最大下游金额)。"""
    agg: Dict[str, float] = {}
    for t in txns:
        if t.direction != "out" or not t.cp_acct:
            continue
        agg[t.cp_acct] = agg.get(t.cp_acct, 0.0) + t.amount
    if not agg:
        return 0, "", 0.0
    top = max(agg.items(), key=lambda kv: (kv[1], kv[0]))
    return len(agg), top[0], top[1]


def _unique_txns(txns) -> list:
    """按 txn_id 去重，保持首次出现顺序；无 txn_id 的交易原样保留。"""
    seen = set()
    out = []
    for t in txns or []:
        tid = getattr(t, "txn_id", None)
        if tid:
            if tid in seen:
                continue
            seen.add(tid)
        out.append(t)
    return out


def sum_unique_txn_amount(txns) -> float:
    """金额汇总只计唯一 txn_id，避免同一笔资金在证据/账户间重复相加。"""
    return sum(float(t.amount) for t in _unique_txns(txns))


def network_amount_total(alerts, accounts=None) -> float:
    """告警网络涉及的金额总额：跨账户按唯一 txn_id 去重，禁止账户行金额直接相加。

    传入 accounts 时按完整 Evidence.txn_ids 回查原始流水，与台账「整链涉及额」同口径；
    未传时退回展示样本（旧行为，仅供无原始数据时的兜底调用）。
    """
    if accounts:
        index = build_txn_index(accounts)
        all_txns: list = []
        for a in alerts or []:
            txns, _m, _f, _c = resolve_evidence_txns(getattr(a, "evidences", []) or [], index)
            if not txns:
                txns = list(getattr(a, "txns", []) or [])
            all_txns.extend(txns)
        return sum_unique_txn_amount(all_txns)
    txns = []
    for a in alerts or []:
        txns.extend(t for e in getattr(a, "evidences", []) or [] for t in getattr(e, "txns", []) or [])
        if not txns:
            txns.extend(getattr(a, "txns", []) or [])
    return sum_unique_txn_amount(txns)


def build_txn_index(accounts: Dict[str, list]) -> Dict[str, object]:
    """建立 txn_id -> 原始交易 的全量索引，供证据金额回查。"""
    idx: Dict[str, object] = {}
    for lst in (accounts or {}).values():
        for t in lst or []:
            tid = getattr(t, "txn_id", None)
            if tid and tid not in idx:
                idx[tid] = t
    return idx


# R05 记录前 21 个 txn_id、R12 记录前 50 个，达到即可能被截断
EVIDENCE_ID_CAPS = (21, 50)


def resolve_evidence_txns(evidences, txn_index: Dict[str, object]):
    """按完整 Evidence.txn_ids 从原始流水回查证据交易并按 txn_id 去重。

    返回 (交易列表, 缺失的 txn_id 列表, 回退展示样本的证据条数, 可能被截断的证据条数)。
    缺失 ID 与回退条数由调用方显式记录，不允许静默按展示样本冒充完整金额。
    """
    seen = set()
    out: list = []
    missing: List[str] = []
    fallback = 0
    capped = 0
    for e in evidences or []:
        tids = [i for i in (getattr(e, "txn_ids", None) or []) if i]
        if len(tids) in EVIDENCE_ID_CAPS:
            capped += 1
        if tids:
            for tid in tids:
                if tid in seen:
                    continue
                seen.add(tid)
                t = txn_index.get(tid)
                if t is None:
                    missing.append(tid)
                else:
                    out.append(t)
        else:
            # 该证据没有记录 txn_id：退回其展示样本并显式计数
            fallback += 1
            for t in getattr(e, "txns", None) or []:
                tid = getattr(t, "txn_id", None)
                if tid:
                    if tid in seen:
                        continue
                    seen.add(tid)
                out.append(t)
    return out, missing, fallback, capped


def _warn(result, msg: str) -> None:
    """把台账口径告警写入 ScreenResult.warnings（幂等，避免每行重复刷屏）。"""
    warns = getattr(result, "warnings", None)
    if isinstance(warns, list) and msg not in warns:
        warns.append(msg)


# ---------------------------------------------------------------- 台账

def build_ledger(result, params: Params, batch_id: str) -> List[dict]:
    """把 ScreenResult 的告警转成台账行（每行字段顺序与 LEDGER_COLUMNS 一致）。

    金额口径分列：账户流水总额（转入+转出）是该账户全部流水，不等同于可疑金额；
    转入/转出分别汇总。「本户证据收付额」只累计证据交易中属于本账户自身的收付，
    数学上恒 ≤ 本行流水总额；「整链涉及额」统计命中证据涉及的全部交易并按唯一 txn_id
    去重（单行内），环状、对倒、多层接力场景下同一批交易归属链上各账户，
    该列可能大于本行「账户流水总额」，跨行汇总不可直接相加。
    """
    run_at: datetime = getattr(result, "generated_at", None) or datetime.now()
    dataset = getattr(result, "dataset", None)
    accounts = dataset.accounts if dataset is not None else {}
    registered_at = format_ts(run_at)

    txn_index = build_txn_index(accounts)
    missing_total: List[str] = []
    fallback_total = 0
    capped_total = 0

    rows: List[dict] = []
    for idx, a in enumerate(getattr(result, "alerts", []) or [], 1):
        txns = _unique_txns(accounts.get(a.account) or list(getattr(a, "txns", []) or []))
        total = sum_unique_txn_amount(txns)
        inflow = sum(t.amount for t in txns if t.direction == "in")
        outflow = sum(t.amount for t in txns if t.direction == "out")
        # 完整证据金额：用 Evidence.txn_ids 回查原始流水（不是被截断的展示样本 txns）
        evidence_txns, missing_ids, fallback_n, capped_n = resolve_evidence_txns(
            a.evidences, txn_index)
        if not evidence_txns:
            evidence_txns = list(getattr(a, "txns", []) or [])
        missing_total.extend(missing_ids)
        fallback_total += fallback_n
        capped_total += capped_n
        evidence_amount = sum_unique_txn_amount(evidence_txns)
        # 本户口径：只累计证据交易中本账户自己的收付（混入整链他户资金会让单户金额虚高）
        own_evidence_amount = sum(
            float(t.amount) for t in evidence_txns
            if getattr(t, "acct", None) == a.account)
        n_cp, top_cp, _top_amt = _cp_stats(txns)
        rule_ids = [e.rule_id for e in a.evidences]
        patterns: List[str] = []
        for rid in rule_ids:
            tag = PATTERN_TAG.get(rid, rid)
            if tag not in patterns:
                patterns.append(tag)
        ctx = getattr(a, "normal_context", None)
        if ctx:
            normal = f"Y（{ctx.get('kind', '')}）"
        else:
            normal = "N"
        rows.append({
            # 用完整批次号而非仅日期，保证同一天多个批次编号唯一、可跨批次定位
            "台账编号": f"AML-{batch_id}-{idx:03d}",
            "筛查批次": batch_id,
            "账户号": a.account,
            "客户号": a.cust_id or "",
            "风险等级": a.risk_level,
            "风险分": str(int(a.risk_score)),
            "疑点类型": "/".join(patterns),
            "命中规则": ";".join(rule_ids),
            "账户流水总额（转入+转出）": _money_raw(total),
            "转入金额": _money_raw(inflow),
            "转出金额": _money_raw(outflow),
            "本户证据收付额": _money_raw(own_evidence_amount),
            "整链涉及额": _money_raw(evidence_amount),
            "资金去向": f"转出对手 {n_cp} 户／最大下游 {top_cp or '—'}",
            "核查建议": (a.suggestions[0] if getattr(a, "suggestions", None) else ""),
            "疑似正常经营": normal,
            "处置状态": "待核查",
            "经办人": "",
            "复核人": "",
            "登记时间": registered_at,
            "办理时限": DEADLINE_BY_LEVEL.get(a.risk_level, ""),
        })
    if missing_total:
        _warn(result, "台账「整链涉及额」有 %d 个 txn_id 未在原始流水中找到，已跳过（该值可能少计）"
              % len(set(missing_total)))
    if fallback_total:
        _warn(result, "台账「整链涉及额」有 %d 条证据未记录 txn_ids，已退回其展示样本金额" % fallback_total)
    if capped_total:
        _warn(result, "台账「整链涉及额」有 %d 条证据的 txn_ids 已达记录上限（21/50），其金额可能为截断样本"
              % capped_total)
    return rows


def write_ledger_csv(rows: List[dict], path: str) -> str:
    """写出 UTF-8 BOM 的 CSV（Excel 直接打开不乱码），返回文件路径。"""
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=LEDGER_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return path


def render_ledger_markdown(rows: List[dict], limit: int = 30) -> str:
    """渲染台账 Markdown 表格；超过 limit 行时只列前 limit 行并提示见 CSV。"""
    lines: List[str] = []
    if not rows:
        lines.append("本次筛查无告警账户，台账为空。")
        return "\n".join(lines)
    lines.append("| " + " | ".join(LEDGER_COLUMNS) + " |")
    lines.append("|" + "---|" * len(LEDGER_COLUMNS))
    for row in rows[:limit]:
        cells = [str(row.get(col, "")).replace("|", "／") for col in LEDGER_COLUMNS]
        lines.append("| " + " | ".join(cells) + " |")
    if len(rows) > limit:
        lines.append("")
        lines.append(f"> 共 {len(rows)} 行，完整台账见 CSV。")
    return "\n".join(lines)


# ---------------------------------------------------------------- 审计清单

def build_manifest(result, params: Params, batch_id: str, data_path: Optional[str],
                   data_sha256: Optional[str] = None) -> dict:
    """生成运行留痕清单：谁、什么时候、用什么数据、什么参数、跑了什么版本、结果指纹。

    两个指纹分工不同：
    - result_sha256：窄口径，仅对标准化判定结果（账户 + 风险分 + 命中规则）取哈希，同一输入、
      同一参数在任意时间、任意批次号下都应复现；为向后兼容保留，不覆盖证据/等级/画像/建议。
    - audit_payload_sha256：全量审计指纹（schema 版本 audit_payload_version=1），在上述判定之外
      还覆盖证据（规则、facts、txn_ids）、风险等级、正常经营画像与核查建议的规范化内容；
      用于证明完整审计载荷未被改动。字段变更必须同时升级 audit_payload_version。
    - report_sha256：对报告全文取哈希；报告正文含生成时间与批次号，换时间跑必然变化，
      只能证明"该报告文件未被改动"，不能作为跨运行的判定指纹。
    """
    from . import __version__            # 延迟导入，避免包初始化期的循环依赖

    run_at: datetime = getattr(result, "generated_at", None) or datetime.now()
    summary: Dict[str, object] = getattr(result, "summary", {}) or {}
    alerts = list(getattr(result, "alerts", []) or [])
    report_md = getattr(result, "report_md", "") or ""

    if data_sha256 is None:
        data_sha256 = _sha256_file(data_path)
    data_file = ""
    if data_path:
        # 内联 CSV 文本不是文件名：不能把整份 CSV 灌进 manifest，data_sha256 另有文本哈希
        data_file = os.path.abspath(data_path) if os.path.isfile(data_path) else "<inline-csv>"

    # 标准化判定指纹：先按账户排序，再对三元组列表取哈希，同一判定不受展示顺序影响
    judged = sorted(
        ([a.account, int(a.risk_score), list(a.rule_ids)] for a in alerts),
        key=lambda item: (item[0], item[1], item[2]),
    )
    result_sha256 = _sha256_text(json.dumps(judged, ensure_ascii=False, sort_keys=True))

    # 全量审计指纹：在窄口径判定之外，覆盖证据、等级、画像与建议
    audit_payload = []
    for a in sorted(alerts, key=lambda x: x.account):
        audit_payload.append({
            "account": a.account,
            "risk_level": a.risk_level,
            "risk_score": int(a.risk_score),
            "evidences": sorted(
                ({"rule": e.rule_id,
                  "facts": list(getattr(e, "facts", []) or []),
                  "txn_ids": sorted(getattr(e, "txn_ids", []) or [])} for e in a.evidences),
                key=lambda item: (item["rule"], item["txn_ids"], item["facts"]),
            ),
            "profile": getattr(a, "normal_context", None),
            "suggestions": list(getattr(a, "suggestions", []) or []),
        })
    audit_payload_sha256 = _sha256_text(
        json.dumps(audit_payload, ensure_ascii=False, sort_keys=True))

    levels = {lv: sum(1 for a in alerts if a.risk_level == lv) for lv in ("高", "中", "低")}
    return {
        "run_id": f"{batch_id}-{run_at:%Y%m%d%H%M%S}",
        "run_at": format_ts(run_at),
        "batch_id": batch_id,
        "data_file": data_file,
        "data_sha256": data_sha256 or "",
        "data_rows": int(summary.get("total_transactions", 0)),
        "data_accounts": int(summary.get("screened_accounts", 0)),
        "engine_version": __version__,
        "params": params.as_dict(),
        "rule_hit_counts": dict(sorted((summary.get("rule_hit_counts") or {}).items())),
        "alert_count": len(alerts),
        "levels": levels,
        "normal_context_count": sum(1 for a in alerts if getattr(a, "normal_context", None)),
        "result_sha256": result_sha256,
        "audit_payload_version": 1,
        "audit_payload_sha256": audit_payload_sha256,
        "report_sha256": _sha256_text(report_md),
    }
