"""Property-based and unit tests for compute_unallocated.

Validates: Requirements 3.7
Property: Budget Conservation
"""

from hypothesis import given, settings
import hypothesis.strategies as st

from code.budget import compute_unallocated
from code.models import Allocation


def _make_allocations(amounts: list[float]) -> list[Allocation]:
    return [
        Allocation(ad_variant_id="ad_test", scope_id="scope_test", allocation_usd=amount)
        for amount in amounts
    ]


@st.composite
def budget_and_amounts(draw):
    budget = draw(st.floats(min_value=1.0, max_value=10000.0, allow_nan=False, allow_infinity=False))
    amounts = draw(st.lists(st.floats(min_value=0.0, max_value=budget, allow_nan=False, allow_infinity=False), min_size=0, max_size=10))
    return budget, amounts


@given(data=budget_and_amounts())
@settings(max_examples=500)
def test_budget_conservation_property(data) -> None:
    """Budget Conservation: sum(allocations) + unallocated must equal budget_usd within $0.01.

    Validates: Requirements 3.7
    """
    budget_usd, amounts = data
    allocations = _make_allocations(amounts)
    unallocated = compute_unallocated(budget_usd, allocations)
    total = sum(alloc.allocation_usd for alloc in allocations) + unallocated
    assert abs(total - budget_usd) <= 0.01, (
        f"Conservation violated: allocations={amounts}, unallocated={unallocated}, "
        f"budget={budget_usd}, total={total}, diff={abs(total - budget_usd)}"
    )


# --- Edge-case unit tests ---

def test_zero_allocations() -> None:
    """No allocations: unallocated equals the full budget."""
    result = compute_unallocated(100.0, [])
    assert result == 100.0


def test_single_allocation_exact() -> None:
    """Single allocation equal to budget: unallocated is 0.0."""
    allocations = _make_allocations([100.0])
    result = compute_unallocated(100.0, allocations)
    assert result == 0.0


def test_over_budget_not_clipped() -> None:
    """Allocation exceeding budget: compute_unallocated returns a negative value without clipping."""
    allocations = _make_allocations([150.0])
    result = compute_unallocated(100.0, allocations)
    assert result == -50.0


def test_multiple_allocations() -> None:
    """Multiple allocations: unallocated is budget minus their sum."""
    allocations = _make_allocations([55.0, 110.0])
    result = compute_unallocated(180.0, allocations)
    assert result == 15.0


def test_rounding() -> None:
    """Three allocations summing to 99.99 (via repeating decimal): unallocated rounds to 0.00."""
    allocations = _make_allocations([33.33, 33.33, 33.34])
    result = compute_unallocated(100.0, allocations)
    assert result == 0.00
