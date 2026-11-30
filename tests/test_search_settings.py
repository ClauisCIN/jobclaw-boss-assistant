from unittest.mock import patch
import pytest
from jobclaw.extension_bridge import Bridge
from jobclaw.launcher import ensure_service, panel_url
from tests.test_extension_bridge import bridge, row, finish_scoring
from tests.test_workflow import profile_fixture


def settings(**changes):
    return dict(dict(minimum_daily_salary=300, minimum_score=75, cities=['101010100'],
                     queries=['Agent 实习'], limit=5), **changes)


def test_salary_change_reclassifies_and_scores_newly_eligible(bridge):
    bridge.ingest({'jobs':[row('200-400元/天')]})
    assert bridge.report.jobs['boss:abc'].metadata['eligibility']=='excluded'
    result=bridge.save_settings(settings(minimum_daily_salary=200))
    assert result['queued']==1
    finish_scoring(bridge)
    assert bridge.report.jobs['boss:abc'].metadata['eligibility']=='eligible'
    assert bridge.report.matches['boss:abc'].status=='ok'
    bridge.save_settings(settings(minimum_daily_salary=500))
    assert bridge.report.jobs['boss:abc'].metadata['eligibility']=='excluded'
    with pytest.raises(ValueError):
        bridge.reserve({'job_id':'boss:abc','greeting':bridge.report.matches['boss:abc'].greeting})


def test_threshold_city_and_persistence(bridge):
    bridge.ingest({'jobs':[row()]});finish_scoring(bridge)
    greeting=bridge.report.matches['boss:abc'].greeting
    for values in [settings(minimum_score=95),settings(cities=['101020100'])]:
        bridge.save_settings(values)
        with pytest.raises(ValueError):bridge.reserve({'job_id':'boss:abc','greeting':greeting})
    bridge.save_settings(settings(cities=['101190400','101190100']))
    restored=Bridge(bridge.root, profile_fixture())
    try:
        assert restored.search_settings()['cities']==['101190400','101190100']
        assert restored.profile.preferred_locations==['苏州','南京']
    finally: restored.close()


@pytest.mark.parametrize('changes',[{'minimum_daily_salary':-1},{'minimum_score':101},{'cities':[]},{'cities':['bad']},{'limit':0},{'limit':101},{'limit':True}])
def test_invalid_preferences_leave_previous_state(bridge,changes):
    before=bridge.search_settings()
    with pytest.raises(ValueError):bridge.save_settings(settings(**changes))
    assert bridge.search_settings()==before


def test_hundred_rows_persist_and_invalid_limit_explained_over_http(bridge):
    import http.client
    import json
    import threading
    from jobclaw.extension_bridge import create_server
    server=create_server(bridge,0)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        for limit,status in [(100,200),(101,400)]:
            conn=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=5)
            conn.request('POST','/settings',json.dumps(settings(limit=limit)),
                         {'Authorization':'Bearer '+bridge.token,'Content-Type':'application/json'})
            response=conn.getresponse();data=json.loads(response.read());conn.close()
            assert response.status==status
            if status==400:assert '1至100' in data['error']
        assert bridge.search_settings()['limit']==100
        restored=Bridge(bridge.root,profile_fixture())
        try:assert restored.search_settings()['limit']==100
        finally:restored.close()
    finally:server.shutdown();server.server_close();thread.join()


def test_archive_excludes_sending_and_keeps_pending_history(bridge):
    bridge.ingest({'jobs':[row()]});finish_scoring(bridge)
    text=bridge.report.matches['boss:abc'].greeting
    bridge.archive_jobs({'job_ids':['boss:abc'],'archived':True})
    with pytest.raises(ValueError):bridge.reserve({'job_id':'boss:abc','greeting':text})
    bridge.ingest({'jobs':[row()]})
    assert bridge.report.jobs['boss:abc'].metadata['archived']
    bridge.archive_jobs({'job_ids':['boss:abc'],'archived':False})
    bridge.reserve({'job_id':'boss:abc','greeting':text})
    bridge.archive_jobs({'job_ids':['boss:abc'],'archived':True})
    assert not bridge.report.jobs['boss:abc'].metadata['archived']
    assert bridge.history.status('boss:abc')=='pending_review'


def test_launcher_reuses_service(tmp_path):
    with patch('jobclaw.launcher.service_ready',return_value=True),patch('jobclaw.launcher.subprocess.Popen') as popen:
        ensure_service(tmp_path)
        popen.assert_not_called()
    assert panel_url(tmp_path)=='chrome://extensions/'

def test_hong_kong_persistence_and_delivery_city_validation(bridge):
    bridge.save_settings(settings(cities=['101320300']))
    assert bridge.profile.preferred_locations == ['香港']
    assert bridge.search_settings()['city_catalog']['101320300'] == '香港'
    bridge.ingest({'jobs': [{**row(), 'location':'香港中西区', 'search_city':'香港'}]})
    finish_scoring(bridge)
    job=bridge.report.jobs['boss:abc']
    assert job.metadata['eligibility'] == 'eligible'
    result=bridge.reserve({'job_id':job.id, 'greeting':bridge.report.matches[job.id].greeting})
    assert result
    restored=Bridge(bridge.root, profile_fixture())
    try:
        assert restored.search_settings()['cities'] == ['101320300']
        assert restored.profile.preferred_locations == ['香港']
    finally:
        restored.close()
