"""Canonical Pydantic v2 output contract for HackerRank Orchestrate December 2026."""

from __future__ import annotations

import json
from typing import Any, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, model_validator


MetricStatus = Literal["confirmed", "pending", "unavailable", "partial_window", "projected"]
ComparisonStatus = Literal["analyzed", "proposed"]
SecondaryOperator = Literal["<=", ">=", "<", ">", "=="]

CSV_COLUMNS: tuple[str, ...] = (
    "case_id",
    "allocations_json",
    "unallocated_budget_usd",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
    "rationale",
)


class ScopeRef(BaseModel):
    model_config = ConfigDict(extra="allow")
    scope_id: str


class AllocationItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ad_variant_id: str
    scope: ScopeRef
    allocation_usd: float

    @model_validator(mode="after")
    def _non_negative(self) -> "AllocationItem":
        if self.allocation_usd < 0:
            raise ValueError("allocation_usd must be non-negative")
        return self


class PrimaryMetric(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str
    value: Optional[float] = None
    unit: str
    status: MetricStatus


class SecondaryMetric(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str
    value: Optional[float] = None
    unit: str
    status: MetricStatus
    operator: SecondaryOperator
    limit: float
    meets_limit: Optional[bool] = None
    numerator: Optional[int] = None
    denominator: Optional[int] = None


class DecisionMetricItem(BaseModel):
    model_config = ConfigDict(extra="allow")
    ad_variant_id: str
    scope: ScopeRef
    spend_usd: Optional[float] = None
    qualifying_outcomes: Optional[int] = None
    primary: PrimaryMetric
    secondary: SecondaryMetric


class CreativeRecommendationItem(BaseModel):
    model_config = ConfigDict(extra="allow")
    ad_variant_id: Optional[str] = None
    element: str
    proposed_change: str
    reference: Optional[str] = None
    reason: Optional[str] = None
    source_id: Optional[str] = None


class ComparisonItem(BaseModel):
    model_config = ConfigDict(extra="allow")
    status: ComparisonStatus
    comparison_id: Optional[str] = None
    arms: list[str]
    varied: list[str]
    held_fixed: list[str]
    finding: Optional[str] = None
    decision_rule: Optional[str] = None
    estimated_cost_usd: Optional[float] = None
    available_for_test_usd: Optional[float] = None
    fits_budget: Optional[bool] = None
    fits_deadline: Optional[bool] = None

    @model_validator(mode="after")
    def _check_by_status(self) -> "ComparisonItem":
        if self.status == "analyzed" and not self.comparison_id:
            raise ValueError("analyzed comparison requires comparison_id")
        if self.status == "analyzed" and not self.finding:
            raise ValueError("analyzed comparison requires finding")
        if self.status == "proposed" and self.comparison_id is not None:
            raise ValueError("proposed comparison must have comparison_id=null")
        if self.status == "proposed" and not self.decision_rule:
            raise ValueError("proposed comparison requires decision_rule")
        return self


class EvidenceRefItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str
    detail: str


def _num_out(val: float) -> int | float:
    """Format whole numbers as int when cleanly integral (e.g. 55.0 -> 55)."""
    return int(val) if float(val).is_integer() else round(float(val), 4)


def compact_json(items: list[BaseModel] | list[dict[str, Any]]) -> str:
    """Serialize a list of Pydantic models/dicts to compact single-line JSON."""
    payload = [
        m.model_dump(exclude_none=False) if isinstance(m, BaseModel) else m
        for m in items
    ]
    # Drop optional keys that are None ONLY where appropriate; keep required nulls
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)


class CampaignPlan(BaseModel):
    """Complete structured decision for one marketing_requests.csv row."""

    model_config = ConfigDict(extra="forbid")

    case_id: str
    allocations_json: list[AllocationItem] = Field(default_factory=list)
    unallocated_budget_usd: float
    decision_metrics_json: list[DecisionMetricItem] = Field(default_factory=list)
    creative_recommendations_json: list[CreativeRecommendationItem] = Field(default_factory=list)
    comparisons_json: list[ComparisonItem] = Field(default_factory=list)
    evidence_refs_json: list[EvidenceRefItem] = Field(default_factory=list)
    rationale: str

    @model_validator(mode="after")
    def _non_negative_unallocated(self) -> "CampaignPlan":
        if self.unallocated_budget_usd < -1e-6:
            raise ValueError("unallocated_budget_usd must be non-negative")
        if abs(self.unallocated_budget_usd) < 1e-9:
            self.unallocated_budget_usd = 0.0
        return self

    @classmethod
    def from_csv_row(cls, row: dict[str, Any]) -> "CampaignPlan":
        """Parse one CSV row dictionary (from sample_output.csv or output.csv)."""
        return cls(
            case_id=str(row["case_id"]).strip(),
            allocations_json=json.loads(row["allocations_json"]),
            unallocated_budget_usd=float(row["unallocated_budget_usd"]),
            decision_metrics_json=json.loads(row["decision_metrics_json"]),
            creative_recommendations_json=json.loads(row["creative_recommendations_json"]),
            comparisons_json=json.loads(row["comparisons_json"]),
            evidence_refs_json=json.loads(row["evidence_refs_json"]),
            rationale=str(row["rationale"]),
        )

    def to_csv_row(self) -> dict[str, Any]:
        """Convert to exact 8-column dictionary for output.csv."""
        allocs = [
            {
                "ad_variant_id": a.ad_variant_id,
                "scope": a.scope.model_dump(exclude_none=True),
                "allocation_usd": _num_out(a.allocation_usd),
            }
            for a in self.allocations_json
        ]
        dms = []
        for dm in self.decision_metrics_json:
            d: dict[str, Any] = {
                "ad_variant_id": dm.ad_variant_id,
                "scope": dm.scope.model_dump(exclude_none=True),
            }
            if dm.spend_usd is not None:
                d["spend_usd"] = dm.spend_usd
            if dm.qualifying_outcomes is not None:
                d["qualifying_outcomes"] = dm.qualifying_outcomes
            d["primary"] = dm.primary.model_dump(exclude_none=False)
            d["secondary"] = dm.secondary.model_dump(exclude_none=True)
            # Ensure value and meets_limit stay explicit null when pending/unavailable
            if "value" not in d["secondary"]:
                d["secondary"]["value"] = None
            if "meets_limit" not in d["secondary"]:
                d["secondary"]["meets_limit"] = None
            dms.append(d)

        creatives = [
            c.model_dump(exclude_none=True) | ({"ad_variant_id": None} if c.ad_variant_id is None else {})
            for c in self.creative_recommendations_json
        ]
        comps = []
        for cp in self.comparisons_json:
            c_dict = cp.model_dump(exclude_none=True)
            if cp.status == "proposed":
                c_dict["comparison_id"] = None
            for money_key in ("estimated_cost_usd", "available_for_test_usd"):
                if money_key in c_dict and c_dict[money_key] is not None:
                    c_dict[money_key] = _num_out(c_dict[money_key])
            comps.append(c_dict)

        refs = [r.model_dump() for r in self.evidence_refs_json]

        return {
            "case_id": self.case_id,
            "allocations_json": compact_json(allocs),
            "unallocated_budget_usd": _num_out(self.unallocated_budget_usd),
            "decision_metrics_json": compact_json(dms),
            "creative_recommendations_json": compact_json(creatives),
            "comparisons_json": compact_json(comps),
            "evidence_refs_json": compact_json(refs),
            "rationale": " ".join(self.rationale.split()),
        }


CriticCategory = Literal[
    "secondary_limit",
    "as_of_cutoff",
    "budget_math",
    "eligibility_or_cap",
    "numeric_grounding",
    "creative_citation",
    "comparison_logic",
    "test_feasibility",
    "schema_or_completeness",
]


class CriticIssue(BaseModel):
    """Single defect identified by the Critic LLM when auditing a draft plan."""

    model_config = ConfigDict(extra="forbid")

    category: CriticCategory
    severity: Literal["blocker", "warning"]
    field: str
    description: str
    suggested_fix: str


class CriticVerdict(BaseModel):
    """Structured audit result returned by the Critic LLM (Phase 2)."""

    model_config = ConfigDict(extra="forbid")

    approved: bool
    issues: list[CriticIssue] = Field(default_factory=list)
    summary: str

    @model_validator(mode="after")
    def _blocker_blocks_approval(self) -> "CriticVerdict":
        has_blocker = any(i.severity == "blocker" for i in self.issues)
        if has_blocker and self.approved:
            self.approved = False
        return self


class JudgeVerdict(BaseModel):
    """Structured LLM-as-a-Judge evaluation verdict for one case (Phase 3)."""

    model_config = ConfigDict(extra="forbid")

    case_id: str
    evidence_grounded: bool
    creative_citations_accurate: bool
    comparisons_valid: bool
    question_fully_answered: bool
    overall_pass: bool
    issues: list[str] = Field(default_factory=list)
    verdict_summary: str
