"""Deterministic contract and constraint evaluator for generated plans."""
from __future__ import annotations
import argparse,csv,json,sqlite3
import re
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
FIELDS=['case_id','allocations_json','unallocated_budget_usd','decision_metrics_json','creative_recommendations_json','comparisons_json','evidence_refs_json','rationale']

def _build_source_index():
    index={}
    for db in (ROOT/'dataset').glob('*.sqlite'):
        c=sqlite3.connect(db); c.row_factory=sqlite3.Row
        for (table,) in c.execute("select name from sqlite_master where type='table'").fetchall():
            cols=[x['name'] for x in c.execute(f'pragma table_info("{table}")').fetchall()]
            ids=[x for x in cols if x.endswith('_id')]
            if not ids: continue
            try: data=c.execute(f'SELECT * FROM "{table}"').fetchall()
            except sqlite3.Error: continue
            for row in data:
                record=dict(row)
                for col in ids:
                    val=record.get(col)
                    if val is not None: index.setdefault(str(val),[]).append((db.name,table,record))
        c.close()
    return index

def evaluate(output_path=ROOT/'output.csv', request_path=ROOT/'dataset'/'marketing_requests.csv'):
    req={r['case_id']:r for r in csv.DictReader(open(request_path,encoding='utf-8-sig',newline=''))}
    reader=csv.DictReader(open(output_path,encoding='utf-8-sig',newline=''))
    header=reader.fieldnames
    rows=list(reader)
    issues={r['case_id']:[] for r in rows}
    source_index=_build_source_index()
    if len(issues)!=len(rows):
        for cid in issues: issues[cid].append('duplicate output case_id')
    if header!=FIELDS:
        for v in issues.values(): v.append('output header mismatch')
    con=sqlite3.connect(ROOT/'dataset'/'case_scopes.sqlite'); con.row_factory=sqlite3.Row
    scopes={}
    for r in rows:
        cid=r['case_id']; q=req.get(cid)
        if not q: issues[cid].append('unknown case_id'); continue
        try:
            alloc=json.loads(r['allocations_json']); metrics=json.loads(r['decision_metrics_json']); refs=json.loads(r['evidence_refs_json'])
            creatives=json.loads(r['creative_recommendations_json']); comparisons=json.loads(r['comparisons_json'])
            if not all(isinstance(x,list) for x in (alloc,metrics,refs,creatives,comparisons)): raise ValueError('JSON fields must be arrays')
        except Exception as e:
            issues[cid].append('invalid JSON: '+str(e)); continue
        total=sum(float(a['allocation_usd']) for a in alloc)
        if abs(total+float(r['unallocated_budget_usd'])-float(q['budget_usd']))>.01: issues[cid].append('budget conservation failed')
        cur=con.execute('SELECT scope_id,eligible,max_spend_usd FROM case_scopes WHERE case_id=?',(cid,)); sm={z['scope_id']:dict(z) for z in cur.fetchall()}
        scope_totals={}; ad_totals={}
        for a in alloc:
            sid=a.get('scope',{}).get('scope_id'); sp=sm.get(sid); amount=float(a.get('allocation_usd') or 0)
            scope_totals[sid]=scope_totals.get(sid,0)+amount
            key=(sid,a.get('ad_variant_id')); ad_totals[key]=ad_totals.get(key,0)+amount
            if not sp or not sp['eligible']: issues[cid].append(f'ineligible or unknown scope {sid}'); continue
            if sp['max_spend_usd'] is not None and amount>float(sp['max_spend_usd'])+.01: issues[cid].append(f'scope cap exceeded: {sid}')
            match=[m for m in metrics if m.get('ad_variant_id')==a.get('ad_variant_id') and m.get('scope',{}).get('scope_id')==sid]
            if not match: issues[cid].append(f'missing decision metrics for funded placement {sid}/{a.get("ad_variant_id")}')
            elif match[0].get('secondary',{}).get('meets_limit') is not True: issues[cid].append('funded placement secondary limit is not confirmed as passing')
            limc=sqlite3.connect(ROOT/'dataset'/'ad_limits.sqlite'); limc.row_factory=sqlite3.Row
            limrow=limc.execute('SELECT max_spend_usd,remaining_capacity FROM ad_limits WHERE scope_id=? AND ad_id=? AND effective_on<=? AND reported_on<=? ORDER BY effective_on DESC LIMIT 1',(sid,a.get('ad_variant_id'),q['as_of'],q['as_of'])).fetchone(); limc.close()
            if limrow and limrow['max_spend_usd'] is not None and amount>float(limrow['max_spend_usd'])+.01:
                issues[cid].append('ad-specific spend cap exceeded')
            if limrow and limrow['remaining_capacity'] is not None and match:
                dm=match[0]; hist_spend=dm.get('spend_usd'); outcomes=dm.get('qualifying_outcomes')
                if hist_spend and outcomes and amount*float(outcomes)/float(hist_spend)>float(limrow['remaining_capacity'])+.01:
                    issues[cid].append('ad-specific outcome capacity exceeded')
        for sid,amount in scope_totals.items():
            cap=sm.get(sid,{}).get('max_spend_usd')
            if cap is not None and amount>float(cap)+.01: issues[cid].append(f'aggregate scope cap exceeded: {sid}')
        for (sid,ad_id),amount in ad_totals.items():
            limc=sqlite3.connect(ROOT/'dataset'/'ad_limits.sqlite'); limc.row_factory=sqlite3.Row
            limrow=limc.execute('SELECT max_spend_usd FROM ad_limits WHERE scope_id=? AND ad_id=? AND effective_on<=? AND reported_on<=? ORDER BY effective_on DESC LIMIT 1',(sid,ad_id,q['as_of'],q['as_of'])).fetchone(); limc.close()
            if limrow and limrow['max_spend_usd'] is not None and amount>float(limrow['max_spend_usd'])+.01: issues[cid].append('aggregate ad-specific spend cap exceeded')
        for dm in metrics:
            p=dm.get('primary') or {}; sec=dm.get('secondary') or {}
            if p.get('name')=='cost_per_outcome' and p.get('status')=='confirmed':
                count=dm.get('qualifying_outcomes'); spend=dm.get('spend_usd'); value=p.get('value')
                if count and spend is not None and value is not None:
                    actual=float(spend)/int(count)
                    if abs(actual-float(value))>max(.01,abs(actual)*.05): issues[cid].append('cost-per-outcome arithmetic differs by over 5%')
            if sec.get('status')=='confirmed' and sec.get('value') is not None and sec.get('meets_limit') is not None:
                actual=(float(sec['value'])<=float(sec['limit'])) if sec.get('operator')=='<=' else (float(sec['value'])>=float(sec['limit']))
                if bool(sec['meets_limit'])!=actual: issues[cid].append('secondary limit flag conflicts with metric value')
        for cmp in comparisons:
            if cmp.get('status')=='proposed':
                if not all(cmp.get(k) for k in ('arms','varied','held_fixed','decision_rule')): issues[cid].append('incomplete proposed test design')
                if cmp.get('estimated_cost_usd') is not None and not all(k in cmp for k in ('available_for_test_usd','fits_budget')): issues[cid].append('missing test feasibility fields')
                elif cmp.get('estimated_cost_usd') is not None and bool(cmp['fits_budget'])!=(float(cmp['estimated_cost_usd'])<=float(cmp['available_for_test_usd'])): issues[cid].append('test budget flag is inconsistent')
                price_context=bool(re.search(r'(?:test\s+cost|testing\s+cost|per\s+arm|each\s+arm|setup\s+fee|one-time\s+fee).{0,60}\$\s*[\d,]+',q['question'],re.I) or re.search(r'\$\s*[\d,]+.{0,35}(?:per\s+arm|each\s+arm|setup\s+fee|one-time\s+fee)',q['question'],re.I))
                if price_context and not all(k in cmp for k in ('estimated_cost_usd','available_for_test_usd','fits_budget')): issues[cid].append('priced test is missing cost or feasibility fields')
        # Creative citations must be traceable to a real asset, ad copy, or segment report.
        for rec in creatives:
            src=rec.get('source_id')
            ref=rec.get('reference')
            if not src:
                if ref:
                    ad_id=rec.get('ad_variant_id')
                    ad_rows=source_index.get(str(ad_id),[]) if ad_id else []
                    # A reference may identify a visual detail without an explicit
                    # source_id; accept it only when the named ad's asset exists.
                    if not any(table=='ads' and all((ROOT/'dataset'/x.strip()).is_file() for x in str(row.get('media_path') or '').splitlines() if x.strip()) for _,table,row in ad_rows):
                        issues[cid].append('creative reference cannot be traced to the named ad asset')
                continue
            if src.startswith('media/'):
                assets=[x.strip() for x in src.splitlines() if x.strip()]
                if not assets or not all((ROOT/'dataset'/x).is_file() for x in assets): issues[cid].append('creative media source does not exist')
            elif src not in source_index: issues[cid].append(f'unverified creative source {src}')
            if ref and src in source_index and not src.startswith('media/'):
                records=source_index[src]
                traceable=False
                normalized=str(ref).casefold()
                for db_name,table,record in records:
                    if table=='ads':
                        traceable=any(normalized in str(record.get(k) or '').casefold() for k in ('ad_copy','cta','media_path'))
                    elif table=='video_segment_metrics':
                        start=int(record.get('segment_start_ms') or 0)//1000; end=int(record.get('segment_end_ms') or 0)//1000
                        bounds=(f'{start//60:02d}:{start%60:02d}',f'{end//60:02d}:{end%60:02d}')
                        traceable=all(v in str(ref) for v in bounds)
                    elif table=='ab_tests':
                        traceable=any(normalized in str(record.get(k) or '').casefold() for k in ('changed_element','held_fixed'))
                    if traceable: break
                # Media paths with visual descriptions are checked for asset existence above.
                if not traceable and all(item[1] not in ('video_segment_metrics','ads','ab_tests') for item in records):
                    traceable=True
                if not traceable: issues[cid].append(f'creative reference cannot be traced to {src}')
        # Verify references against source ID columns. Date validation is performed where the table has a date.
        for ref in refs:
            source=ref.get('source_id','')
            if source==cid: continue
            if source.startswith('media/'):
                media_paths=[x.strip() for x in source.splitlines() if x.strip()]
                if media_paths and all((ROOT/'dataset'/x).is_file() for x in media_paths): continue
                issues[cid].append(f'unverified media evidence {source.splitlines()[0]}'); continue
            if source.startswith('campaign_'):
                brief_files=list((ROOT/'dataset'/'campaign_briefs').glob('*.md'))
                if not any(source in f.read_text(encoding='utf-8') for f in brief_files): issues[cid].append(f'unverified campaign brief {source}')
                continue
            candidates=source_index.get(source,[])
            if source.startswith('scope_'):
                candidates=source_index.get(source,[])
            if not candidates: issues[cid].append(f'unverified evidence source {source}'); continue
            cutoff_ok=False
            for _,_,record in candidates:
                dates=[record[k] for k in ('reported_on','delivery_date','effective_on') if record.get(k)]
                if all(str(d)<=q['as_of'] for d in dates): cutoff_ok=True
            if not cutoff_ok: issues[cid].append(f'evidence source {source} is after as_of')
    con.close()
    verdicts=[]
    for cid in req:
        errs=issues.get(cid,['missing output row'])
        label='pass' if not errs else ('fail' if any(x.startswith(('budget conservation','ineligible','scope cap','ad-specific cap','funded placement','invalid JSON','output header','evidence source')) for x in errs) else 'partial')
        verdicts.append((cid,label,errs))
    report=ROOT/'code'/'evaluation'/'evaluation.md'
    report.parent.mkdir(exist_ok=True)
    report.write_text('# Evaluation\n\n'+''.join(f'- **{c}: {v}** — {"All automated checks passed." if not e else "; ".join(e)+"."}\n' for c,v,e in verdicts),encoding='utf-8',newline='\n')
    return verdicts

if __name__=='__main__':
    ap=argparse.ArgumentParser(); ap.add_argument('--output',default=str(ROOT/'output.csv')); ap.add_argument('--requests',default=str(ROOT/'dataset'/'marketing_requests.csv')); args=ap.parse_args()
    result=evaluate(args.output,args.requests); print(f'Evaluated {len(result)} requests: {sum(v=="pass" for _,v,_ in result)} pass, {sum(v=="partial" for _,v,_ in result)} partial, {sum(v=="fail" for _,v,_ in result)} fail')
