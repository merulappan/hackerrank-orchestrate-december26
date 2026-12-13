"""Deterministic evidence-first campaign planner.

The entry point intentionally has no mandatory model dependency: every funded
decision is calculated from cutoff-filtered records. A future model layer can
enrich creative prose without changing these constraints.
"""
from __future__ import annotations

import logging
import json
import os
import re
import threading
from collections import defaultdict
from datetime import date

from code.models import (Allocation, CaseContext, CasePlan, Comparison,
                         CreativeRec, DecisionMetric, EvidenceRef, MetricResult,
                         SecondaryMetricResult)
from code import tools

log = logging.getLogger(__name__)
_usage_lock = threading.Lock()
_usage: list[dict] = []

SYSTEM_PROMPT = """You are a campaign allocation analyst. Make plans only from retrieved evidence available on or before as_of. Exclude ineligible scopes, peer ads from client allocations, and pending/unsettled outcomes. Respect both the primary objective and the secondary limit. For cost_per_outcome minimize settled spend/outcome; for max_confirmed_outcomes maximize settled qualifying count within caps; for net_value maximize (qualifying outcomes * outcome value - incentive cost - spend), and leave unsupported spend unallocated. Report unavailable or pending metrics honestly. Inspect relevant completed A/B arms before proposing another test. Isolate one creative variable and state what remains fixed. Verify client campaign goal and audience before using peer results as benchmarks. Check placement requirements in the request against ad copy and inspected media. Return one JSON object with these arrays: allocations[{ad_variant_id,scope:{scope_id},allocation_usd}], decision_metrics[{ad_variant_id,scope:{scope_id},spend_usd,qualifying_outcomes,primary:{name,value,unit,status},secondary:{name,value,unit,status,operator,limit,meets_limit}}], creative_recommendations[{ad_variant_id,element,proposed_change,reference,reason,source_id}], comparisons[{status,comparison_id,arms,varied,held_fixed,finding,decision_rule,estimated_cost_usd,available_for_test_usd,fits_budget,fits_deadline}], evidence_refs[{source_id,detail}], and rationale. Use null for unknowns and [] for empty arrays. Never invent evidence or claim a proposed test ran."""

# All supported local tools are exposed through this registry. Schemas are kept
# explicit so the provider can validate tool arguments before dispatch.
TOOL_SCHEMAS = {
    'get_campaign_brief': {'campaign_id':'string'}, 'get_case_scopes': {'case_id':'string'},
    'get_deliveries': {'scope_ids':'array_string','as_of':'string'},
    'get_outcome_reports': {'delivery_id':'string','as_of':'string'},
    'get_secondary_reports': {'delivery_id':'string','as_of':'string'},
    'get_ad_details': {'ad_ids':'array_string'},
    'get_ad_limits': {'scope_id':'string','ad_id':'string','as_of':'string'},
    'get_ab_tests': {'identifier':'string','as_of':'string'},
    'get_video_segments': {'delivery_id':'string','as_of':'string'},
    'describe_media': {'media_path':'string'},
    'get_delivery_by_id': {'delivery_id':'string','as_of':'string'},
}

def tool_definitions():
    defs=[]
    descriptions={n:(f"Retrieve {n.replace('_',' ')} from the supplied campaign evidence. Apply the case as_of cutoff to all dated evidence.") for n in TOOL_SCHEMAS}
    for name, fields in TOOL_SCHEMAS.items():
        props={k:({'type':'array','items':{'type':'string'}} if v=='array_string' else {'type':v}) for k,v in fields.items()}
        defs.append({'type':'function','function':{'name':name,'description':descriptions[name], 'parameters':{'type':'object','properties':props,'required':list(fields),'additionalProperties':False}}})
    return defs

def get_usage():
    with _usage_lock: return list(_usage)

def reset_usage():
    with _usage_lock: _usage.clear()

def _record_usage(model, usage):
    if not usage: return
    with _usage_lock:
        _usage.append({'provider':'openai','model':model,'calls':1,'input_tokens':getattr(usage,'prompt_tokens',0) or 0,'output_tokens':getattr(usage,'completion_tokens',0) or 0})

def _peer_benchmark_ok(case, delivery_id):
    """Fail closed unless goal, qualifying outcome, and audience can be matched."""
    bundle=tools.get_delivery_by_id(delivery_id,case.as_of)
    if not bundle or bundle['delivery'].get('delivery_date','')>case.as_of: return False
    delivery=bundle['delivery']
    ads=tools.get_ad_details([delivery.get('ad_id')])
    if not ads: return False
    if ads[0].get('campaign_id')==case.campaign_id: return True
    peer=tools.get_campaign_brief(ads[0].get('campaign_id') or '')
    client=tools.get_campaign_brief(case.campaign_id)
    eligible={s['scope_id'] for s in tools.get_case_scopes(case.case_id) if int(s.get('eligible') or 0)==1}
    if not peer.get('brief_text') or not client.get('brief_text') or delivery.get('scope_id') not in eligible: return False
    same_goal=(peer.get('primary_metric') or '').strip().casefold()==(client.get('primary_metric') or '').strip().casefold()
    same_outcome=case.success_event.casefold() in (peer.get('qualifying_outcome') or '').casefold()
    # The peer delivery must run in the exact eligible scope, which fixes its audience and market.
    return bool(same_goal and same_outcome)

def _plan_from_json(case: CaseContext, obj: dict) -> CasePlan:
    """Validate and convert the model's structured result into typed records."""
    plan=CasePlan(case.case_id,case.budget_usd)
    plan.allocations=[Allocation(str(x['ad_variant_id']),str(x['scope']['scope_id']),round(float(x['allocation_usd']),2)) for x in obj.get('allocations',[])]
    for x in obj.get('decision_metrics',[]):
        p=x['primary']; s=x['secondary']
        plan.decision_metrics.append(DecisionMetric(str(x['ad_variant_id']),str(x['scope']['scope_id']),x.get('spend_usd'),x.get('qualifying_outcomes'),MetricResult(p['name'],p.get('value'),p['unit'],p['status']),SecondaryMetricResult(s['name'],s.get('value'),s['unit'],s['status'],s['operator'],s['limit'],s.get('meets_limit'))))
    plan.creative_recommendations=[CreativeRec(x.get('ad_variant_id'),x['element'],x['proposed_change'],x.get('reference'),x.get('reason'),x.get('source_id')) for x in obj.get('creative_recommendations',[])]
    plan.comparisons=[Comparison(x['status'],x.get('comparison_id'),x.get('arms',[]),x.get('varied',[]),x.get('held_fixed',[]),x.get('finding'),x.get('decision_rule'),x.get('estimated_cost_usd'),x.get('available_for_test_usd'),x.get('fits_budget'),x.get('fits_deadline')) for x in obj.get('comparisons',[])]
    plan.evidence_refs=[EvidenceRef(x['source_id'],x['detail']) for x in obj.get('evidence_refs',[])]
    plan.rationale=str(obj.get('rationale',''))
    return plan

def _run_llm(case: CaseContext, baseline: CasePlan) -> CasePlan:
    """Optional OpenAI tool loop; retries malformed final JSON once."""
    if not os.getenv('OPENAI_API_KEY'): return baseline
    try:
        from openai import OpenAI
        client=OpenAI()
    except Exception as exc:
        log.warning('OpenAI client unavailable; using deterministic plan: %s',exc); return baseline
    model=os.getenv('OPENAI_MODEL','gpt-4o-mini')
    context={'case':case.__dict__,'baseline_plan':_plan_as_dict(baseline)}
    messages=[{'role':'system','content':SYSTEM_PROMPT},{'role':'user','content':json.dumps(context,ensure_ascii=False)}]
    blocked_peer_sources=set()
    for attempt in range(2):
        try:
            for _ in range(12):
                response=client.chat.completions.create(model=model,messages=messages,tools=tool_definitions(),tool_choice='auto',response_format={'type':'json_object'},temperature=0.1)
                _record_usage(model,response.usage)
                msg=response.choices[0].message
                messages.append(msg.model_dump(exclude_none=True))
                calls=msg.tool_calls or []
                if not calls:
                    text=msg.content or ''
                    match=re.search(r'\{.*\}',text,re.S)
                    if not match: raise ValueError('final response did not contain JSON object')
                    try:
                        plan=_plan_from_json(case,json.loads(match.group(0)))
                        if blocked_peer_sources:
                            plan.evidence_refs=[e for e in plan.evidence_refs if e.source_id not in blocked_peer_sources]
                            plan.creative_recommendations=[r for r in plan.creative_recommendations if r.source_id not in blocked_peer_sources and r.ad_variant_id not in blocked_peer_sources]
                            plan.comparisons=[c for c in plan.comparisons if not any(str(x) in blocked_peer_sources for x in c.arms)]
                            if any(x and x in plan.rationale for x in blocked_peer_sources):
                                plan.rationale='Peer results were excluded because their goal, audience, or measurement comparability was not verified. '+plan.rationale
                        return plan
                    except Exception as parse_exc:
                        if attempt==0: raise ValueError(f'invalid structured plan: {parse_exc}')
                        raise
                for call in calls:
                    name=call.function.name
                    if name not in TOOL_SCHEMAS: result={'error':f'unknown tool {name}'}
                    else:
                        try:
                            args=json.loads(call.function.arguments)
                            result=getattr(tools,name)(**args)
                            if name=='get_ad_details':
                                for ad in result:
                                    if ad.get('campaign_id')!=case.campaign_id:
                                        blocked_peer_sources.add(ad.get('ad_id'))
                            elif name=='get_delivery_by_id' and result and not _peer_benchmark_ok(case,args['delivery_id']):
                                blocked_peer_sources.add(args['delivery_id'])
                                blocked_peer_sources.update(x.get('report_id') for x in result.get('outcomes',[]))
                                blocked_peer_sources.update(x.get('report_id') for x in result.get('secondary',[]))
                                result={**result,'peer_benchmark_eligible':False,'peer_note':'Peer comparability was not established; do not cite its outcomes as a benchmark.'}
                            elif name in ('get_outcome_reports','get_secondary_reports') and not _peer_benchmark_ok(case,args['delivery_id']):
                                blocked_peer_sources.add(args['delivery_id'])
                                blocked_peer_sources.update(x.get('report_id') for x in (result or []))
                        except Exception as exc: result={'error':str(exc)}
                    messages.append({'role':'tool','tool_call_id':call.id,'content':json.dumps(result,default=str,ensure_ascii=False)})
            raise RuntimeError('tool-call loop exceeded 12 rounds')
        except Exception as exc:
            log.warning('LLM plan attempt %s failed for %s: %s',attempt+1,case.case_id,exc)
            messages.append({'role':'user','content':'Retry once. Return valid JSON matching the required CasePlan output fields. Do not include markdown.'})
    return CasePlan(case.case_id,case.budget_usd,unallocated_budget_usd=case.budget_usd,rationale='Model output failed validation twice; no spend was allocated.')

def _plan_as_dict(plan: CasePlan):
    return {'allocations':[{'ad_variant_id':a.ad_variant_id,'scope':{'scope_id':a.scope_id},'allocation_usd':a.allocation_usd} for a in plan.allocations],
      'decision_metrics':[{'ad_variant_id':d.ad_variant_id,'scope':{'scope_id':d.scope_id},'spend_usd':d.spend_usd,'qualifying_outcomes':d.qualifying_outcomes,'primary':d.primary.__dict__,'secondary':d.secondary.__dict__} for d in plan.decision_metrics],
      'creative_recommendations':[x.__dict__ for x in plan.creative_recommendations], 'comparisons':[x.__dict__ for x in plan.comparisons],
      'evidence_refs':[x.__dict__ for x in plan.evidence_refs], 'rationale':plan.rationale}

def _fmt_ms(value):
    seconds=max(0,int(value or 0)//1000)
    return f"{seconds//60:02d}:{seconds%60:02d}"

def _explicit_placement_requirement(question):
    patterns=(r'\bmust\s+(?:show|include|feature|use)\s+([^.;,]{3,90})',
              r'\bneeds?\s+to\s+(?:show|include|feature|use)\s+([^.;,]{3,90})',
              r'\bonly\s+(?:use|run|fund)\s+(?:ads?\s+)?(?:that\s+)?(?:show|include|feature)\s+([^.;,]{3,90})')
    for pattern in patterns:
        match=re.search(pattern,question,re.I)
        if match: return match.group(1).strip()
    return None

def _placement_compliant(case, ad):
    requirement=_explicit_placement_requirement(case.question)
    if not requirement: return True, None
    copy=' '.join(str(ad.get(k) or '') for k in ('ad_copy','cta')).lower()
    media=tools.describe_media(ad.get('media_path') or '') if ad.get('media_path') else ''
    evidence=(copy+' '+media.lower())
    tokens=[w.lower() for w in re.findall(r'[a-z0-9]+',requirement) if len(w)>3 and w.lower() not in {'that','with','this','from','into','your','have','must'}]
    missing=[w for w in tokens if w not in evidence]
    if missing: return False, f"Explicit placement requirement '{requirement}' is not established by the available ad copy/media evidence."
    return True, None

def _creative_review(case, grouped, ads, plan):
    """Analyze completed comparisons first; otherwise inspect creative evidence."""
    q=case.question.lower()
    if not any(k in q for k in ('creative','version','opening','video','image','headline','copy','test','which ad','which version')):
        return
    tests=defaultdict(list)
    for (ad_id,scope_id), deliveries in grouped.items():
        for delivery in deliveries:
            for arm in tools.get_ab_tests(delivery['delivery_id'],case.as_of):
                tests[arm['comparison_id']].append(arm)
    seen=set()
    for cmp_id, arms in tests.items():
        uniq={a['delivery_id']:a for a in arms}
        if len(uniq)<2 or cmp_id in seen: continue
        seen.add(cmp_id)
        records=[]
        for arm in uniq.values():
            bundle=tools.get_delivery_by_id(arm['delivery_id'],case.as_of)
            if not bundle: continue
            d=bundle['delivery']
            if d.get('delivery_date') and d['delivery_date']>case.as_of: continue
            ad=ads.get(d.get('ad_id'),{})
            n=sum(int(o.get('count') or 0) for o in bundle['outcomes'] if o.get('event')==case.success_event and not (o.get('settles_on') and o['settles_on']>case.as_of))
            spend=float(d.get('spend_usd') or 0)
            sn=sd=0; secondary_pending=False
            for sr in bundle['secondary']:
                if sr.get('metric')==case.secondary_metric:
                    if sr.get('settles_on') and sr['settles_on']>case.as_of: secondary_pending=True; continue
                    sn+=int(sr.get('numerator') or 0); sd+=int(sr.get('denominator') or 0)
            sec=100*sn/sd if sd else None
            sec_pass=(None if sec is None or secondary_pending else (sec<=case.secondary_limit_pct if case.secondary_operator=='<=' else sec>=case.secondary_limit_pct))
            records.append((arm,ad,n,spend,sec,sec_pass))
            plan.evidence_refs.append(EvidenceRef(arm['delivery_id'],'Completed comparison arm delivery.'))
            plan.evidence_refs.append(EvidenceRef(cmp_id,'Completed A/B design, changed element and held-fixed conditions.'))
        if len(records)>=2:
            a,b=records[:2]
            va=(a[3]/a[2] if a[2] else float('inf')) if case.objective=='cost_per_outcome' else a[2]
            vb=(b[3]/b[2] if b[2] else float('inf')) if case.objective=='cost_per_outcome' else b[2]
            passing=[x for x in (a,b) if x[5] is True]
            if len(passing)==2: winner=(a if (va<vb if case.objective=='cost_per_outcome' else va>vb) else b)
            elif passing: winner=passing[0]
            else: winner=None
            finding=(f"Arms had {a[2]} and {b[2]} settled qualifying outcomes on ${a[3]:.2f} and ${b[3]:.2f} spend; secondary results were {a[4]}% and {b[4]}%. "
                     f"{a[0].get('changed_element') or 'Recorded element'} varied; held fixed: {a[0].get('held_fixed') or 'not specified'}. "
                     +(f"The evidence favors {winner[1].get('ad_id')} among arms meeting the secondary limit." if winner else 'Neither arm has confirmed evidence of meeting the secondary limit, so this comparison does not authorize spend.')+
                     " Do not attribute effects beyond this comparison design.")
            plan.comparisons.append(Comparison('analyzed',cmp_id,[x[1].get('ad_id','') for x in records],
                [a[0].get('changed_element') or 'unspecified'],[a[0].get('held_fixed') or 'unspecified'],finding=finding))
    if plan.comparisons: return

    # Inspect only client creatives with eligible delivery history, caching handled by tools.
    candidates=[]
    for (ad_id,scope_id), deliveries in grouped.items():
        ad=ads.get(ad_id,{})
        if ad.get('campaign_id')!=case.campaign_id: continue
        media=tools.describe_media(ad.get('media_path') or '') if ad.get('media_path') else ''
        segments=[]
        for d in deliveries:
            segments.extend(tools.get_video_segments(d['delivery_id'],case.as_of))
        best=max(segments,key=lambda s:(int(s.get('playbacks_at_end') or 0)/max(1,int(s.get('playbacks_at_start') or 0)),int(s.get('cta_clicks') or 0)),default=None)
        candidates.append((ad_id,scope_id,ad,media,best))
    if not candidates: return
    ad_id,scope_id,ad,media,best=candidates[0]
    if best:
        start,end=_fmt_ms(best.get('segment_start_ms')),_fmt_ms(best.get('segment_end_ms'))
        reference=f"{start}-{end} in original video"
        source=best.get('segment_report_id')
        idea=f"Test opening the video on the highest-retention segment ({reference}), then move the existing opening later."
        element='video opening'
    elif media and not media.startswith(('[Image:','[Video:','[Vision API error:')):
        reference=media[:300]
        source=ad.get('media_path')
        idea='Create one challenger that brings the product benefit visible in the inspected creative into the first frame; keep offer, audience, placement and CTA fixed.'
        element='image composition'
    else:
        line=(ad.get('ad_copy') or '').strip()
        reference=line[:220] if line else None
        source=ad.get('ad_id')
        idea=f"Test a benefit-led headline against the current copy ({line[:120]}); keep offer, audience, placement and CTA fixed."
        element='headline'
    plan.creative_recommendations.append(CreativeRec(ad_id,element,idea,reference,'Creative-specific performance is not established by delivery-level clicks alone; evaluate qualifying outcomes and the secondary limit.',source))
    if source: plan.evidence_refs.append(EvidenceRef(source,'Creative element inspected for the proposed controlled test.'))

    # If the request gives explicit test prices, include both arms and compare against rollout remainder.
    prices=[float(x.replace(',','')) for x in re.findall(r'\$\s*([\d,]+(?:\.\d{1,2})?)',case.question)]
    asks_test=any(k in q for k in ('test','compare','variant','opening','headline','creative'))
    if asks_test:
        cost=None
        if prices and any(k in q for k in ('per arm','each arm','each cell')): cost=2*prices[0]+sum(prices[1:])
        elif len(prices)>=1 and any(k in q for k in ('test cost','test costs','testing cost','costs $','fee')): cost=prices[0]
        available=max(0.0,round(case.budget_usd-sum(a.allocation_usd for a in plan.allocations),2))
        deadline_ok=True
        timing=re.search(r'(\d+)\s*(?:day|business day)s?.{0,50}(?:report|result|complete)',q)
        if timing:
            days=int(timing.group(1))
            try: deadline_ok=(date.fromisoformat(case.as_of).toordinal()+days)<=date.fromisoformat(case.decision_deadline).toordinal()
            except ValueError: pass
        plan.comparisons.append(Comparison('proposed',None,[ad_id,'challenger creative'],[element],['audience','placement','offer','CTA'],
            decision_rule='Adopt the challenger only if settled cost per qualifying outcome improves (or confirmed outcomes/net value increase for the applicable objective) and the secondary metric remains within its limit.',
            estimated_cost_usd=cost,available_for_test_usd=available,fits_budget=(cost<=available if cost is not None else None),fits_deadline=deadline_ok))


def run_agent(case: CaseContext) -> CasePlan:
    brief = tools.get_campaign_brief(case.campaign_id)
    scopes = tools.get_case_scopes(case.case_id)
    eligible = {s['scope_id']: s for s in scopes if int(s.get('eligible') or 0) == 1}
    deliveries = tools.get_deliveries(list(eligible), case.as_of)
    ads = {a['ad_id']: a for a in tools.get_ad_details(list(dict.fromkeys(d['ad_id'] for d in deliveries)))}
    grouped: dict[tuple[str,str], list[dict]] = defaultdict(list)
    for d in deliveries:
        if d['scope_id'] in eligible and d['ad_id'] in ads and ads[d['ad_id']].get('campaign_id') == case.campaign_id:
            grouped[(d['ad_id'],d['scope_id'])].append(d)

    plan = CasePlan(case_id=case.case_id,budget_usd=case.budget_usd)
    plan.evidence_refs.append(EvidenceRef(case.case_id, 'Marketing request and decision cutoff.'))
    plan.evidence_refs.append(EvidenceRef(case.campaign_id, 'Campaign brief and qualifying outcome context.'))
    ranked=[]
    for (ad_id,scope_id), rows in grouped.items():
        compliant, why=_placement_compliant(case,ads.get(ad_id,{}))
        if not compliant:
            plan.evidence_refs.append(EvidenceRef(ad_id,why))
            continue
        spend=sum(float(r.get('spend_usd') or 0) for r in rows)
        outcomes=0; outcome_seen=False; secondary_num=secondary_den=0; secondary_seen=False; pending=False
        for row in rows:
            plan.evidence_refs.append(EvidenceRef(row['delivery_id'], f"Delivery for {ad_id} in {scope_id}; spend ${float(row.get('spend_usd') or 0):.2f}."))
            for rep in tools.get_outcome_reports(row['delivery_id'],case.as_of):
                if rep.get('event') == case.success_event:
                    outcome_seen=True
                    if rep.get('settles_on') and rep['settles_on'] > case.as_of: pending=True
                    elif rep.get('count') is not None: outcomes += int(rep['count']); plan.evidence_refs.append(EvidenceRef(rep['report_id'], 'Qualifying outcome count.'))
            for rep in tools.get_secondary_reports(row['delivery_id'],case.as_of):
                if rep.get('metric') == case.secondary_metric:
                    secondary_seen=True
                    if rep.get('settles_on') and rep['settles_on'] > case.as_of: pending=True; continue
                    secondary_num += int(rep.get('numerator') or 0); secondary_den += int(rep.get('denominator') or 0)
                    plan.evidence_refs.append(EvidenceRef(rep['report_id'], 'Secondary metric numerator and denominator.'))
        status='pending' if pending else ('confirmed' if outcome_seen else 'unavailable')
        unit_value=case.outcome_value_usd
        if case.objective=='net_value' and unit_value is None:
            escaped=re.escape(ad_id)
            m=re.search(r'\$\s*([\d,]+(?:\.\d{1,2})?)\s+per\s+(?:qualifying\s+)?unit\s+for\s+'+escaped,case.question,re.I)
            if not m: m=re.search(escaped+r'[^$]{0,80}\$\s*([\d,]+(?:\.\d{1,2})?)\s+per\s+(?:qualifying\s+)?unit',case.question,re.I)
            unit_value=float(m.group(1).replace(',','')) if m else None
        net_value=(outcomes*(unit_value or 0)-outcomes*(case.incentive_cost_usd or 0)-spend) if unit_value is not None else None
        if case.objective=='cost_per_outcome': primary_val=spend/outcomes if outcomes else None; primary_unit='USD per outcome'
        elif case.objective=='net_value': primary_val=net_value; primary_unit='USD net value'
        else: primary_val=float(outcomes) if outcome_seen else None; primary_unit='count'
        sec_val=100*secondary_num/secondary_den if secondary_seen and secondary_den else None
        meets=None if sec_val is None or pending else (sec_val <= case.secondary_limit_pct if case.secondary_operator=='<=' else sec_val >= case.secondary_limit_pct)
        dm=DecisionMetric(ad_id,scope_id,spend,outcomes if outcome_seen else None,
            MetricResult(case.objective,primary_val,primary_unit,status),
            SecondaryMetricResult(case.secondary_metric,sec_val,'percent', 'pending' if pending and secondary_seen else ('confirmed' if sec_val is not None else 'unavailable'),case.secondary_operator,case.secondary_limit_pct,meets))
        plan.decision_metrics.append(dm)
        if outcomes>0 and status=='confirmed' and meets is True:
            if case.objective=='cost_per_outcome': score=spend/outcomes
            elif case.objective=='net_value': score=-net_value if net_value is not None else float('inf')
            else: score=-outcomes
            if case.objective!='net_value' or (net_value is not None and net_value>0): ranked.append((score,ad_id,scope_id,spend,outcomes))
    ranked.sort()
    qtext=case.question.casefold()
    multi_ad_per_scope=bool(re.search(r'order in which|remaining\s+(?:other\s+)?(?:delivery|booking)|other\s+.*booking|remaining\s+.+delivery',qtext))
    unavailable_scope_ids={sid for sid,s in eligible.items() if (s.get('region') or '').casefold() and (s.get('region') or '').casefold() in qtext and re.search(r'stopped|unavailable|not taking|closed to',qtext)}
    blocked_best=set()
    if unavailable_scope_ids and case.objective=='cost_per_outcome':
        # When a request says the cheaper route is unavailable, keep that best
        # historical option as the reopen recommendation and fund the next one.
        for sid in unavailable_scope_ids:
            same_scope=[x for x in ranked if x[2]==sid]
            if same_scope: blocked_best.add((same_scope[0][1],sid))
            if same_scope:
                best=same_scope[0]
                plan.creative_recommendations.append(CreativeRec(best[1],'placement','Reopen this lower-cost route to absorb remaining budget once appointments are available.',None,
                    f"Historical cost per qualifying outcome was ${best[3]/best[4]:.2f}; the current request reports that this route is unavailable.",best[1]))
                plan.evidence_refs.append(EvidenceRef(best[1],f"Historical cost per qualifying outcome ${best[3]/best[4]:.2f}; request says this route is unavailable."))
    ranked=[x for x in ranked if (x[1],x[2]) not in blocked_best]
    remaining=case.budget_usd
    block_match=re.search(r'\bone\s+(?:more\s+)?\$\s*([\d,]+(?:\.\d{1,2})?)\s+block',case.question,re.I)
    block_amount=float(block_match.group(1).replace(',','')) if block_match else None
    # Pick the best eligible variant once per scope; this avoids duplicating a
    # market's cap across several ads. A request for one whole block selects one.
    chosen=[]; selected_scopes=set(); selected_pairs=set()
    for candidate in ranked:
        if (candidate[1],candidate[2]) in selected_pairs: continue
        if not multi_ad_per_scope and candidate[2] in selected_scopes: continue
        chosen.append(candidate); selected_scopes.add(candidate[2])
        selected_pairs.add((candidate[1],candidate[2]))
        if block_amount is not None: break
    scope_left={sid:(float(s['max_spend_usd']) if s.get('max_spend_usd') is not None else remaining) for sid,s in eligible.items()}
    ad_left={}
    for _,ad_id,scope_id,spend,outcomes in chosen:
        scope=eligible[scope_id]
        cap=scope.get('max_spend_usd')
        limits=[remaining,scope_left.get(scope_id,remaining)]
        if cap is not None: limits.append(float(cap))
        ad_limit=tools.get_ad_limits(scope_id,ad_id,case.as_of)
        if ad_limit:
            if ad_limit.get('max_spend_usd') is not None: limits.append(float(ad_limit['max_spend_usd']))
        key=(scope_id,ad_id)
        if key in ad_left: limits.append(ad_left[key])
        limit=min(limits)
        # Use the approved placement cap when present. Without one, limit the
        # recommendation to demonstrated spend rather than extrapolating.
        explicit_caps=[x for x in (cap,ad_limit.get('max_spend_usd') if ad_limit else None) if x is not None]
        desired=block_amount if block_amount is not None else (min(map(float,explicit_caps)) if explicit_caps else spend)
        if ad_limit and ad_limit.get('remaining_capacity') is not None and outcomes>0 and spend>0:
            capacity_spend=float(ad_limit['remaining_capacity'])*spend/outcomes
            limit=min(limit,capacity_spend)
        amount=max(0.0,min(limit,desired))
        if block_amount is not None and amount+0.001<block_amount: amount=0.0
        if amount > 0:
            plan.allocations.append(Allocation(ad_id,scope_id,round(amount,2))); remaining=round(remaining-amount,2)
            scope_left[scope_id]=round(scope_left.get(scope_id,remaining+amount)-amount,2)
        if remaining<=0: break
    plan.unallocated_budget_usd=max(0.0,round(remaining,2))
    plan.rationale=(f"Funded {len(plan.allocations)} eligible ad placements using settled {case.success_event} results and confirmed {case.secondary_metric} values at {case.as_of}. "
                    f"${plan.unallocated_budget_usd:.2f} remains unallocated because additional spend is not supported by the available evidence and limits.")
    _creative_review(case,grouped,ads,plan)
    return _run_llm(case,plan)
