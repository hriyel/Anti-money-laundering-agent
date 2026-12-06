"""参数与配置。

所有阈值集中在 Params 中，便于现场演示时通过参数覆盖（如窗口 24h→48h）。
"""
from __future__ import annotations

from dataclasses import dataclass, asdict, replace


# 12 类异常模式（规则 → 模式名，用于报告与分模式召回）
PATTERN_NAMES = {
    "R01": "Fan-Out 分散转出",
    "R02": "Fan-In 集中转入",
    "R03": "Structured 阈值规避",
    "R04": "Dormant 睡眠户激活",
    "R05": "Fast-In-Out 快进快出",
    "R06": "Cycle 循环转账",
    "R07": "Stack 多层接力",
    "R08": "Scatter-Gather 集散组合",
    "R09": "Bipartite 固定群组对倒",
    "R10": "Cash 现金通道异常",
    "R11": "Cross-Border/FX 跨行跨币种",
    "R12": "Baseline-Deviation 行为基线偏离",
    "R13": "Cluster-Relay 集群接力过账",
}


@dataclass
class Params:
    # 窗口与金额（对应方案表 4-2）
    window_hours: int = 24
    min_counterparties: int = 5
    amount_threshold: float = 100000.0
    cash_threshold: float = 50000.0
    transfer_threshold: float = 500000.0
    # 时间结构
    dormant_days: int = 90
    fast_out_hours: int = 24
    # 窗口转出 / 窗口累计非现金转入。real_120k 实测真案最低 0.96、误报最高 0.877，
    # 取间隙中点 0.9；medium 档下调 0.1 后为 0.8，仍覆盖旧口径。
    fast_out_ratio: float = 0.9
    spike_multiple: float = 5.0
    evade_window_days: int = 7
    # 图
    cycle_max_len: int = 6
    chain_max_len: int = 5
    group_window_days: int = 7
    # 基线
    baseline_days: int = 90
    # 输出控制
    sensitivity: str = "medium"          # low / medium / high
    # T3：真实分布（可疑占比 ≈1%）下 20 个名额对应队列召回仅 0.53，漏检全部落在 50–54 分段，
    # 原因是 Top-N 截断而非规则失灵。默认配额 20→60，使 50 分以上的全部候选进入人工队列。
    # 门槛保持 50：模板报告与现场演示（data/live.csv 1,199 笔 / 57 户 / 9 告警）依赖该值，
    # 实测 real_120k 在 50 分 + 60 条下仍 FN=0、R=1.000；同时抬高门槛会把这批 50–54 分账户
    # 重新挤出队列，与「补回漏检」的目标相反。
    # eval/evaluate.py 用 overrides 把两者拉满（max_alerts=10000, min_alert_score=1）评测，
    # 故此处只影响演示/生产默认体验，不影响评测口径。
    max_alerts: int = 60
    min_amount_for_graph: float = 20000.0  # 图规则只看有意义的金额
    output_language: str = "zh"
    seed: int = 20261120
    # 融合
    rule_base_score: int = 50
    model_percentile_low: float = 90.0
    model_percentile_high: float = 97.0
    model_only_cap: int = 69
    min_alert_score: int = 50          # T3：保持 50（演示契约 + 补回 50–54 分段漏检，见上）

    def as_dict(self) -> dict:
        return asdict(self)

    def with_overrides(self, overrides: dict) -> "Params":
        """只接受已知字段；未知字段抛 ValueError 由调用方转成 warnings。"""
        unknown = [k for k in overrides if k not in self.as_dict()]
        if unknown:
            raise ValueError("未知参数: " + ", ".join(unknown))
        return replace(self, **{k: _coerce(v, getattr(self, k)) for k, v in overrides.items()})

    def with_sensitivity(self, level: str) -> "Params":
        """灵敏度预设：high 更宽松（多报）、low 更严格（少报）。"""
        level = (level or "medium").lower()
        if level not in ("low", "medium", "high"):
            raise ValueError("sensitivity 必须是 low/medium/high")
        if level == "medium":
            return replace(self, sensitivity="medium")
        if level == "high":
            return replace(
                self,
                sensitivity="high",
                min_counterparties=max(3, self.min_counterparties - 1),
                amount_threshold=round(self.amount_threshold * 0.7, 2),
                fast_out_ratio=max(0.5, self.fast_out_ratio - 0.1),
                spike_multiple=max(3.0, self.spike_multiple * 0.7),
            )
        return replace(
            self,
            sensitivity="low",
            min_counterparties=self.min_counterparties + 2,
            amount_threshold=round(self.amount_threshold * 1.5, 2),
            fast_out_ratio=min(0.95, self.fast_out_ratio + 0.05),
            spike_multiple=self.spike_multiple * 1.3,
        )


def _coerce(value, default):
    if isinstance(default, bool):
        return bool(value)
    if isinstance(default, int) and not isinstance(default, bool):
        return int(value)
    if isinstance(default, float):
        return float(value)
    return str(value)


# FastGPT 调参示例：现场把窗口从 24 小时改成 48 小时
DEMO_OVERRIDE = {"window_hours": 48, "fast_out_hours": 48}
