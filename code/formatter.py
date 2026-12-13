"""Output formatter: converts CasePlan objects to CSV rows with serialized JSON fields."""

import csv
import json
from typing import Any

from code.models import CasePlan


# Column order matches the spec exactly
_FIELDNAMES = [
    "case_id",
    "allocations_json",
    "unallocated_budget_usd",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
    "rationale",
]


def _compact(obj: Any) -> str:
    """Serialize *obj* to compact JSON (no extra whitespace)."""
    return json.dumps(obj, separators=(",", ":"))


def _serialize_allocations(plan: CasePlan) -> str:
    items = [
        {
            "ad_variant_id": a.ad_variant_id,
            "scope": {"scope_id": a.scope_id},
            "allocation_usd": a.allocation_usd,
        }
        for a in plan.allocations
    ]
    return _compact(items)


def _serialize_decision_metrics(plan: CasePlan) -> str:
    items = []
    for dm in plan.decision_metrics:
        obj: dict[str, Any] = {
            "ad_variant_id": dm.ad_variant_id,
            "scope": {"scope_id": dm.scope_id},
        }
        # Include spend_usd and qualifying_outcomes only when they carry a value
        # (they are Optional; include them always to match the sample output schema)
        obj["spend_usd"] = dm.spend_usd
        obj["qualifying_outcomes"] = dm.qualifying_outcomes
        obj["primary"] = {
            "name": dm.primary.name,
            "value": dm.primary.value,
            "unit": dm.primary.unit,
            "status": dm.primary.status,
        }
        obj["secondary"] = {
            "name": dm.secondary.name,
            "value": dm.secondary.value,
            "unit": dm.secondary.unit,
            "status": dm.secondary.status,
            "operator": dm.secondary.operator,
            "limit": dm.secondary.limit,
            "meets_limit": dm.secondary.meets_limit,
        }
        items.append(obj)
    return _compact(items)


def _serialize_creative_recommendations(plan: CasePlan) -> str:
    items = []
    for cr in plan.creative_recommendations:
        obj: dict[str, Any] = {
            "ad_variant_id": cr.ad_variant_id,
            "element": cr.element,
            "proposed_change": cr.proposed_change,
        }
        # Omit None-valued optional fields per spec ("omit None-valued optional fields OR include them as null")
        if cr.reference is not None:
            obj["reference"] = cr.reference
        if cr.reason is not None:
            obj["reason"] = cr.reason
        if cr.source_id is not None:
            obj["source_id"] = cr.source_id
        items.append(obj)
    return _compact(items)


def _serialize_comparisons(plan: CasePlan) -> str:
    items = []
    for c in plan.comparisons:
        obj: dict[str, Any] = {
            "status": c.status,
            "comparison_id": c.comparison_id,
            "arms": c.arms,
            "varied": c.varied,
            "held_fixed": c.held_fixed,
        }
        # Omit None-valued optional fields
        if c.finding is not None:
            obj["finding"] = c.finding
        if c.decision_rule is not None:
            obj["decision_rule"] = c.decision_rule
        if c.estimated_cost_usd is not None:
            obj["estimated_cost_usd"] = c.estimated_cost_usd
        if c.available_for_test_usd is not None:
            obj["available_for_test_usd"] = c.available_for_test_usd
        if c.fits_budget is not None:
            obj["fits_budget"] = c.fits_budget
        if c.fits_deadline is not None:
            obj["fits_deadline"] = c.fits_deadline
        items.append(obj)
    return _compact(items)


def _serialize_evidence_refs(plan: CasePlan) -> str:
    items = [
        {"source_id": e.source_id, "detail": e.detail}
        for e in plan.evidence_refs
    ]
    return _compact(items)


def plan_to_row(plan: CasePlan) -> dict:
    """Convert a CasePlan to a dict with the eight required CSV columns.

    All ``_json`` fields are compact JSON strings. Empty lists serialize as
    ``"[]"`` (never ``null`` or an empty string). The ``unallocated_budget_usd``
    and ``rationale`` values are returned as-is (float and str respectively).
    """
    return {
        "case_id": plan.case_id,
        "allocations_json": _serialize_allocations(plan),
        "unallocated_budget_usd": plan.unallocated_budget_usd,
        "decision_metrics_json": _serialize_decision_metrics(plan),
        "creative_recommendations_json": _serialize_creative_recommendations(plan),
        "comparisons_json": _serialize_comparisons(plan),
        "evidence_refs_json": _serialize_evidence_refs(plan),
        "rationale": plan.rationale,
    }


def write_output_csv(plans: list[CasePlan], output_path: str) -> None:
    """Write *plans* to a CSV file at *output_path*.

    The file is created (or overwritten) with UTF-8 encoding and Windows-safe
    ``newline=''`` to prevent double line endings. The column order matches the
    spec header exactly.
    """
    with open(output_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=_FIELDNAMES,
            extrasaction="ignore",
            lineterminator="\n",
        )
        writer.writeheader()
        for plan in plans:
            writer.writerow(plan_to_row(plan))
