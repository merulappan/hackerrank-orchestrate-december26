from code.budget import (compute_unallocated, enforce_caps, validate_budget_conservation,
                         classify_secondary_status)
from code.models import Allocation

def test_caps_clip_to_lower_limit_and_report_release():
    alloc=[Allocation('a','s',90)]
    result,released=enforce_caps(alloc,{'s':70},{('s','a'):40})
    assert result[0].allocation_usd==40 and released==50

def test_scope_and_ad_caps_are_aggregate_across_repeated_allocations():
    alloc=[Allocation('a','s',60),Allocation('b','s',60),Allocation('a','s',10)]
    result,released=enforce_caps(alloc,{'s':100},{('s','a'):65})
    assert [x.allocation_usd for x in result]==[60,40,0]
    assert released==30

def test_budget_conservation():
    alloc=[Allocation('a','s',40)]
    unallocated=compute_unallocated(100,alloc)
    validate_budget_conservation(100,alloc,unallocated)
    assert unallocated==60

def test_secondary_status_cutoff_states():
    assert classify_secondary_status(None,None,'2026-01-01')=='unavailable'
    assert classify_secondary_status('2026-01-02',None,'2026-01-01')=='unavailable'
    assert classify_secondary_status('2026-01-01','2026-01-02','2026-01-01')=='pending'
    assert classify_secondary_status('2026-01-01',None,'2026-01-01',partial_window=True)=='partial_window'
    assert classify_secondary_status('2026-01-01',None,'2026-01-01')=='confirmed'
