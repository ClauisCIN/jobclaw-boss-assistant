"""Regression coverage for collection, eligibility, scoring and confirmed sending."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from click.testing import CliRunner

from jobclaw.models import Job, JobSource, Match, Profile, ApplicationStatus
from jobclaw.config import Settings
from jobclaw.scraper.boss import BossScraper, _parse_boss_salary, stable_boss_id
from jobclaw.results import eligibility, Report
from jobclaw.matcher.llm_matcher import LLMMatcher
from jobclaw.cli import _run_pipeline, main
from jobclaw.applier.boss import BossApplier
from jobclaw.applier.history import ApplyHistory
from tests.test_boss_applier import _make_mock_page


def job_fixture(salary="300-400元/天", title="Python实习生"):
    return Job(
        id="boss:abc",
        source=JobSource.BOSS,
        title=title,
        company="TestCorp",
        location="北京",
        url="https://www.zhipin.com/job_detail/abc.html",
        description="使用Python和SQL开发数据处理工具。",
        salary=_parse_boss_salary(salary),
        metadata={"detail_complete": True},
    )


def profile_fixture():
    return Profile(
        name="测试", skills=["Python", "SQL"], internship_only=True, minimum_daily_salary=300
    )


@pytest.mark.parametrize(
    "text,status",
    [
        ("300-400元/天", "eligible"),
        ("200-400元/天", "excluded"),
        ("300元/天", "eligible"),
        ("300—500元/天", "eligible"),
        ("8-13K·13薪", "pending"),
        ("面议", "pending"),
    ],
)
def test_daily_salary_policy(text, status):
    assert eligibility(job_fixture(text), profile_fixture())[0] == status


def test_unclear_internship_and_incomplete_detail():
    assert eligibility(job_fixture(title="Python工程师"), profile_fixture())[0] == "pending"
    job = job_fixture()
    job.metadata["detail_complete"] = False
    assert eligibility(job, profile_fixture())[0] == "pending"


def test_stable_id_ignores_tracking():
    assert stable_boss_id("https://www.zhipin.com/job_detail/abc.html?lid=123") == "boss:abc"
    assert stable_boss_id("https://www.zhipin.com/job_detail/abc.html?lid=456") == "boss:abc"
    with pytest.raises(ValueError):
        stable_boss_id("https://www.zhipin.com")


def mock_scraper(rows):
    scraper = BossScraper(Settings())
    scraper._browser = MagicMock()
    scraper._browser.is_connected.return_value = True
    scraper._browser.contexts = [MagicMock()]
    page = MagicMock()
    page.is_closed.return_value = False
    page.url = "https://www.zhipin.com/web/geek/job?query=Python&city=101010100"
    for method in ("bring_to_front", "goto", "evaluate", "wait_for_timeout"):
        setattr(page, method, AsyncMock())
    locator = MagicMock()
    locator.count = AsyncMock(return_value=0)
    page.locator.return_value.first = locator
    scraper._page = page
    scraper._wait_results = AsyncMock()
    scraper._ready = AsyncMock(return_value=True)
    scraper._read_cards = AsyncMock(side_effect=rows)

    async def details(job):
        job.metadata["detail_complete"] = True

    scraper._detail = AsyncMock(side_effect=details)
    return scraper


def card(id="abc"):
    return dict(
        title="Python实习生",
        company="TestCorp",
        location="北京·海淀",
        salary="300-400元/天",
        href=f"/job_detail/{id}.html",
        tags=["实习"],
        summary="Python",
        text="Python实习生",
    )


@pytest.mark.asyncio
async def test_scraper_returns_jobs_and_checkpoints():
    scraper = mock_scraper([[card()]])
    scraper.on_job = MagicMock()
    with patch("jobclaw.scraper.boss._load_live_city_codes", new=AsyncMock(return_value={})):
        jobs = await scraper.scrape_jobs("Python", "北京", 1)
    assert len(jobs) == 1 and jobs[0].id == "boss:abc"
    assert jobs[0].location == "北京·海淀"
    assert scraper.on_job.call_count == 2
    assert scraper.last_error is None


@pytest.mark.asyncio
async def test_pagination_deduplicates_and_stops():
    scraper = mock_scraper([[card()], [card(), card("def")], [card(), card("def")]])
    with patch("jobclaw.scraper.boss._load_live_city_codes", new=AsyncMock(return_value={})):
        jobs = await scraper.scrape_jobs("Python", "北京", 10)
    assert len(jobs) == 2
    assert scraper._read_cards.await_count == 3


@pytest.mark.asyncio
async def test_error_retains_partial_results():
    scraper = mock_scraper([[card()], RuntimeError("closed")])
    with patch("jobclaw.scraper.boss._load_live_city_codes", new=AsyncMock(return_value={})):
        jobs = await scraper.scrape_jobs("Python", "北京", 10)
    assert len(jobs) == 1 and scraper.last_error


@pytest.mark.asyncio
async def test_empty_is_not_error():
    scraper = mock_scraper([[]])
    with patch("jobclaw.scraper.boss._load_live_city_codes", new=AsyncMock(return_value={})):
        assert await scraper.scrape_jobs("Python", "北京", 1) == []
    assert scraper.last_error is None


@pytest.mark.parametrize("closed,connected", [(True, True), (False, False)])
def test_browser_loss_explicit(closed, connected):
    scraper = mock_scraper([])
    scraper._page.is_closed.return_value = closed
    scraper._browser.is_connected.return_value = connected
    with pytest.raises(RuntimeError):
        scraper._check_connection()


@pytest.mark.asyncio
async def test_wrong_city_not_accepted():
    scraper = mock_scraper([])
    assert not await BossScraper._ready(scraper, scraper._page, "Python", "101020100")


@pytest.mark.asyncio
async def test_verification_can_resume():
    scraper = mock_scraper([])
    scraper._wait_results = BossScraper._wait_results.__get__(scraper)
    scraper._page.locator.return_value.first.wait_for = AsyncMock()
    scraper._ready = AsyncMock(side_effect=[False, True])
    with patch("builtins.input", return_value="") as prompt:
        await scraper._wait_results("Python", "北京", "101010100", "https://www.zhipin.com")
    assert prompt.call_count == 1


def make_matcher(content):
    matcher = LLMMatcher.__new__(LLMMatcher)
    matcher._claude_client = None
    matcher._llm = SimpleNamespace(ainvoke=AsyncMock(side_effect=content))
    return matcher


def valid_response():
    return SimpleNamespace(
        content=json.dumps(
            dict(
                score=0.88,
                reasoning=["技能匹配"],
                matched_skills=["Python"],
                missing_skills=[],
                greeting="您好，我有Python项目经验，对贵司实习岗位感兴趣，方便沟通吗？",
            ),
            ensure_ascii=False,
        )
    )


@pytest.mark.asyncio
async def test_llm_retry_and_validation():
    matcher = make_matcher([SimpleNamespace(content="not json"), valid_response()])
    with patch("jobclaw.matcher.llm_matcher.asyncio.sleep", new=AsyncMock()):
        result = await matcher.match(job_fixture(), profile_fixture())
    assert result.status == "ok" and result.score == 0.88
    assert matcher._llm.ainvoke.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [TimeoutError(), ValueError("invalid")])
async def test_llm_failure_not_zero(error):
    matcher = make_matcher([error, error])
    with patch("jobclaw.matcher.llm_matcher.asyncio.sleep", new=AsyncMock()):
        result = await matcher.match(job_fixture(), profile_fixture())
    assert result.status == "failed" and result.score is None


@pytest.mark.asyncio
@pytest.mark.parametrize("send,confirm", [(False, False), (True, False)])
async def test_pipeline_does_not_send_without_confirmation(tmp_path, send, confirm):
    job = job_fixture()

    async def collect(platform, queries, cities, limit, report):
        report.jobs[job.id] = job

    matcher = MagicMock()
    matcher.match = AsyncMock(return_value=Match(job_id=job.id, score=0.9, greeting="已确认文本"))
    with (
        patch("jobclaw.cli.PROJECT", tmp_path),
        patch("jobclaw.cli._collect", side_effect=collect),
        patch("jobclaw.cli.load_profile", return_value=profile_fixture()),
        patch("jobclaw.cli.LLMMatcher", return_value=matcher),
        patch("jobclaw.cli._confirm_send", return_value=confirm) as prompt,
        patch("jobclaw.cli.BossApplier") as applier,
    ):
        await _run_pipeline("boss", ("Python",), ("北京",), Path("me.yaml"), 1, send)
    applier.assert_not_called()
    assert prompt.call_count == int(send)
    report = json.loads(
        next((tmp_path / "outputs").glob("*/results.json")).read_text(encoding="utf-8")
    )
    assert report["matches"][0]["greeting"] == "已确认文本"


@pytest.mark.asyncio
async def test_sent_text_is_confirmed_text(tmp_path):
    job = job_fixture(title="大模型工程师")
    history = ApplyHistory(tmp_path / "history.json")
    applier = BossApplier(Settings(boss_greeting="另一个模板"), history=history)
    page = _make_mock_page()
    page.context.pages = [page]
    with patch("jobclaw.applier.boss.asyncio.sleep", new=AsyncMock()):
        result = await applier._do_apply(page, job, profile_fixture(), 0, "审核后的文本")
    assert result.status == ApplicationStatus.SUBMITTED
    assert result.extra["greeting_sent"] == "审核后的文本"
    assert page.wait_for_function.call_args.kwargs["arg"] == "审核后的文本"


@pytest.mark.asyncio
async def test_unknown_delivery_blocks_repeat(tmp_path):
    job = job_fixture(title="大模型工程师")
    history = ApplyHistory(tmp_path / "history.json")
    applier = BossApplier(Settings(), history=history)
    page = _make_mock_page()
    page.wait_for_function = AsyncMock(side_effect=TimeoutError())
    with patch("jobclaw.applier.boss.asyncio.sleep", new=AsyncMock()):
        result = await applier._do_apply(page, job, profile_fixture(), 0, "审核后的文本")
    assert result.status == ApplicationStatus.PENDING_REVIEW
    assert history.status(job.id) == "pending_review"
    repeat = await applier.apply(job, profile_fixture(), "审核后的文本")
    assert repeat.status == ApplicationStatus.PENDING_REVIEW


def test_repeated_queries_cli():
    with patch("jobclaw.cli._scrape", new=AsyncMock()) as scrape:
        result = CliRunner().invoke(
            main, ["scrape", "--query", "Python", "--query", "Agent", "--location", "北京"]
        )
    assert result.exit_code == 0
    assert scrape.call_args.kwargs["query"] == ("Python", "Agent")


def test_report_keeps_failed_scores(tmp_path):
    report = Report(tmp_path)
    job = job_fixture()
    report.jobs[job.id] = job
    report.matches[job.id] = Match(job_id=job.id, status="failed", error="TimeoutError")
    report.save()
    assert "评分失败" in (report.folder / "report.md").read_text(encoding="utf-8")
    assert (
        json.loads((report.folder / "results.json").read_text(encoding="utf-8"))["matches"][0][
            "score"
        ]
        is None
    )

@pytest.mark.asyncio
async def test_scraper_exit_only_detaches():
    scraper = mock_scraper([])
    scraper._playwright = SimpleNamespace(stop=AsyncMock())
    await scraper.__aexit__(None, None, None)
    scraper._playwright.stop.assert_awaited_once()
    scraper._browser.close.assert_not_called()
    scraper._page.close.assert_not_called()


def test_profile_and_city_policy(tmp_path):
    from jobclaw.profile.loader import load_profile
    sample = tmp_path / 'candidate.yaml'
    sample.write_text('name: Test Candidate\nskills: [Python, SQL]\npreferences:\n  internship_only: true\n  minimum_daily_salary: 300\n  locations: [北京]\n', encoding='utf-8')
    profile = load_profile(sample)
    assert profile.internship_only and profile.minimum_daily_salary == 300
    assert profile.salary_expectation is None
    job = job_fixture()
    job.metadata['search_city'] = '上海'
    assert eligibility(job, profile)[0] == 'pending'


def test_log_redacts_credentials():
    import logging
    from jobclaw.diagnostics import RedactingFormatter
    formatter = RedactingFormatter('%(message)s')
    formatter.secrets = ('my-private-key',)
    record = logging.LogRecord('test', logging.ERROR, '', 0,
        'key=my-private-key Bearer sk-abcdef URL https://example.com/path?cookie=secret', (), None)
    text = formatter.format(record)
    assert 'my-private-key' not in text and 'sk-abcdef' not in text and 'cookie=secret' not in text

@pytest.mark.asyncio
async def test_long_greeting_gets_explicit_length_feedback():
    response=valid_response()
    data=json.loads(response.content);data['greeting']='长'*316
    matcher=make_matcher([SimpleNamespace(content=json.dumps(data)),valid_response()])
    with patch('jobclaw.matcher.llm_matcher.asyncio.sleep',new=AsyncMock()):
        result=await matcher.match(job_fixture(),profile_fixture())
    assert result.status=='ok' and len(result.greeting)<=300
    second=matcher._llm.ainvoke.call_args_list[1].args[0][1].content
    assert '316' in second and '160-240' in second

@pytest.mark.asyncio
async def test_unsupported_learning_claim_is_regenerated():
    response=valid_response()
    data=json.loads(response.content)
    data['greeting']='您好，我熟悉Python，正在学习Go和Java。'
    matcher=make_matcher([SimpleNamespace(content=json.dumps(data)),valid_response()])
    with patch('jobclaw.matcher.llm_matcher.asyncio.sleep',new=AsyncMock()):
        result=await matcher.match(job_fixture(),profile_fixture())
    assert result.status=='ok'
    assert 'Go' not in result.greeting and 'Java' not in result.greeting
    second=matcher._llm.ainvoke.call_args_list[1].args[0][1].content
    assert 'NOT in the candidate profile' in second

@pytest.mark.asyncio
async def test_required_opening_is_enforced():
    profile=profile_fixture()
    profile.greeting_opening='您好！我是某理工大学本科生，可尽快到岗，每周五天，至少三个月。'
    corrected=json.loads(valid_response().content)
    corrected['greeting']=profile.greeting_opening+'我有Python和SQL基础，对该实习岗位很感兴趣。'
    matcher=make_matcher([valid_response(),SimpleNamespace(content=json.dumps(corrected))])
    with patch('jobclaw.matcher.llm_matcher.asyncio.sleep',new=AsyncMock()):
        result=await matcher.match(job_fixture(),profile)
    assert result.status=='ok' and result.greeting.startswith(profile.greeting_opening)
    assert profile.greeting_opening in matcher._llm.ainvoke.call_args_list[1].args[0][1].content
