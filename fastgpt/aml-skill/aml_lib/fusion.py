"""风险融合与分级（对应方案表 5-2）。

风险分 = min(100, 规则基础分 + 组合加成 + 模型加成)
- 规则基础分：取该账户命中规则中的最高分（单规则 50 分起，按金额/对手数/窗口加 5–15）；
- 组合加成：命中集散组合 R08 +20；同账户命中 ≥3 条规则 +10；
- 模型加成：无监督异常分 ≥90 分位 +10、≥97 分位 +20；
- 仅模型命中：封顶 69 分，且不计入正式告警（仅在摘要中提示，避免模型噪声污染规则精度）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

from .baseline import MIN_CONFIDENCE, profile_accounts
from .dataio import DataSet, Txn
from .features import FeatureBundle
from .params import Params
from .rules import Evidence, RuleRun

LEVEL_HIGH = "高"
LEVEL_MEDIUM = "中"
LEVEL_LOW = "低"

SUGGESTIONS = {
    "R01": "核实收款账户与账户主体的关系，确认是否为代持、出租出借账户；调取大额转出前的资金来源凭证。",
    "R02": "核实资金归集目的与业务背景；对上游多个转入账户做关联分析，排查是否为归集账户。",
    "R03": "需以合规核查为前提：核查现金来源与拆分动机，按现行制度和内部流程核查是否需补报大额交易，并评估是否需提交可疑交易报告。",
    "R04": "核实账户控制权是否发生变更（出租、出借、买卖），重评客户风险等级并加强客户身份识别。",
    "R05": "核查过手资金是否对应真实经营/劳务背景，关注是否为过渡账户或被用于资金清洗通道。",
    "R06": "核查环内各账户实际控制人及交易背景，评估是否存在虚增交易、资金回流或自我交易。",
    "R07": "核查多层转移的业务实质，识别最终受益所有人；对中间层账户做开户资料与职业收入匹配性核查。",
    "R08": "核实集中转入后分散转出的交易背景（代收代付、货款分发等），要求客户提供资金来源与用途说明。",
    "R09": "核查是否同一控制人控制的账户群，关注通过互转制造流水、虚增交易规模的嫌疑。",
    "R10": "核查现金存取来源与用途，现金交易占比异常升高需加强尽职调查并留存核查记录。",
    "R11": "核查跨行跨币种交易的真实需求与汇率损失合理性，关注无经济背景的币种转换。",
    "R12": "重新核实近期大额交易背景，补充收集客户职业、收入与资产状况材料，必要时重评风险等级。",
}

# 结构类规则：证明资金流向被刻意构造（成环 / 多层接力 / 双向对倒 / 集群接力过账）。
# 命中这些规则时，"正常经营"只能解释资金来源合理，解释不了资金成环，禁止降分与打标。
# R13（集群接力过账，2026-11 WP-8 新增）：微型户团伙接力的结构证据与 R06/R07/R09
# 同性质，命中即禁止画像降分；契约同步（tests/test_profiles.py 断言 +
# docs/监管映射.md + 问题台账）已按 lead 仲裁一并处理。
STRUCTURAL_RULE_IDS = frozenset({"R06", "R07", "R09", "R13"})

# 互斥约束（T1）：分散转出 / 快进快出 / 循环 / 群组对倒 同时命中两条及以上，
# 说明资金被刻意拆分、过手或成环，"工资代发""家庭互转"等画像只能解释资金来源合理，
# 解释不了这种结构，此时一律禁止降分（否则真实业务中的跑分账户会被当正常户豁免）。
DOWNGRADE_MUTEX_RULES = frozenset({"R01", "R05", "R06", "R09"})

# T4：闭环成员加成。R06 命中完整闭环时，环上每个账户 +12 分。
CYCLE_MEMBER_BONUS = 12

PATTERN_TAG = {
    "R01": "分散转出",
    "R02": "集中转入",
    "R03": "阈值规避",
    "R04": "睡眠户激活",
    "R05": "快进快出",
    "R06": "循环转账",
    "R07": "多层接力",
    "R08": "集散组合",
    "R09": "群组对倒",
    "R10": "现金通道",
    "R11": "跨行跨币种",
    "R12": "基线偏离",
}


@dataclass
class AccountAlert:
    account: str
    risk_score: int
    risk_level: str
    evidences: List[Evidence]
    model_percentile: float = 0.0
    model_bonus: int = 0
    combo_bonus: int = 0
    suggestions: List[str] = field(default_factory=list)
    txns: List[Txn] = field(default_factory=list)
    cust_id: str = ""
    # 疑似正常经营标注（baseline 画像命中时填入；未命中为 None）
    normal_context: Optional[dict] = None
    # 降分前的原始风险分：先按它截断、再按降分后分数排序展示，避免降分账户被挤出列表
    rank_score: int = 0

    @property
    def rule_ids(self) -> List[str]:
        return [e.rule_id for e in self.evidences]

    @property
    def patterns(self) -> List[str]:
        return [PATTERN_TAG.get(e.rule_id, e.rule_name) for e in self.evidences]


def downgrade_block_reason(evs: Sequence[Evidence], p: Params) -> Optional[str]:
    """T1：判断该账户是否因结构性证据而禁止「疑似正常经营」降分。

    返回 None 表示允许降分；否则返回禁止原因（写入证据链，便于复核）。
    判据（三者任一命中即禁止）：
    1. 命中结构类规则 R06/R07/R09（资金成环、多层接力、双向对倒）；
    2. 互斥规则集 R01/R05/R06/R09 中命中 ≥2 条（拆分 + 过手等组合形态）；
    3. 存在快出比例 ρ ≥ params.fast_out_ratio 的 R05 证据（默认 80%）。
    降分只允许用于「单一弱规则命中且无结构性证据」的账户。
    """
    ids = [e.rule_id for e in evs]
    structural = sorted(set(ids) & STRUCTURAL_RULE_IDS)
    if structural:
        return f"命中结构类规则 {'/'.join(structural)}，禁止降分"
    mutex = sorted(set(ids) & DOWNGRADE_MUTEX_RULES)
    if len(mutex) >= 2:
        return f"同时命中互斥规则 {'/'.join(mutex)}（≥2 条），禁止降分"
    if len(ids) > 1:
        return f"命中 {len(ids)} 条规则（非单一弱规则），禁止降分"
    for e in evs:
        if e.rule_id == "R05":
            ratio = float(e.metrics.get("ratio") or 0.0)
            if ratio >= p.fast_out_ratio:
                return f"窗口快出比例 {ratio:.0%} ≥ {p.fast_out_ratio:.0%}，禁止降分"
    return None


def fuse(ds: DataSet, bundle: FeatureBundle, rule_run: RuleRun, p: Params,
         return_meta: bool = False):
    by_acct = rule_run.by_account()
    # 正常经营画像：全量计算（疑似熟人互转组需要全行关系网），但只有已命中规则的账户会被取用
    profiles = profile_accounts(bundle, p)
    alerts: List[AccountAlert] = []
    for acct, evs in by_acct.items():
        if not evs:
            continue
        evs = sorted(evs, key=lambda e: -e.score)
        base = max(e.score for e in evs)
        combo = 0
        if any(e.rule_id == "R08" for e in evs):
            combo += 20
        if any(e.rule_id == "R06" for e in evs):
            # T4：闭环成员加成。环形证据分散在环上 3 个账户，单户基础分被摊薄，
            # 逐户给 +12 分补偿「闭环成员」身份，使参与户稳定进入告警区；
            # 分数仍由 min(100, …) 封顶，recompute 侧须同步此常量。
            combo += CYCLE_MEMBER_BONUS
        if len(evs) >= 3:
            combo += 10

        pct = bundle.anomaly.get(acct, 0.0)
        model_bonus = 0
        if pct >= p.model_percentile_high:
            model_bonus = 20
        elif pct >= p.model_percentile_low:
            model_bonus = 10

        score = min(100, base + combo + model_bonus)
        # 门槛真实生效（W-11）：分数严格低于 min_alert_score 的账户不进入告警集合。
        # 梯度回归见 tests/test_rule_regression.py；参数保留在配置与报告中，不是装饰开关。
        if score < p.min_alert_score:
            continue

        # 误判抑制：先用原分数通过阈值（保证"降分后仍在告警列表里"），再按画像下调分数并标注。
        # 最低保留 40 分，账户不会因降分被删除；规则证据本身不做任何修改。
        rank_score = score                  # 降分前原始分，截断排序用
        normal_context: Optional[dict] = None
        prof = profiles.get(acct)
        # T1：互斥约束。结构性证据（成环/对倒/拆分+过手组合/高快出比例）在场时，
        # 「工资代发」「家庭互转」等画像只能解释资金来源，不能解释结构，禁止降分。
        block_reason = downgrade_block_reason(evs, p)
        if prof is not None and prof.confidence >= MIN_CONFIDENCE and block_reason is None:
            score = max(40, score - prof.suggested_adjustment)
            normal_context = {
                "kind": prof.kind,
                "reasons": list(prof.reasons),
                "confidence": prof.confidence,
                "adjustment": prof.suggested_adjustment,
            }
        level = LEVEL_HIGH if score >= 80 else LEVEL_MEDIUM if score >= 60 else LEVEL_LOW

        suggestions: List[str] = []
        for e in evs:
            s = SUGGESTIONS.get(e.rule_id)
            if s and s not in suggestions:
                suggestions.append(s)

        txns: List[Txn] = []
        seen = set()
        for e in evs:
            for t in e.txns:
                if t.txn_id not in seen:
                    seen.add(t.txn_id)
                    txns.append(t)
        txns.sort(key=lambda t: t.ts)
        cust = next((t.cust_id for t in ds.accounts.get(acct, [])), "")
        alerts.append(AccountAlert(
            account=acct, risk_score=score, risk_level=level, evidences=evs,
            model_percentile=pct, model_bonus=model_bonus, combo_bonus=combo,
            suggestions=suggestions, txns=txns[:12], cust_id=cust,
            normal_context=normal_context, rank_score=rank_score,
        ))

    # 先按原始分截断（降分账户不会因分数下调被机器销案），再按降分后分数排序展示。
    alerts.sort(key=lambda a: (-a.rank_score, -len(a.evidences), a.account))
    candidate_total = len(alerts)
    # max_alerts=0 明确定义为“不输出告警”；负数同样按 0 处理，不再用 max(1, …) 抬升下限。
    limit = max(0, int(p.max_alerts))
    alerts = alerts[:limit]
    alerts.sort(key=lambda a: (-a.risk_score, -len(a.evidences), a.account))
    if return_meta:
        return alerts, {
            "candidate_total": candidate_total,
            "returned": len(alerts),
            "truncated": candidate_total > len(alerts),
        }
    return alerts


def model_only_accounts(bundle: FeatureBundle, rule_run: RuleRun, p: Params) -> List[Dict[str, object]]:
    """仅模型命中、无规则支撑的账户：封顶 69 分，单独提示不计入告警。"""
    hit = set(rule_run.by_account())
    out: List[Dict[str, object]] = []
    for acct, pct in sorted(bundle.anomaly.items(), key=lambda kv: -kv[1]):
        if acct in hit or pct < p.model_percentile_high:
            continue
        out.append({"account": acct, "model_percentile": pct,
                    "risk_score": min(p.model_only_cap, 50 + 19),
                    "note": "仅无监督异常分命中，无规则证据支撑，仅作线索提示"})
    return out[:50]
