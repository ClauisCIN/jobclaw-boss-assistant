import json
from tests.test_extension_bridge import bridge


def test_snapshot_compacts_large_history(bridge):
    from jobclaw.extension_bridge import normalize_job
    from tests.test_extension_bridge import row
    for i in range(1800):
        value = {**row(), "url": f"https://www.zhipin.com/job_detail/snap{i}.html",
                 "title": f"岗位{i}", "description": "x" * 15000,
                 "requirements": "y" * 5000}
        bridge.report.jobs[f"boss:snap{i}"] = normalize_job(value)
    data = bridge.snapshot()
    encoded = json.dumps(data, ensure_ascii=False)
    assert data["total_items"] == 1800
    assert data["items_truncated"] is True
    assert len(data["items"]) <= 1500
    assert len(encoded) < 2_000_000
    assert max(len(i["job"]["description"]) for i in data["items"]) <= 800
