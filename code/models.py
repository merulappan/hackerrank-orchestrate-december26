"""Data models for the ad budget allocation agent.

All dataclasses used across tools, agent, budget enforcer, and formatter.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class CaseContext:
    """One marketing request parsed from marketing_requests.csv."""

    case_id: str
    campaign_id: str
    question: str
    as_of: str               # ISO date string YYYY-MM-DD
    decision_deadline: str
    budget_usd: float
    objective: str           # cost_per_outcome | max_confirmed_outcomes | net_value
    success_event: str
    outcome_value_usd: Optional[float]
    incentive_cost_usd: Optional[float]
    secondary_metric: str
    secondary_operator: str  # <= | >=
    secondary_limit_pct: float


@dataclass
class MetricResult:
    """Primary metric measurement for one ad-scope pair."""

    name: str
    value: Optional[float]
    unit: str
    status: str  # confirmed | pending | unavailable | partial_window | projected


@dataclass
class SecondaryMetricResult(MetricResult):
    """Secondary metric measurement with its constraint fields."""

    operator: str           # <= | >=
    limit: float
    meets_limit: Optional[bool]  # True=pass, False=fail, None=unknown


@dataclass
class Allocation:
    """A recommended spend for one ad variant in one scope."""

    ad_variant_id: str
    scope_id: str
    allocation_usd: float


@dataclass
class DecisionMetric:
    """Full metric summary for one ad-scope pair included in the plan."""

    ad_variant_id: str
    scope_id: str
    spend_usd: Optional[float]
    qualifying_outcomes: Optional[int]
    primary: MetricResult
    secondary: SecondaryMetricResult


@dataclass
class CreativeRec:
    """One creative recommendation or proposed change."""

    ad_variant_id: Optional[str]  # None for a new idea with no base variant
    element: str
    proposed_change: str
    reference: Optional[str]
    reason: Optional[str]
    source_id: Optional[str]


@dataclass
class Comparison:
    """An analyzed or proposed A/B test."""

    status: str                       # analyzed | proposed
    comparison_id: Optional[str]
    arms: list[str] = field(default_factory=list)
    varied: list[str] = field(default_factory=list)
    held_fixed: list[str] = field(default_factory=list)
    finding: Optional[str] = None           # for analyzed comparisons
    decision_rule: Optional[str] = None     # for proposed comparisons
    estimated_cost_usd: Optional[float] = None
    available_for_test_usd: Optional[float] = None
    fits_budget: Optional[bool] = None
    fits_deadline: Optional[bool] = None


@dataclass
class EvidenceRef:
    """A citation linking a source record to what it supports."""

    source_id: str
    detail: str


@dataclass
class CasePlan:
    """The agent's complete output for one case."""

    case_id: str
    budget_usd: float
    allocations: list[Allocation] = field(default_factory=list)
    unallocated_budget_usd: float = 0.0
    decision_metrics: list[DecisionMetric] = field(default_factory=list)
    creative_recommendations: list[CreativeRec] = field(default_factory=list)
    comparisons: list[Comparison] = field(default_factory=list)
    evidence_refs: list[EvidenceRef] = field(default_factory=list)
    rationale: str = ""
