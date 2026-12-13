import csv
from pathlib import Path

from code import tools

ROOT=Path(__file__).resolve().parents[2]

def _case():
    with (ROOT/'dataset'/'sample_marketing_requests.csv').open(encoding='utf-8-sig',newline='') as f:
        return next(csv.DictReader(f))

def test_tools_use_real_data_and_cutoff(monkeypatch):
    row=_case(); case_id=row['case_id']; campaign=row['campaign_id']; cutoff=row['as_of']
    brief=tools.get_campaign_brief(campaign)
    assert brief['campaign_id']==campaign and brief['brief_text']
    scopes=tools.get_case_scopes(case_id)
    assert scopes and all('eligible' in s and 'max_spend_usd' in s for s in scopes)
    deliveries=tools.get_deliveries([s['scope_id'] for s in scopes],cutoff)
    assert all(d['delivery_date']<=cutoff for d in deliveries)
    if deliveries:
        d=deliveries[0]; ad=tools.get_ad_details([d['ad_id']])[0]
        assert ad['ad_id']==d['ad_id'] and 'ad_source' in ad
        assert all(x['reported_on']<=cutoff for x in tools.get_outcome_reports(d['delivery_id'],cutoff))
        assert all(x['reported_on']<=cutoff for x in tools.get_secondary_reports(d['delivery_id'],cutoff))
        assert tools.get_delivery_by_id(d['delivery_id'],cutoff)['delivery']['delivery_id']==d['delivery_id']
        assert all(x['reported_on']<=cutoff for x in tools.get_video_segments(d['delivery_id'],cutoff))
        arms=tools.get_ab_tests(d['delivery_id'],cutoff)
        assert all(x['reported_on']<=cutoff for x in arms)
        limits=tools.get_ad_limits(d['scope_id'],d['ad_id'],cutoff)
        assert limits is None or limits['effective_on']<=cutoff
        if ad.get('media_path'):
            monkeypatch.delenv('OPENAI_API_KEY',raising=False)
            assert isinstance(tools.describe_media(ad['media_path']),str)

def test_media_path_cannot_escape_media_directory():
    assert tools.describe_media('../campaign_briefs/anything.md')==''
