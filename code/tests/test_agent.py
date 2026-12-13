import json
from types import SimpleNamespace

from code import agent
from code.models import CaseContext, CasePlan

def test_tool_catalog_covers_all_local_tools():
    catalog={x['function']['name']:x['function']['parameters'] for x in agent.tool_definitions()}
    assert set(catalog)==set(agent.TOOL_SCHEMAS)
    assert all(schema['required']==list(agent.TOOL_SCHEMAS[name]) for name,schema in catalog.items())

def test_openai_loop_dispatches_tool_and_parses_final_json(monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY','test-only')
    dispatched=[]
    monkeypatch.setattr(agent.tools,'get_campaign_brief',lambda campaign_id:dispatched.append(campaign_id) or {'campaign_id':campaign_id})
    case=CaseContext('case_test','campaign_test','question','2026-01-01','2026-01-03',100,'cost_per_outcome','purchase',None,None,'returns','<=',8)
    tool_call=SimpleNamespace(id='call-1',function=SimpleNamespace(name='get_campaign_brief',arguments='{"campaign_id":"campaign_test"}'))
    class Message:
        def __init__(self,content=None,tool_calls=None): self.content=content; self.tool_calls=tool_calls or []
        def model_dump(self,exclude_none=True): return {'role':'assistant','content':self.content,'tool_calls':[]}
    class Completion:
        def __init__(self,msg): self.choices=[SimpleNamespace(message=msg)]; self.usage=SimpleNamespace(prompt_tokens=10,completion_tokens=5)
    payload={'allocations':[],'decision_metrics':[],'creative_recommendations':[],'comparisons':[],'evidence_refs':[],'rationale':'No supported spend.'}
    responses=[Completion(Message(tool_calls=[tool_call])),Completion(Message(content=json.dumps(payload)))]
    class FakeOpenAI:
        def __init__(self): self.chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kwargs:responses.pop(0)))
    monkeypatch.setitem(__import__('sys').modules,'openai',SimpleNamespace(OpenAI=FakeOpenAI))
    with agent._usage_lock: agent._usage.clear()
    result=agent._run_llm(case,CasePlan(case.case_id,case.budget_usd,unallocated_budget_usd=100))
    assert result.case_id==case.case_id and result.rationale=='No supported spend.'
    assert dispatched==['campaign_test']
    assert len(agent.get_usage())==2
