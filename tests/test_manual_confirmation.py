from tests.test_extension_bridge import bridge

def test_manual_confirmation_releases_pending_review_without_sending(bridge):
    from tests.test_extension_bridge import finish_scoring, row
    bridge.ingest({'jobs': [row()]})
    finish_scoring(bridge)
    greeting = bridge.report.matches['boss:abc'].greeting
    ticket = bridge.reserve({'job_id': 'boss:abc', 'greeting': greeting})
    bridge.delivery({'reservation': ticket['reservation'], 'status': 'pending_review'})
    before = len(bridge.report.applications)
    result = bridge.manual_confirm({'job_id': 'boss:abc'})
    assert result == {'status': 'submitted', 'manual': True}
    assert bridge.history.status('boss:abc') == 'submitted'
    assert len(bridge.report.applications) == before + 1
    assert bridge.report.applications[-1].extra['manual_confirmation'] is True
    assert bridge.snapshot()['items'][0]['delivery'] == 'submitted'
    try:
        bridge.manual_confirm({'job_id': 'boss:abc'})
    except ValueError as exc:
        assert '待核验' in str(exc)
    else:
        raise AssertionError('manual confirmation must be one-time')
