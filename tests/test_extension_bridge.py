"""Loopback extension bridge regression tests; no external calls."""
import http.client
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jobclaw.extension_bridge import Bridge, create_server, normalize_job
from jobclaw.models import Match
from tests.test_workflow import profile_fixture


def row(salary='300-400元/天'):
    return dict(url='https://www.zhipin.com/job_detail/abc.html?lid=1',title='Python实习生',
                company='测试公司',location='北京·海淀',salary=salary,tags=['实习','Python'],
                description='使用Python开发工具',detail_complete=True,search_city='北京')


@pytest.fixture
def bridge(tmp_path):
    matcher = SimpleNamespace(match=AsyncMock(return_value=Match(job_id='boss:abc',score=.9,greeting='您好，对Python实习岗位感兴趣。')))
    b = Bridge(tmp_path,profile_fixture(),token='t'*40,matcher_factory=lambda:matcher)
    yield b
    b.close()


def finish_scoring(bridge):
    bridge.pool.submit(lambda:None).result(timeout=5)


def test_import_score_and_deduplicate(bridge):
    assert bridge.ingest({'jobs':[row()]})['queued']==1
    finish_scoring(bridge)
    assert bridge.ingest({'jobs':[row()]})['queued']==0
    snapshot=bridge.snapshot()
    assert len(snapshot['items'])==1
    assert snapshot['items'][0]['match']['score']==.9
    assert (bridge.report.folder/'results.json').exists()


def test_partial_can_be_enriched(bridge):
    partial=row();partial['description']='';partial['detail_complete']=False
    assert bridge.ingest({'jobs':[partial]})['queued']==0
    assert bridge.ingest({'jobs':[row()]})['queued']==1
    finish_scoring(bridge)
    bridge.ingest({'jobs':[partial]})
    assert bridge.snapshot()['items'][0]['job']['metadata']['detail_complete']


@pytest.mark.parametrize('salary',['200-400元/天','8-13K','面议'])
def test_salary_policy_before_model(bridge,salary):
    assert bridge.ingest({'jobs':[row(salary)]})['queued']==0
    with pytest.raises(ValueError):bridge.reserve({'job_id':'boss:abc','greeting':'hello'})


def test_send_requires_exact_confirmed_greeting_and_reservation(bridge):
    bridge.ingest({'jobs':[row()]});finish_scoring(bridge)
    with pytest.raises(ValueError):bridge.reserve({'job_id':'boss:abc','greeting':'篡改文本'})
    greeting=bridge.snapshot()['items'][0]['match']['greeting']
    ticket=bridge.reserve({'job_id':'boss:abc','greeting':greeting})
    assert bridge.history.status('boss:abc')=='pending_review'
    with pytest.raises(ValueError):bridge.reserve({'job_id':'boss:abc','greeting':greeting})
    result=bridge.delivery({'reservation':ticket['reservation'],'status':'submitted','evidence':greeting})
    assert result['status']=='submitted'
    with pytest.raises(ValueError):bridge.delivery({'reservation':ticket['reservation'],'status':'submitted','evidence':greeting})


def test_bad_evidence_remains_pending(bridge):
    bridge.ingest({'jobs':[row()]});finish_scoring(bridge)
    greeting=bridge.snapshot()['items'][0]['match']['greeting']
    ticket=bridge.reserve({'job_id':'boss:abc','greeting':greeting})
    assert bridge.delivery({'reservation':ticket['reservation'],'status':'submitted','evidence':'different','failure_stage':'sending_greeting'})['status']=='pending_review'
    assert bridge.snapshot()['items'][0]['failure_stage']=='sending_greeting'


def test_reviewed_recovery_preserves_history_and_blocks_duplicates(bridge):
    bridge.ingest({'jobs':[row()]});finish_scoring(bridge)
    bridge.resume_image=lambda:dict(sha256='test-image')
    greeting=bridge.report.matches['boss:abc'].greeting
    payload=dict(job_id='boss:abc',greeting=greeting,include_resume=True,review='both_missing')
    with pytest.raises(ValueError):bridge.resume_delivery(payload)
    first=bridge.reserve(payload)
    with pytest.raises(ValueError):bridge.resume_delivery(payload)
    bridge.delivery(dict(reservation=first['reservation'],status='pending_review'))
    old=list(bridge.report.applications)
    with pytest.raises(ValueError):bridge.resume_delivery({**payload,'review':''})
    with pytest.raises(ValueError):bridge.reserve(payload)
    resumed=bridge.resume_delivery(payload)
    assert bridge.report.applications[:len(old)]==old
    with pytest.raises(ValueError):bridge.resume_delivery(payload)
    bridge.delivery(dict(reservation=resumed['reservation'],status='pending_review',resume_evidence='test-image'))
    with pytest.raises(ValueError,match='已有确认发送'):bridge.resume_delivery(payload)


def test_url_validation():
    for url in ('https://evil.example/job_detail/a.html','http://www.zhipin.com/job_detail/a.html','https://www.zhipin.com/'):
        bad=row();bad['url']=url
        with pytest.raises(ValueError):normalize_job(bad)


def test_http_auth_origin_and_ingestion(bridge):
    server=create_server(bridge,0)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    def call(path, method='GET', data=None, auth=True, origin=None):
        conn=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=5)
        headers={'Content-Type':'application/json'}
        if auth:headers['Authorization']='Bearer '+bridge.token
        if origin:headers['Origin']=origin
        conn.request(method,path,body=json.dumps(data) if data else None,headers=headers)
        response=conn.getresponse(); result=(response.status,json.loads(response.read()));conn.close();return result
    try:
        assert call('/health',auth=False)[0]==401
        assert call('/health',origin='https://evil.example')[0]==403
        assert call('/health',origin='chrome-extension://'+'a'*32)[0]==200
        assert call('/jobs','POST',{'jobs':[row()]})[0]==200
        finish_scoring(bridge)
        assert len(call('/results')[1]['items'])==1
        assert call('/reserve','POST',{'job_id':'boss:abc','greeting':'wrong'})[0]==400
    finally:server.shutdown();server.server_close();thread.join()


def test_retry_reuses_event_loop_and_matcher(tmp_path):
    import asyncio
    loops=[]
    factories=[]
    async def match(job,profile):
        loops.append(asyncio.get_running_loop())
        return Match(job_id=job.id,status='failed',error='timeout') if len(loops)==1 else Match(job_id=job.id,score=.85,greeting='简短招呼语')
    def factory():
        factories.append(True)
        return SimpleNamespace(match=match)
    b=Bridge(tmp_path,profile_fixture(),matcher_factory=factory)
    try:
        b.ingest({'jobs':[row()]});finish_scoring(b)
        assert b.retry_failed({})['queued']==1
        finish_scoring(b)
        assert b.snapshot()['items'][0]['match']['status']=='ok'
        assert loops[0] is loops[1]
        assert len(factories)==1
        assert b.retry_failed({})['queued']==0
    finally:b.close()


def test_restore_preserves_report_and_matches(tmp_path):
    b=Bridge(tmp_path,profile_fixture(),matcher_factory=lambda:SimpleNamespace(match=AsyncMock(return_value=Match(job_id='boss:abc',score=.8,greeting='您好'))))
    b.ingest({'jobs':[row()]});finish_scoring(b)
    path=b.report.folder/'results.json'
    b.close()
    restored=Bridge(tmp_path,profile_fixture(),token='same-token')
    try:
        restored.restore(path)
        assert restored.report.folder==path.parent
        assert restored.snapshot()['items'][0]['match']['score']==.8
        assert restored.token=='same-token'
    finally:restored.close()


def test_expanded_greeting_length_is_accepted_for_sending(bridge):
    bridge.ingest({'jobs':[row()]});finish_scoring(bridge)
    long_greeting='您好！'+'相关项目经验。'*25
    assert 100 < len(long_greeting) < 300
    bridge.report.matches['boss:abc'].greeting=long_greeting
    ticket=bridge.reserve({'job_id':'boss:abc','greeting':long_greeting})
    assert ticket['greeting']==long_greeting


@pytest.mark.parametrize('evidence,expected', [(False,'pending_review'), (True,'submitted')])
def test_resume_delivery_requires_both_image_and_text(bridge,evidence,expected):
    folder=bridge.root/'.jobclaw';folder.mkdir(exist_ok=True)
    (folder/'resume.jpg').write_bytes(b'\xff\xd8\xfftest-jpeg')
    bridge.ingest({'jobs':[row()]});finish_scoring(bridge)
    greeting=bridge.report.matches['boss:abc'].greeting
    ticket=bridge.reserve({'job_id':'boss:abc','greeting':greeting,'include_resume':True})
    result=bridge.delivery({'reservation':ticket['reservation'],'status':'submitted','evidence':greeting,
                           'resume_evidence':ticket['resume']['sha256'] if evidence else None})
    assert result['status']==expected
    with pytest.raises(ValueError):bridge.reserve({'job_id':'boss:abc','greeting':greeting,'include_resume':True})


def test_missing_resume_does_not_reserve_or_send(bridge):
    bridge.ingest({'jobs':[row()]});finish_scoring(bridge)
    with pytest.raises(ValueError):
        bridge.reserve({'job_id':'boss:abc','greeting':bridge.report.matches['boss:abc'].greeting,'include_resume':True})
    assert not bridge.history.is_applied('boss:abc')
