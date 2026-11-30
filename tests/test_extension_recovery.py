import json
import os

from jobclaw.extension_bridge import latest_saved_report


def test_recovery_skips_newer_empty_and_broken_reports(tmp_path):
    for name, content, timestamp in [
        ('old', {'jobs': [{'id': 'boss:old'}]}, 100),
        ('working', {'jobs': [{'id': 'boss:latest'}]}, 200),
        ('empty', {'jobs': []}, 300),
        ('broken', None, 400),
    ]:
        path = tmp_path / 'outputs' / name / 'results.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(content) if content else '{', encoding='utf-8')
        os.utime(path, (timestamp, timestamp))
    assert latest_saved_report(tmp_path) == tmp_path / 'outputs/working/results.json'


def test_first_start_without_reports(tmp_path):
    assert latest_saved_report(tmp_path) is None
