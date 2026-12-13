import csv
from pathlib import Path
from code.evaluation.evaluator import evaluate

ROOT=Path(__file__).resolve().parents[2]

def test_evaluator_writes_one_passing_verdict_for_each_sample_request():
    # Run the evaluator against the supplied worked plans and sample request IDs.
    verdicts=evaluate(ROOT/'dataset'/'sample_output.csv',ROOT/'dataset'/'sample_marketing_requests.csv')
    with (ROOT/'dataset'/'sample_marketing_requests.csv').open(encoding='utf-8-sig',newline='') as f:
        expected={r['case_id'] for r in csv.DictReader(f)}
    assert len(verdicts)==37
    assert {case for case,_,_ in verdicts}==expected
    assert all(label=='pass' for _,label,_ in verdicts), [(case,errs) for case,label,errs in verdicts if label!='pass']
