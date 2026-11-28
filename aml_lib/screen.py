"""筛查主流程：validate → features → rules → anomaly → fuse → report → 台账/审计清单。"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional

from .dataio import DataSet, load_transactions
from .features import build_features
from .fusion import AccountAlert, fuse, model_only_accounts
from .ledger import (_sha256_file, _sha256_text, build_ledger, build_manifest,
                     network_amount_total, write_ledger_csv)
from .params import Params
from .report import alert_to_dict, build_report
from .rules import run_rules

PKG_DIR = os.path.dirname(os.path.abspath(__file__))
BUILTIN_DEMO = os.path.join(PKG_DIR, "..", "data", "demo.csv")
DEFAULT_TITLE = "零售客户反洗钱异常行为甄别报告"


def _resolve_input(data: Optional[str]) -> str:
    if data:
        return data
    if os.path.exists(BUILTIN_DEMO):
        return BUILTIN_DEMO
    alt = os.path.join(PKG_DIR, "..", "data", "zh_retail.csv")
    if os.path.exists(alt):
        return alt
    raise FileNotFoundError("未指定输入数据，且内置演示数据不存在")


def _new_batch_id(now: datetime) -> str:
    return f"B{now:%Y%m%d%H%M%S}"


def _load_labels(path: str) -> Dict[str, bool]:
    """读取账户级标签（列：账号, 是否可疑）。兼容 1/Y/是 三种真值写法。"""
    import csv
    out: Dict[str, bool] = {}
    with open(path, encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            acct = (row.get("账号") or "").strip()
            if not acct:
                continue
            out[acct] = str(row.get("是否可疑", "")).strip().lower() in ("1", "y", "yes", "true", "是")
    if not out:
        raise ValueError("标签文件为空或缺少「账号」列")
    return out


def _prf(pred: set, truth: set, universe: set) -> Dict[str, object]:
    tp = len(pred & truth)
    fp = len(pred - truth)
    fn = len(truth - pred)
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    return {"alerts": len(pred), "tp": tp, "fp": fp, "fn": fn,
            "precision": round(prec, 4), "recall": round(rec, 4)}


def _params_summary(p: Params) -> str:
    """报告头部的一行参数摘要（人话，不堆 JSON）。"""
    return (f"窗口 {p.window_hours}h · 金额阈值 {p.amount_threshold:,.0f} 元 · "
            f"灵敏度 {p.sensitivity} · 正式告警门槛 {p.min_alert_score} 分"
            f"（疑似正常经营降分至门槛以下的账户仍保留，见第 4.B 节）")


@dataclass
class ScreenResult:
    """一次筛查的完整产物（内存对象 + 落盘路径）。"""

    summary: Dict[str, object]
    alerts: List[AccountAlert]
    warnings: List[str]
    params: Dict[str, object]
    report_md: str
    report_json: Dict[str, object]
    elapsed_seconds: float
    batch_id: str = ""
    ok: bool = True
    generated_at: datetime = field(default_factory=lambda: datetime.now().astimezone())
    title: str = DEFAULT_TITLE
    dataset: Optional[DataSet] = None
    ledger_rows: List[dict] = field(default_factory=list)
    manifest: Dict[str, object] = field(default_factory=dict)
    timings: Dict[str, float] = field(default_factory=dict)
    profile_info: Optional[dict] = None
    write_ledger: bool = True
    report_md_path: Optional[str] = None
    report_json_path: Optional[str] = None
    ledger_csv_path: Optional[str] = None
    manifest_path: Optional[str] = None

    # ---- 落盘 ----
    def save_outputs(self, out_dir: str) -> "ScreenResult":
        """写报告 md/json、台账 CSV 与审计清单 JSON（台账开关由 write_ledger 控制）。"""
        os.makedirs(out_dir, exist_ok=True)
        ts = self.generated_at.strftime("%Y%m%d_%H%M%S")
        self.report_md_path = os.path.join(out_dir, f"aml_report_{ts}.md")
        self.report_json_path = os.path.join(out_dir, f"aml_report_{ts}.json")
        with open(self.report_md_path, "w", encoding="utf-8") as fh:
            fh.write(self.report_md)
        with open(self.report_json_path, "w", encoding="utf-8") as fh:
            json.dump(self.report_json, fh, ensure_ascii=False, indent=2)
        # 便于反复演示：同时保留一份 latest 副本
        with open(os.path.join(out_dir, "latest.md"), "w", encoding="utf-8") as fh:
            fh.write(self.report_md)
        with open(os.path.join(out_dir, "latest.json"), "w", encoding="utf-8") as fh:
            json.dump(self.report_json, fh, ensure_ascii=False, indent=2)

        if self.write_ledger:
            self.ledger_csv_path = os.path.join(out_dir, f"aml_ledger_{self.batch_id}.csv")
            write_ledger_csv(self.ledger_rows, self.ledger_csv_path)
            self.manifest_path = os.path.join(out_dir, f"aml_manifest_{self.batch_id}.json")
            with open(self.manifest_path, "w", encoding="utf-8") as fh:
                json.dump(self.manifest, fh, ensure_ascii=False, indent=2)
        return self

    # ---- 转 dict（兼容旧 aml_screen 契约） ----
    def to_dict(self) -> Dict[str, object]:
        out: Dict[str, object] = {
            "ok": self.ok,
            "batch_id": self.batch_id,
            "summary": self.summary,
            "alerts": [alert_to_dict(a) for a in self.alerts],
            "model_only": self.report_json.get("model_only", []),
            "warnings": self.warnings,
            "params": self.params,
            "timings": self.timings or {"total_seconds": round(self.elapsed_seconds, 3)},
            "report_markdown": self.report_md,
            "ledger_rows": self.ledger_rows,
            "manifest": self.manifest,
            "ledger_csv_path": self.ledger_csv_path,
        }
        if self.profile_info is not None:
            out["profile"] = self.profile_info
        if self.report_md_path:
            out["report_uri"] = self.report_md_path
            out["report_json_uri"] = self.report_json_path
        return out


def screen(
    data: Optional[str] = None,
    dataset: Optional[DataSet] = None,
    params: Optional[Params] = None,
    sensitivity: Optional[str] = None,
    max_alerts: Optional[int] = None,
    title: str = DEFAULT_TITLE,
    out_dir: Optional[str] = None,
    write_files: bool = True,
    overrides: Optional[Dict[str, object]] = None,
    profile: bool = False,
    batch_id: Optional[str] = None,
    write_ledger: bool = True,
    labels: Optional[str] = None,
) -> ScreenResult:
    """主接口。data 可为路径或 CSV 文本；dataset 可直接传已解析的 DataSet。"""
    t_start = time.time()
    warnings: List[str] = []

    p = params or Params()
    if sensitivity:
        try:
            p = p.with_sensitivity(str(sensitivity))
        except ValueError as exc:
            warnings.append(str(exc))
    if max_alerts is not None:
        p = p.with_overrides({"max_alerts": int(max_alerts)})
    overrides = dict(overrides or {})
    sens = overrides.pop("sensitivity", None)
    if sens:
        try:
            p = p.with_sensitivity(str(sens))
        except ValueError as exc:
            warnings.append(str(exc))
    if overrides:
        try:
            p = p.with_overrides(overrides)
        except (ValueError, TypeError) as exc:
            warnings.append(f"参数覆盖失败，已使用默认参数：{exc}")

    data_path: Optional[str] = None
    if dataset is not None:
        ds = dataset
    else:
        data_path = _resolve_input(data)
        ds = load_transactions(data_path)
    warnings.extend(ds.warnings)

    generated_at = datetime.now().astimezone()
    batch = batch_id or _new_batch_id(generated_at)

    if not ds.txns:
        return ScreenResult(
            ok=False,
            batch_id=batch,
            summary={"total_transactions": 0, "screened_accounts": 0,
                     "high_risk_accounts": 0, "medium_risk_accounts": 0,
                     "rule_hit_counts": {}},
            alerts=[], warnings=warnings, params=p.as_dict(),
            report_md="输入数据为空或无法解析，未生成筛查结论。",
            report_json={}, elapsed_seconds=round(time.time() - t_start, 3),
            generated_at=generated_at, title=title, dataset=ds,
        )
    if len(ds.txns) > 100000:
        warnings.append(f"交易量较大（{len(ds.txns):,} 笔），建议按客户或时间分片筛查以保证响应速度")

    t_feat = time.time()
    bundle = build_features(ds, min_graph_amount=min(p.min_amount_for_graph, p.amount_threshold / 5))
    feat_sec = time.time() - t_feat

    t_rule = time.time()
    rule_run = run_rules(ds, bundle, p)
    rule_sec = time.time() - t_rule

    alerts, alert_meta = fuse(ds, bundle, rule_run, p, return_meta=True)
    model_only = model_only_accounts(bundle, rule_run, p)

    # T2：全量口径（阈值 1、不截断）。只重做评分合成，不重跑规则，代价可忽略。
    full_alerts, full_meta = fuse(
        ds, bundle, rule_run,
        p.with_overrides({"min_alert_score": 1, "max_alerts": 1000000}), return_meta=True)
    caliber: Dict[str, object] = {
        "queue": {"top_n": p.max_alerts, "min_score": p.min_alert_score,
                  "alerts": len(alerts), "candidates": alert_meta["candidate_total"],
                  "truncated": bool(alert_meta["truncated"])},
        "full": {"alerts": len(full_alerts)},
        "labels": {"available": False},
    }
    if labels:
        try:
            label_rows = _load_labels(labels)
        except (OSError, ValueError) as exc:
            warnings.append(f"标签文件读取失败，口径声明将不含 P/R：{exc}")
            label_rows = {}
        if label_rows:
            truth = {a for a, v in label_rows.items() if v}
            universe = set(label_rows)
            caliber["labels"] = {
                "available": True, "total": len(universe), "suspicious": len(truth),
                "prevalence": round(len(truth) / len(universe), 6) if universe else 0.0,
            }
            caliber["queue"]["metrics"] = _prf({a.account for a in alerts}, truth, universe)  # type: ignore[index]
            caliber["full"]["metrics"] = _prf({a.account for a in full_alerts}, truth, universe)  # type: ignore[index]

    summary: Dict[str, object] = {
        "total_transactions": len(ds.txns),
        "screened_accounts": len(ds.accounts),
        "alert_candidates": alert_meta["candidate_total"],
        "alerts_returned": alert_meta["returned"],
        "truncated": alert_meta["truncated"],
        "alerts_network_amount": round(network_amount_total(alerts, ds.accounts), 2),
        "high_risk_accounts": sum(1 for a in alerts if a.risk_level == "高"),
        "medium_risk_accounts": sum(1 for a in alerts if a.risk_level == "中"),
        "low_risk_accounts": sum(1 for a in alerts if a.risk_level == "低"),
        "rule_hit_counts": dict(sorted(rule_run.hit_counts.items())),
        "model_only_accounts": len(model_only),
        "normal_context_accounts": sum(1 for a in alerts if a.normal_context),
        "full_scope_alerts": len(full_alerts),
        "batch_id": batch,
        "data_range": {
            "start": ds.stats["start"].isoformat(sep=" ") if ds.stats.get("start") else None,
            "end": ds.stats["end"].isoformat(sep=" ") if ds.stats.get("end") else None,
        },
        "total_amount": ds.stats.get("total_amount", 0.0),
    }

    # 先建结果对象（台账只需要 alerts/dataset），再按台账渲染报告，最后补审计清单
    result = ScreenResult(
        summary=summary,
        alerts=alerts,
        warnings=warnings,
        params=p.as_dict(),
        report_md="",
        report_json={},
        elapsed_seconds=0.0,
        batch_id=batch,
        generated_at=generated_at,
        title=title,
        dataset=ds,
        write_ledger=write_ledger,
    )
    from . import __version__            # 延迟导入，避免包初始化期循环依赖
    # data 既可能是文件路径，也可能是内联 CSV 文本：路径取文件指纹，文本取全文哈希
    data_sha = (_sha256_file(data_path) if data_path and os.path.isfile(data_path)
                else (_sha256_text(data_path) if data_path else ""))
    result.ledger_rows = build_ledger(result, p, batch) if write_ledger else []
    result.report_md = build_report(
        ds, bundle, rule_run, alerts, model_only, p,
        generated_at=generated_at, title=title, batch_id=batch,
        audit={
            "data_sha256": data_sha,
            "engine_version": __version__,
            "params_summary": _params_summary(p),
        },
        ledger_rows=result.ledger_rows if write_ledger else None,
        caliber=caliber,
    )
    result.report_json = {
        "ok": True,
        "batch_id": batch,
        "summary": summary,
        "alerts": [alert_to_dict(a) for a in alerts],
        "model_only": model_only,
        "warnings": warnings,
        "params": p.as_dict(),
        "truncated": summary["truncated"],
        "alert_candidates": summary["alert_candidates"],
        "alerts_returned": summary["alerts_returned"],
        "ledger_rows": result.ledger_rows,
        "timings": {
            "features_seconds": round(feat_sec, 3),
            "rules_seconds": round(rule_sec, 3),
            "total_seconds": round(time.time() - t_start, 3),
        },
    }
    result.timings = result.report_json["timings"]          # type: ignore[assignment]
    result.manifest = build_manifest(result, p, batch, data_path, data_sha256=data_sha)
    result.elapsed_seconds = float(result.timings["total_seconds"])
    if profile:
        result.profile_info = {
            "transactions": len(ds.txns),
            "accounts": len(ds.accounts),
            "edges": len(bundle.edges),
        }

    if write_files and out_dir:
        result.save_outputs(out_dir)
    return result


def aml_screen(
    data: Optional[str] = None,
    overrides: Optional[Dict[str, object]] = None,
    params: Optional[Params] = None,
    out_dir: Optional[str] = None,
    write_files: bool = True,
    profile: bool = False,
    batch_id: Optional[str] = None,
    write_ledger: bool = True,
    labels: Optional[str] = None,
) -> Dict[str, object]:
    """兼容旧调用方的 dict 接口（FastGPT / 服务化层使用）。"""
    return screen(
        data=data, params=params, out_dir=out_dir, write_files=write_files,
        overrides=overrides, profile=profile, batch_id=batch_id, write_ledger=write_ledger,
        labels=labels,
    ).to_dict()
