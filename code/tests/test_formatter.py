import json
import csv
from code.formatter import plan_to_row
from code.models import CasePlan

def test_empty_plan_serializes_contract_arrays():
    row=plan_to_row(CasePlan('case_x',100,unallocated_budget_usd=100))
    assert list(row)==['case_id','allocations_json','unallocated_budget_usd','decision_metrics_json','creative_recommendations_json','comparisons_json','evidence_refs_json','rationale']
    for key in ('allocations_json','decision_metrics_json','creative_recommendations_json','comparisons_json','evidence_refs_json'):
        assert json.loads(row[key])==[]
    assert row['unallocated_budget_usd']==100

def test_csv_writer_emits_exact_header_and_one_row(tmp_path):
    from code.formatter import write_output_csv
    path=tmp_path/'out.csv'
    write_output_csv([CasePlan('case_x',25,unallocated_budget_usd=25)],str(path))
    with path.open(encoding='utf-8',newline='') as f:
        rows=list(csv.DictReader(f))
    assert len(rows)==1 and rows[0]['case_id']=='case_x'
    assert list(rows[0])==['case_id','allocations_json','unallocated_budget_usd','decision_metrics_json','creative_recommendations_json','comparisons_json','evidence_refs_json','rationale']
    assert b'\r\n' not in path.read_bytes()
