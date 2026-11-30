"""Command-line interface for JobClaw workflows."""

from __future__ import annotations

import asyncio
from pathlib import Path

import click

from jobclaw.applier.boss import BossApplier
from jobclaw.auth.browser_login import (
    PLATFORM_CONFIG,
    cookies_valid,
    get_cookie_age_hours,
    interactive_login,
)
from jobclaw.config import get_settings
from jobclaw.matcher.llm_matcher import LLMMatcher
from jobclaw.models import JobSource
from jobclaw.diagnostics import configure_logging
from jobclaw.results import Report, eligibility
from jobclaw.applier.history import ApplyHistory
from jobclaw.profile.loader import load_profile
from jobclaw.scraper.boss import BossScraper
from jobclaw.scraper.linkedin import LinkedInScraper


@click.group(help="JobClaw: AI-powered job hunting agent.")
def main() -> None:
    """Root CLI group."""
    configure_logging(get_settings().jobclaw_log_level)


@main.command("validate-profile")
@click.option(
    "--profile",
    "profile_path",
    type=click.Path(path_type=Path, exists=True, dir_okay=False),
    required=True,
    help="Path to profile YAML or JSON file.",
)
def validate_profile_command(profile_path: Path) -> None:
    """Validate a profile document against the Profile model."""

    profile = load_profile(profile_path)
    click.echo(f"Profile OK: {profile.name} ({len(profile.skills)} skills)")


@main.command("scrape")
@click.option("--platform", type=click.Choice(["boss", "linkedin", "all"]), default="boss")
@click.option("--query", required=True, multiple=True, help="Search query, e.g. 'Python Engineer'.")
@click.option(
    "--location", "locations", multiple=True, help="Target city; repeat for multiple cities."
)
@click.option("--limit", default=20, show_default=True, type=click.IntRange(1, 500))
def scrape_command(
    platform: str, query: tuple[str, ...], locations: tuple[str, ...], limit: int
) -> None:
    """Scrape jobs from selected platforms and print a summary."""

    asyncio.run(_scrape(platform=platform, query=query, locations=locations, limit=limit))


@main.command("run")
@click.option("--platform", type=click.Choice(["boss", "linkedin", "all"]), default="boss")
@click.option("--query", required=True, multiple=True, help="Search query, e.g. 'AI Engineer'.")
@click.option(
    "--location", "locations", multiple=True, help="Target city; repeat for multiple cities."
)
@click.option(
    "--profile",
    "profile_path",
    type=click.Path(path_type=Path, exists=True, dir_okay=False),
    required=True,
)
@click.option("--limit", default=20, show_default=True, type=click.IntRange(1, 500))
@click.option(
    "--apply",
    "send_messages",
    is_flag=True,
    help="Send greetings to qualifying jobs; without this flag, only preview.",
)
def run_command(
    platform: str,
    query: tuple[str, ...],
    locations: tuple[str, ...],
    profile_path: Path,
    limit: int,
    send_messages: bool,
) -> None:
    """Run collection, matching, reporting and optionally confirmed sending."""

    asyncio.run(
        _run_pipeline(
            platform=platform,
            query=query,
            locations=locations,
            profile_path=profile_path,
            limit=limit,
            send_messages=send_messages,
        )
    )


@main.command("login")
@click.option(
    "--platform",
    type=click.Choice(["boss", "linkedin", "all"]),
    default="boss",
    show_default=True,
    help="Platform to log in to.",
)
@click.option("--check", is_flag=True, help="Only check if existing cookies are valid.")
def login_command(platform: str, check: bool) -> None:
    """Interactive browser login to save cookies."""
    platforms = list(PLATFORM_CONFIG.keys()) if platform == "all" else [platform]
    asyncio.run(_login(platforms=platforms, check_only=check))


async def _login(platforms: list[str], check_only: bool) -> None:
    """Internal async login workflow."""
    for plat in platforms:
        if check_only:
            age = get_cookie_age_hours(plat)
            if age is not None:
                click.echo(f"[{plat}] Cookie file age: {age:.1f} hours")
            else:
                click.echo(f"[{plat}] No saved cookies found.")
                continue

            click.echo(f"[{plat}] Validating cookies...")
            valid = await cookies_valid(plat)
            if valid:
                status = (
                    "Saved BOSS session cookies are present (server acceptance not checked)."
                    if plat == "boss"
                    else "Cookies are valid!"
                )
                click.echo(click.style(f"[{plat}] ✅ {status}", fg="green"))
            else:
                click.echo(
                    click.style(
                        f"[{plat}] ❌ Cookies expired or invalid. Run: jobclaw login --platform {plat}",
                        fg="red",
                    )
                )
            continue

        # Interactive login
        click.echo(f"[{plat}] Opening browser for login...")
        if plat != "boss":
            click.echo("Complete sign-in in the browser, then press Enter here to save cookies.")
        try:
            key_cookies = await interactive_login(plat)
            click.echo(click.style(f"[{plat}] ✅ Login successful!", fg="green"))
            click.echo(f"  Key cookies saved: {', '.join(key_cookies.keys())}")
            age = get_cookie_age_hours(plat)
            if age is not None:
                click.echo(f"  Cookie file age: {age:.1f} hours")
        except TimeoutError as e:
            click.echo(click.style(f"[{plat}] ❌ {e}", fg="red"))
        except Exception as e:
            click.echo(click.style(f"[{plat}] ❌ Login failed: {e}", fg="red"))


PROJECT = Path(__file__).resolve().parents[1]


async def _collect(platform, queries, locations, limit, report):
    settings = get_settings()
    scrapers = []
    if platform in {"boss", "all"}:
        scrapers.append(BossScraper(settings))
    if platform in {"linkedin", "all"}:
        scrapers.append(LinkedInScraper(settings))
    for scraper in scrapers:

        def checkpoint(job):
            report.jobs[job.id] = job
            report.save()

        if isinstance(scraper, BossScraper):
            scraper.on_job = checkpoint
        try:
            async with scraper:
                for city in locations:
                    for query in queries:
                        click.echo(f"正在搜索 {scraper.source.value} / {city} / {query}")
                        jobs = await scraper.scrape_jobs(query=query, location=city, limit=limit)
                        for job in jobs:
                            report.jobs.setdefault(job.id, job)
                        error = getattr(scraper, "last_error", None)
                        if error:
                            # Full details are in the redacted local log.
                            report.errors.append(
                                f"{city}/{query} 抓取未完成，请查看 work/logs/jobclaw.log"
                            )
                        report.save()
                        click.echo(f"读取 {len(jobs)} 条；累计去重后 {len(report.jobs)} 条")
                        if error:
                            return
        except Exception as exc:
            import logging

            logging.getLogger(__name__).exception("Collection failed")
            report.errors.append(f"抓取失败：{type(exc).__name__}，请查看日志")
            report.save()


async def _scrape(platform, query, locations, limit):
    report = Report(PROJECT / "outputs")
    try:
        await _collect(
            platform,
            (query,) if isinstance(query, str) else query,
            locations or ("北京",),
            limit,
            report,
        )
    finally:
        report.save()
        click.echo(f"结果已保存：{report.folder}")
    if report.errors:
        raise click.ClickException("抓取未完成；已保存可用岗位与错误提示。")
    if not report.jobs:
        click.echo("当前搜索条件下没有岗位。")


def _show_job(job, match=None):
    click.echo(f"\n{job.company}｜{job.title}｜{job.location or '城市待确认'}")
    click.echo(f"薪资：{job.salary.raw if job.salary else '未注明'}\n链接：{job.url}")
    click.echo(f"筛选：{job.metadata.get('eligibility_reason', '')}")
    if match:
        if match.status != "ok" or match.score is None:
            click.echo("评分失败（不是零分），可稍后重试。")
            return
        click.echo(f"匹配分数：{match.score:.0%}")
        for reason in match.reasoning:
            click.echo(f"  - {reason}")
        click.echo(f"匹配技能：{', '.join(match.matched_skills)}")
        click.echo(f"缺少技能：{', '.join(match.missing_skills)}")
        click.echo(f"招呼语：{match.greeting}")


def _confirm_send(job, greeting):
    click.echo(f"\n接收方：{job.company} / {job.title}\n岗位：{job.url}\n最终发送文本：{greeting}")
    click.echo("BOSS 点击立即沟通时可能先发送平台默认招呼语；自定义消息将以以上文本发送。")
    return click.confirm("确认现在发起沟通并发送？", default=False)


async def _run_pipeline(platform, query, locations, profile_path, limit, send_messages=False):
    settings = get_settings()
    profile = load_profile(profile_path)
    report = Report(PROJECT / "outputs")
    matcher = None
    try:
        try:
            matcher = LLMMatcher(model_name=settings.jobclaw_llm_model)
        except Exception as exc:
            report.errors.append(
                f"评分配置不可用：{type(exc).__name__}。请检查项目 .env 中的模型与密钥。"
            )
            click.echo("模型未配置成功；将先保存抓取结果。请检查项目 .env 中的 DEEPSEEK_API_KEY。")
        await _collect(
            platform,
            (query,) if isinstance(query, str) else query,
            locations or tuple(profile.preferred_locations) or ("北京",),
            limit,
            report,
        )
        for job in report.jobs.values():
            status, reason = eligibility(job, profile)
            job.metadata.update(eligibility=status, eligibility_reason=reason)
            if status == "eligible" and matcher:
                report.matches[job.id] = await matcher.match(job, profile)
            report.save()
        ranked = sorted(
            report.jobs.values(),
            key=lambda j: (
                report.matches[j.id].score
                if j.id in report.matches and report.matches[j.id].score is not None
                else -1
            ),
            reverse=True,
        )
        for job in ranked:
            _show_job(job, report.matches.get(job.id))
        if not send_messages:
            click.echo("预览完成，没有发送消息。使用 --apply 才会逐条询问是否发送。")
        else:
            history = ApplyHistory(PROJECT / ".jobclaw" / "apply_history.json")
            if history.has_legacy_ids:
                click.echo("发现旧随机编号历史，无法可靠关联新岗位；将检查页面已有沟通状态。")
            for job in ranked:
                match = report.matches.get(job.id)
                if (
                    job.metadata.get("eligibility") != "eligible"
                    or not match
                    or match.status != "ok"
                    or match.score is None
                    or match.score < 0.75
                ):
                    continue
                if history.is_applied(job.id):
                    click.echo(f"跳过已发送或待核验岗位：{job.title} ({history.status(job.id)})")
                    continue
                if job.source != JobSource.BOSS:
                    click.echo("本轮发送仅支持已核验的 BOSS 岗位。")
                    continue
                if not match.greeting or not _confirm_send(job, match.greeting):
                    continue
                async with BossApplier(settings, history=history) as applier:
                    result = await applier.apply(job, profile, greeting=match.greeting)
                    report.applications.append(result)
                    report.save()
                    click.echo(f"发送状态：{result.status.value}；{result.extra.get('reason', '')}")
        if not report.jobs and not report.errors:
            click.echo("当前搜索条件下没有岗位。")
    finally:
        report.save()
        click.echo(f"结果已保存：{report.folder}")
    if report.errors:
        raise click.ClickException("本轮存在未完成步骤；可用结果已保存在报告中。")
    if any(m.status == "failed" for m in report.matches.values()):
        raise click.ClickException("部分岗位评分失败，已在报告中标明。")


@main.command("serve")
@click.option(
    "--profile",
    "profile_path",
    type=click.Path(path_type=Path, exists=True, dir_okay=False),
    required=True,
)
@click.option("--port", default=9224, type=click.IntRange(1024, 65535))
@click.option(
    "--resume",
    type=click.Path(path_type=Path, exists=True, dir_okay=False),
    help="Resume an existing results.json report.",
)
def serve_command(profile_path, port, resume):
    """Start the local Chrome-extension collector and scoring bridge."""
    from jobclaw.extension_bridge import serve

    serve(profile_path, port, resume)


if __name__ == "__main__":
    main()
