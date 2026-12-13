"""Run the planner for every scored request and write the root output.csv."""
from __future__ import annotations

import csv
import logging
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT=Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0,str(ROOT))

from code.agent import run_agent
from code.budget import compute_unallocated, enforce_caps, validate_budget_conservation
from code.formatter import write_output_csv
from code.models import Allocation, CaseContext

logging.basicConfig(level=os.getenv('LOG_LEVEL','INFO'))
try:
    from dotenv import load_dotenv
    load_dotenv(ROOT/'.env')
except ImportError:
    pass

def _optional_float(value):
    return float(value) if value not in (None,'') else None

def load_cases(path: Path) -> list[CaseContext]:
    with path.open(encoding='utf-8-sig',newline='') as f:
        return [CaseContext(row['case_id'],row['campaign_id'],row['question'],row['as_of'],row['decision_deadline'],float(row['budget_usd']),row['objective'],row['success_event'],_optional_float(row.get('outcome_value_usd')),_optional_float(row.get('incentive_cost_usd')),row['secondary_metric'],row['secondary_operator'],float(row['secondary_limit_pct'])) for row in csv.DictReader(f)]

def _process(case):
    from code.tools import get_case_scopes, get_ad_limits, get_ad_details
    plan=run_agent(case)
    scopes={s['scope_id']:s for s in get_case_scopes(case.case_id) if int(s.get('eligible') or 0)==1}
    ads={x['ad_id']:x for x in get_ad_details(list({a.ad_variant_id for a in plan.allocations}))}
    metric_index={(m.ad_variant_id,m.scope_id):m for m in plan.decision_metrics}
    plan.allocations=[a for a in plan.allocations if a.scope_id in scopes
        and ads.get(a.ad_variant_id,{}).get('campaign_id')==case.campaign_id
        and metric_index.get((a.ad_variant_id,a.scope_id)) is not None
        and metric_index[(a.ad_variant_id,a.scope_id)].secondary.meets_limit is True
        and metric_index[(a.ad_variant_id,a.scope_id)].primary.status in ('confirmed','projected')]
    scope_caps={k:(float(v['max_spend_usd']) if v.get('max_spend_usd') is not None else None) for k,v in scopes.items()}
    ad_caps={}
    metric_index={(m.ad_variant_id,m.scope_id):m for m in plan.decision_metrics}
    for a in plan.allocations:
        lim=get_ad_limits(a.scope_id,a.ad_variant_id,case.as_of)
        if lim:
            vals=[v for v in (lim.get('max_spend_usd'),) if v is not None]
            ad_caps[(a.scope_id,a.ad_variant_id)]=min(map(float,vals)) if vals else None
            metric=metric_index.get((a.ad_variant_id,a.scope_id))
            if lim.get('remaining_capacity') is not None and metric and metric.spend_usd and metric.qualifying_outcomes:
                capacity_spend=float(lim['remaining_capacity'])*float(metric.spend_usd)/int(metric.qualifying_outcomes)
                a.allocation_usd=min(a.allocation_usd,capacity_spend)
    plan.allocations,_=enforce_caps(plan.allocations,scope_caps,ad_caps)
    plan.allocations=[a for a in plan.allocations if a.allocation_usd>0]
    # Trim any excess request-level budget deterministically; conserve the full budget.
    total=sum(a.allocation_usd for a in plan.allocations)
    if total>case.budget_usd:
        excess=total-case.budget_usd
        for a in reversed(plan.allocations):
            cut=min(excess,a.allocation_usd); a.allocation_usd=round(a.allocation_usd-cut,2); excess=round(excess-cut,2)
            if excess<=0: break
        plan.allocations=[a for a in plan.allocations if a.allocation_usd>0]
    plan.unallocated_budget_usd=compute_unallocated(case.budget_usd,plan.allocations)
    validate_budget_conservation(case.budget_usd,plan.allocations,plan.unallocated_budget_usd)
    return plan

def main(input_path: str|Path|None=None, output_path: str|Path|None=None):
    from code.agent import reset_usage
    from code.tools import reset_api_usage
    reset_usage(); reset_api_usage()
    cases=load_cases(Path(input_path) if input_path else ROOT/'dataset'/'marketing_requests.csv')
    workers=max(1,int(os.getenv('CONCURRENCY','5')))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        plans=list(pool.map(_process,cases))
    out=Path(output_path) if output_path else ROOT/'output.csv'
    write_output_csv(plans,str(out))
    report=ROOT/'code'/'evaluation'/'usage_report.md'
    from code.agent import get_usage
    from code.tools import get_api_usage
    usage=get_usage()+get_api_usage()
    by_model={}
    for item in usage:
        key=(item['provider'],item['model']); agg=by_model.setdefault(key,{'calls':0,'input':0,'output':0})
        agg['calls']+=item['calls']; agg['input']+=item['input_tokens']; agg['output']+=item['output_tokens']
    input_rate=float(os.getenv('OPENAI_INPUT_USD_PER_1M','0'))
    output_rate=float(os.getenv('OPENAI_OUTPUT_USD_PER_1M','0'))
    lines=['# Token usage and cost','',f'Requests: {len(cases)}','', '| Provider | Model | Calls | Input tokens | Output tokens | Total tokens | Estimated cost (USD) |','|---|---|---:|---:|---:|---:|---:|']
    total_in=total_out=total_calls=0; total_cost=0.0
    if not by_model: lines.append('| none | none | 0 | 0 | 0 | 0 | 0.00 |')
    for (provider,model),v in sorted(by_model.items()):
        cost=(v['input']*input_rate+v['output']*output_rate)/1_000_000
        total_calls+=v['calls']; total_in+=v['input']; total_out+=v['output']; total_cost+=cost
        lines.append(f"| {provider} | {model} | {v['calls']} | {v['input']} | {v['output']} | {v['input']+v['output']} | {cost:.6f} |")
    lines += ['',f'Total API calls: {total_calls}',f'Total tokens: {total_in+total_out}',f'Average tokens per request: {(total_in+total_out)/len(cases) if cases else 0:.2f}',f'Estimated total cost: ${total_cost:.6f}',f'Estimated cost per request: ${total_cost/len(cases) if cases else 0:.6f}', '',f'Cost rates: input ${input_rate:g}/1M tokens, output ${output_rate:g}/1M tokens. Set `OPENAI_INPUT_USD_PER_1M` and `OPENAI_OUTPUT_USD_PER_1M` to the actual rates for the selected model; zero means unconfigured. No credentials are recorded.']
    report.write_text('\n'.join(lines)+'\n',encoding='utf-8',newline='\n')
    logging.info('Wrote %d plans to %s',len(plans),out)
    return plans

if __name__=='__main__': main()
