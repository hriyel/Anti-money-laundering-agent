"""数据读取、字段映射与质量校验（纯标准库）。

设计要点：
- 中文字段为主，同时兼容英文/常见别名，便于主办方提供不同口径的数据；
- 流式读取，支持 10 万行以上文件并给出分块提示；
- 脏数据（空文件、缺列、金额非法、时间不可解析、方向缺失）只产生 warnings，不中断。
"""
from __future__ import annotations

import csv
import io
import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Tuple


# 标准字段 → 允许的别名（含英文、常见口径差异）
COLUMN_ALIASES: Dict[str, List[str]] = {
    "txn_id": ["交易编号", "交易ID", "流水号", "交易流水号", "txn_id", "transaction_id", "id"],
    "ts": ["交易时间", "交易日期时间", "时间", "交易日期", "txn_time", "timestamp", "datetime", "date"],
    "cust_id": ["客户编号", "客户号", "客户ID", "cust_id", "customer_id", "client_id"],
    "acct": ["账号", "本方账号", "交易账号", "付款账号", "account", "account_id", "acct"],
    "direction": ["交易方向", "方向", "借贷标志", "收付标志", "direction", "dr_cr"],
    "amount": ["交易金额", "金额", "发生额", "amount", "transaction_amount", "amt"],
    "balance_after": ["交易后余额", "余额", "账户余额", "balance", "balance_after"],
    "cp_acct": ["对手账号", "对方账号", "对手方账号", "counterparty", "cp_account", "opposite_account"],
    "channel": ["交易渠道", "渠道", "channel"],
    "txn_type": ["交易类型", "类型", "业务类型", "txn_type", "type"],
    "ccy": ["币种", "货币", "currency", "ccy"],
    "bank_src": ["本方银行", "开户行", "本方机构", "bank_src", "bank"],
    "bank_cp": ["对手银行", "对方银行", "对手方银行", "bank_cp", "cp_bank"],
}

REQUIRED = ("txn_id", "ts", "acct", "direction", "amount", "cp_acct")

# 方向归一化
_OUT_WORDS = {"转出", "支出", "付款", "出账", "借记", "借", "out", "debit", "d", "-1"}
_IN_WORDS = {"转入", "收入", "收款", "入账", "贷记", "贷", "in", "credit", "c", "1"}

_TIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M:%S.%f",
    "%Y%m%d%H%M%S",
    "%Y-%m-%d",
)


@dataclass
class Txn:
    idx: int
    txn_id: str
    ts: datetime
    acct: str
    direction: str          # "out" / "in"
    amount: float
    balance_after: Optional[float]
    cp_acct: str
    channel: str
    txn_type: str
    ccy: str
    bank_src: str
    bank_cp: str
    cust_id: str

    @property
    def is_cash(self) -> bool:
        return "现金" in self.txn_type or "现金" in self.channel or self.channel == "ATM" and "现金" in self.txn_type

    @property
    def is_transfer(self) -> bool:
        return "转账" in self.txn_type or self.txn_type == ""

    def brief(self) -> str:
        return (
            f"{self.ts:%Y-%m-%d %H:%M:%S} {'转出' if self.direction == 'out' else '转入'} "
            f"{self.amount:,.2f} 元 对手{self.cp_acct} {self.channel}/{self.txn_type}"
        )


@dataclass
class DataSet:
    txns: List[Txn]
    accounts: Dict[str, List[Txn]] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    stats: Dict[str, object] = field(default_factory=dict)
    source: str = ""

    def sorted_by_time(self) -> List[Txn]:
        return sorted(self.txns, key=lambda t: (t.ts, t.idx))


def _read_text(path_or_text: str) -> str:
    """path 或直接传入的文本内容（演示模式）；自动处理 BOM 与常见编码。"""
    if os.path.exists(path_or_text) and os.path.isfile(path_or_text):
        with open(path_or_text, "rb") as fh:
            raw = fh.read()
        for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk", "latin-1"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", errors="replace")
    return path_or_text


def _sniff_delimiter(text: str) -> str:
    head = text.splitlines()[0] if text.splitlines() else ""
    for delim in (",", "\t", ";", "|"):
        if head.count(delim) >= 3:
            return delim
    return ","


def _parse_amount(raw: str) -> Optional[float]:
    if raw is None:
        return None
    s = str(raw).strip().replace(",", "").replace("，", "").replace("¥", "").replace("￥", "")
    s = s.replace("元", "").replace(" ", "")
    if s in ("", "-", "--", "null", "None", "NULL"):
        return None
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg, s = True, s[1:-1]
    try:
        val = float(s)
    except ValueError:
        return None
    if neg or val < 0:
        # 负数表示流出，方向信息交由 direction 表达，这里取绝对值
        val = abs(val)
    return val


def _parse_time(raw: str) -> Optional[datetime]:
    s = str(raw).strip()
    if not s:
        return None
    s = s.replace("T", " ").replace("/", "-") if "T" in s and "-" in s else s
    for fmt in _TIME_FORMATS:
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    # 兼容 2026-01-05 08:30:00.000 / 带时区
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def _norm_direction(raw: str, amount_raw: str = "") -> Optional[str]:
    s = str(raw or "").strip().lower()
    if s in _OUT_WORDS:
        return "out"
    if s in _IN_WORDS:
        return "in"
    if "转出" in s or "付" in s or "借" in s:
        return "out"
    if "转入" in s or "收" in s or "贷" in s:
        return "in"
    if amount_raw.strip().startswith("-"):
        return "out"
    return None


def _build_header_map(header: List[str]) -> Dict[str, str]:
    """返回 标准字段 → 文件列名。"""
    cleaned = {h.strip().lstrip("\ufeff"): h for h in header}
    lower = {str(h).strip().lower(): h for h in header}
    mapping: Dict[str, str] = {}
    for std, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            if alias in cleaned:
                mapping[std] = cleaned[alias]
                break
            if alias.lower() in lower:
                mapping[std] = lower[alias.lower()]
                break
    return mapping


def load_transactions(source: str, max_rows: int = 0, progress=None) -> DataSet:
    """读取交易流水。source 可以是 CSV/TSV 路径，也可以是 CSV 文本（演示模式）。"""
    t0 = time.time()
    text = _read_text(source)
    warnings: List[str] = []
    if not text.strip():
        return DataSet(txns=[], warnings=["输入为空文件，未解析到任何交易"], stats={"rows": 0}, source=source)

    delim = _sniff_delimiter(text)
    reader = csv.DictReader(io.StringIO(text), delimiter=delim)
    header = reader.fieldnames or []
    mapping = _build_header_map(header)
    missing = [f for f in REQUIRED if f not in mapping]
    if missing:
        human = {"txn_id": "交易编号", "ts": "交易时间", "acct": "账号", "direction": "交易方向",
                 "amount": "交易金额", "cp_acct": "对手账号"}
        warnings.append("缺少必需字段: " + "、".join(human.get(m, m) for m in missing) + "，相关规则将无法执行")
    if "balance_after" not in mapping:
        warnings.append("缺少交易后余额字段，快进快出与留存率规则改用时间序推算")

    rows = 0
    skipped_bad_time = 0
    skipped_bad_amount = 0
    skipped_bad_direction = 0
    txns: List[Txn] = []
    seen_ids = set()
    daily_counter = 0
    for raw in reader:
        rows += 1
        if max_rows and rows > max_rows:
            warnings.append(f"数据超过 {max_rows} 行上限，已截断，建议分批筛查")
            break
        get = lambda k: (raw.get(mapping[k]) or "").strip() if k in mapping else ""
        ts = _parse_time(get("ts"))
        if ts is None:
            skipped_bad_time += 1
            continue
        amount = _parse_amount(get("amount"))
        if amount is None:
            skipped_bad_amount += 1
            continue
        direction = _norm_direction(get("direction"), get("amount"))
        if direction is None:
            skipped_bad_direction += 1
            continue
        acct = get("acct")
        if not acct:
            skipped_bad_amount += 1
            continue
        txn_id = get("txn_id") or f"T{rows:08d}"
        if txn_id in seen_ids:
            txn_id = f"{txn_id}-{rows}"
        seen_ids.add(txn_id)
        balance = _parse_amount(get("balance_after"))
        txns.append(
            Txn(
                idx=len(txns),
                txn_id=txn_id,
                ts=ts,
                acct=acct,
                direction=direction,
                amount=amount,
                balance_after=balance,
                cp_acct=get("cp_acct"),
                channel=get("channel") or "未知",
                txn_type=get("txn_type") or "转账",
                ccy=(get("ccy") or "CNY").upper(),
                bank_src=get("bank_src") or "未知",
                bank_cp=get("bank_cp") or "未知",
                cust_id=get("cust_id") or acct,
            )
        )
        if progress and rows % 20000 == 0:
            progress(rows)

    if skipped_bad_time:
        warnings.append(f"交易时间无法解析 {skipped_bad_time} 行，已跳过")
    if skipped_bad_amount:
        warnings.append(f"交易金额/账号缺失或非法 {skipped_bad_amount} 行，已跳过")
    if skipped_bad_direction:
        warnings.append(f"交易方向无法识别 {skipped_bad_direction} 行，已跳过")
    if not txns:
        warnings.append("未解析到有效交易记录")

    by_acct: Dict[str, List[Txn]] = {}
    for t in txns:
        by_acct.setdefault(t.acct, []).append(t)
    for lst in by_acct.values():
        lst.sort(key=lambda x: (x.ts, x.idx))

    stats = {
        "rows": rows,
        "valid": len(txns),
        "accounts": len(by_acct),
        "customers": len({t.cust_id for t in txns}),
        "start": min((t.ts for t in txns), default=None),
        "end": max((t.ts for t in txns), default=None),
        "total_amount": round(sum(t.amount for t in txns), 2),
        "parse_seconds": round(time.time() - t0, 3),
    }
    return DataSet(txns=txns, accounts=by_acct, warnings=warnings, stats=stats, source=source)


def account_labels(ds: DataSet) -> Dict[str, int]:
    """无标签时统一返回 0，便于评估脚本复用。"""
    return {a: 0 for a in ds.accounts}
