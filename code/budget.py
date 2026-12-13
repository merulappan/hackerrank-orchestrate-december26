"""Budget arithmetic enforcer: computes unallocated budget, enforces caps, and validates conservation."""

from __future__ import annotations

from typing import Optional

from code.models import Allocation


def compute_unallocated(budget_usd: float, allocations: list[Allocation]) -> float:
    """Return budget_usd minus the sum of all allocation amounts, rounded to 2 decimal places.

    Requirements: 3.7
    """
    total_allocated = sum(alloc.allocation_usd for alloc in allocations)
    return round(budget_usd - total_allocated, 2)


def enforce_caps(
    allocations: list[Allocation],
    scope_caps: dict[str, Optional[float]],
    ad_caps: dict[tuple[str, str], Optional[float]],
) -> tuple[list[Allocation], float]:
    """Clip each allocation to the effective cap and return updated allocations plus released amount.

    For each allocation:
    - Scope cap: scope_caps[scope_id] (None = uncapped at scope level).
    - Ad-scope cap: ad_caps[(scope_id, ad_variant_id)] (None = uncapped at ad level).
    - Effective cap: min of whichever caps are not None. If both are None, no cap applies.

    Returns (updated_allocations, released) where released is the total clipped amount.

    Requirements: 2.4, 2.5
    """
    updated: list[Allocation] = []
    total_released = 0.0
    scope_used: dict[str, float] = {}
    ad_used: dict[tuple[str, str], float] = {}

    for alloc in allocations:
        scope_cap: Optional[float] = scope_caps.get(alloc.scope_id)
        ad_cap: Optional[float] = ad_caps.get((alloc.scope_id, alloc.ad_variant_id))

        remaining_scope = None if scope_cap is None else max(0.0, scope_cap-scope_used.get(alloc.scope_id,0.0))
        key=(alloc.scope_id,alloc.ad_variant_id)
        remaining_ad = None if ad_cap is None else max(0.0,ad_cap-ad_used.get(key,0.0))
        active_caps=[alloc.allocation_usd]+[x for x in (remaining_scope,remaining_ad) if x is not None]
        amount=max(0.0,round(min(active_caps),2))
        released=round(alloc.allocation_usd-amount,2)
        total_released=round(total_released+released,2)
        updated.append(Allocation(alloc.ad_variant_id,alloc.scope_id,amount))
        scope_used[alloc.scope_id]=round(scope_used.get(alloc.scope_id,0.0)+amount,2)
        ad_used[key]=round(ad_used.get(key,0.0)+amount,2)

    return updated, total_released


def validate_budget_conservation(
    budget_usd: float,
    allocations: list[Allocation],
    unallocated: float,
) -> None:
    """Raise ValueError if allocations + unallocated differs from budget_usd by more than $0.01.

    Requirements: 3.7
    """
    total_allocated = sum(alloc.allocation_usd for alloc in allocations)
    actual_total = total_allocated + unallocated
    discrepancy = abs(actual_total - budget_usd)

    if discrepancy > 0.01:
        raise ValueError(
            f"Budget conservation violated: sum(allocations)={total_allocated:.2f} + "
            f"unallocated={unallocated:.2f} = {actual_total:.2f}, "
            f"but budget_usd={budget_usd:.2f} "
            f"(discrepancy={discrepancy:.4f} > 0.01)"
        )


def classify_secondary_status(
    reported_on: Optional[str],
    settles_on: Optional[str],
    as_of: str,
    partial_window: bool = False,
) -> str:
    """Classify secondary metric settlement status relative to the as_of cutoff.

    Returns one of: "confirmed", "pending", "unavailable", "partial_window".

    Rules (Requirements: 3.9):
    - reported_on is None                           -> "unavailable"
    - reported_on > as_of                           -> "unavailable"
    - settles_on is not None AND settles_on > as_of -> "pending"
    - otherwise                                     -> "confirmed"

    Pass ``partial_window=True`` when the report exists but its measurement period
    is incomplete at the cutoff. Pending settlement takes precedence.
    """
    if reported_on is None:
        return "unavailable"
    if reported_on > as_of:
        return "unavailable"
    if settles_on is not None and settles_on > as_of:
        return "pending"
    if partial_window:
        return "partial_window"
    return "confirmed"
