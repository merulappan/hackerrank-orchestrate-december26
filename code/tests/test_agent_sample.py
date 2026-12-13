import csv,json,os
from pathlib import Path

from code.agent import run_agent
from code.models import CaseContext
from code.tools import get_case_scopes

ROOT=Path(__file__).resolve().parents[2]

def test_agent_handles_all_sample_cases_with_eligible_funded_scopes(monkeypatch):
    monkeypatch.delenv('OPENAI_API_KEY',raising=False)
    with (ROOT/'dataset'/'sample_marketing_requests.csv').open(encoding='utf-8-sig',newline='') as f:
        cases=list(csv.DictReader(f))
    with (ROOT/'dataset'/'sample_output.csv').open(encoding='utf-8-sig',newline='') as f:
        worked={r['case_id']:r for r in csv.DictReader(f)}
    assert len(cases)==37
    for r in cases:
        case=CaseContext(r['case_id'],r['campaign_id'],r['question'],r['as_of'],r['decision_deadline'],float(r['budget_usd']),r['objective'],r['success_event'],float(r['outcome_value_usd']) if r['outcome_value_usd'] else None,float(r['incentive_cost_usd']) if r['incentive_cost_usd'] else None,r['secondary_metric'],r['secondary_operator'],float(r['secondary_limit_pct']))
        plan=run_agent(case)
        eligible={s['scope_id'] for s in get_case_scopes(case.case_id) if int(s['eligible'])==1}
        assert all(a.scope_id in eligible for a in plan.allocations)
        assert abs(sum(a.allocation_usd for a in plan.allocations)+plan.unallocated_budget_usd-case.budget_usd)<=.01
        expected=json.loads(worked[case.case_id]['allocations_json'])
        assert {a.scope_id for a in plan.allocations}=={a['scope']['scope_id'] for a in expected}
        assert abs(plan.unallocated_budget_usd-float(worked[case.case_id]['unallocated_budget_usd']))<=1
        funded={(a.ad_variant_id,a.scope_id) for a in plan.allocations}
        actual_metrics={(m.ad_variant_id,m.scope_id):m for m in plan.decision_metrics}
        reference_metrics={(m['ad_variant_id'],m['scope']['scope_id']):m for m in json.loads(worked[case.case_id]['decision_metrics_json'])}
        for key in funded:
            actual=actual_metrics[key].secondary.meets_limit
            expected_status=reference_metrics[key]['secondary']['meets_limit']
            assert actual==expected_status
