"""Authenticated loopback bridge for the ordinary-Chrome extension."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import threading
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from jobclaw.applier.history import ApplyHistory
from jobclaw.greeting import MAX_GREETING_LENGTH
from jobclaw.config import get_settings
from jobclaw.matcher.llm_matcher import LLMMatcher
from jobclaw.models import Application, ApplicationStatus, Job, JobSource, Match
from jobclaw.profile.loader import load_profile
from jobclaw.results import Report, eligibility
from jobclaw.scraper.boss import _parse_boss_salary, stable_boss_id

logger = logging.getLogger(__name__)
# BOSS public city catalog, retrieved 2026-11-20 from
# https://www.zhipin.com/wapi/zpCommon/data/city.json (city level only).
CITY_CODES = json.loads(Path(__file__).with_name("boss_cities.json").read_text(encoding="utf-8"))


def normalize_job(raw):
    url = str(raw.get("url", ""))
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "www.zhipin.com"
        or not re.fullmatch(r"/job_detail/[\w~-]+\.html", parsed.path)
    ):
        raise ValueError("仅接受 BOSS 岗位详情链接")

    def value(key, maximum=500):
        return str(raw.get(key) or "").strip()[:maximum]

    title, company = value("title"), value("company")
    if not title or not company:
        raise ValueError("岗位缺少名称或公司")
    description = value("description", 15000)
    tags = raw.get("tags", [])
    if not isinstance(tags, list):
        raise ValueError("tags 必须为列表")
    return Job(
        id=stable_boss_id(url),
        source=JobSource.BOSS,
        title=title,
        company=company,
        location=value("location"),
        url=url,
        description=description,
        tags=[str(t)[:100] for t in tags[:30]],
        salary=_parse_boss_salary(value("salary")),
        metadata={
            "collector": "chrome_extension",
            "search_city": value("search_city"),
            "search_query": value("search_query"),
            "detail_complete": bool(description) and bool(raw.get("detail_complete")),
            "detail_requirements": value("requirements", 2000),
            "contact_evidence": value("contact_evidence") if value("contact_evidence") in ("继续沟通", "已沟通", "已投递", "已申请") else "",
        },
    )


class Bridge:
    def _record_contact(self, job, evidence):
        # Never turn an unresolved send into a claimed success or erase its history.
        if not self.history.is_applied(job.id):
            self.history.mark_applied(job.id, "existing_contact")
        job.metadata.update(contact_evidence=evidence, contact_checked_at=datetime.now(timezone.utc).isoformat())
        if self.history.status(job.id) == "existing_contact":
            job.metadata.update(eligibility="excluded", eligibility_reason="BOSS已有沟通，自动排除重复投递")
        if self.history.status(job.id) != "pending_review":
            job.metadata["archived"] = True

    def contacted(self, payload):
        evidence = payload.get("evidence")
        if evidence not in ("继续沟通", "已沟通", "已投递", "已申请"):
            raise ValueError("缺少明确的已有沟通标记")
        with self.lock:
            job = self.report.jobs.get(payload.get("job_id"))
            if not job:
                raise ValueError("岗位不存在")
            self._record_contact(job, evidence)
            self.report.save()
        return {"ok": True}

    def autostart_settings(self, payload):
        from jobclaw.launcher import autostart
        if type(payload.get('enabled')) is not bool: raise ValueError('无效开关')
        return autostart(payload['enabled'],self.root)

    def job_status(self, payload):
        state = payload.get('status')
        if state not in ('open', 'closed', 'unknown'):
            raise ValueError('无效岗位状态')
        with self.lock:
            job = self.report.jobs.get(payload.get('job_id'))
            if not job:
                raise ValueError('岗位不存在')
            job.metadata['status_checked_at'] = datetime.now(timezone.utc).isoformat()
            job.metadata['status_check_result'] = state
            if state == 'open' and payload.get('contact_evidence') == '继续沟通':
                self._record_contact(job, '继续沟通')
            if state != 'unknown':
                job.metadata['recruitment_status'] = state
                if state == 'closed':
                    job.metadata['archived'] = True
            self.report.save()
        return {'ok': True}

    def search_settings(self):
        return {**self.preferences, "city_catalog": CITY_CODES}

    def save_settings(self, payload):
        floor, score, limit = payload.get("minimum_daily_salary"), payload.get("minimum_score"), payload.get("limit")
        cities, queries = payload.get("cities"), payload.get("queries")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("每个关键词/城市读取条数须为1至100的整数")
        if (type(floor) not in (int, float) or not 0 <= floor <= 10000 or
                type(score) is not int or not 0 <= score <= 100 or
                not isinstance(cities, list) or not cities or any(c not in CITY_CODES for c in cities) or
                not isinstance(queries, list) or not 1 <= len(queries) <= 10 or
                any(not isinstance(q, str) or not q.strip() or len(q) > 100 for q in queries)):
            raise ValueError("请检查求职条件：日薪须为0至10000，评分须为0至100的整数，至少选择一个城市，并填写1至10个关键词")
        with self.lock:
            if self.pending or self.reservations:
                raise ValueError("请等待评分或发送完成后修改条件")
            self.preferences = {"minimum_daily_salary": floor, "minimum_score": score, "limit": limit,
                                "cities": list(dict.fromkeys(cities)), "queries": [q.strip() for q in queries]}
            self.profile.preferred_locations = [CITY_CODES[c] for c in self.preferences["cities"]]
            self.profile.minimum_daily_salary = floor
            path = self.root / ".jobclaw/search-settings.json"
            path.parent.mkdir(exist_ok=True)
            temp = path.with_suffix(".tmp")
            temp.write_text(json.dumps(self.preferences, ensure_ascii=False), encoding="utf-8")
            temp.replace(path)
            for job in self.report.jobs.values():
                if self.history.status(job.id) == "existing_contact":
                    continue
                state, reason = eligibility(job, self.profile)
                job.metadata.update(eligibility=state, eligibility_reason=reason)
            self.report.save()
        return {"settings": self.search_settings(), **self.retry_failed({})}

    def archive_jobs(self, payload):
        with self.lock:
            ids = payload.get("job_ids", [])
            if not isinstance(ids, list) or len(ids) > 10000:
                raise ValueError("无效岗位列表")
            for job_id in ids:
                job = self.report.jobs.get(job_id)
                if job and self.history.status(job_id) != "pending_review":
                    job.metadata["archived"] = payload.get("archived") is True
            self.report.save()
        return {"ok": True}

    def save_diagnostics(self, payload):
        if not isinstance(payload.get("nodes"), list) or len(payload["nodes"]) > 250:
            raise ValueError("无效页面诊断")
        # Keep structural fields only; never persist arbitrary page text or credentials.
        allowed = {"tag", "id", "classes", "parent", "type", "accept", "editable", "visible", "children"}
        data = {"path": str(payload.get("path", "")).split("?")[0][:150],
                "nodes": [{k: v for k, v in n.items() if k in allowed} for n in payload["nodes"] if isinstance(n, dict)]}
        folder = self.root / "work"
        folder.mkdir(exist_ok=True)
        (folder / "chat-diagnostics.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"ok": True}

    def resume_image(self):
        path = self.root / ".jobclaw" / "resume.jpg"
        if not path.exists():
            raise ValueError("请先配置简历图片")
        content = path.read_bytes()
        if not content.startswith(b"\xff\xd8\xff") or len(content) > 10_000_000:
            raise ValueError("简历图片必须为10MB以内的JPEG")
        return {"name": "resume.jpg", "mime": "image/jpeg",
                "sha256": hashlib.sha256(content).hexdigest(),
                "data_url": "data:image/jpeg;base64," + base64.b64encode(content).decode("ascii")}

    def __init__(self, root, profile, token=None, matcher_factory=LLMMatcher):
        self.root = Path(root)
        self.profile = profile
        self.preferences = {"minimum_daily_salary": profile.minimum_daily_salary or 300, "minimum_score": 75,
                            "limit": 5, "cities": ["101010100"], "queries": ["Python 实习", "Agent 实习", "AI应用 实习"]}
        preferences_file = self.root / ".jobclaw/search-settings.json"
        if preferences_file.exists():
            self.preferences.update(json.loads(preferences_file.read_text(encoding="utf-8")))
            self.profile.minimum_daily_salary = self.preferences["minimum_daily_salary"]
        self.profile.preferred_locations = [CITY_CODES[c] for c in self.preferences["cities"] if c in CITY_CODES]
        self.token = token or secrets.token_urlsafe(32)
        self.report = Report(self.root / "outputs")
        self.history = ApplyHistory(self.root / ".jobclaw" / "apply_history.json")
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="jobclaw-score")
        self.pending = set()
        self.reservations = {}
        self.matcher_factory = matcher_factory
        self._runner = None
        self._matcher = None
        self.report.save()

    def ingest(self, payload):
        rows = payload.get("jobs")
        if not isinstance(rows, list) or not 1 <= len(rows) <= 50:
            raise ValueError("每次提交1至50个岗位")
        # Validate entire request before saving any row.
        jobs = [normalize_job(row) for row in rows]
        to_score = []
        with self.lock:
            for job in jobs:
                old = self.report.jobs.get(job.id)
                if job.metadata.get("contact_evidence"):
                    target = old or job
                    self._record_contact(target, job.metadata["contact_evidence"])
                    self.report.jobs[job.id] = target
                    continue
                if old and old.metadata.get("archived"):
                    job.metadata["archived"] = True
                if old:
                    for key in ('recruitment_status', 'status_checked_at', 'status_check_result'):
                        if key in old.metadata:
                            job.metadata[key] = old.metadata[key]
                if (
                    old
                    and old.metadata.get("detail_complete")
                    and not job.metadata["detail_complete"]
                ):
                    continue
                if self.history.is_applied(job.id) or job.id in self.pending:
                    continue
                status, reason = eligibility(job, self.profile)
                job.metadata.update(eligibility=status, eligibility_reason=reason)
                changed = old is None or any(
                    getattr(old, k) != getattr(job, k)
                    for k in ("title", "company", "description", "salary", "location", "tags")
                )
                old_match = self.report.matches.get(job.id)
                self.report.jobs[job.id] = job
                if changed:
                    self.report.matches.pop(job.id, None)
                if status == "eligible" and (
                    changed or not old_match or old_match.status == "failed"
                ):
                    self.pending.add(job.id)
                    to_score.append(job)
            self.report.save()
        if to_score:
            self.pool.submit(self._score, to_score)
        return {"accepted": len(jobs), "queued": len(to_score)}

    def _score(self, jobs):
        async def run():
            try:
                if self._matcher is None:
                    self._matcher = self.matcher_factory()
                matcher = self._matcher
            except Exception as exc:
                logger.warning("LLM setup failed: %s", type(exc).__name__)
                matcher = None
            for job in jobs:
                with self.lock:
                    if self.history.is_applied(job.id):
                        self.pending.discard(job.id)
                        continue
                try:
                    match = (
                        await matcher.match(job, self.profile)
                        if matcher
                        else Match(
                            job_id=job.id,
                            status="failed",
                            error="configuration",
                            reasoning=["模型配置失败，请检查项目 .env"],
                        )
                    )
                except Exception as exc:
                    match = Match(job_id=job.id, status="failed", error=type(exc).__name__)
                with self.lock:
                    if not self.history.is_applied(job.id):
                        self.report.matches[job.id] = match
                    self.pending.discard(job.id)
                    self.report.save()

        # All model requests share this worker thread and event loop. Cached HTTP
        # clients must never be reused across closed asyncio.run() loops.
        if self._runner is None:
            self._runner = asyncio.Runner()
        self._runner.run(run())

    def retry_failed(self, payload):
        with self.lock:
            jobs = [
                job
                for job in self.report.jobs.values()
                if eligibility(job, self.profile)[0] == "eligible"
                and not job.metadata.get("archived") and not self.history.is_applied(job.id)
                and job.id not in self.pending
                and (
                    job.id not in self.report.matches
                    or self.report.matches[job.id].status == "failed"
                )
            ]
            self.pending.update(job.id for job in jobs)
        if jobs:
            self.pool.submit(self._score, jobs)
        return {"queued": len(jobs)}

    def restore(self, path):
        path = Path(path).resolve()
        if (
            not path.is_relative_to((self.root / "outputs").resolve())
            or path.name != "results.json"
        ):
            raise ValueError("只能恢复项目outputs目录内的results.json")
        data = json.loads(path.read_text(encoding="utf-8"))
        with self.lock:
            self.report.jobs = {j.id: j for j in map(Job.model_validate, data.get("jobs", []))}
            self.report.matches = {
                m.job_id: m for m in map(Match.model_validate, data.get("matches", []))
            }
            self.report.applications = [
                Application.model_validate(a) for a in data.get("applications", [])
            ]
            self.report.errors = data.get("errors", [])
            self.report.folder = path.parent
            self.report.save()

    def snapshot(self):
        with self.lock:
            items = []
            failure_stages = {a.job_id: a.extra.get("failure_stage", "") for a in self.report.applications}
            jobs = list(self.report.jobs.values())
            priority = [j for j in jobs if self.history.status(j.id) == "pending_review" or not j.metadata.get("archived")]
            selected_by_id = {j.id: j for j in priority[-1200:] + jobs[-300:]}
            for job in selected_by_id.values():
                match = self.report.matches.get(job.id)
                job_data = job.model_dump(mode="json")
                job_data["description"] = (job_data.get("description") or "")[:800]
                metadata = job_data.get("metadata") or {}
                metadata.pop("detail_requirements", None)
                job_data["metadata"] = metadata
                items.append(
                    {
                        "job": job_data,
                        "match": match.model_dump(mode="json") if match else None,
                        "scoring": job.id in self.pending,
                        "delivery": self.history.status(job.id),
                        "failure_stage": failure_stages.get(job.id, ""),
                    }
                )
            return {
                "items": items,
                "total_items": len(jobs),
                "items_truncated": len(items) < len(jobs),
                "pending": len(self.pending),
                "report_path": str(self.report.folder),
                "legacy_history": self.history.has_legacy_ids,
                "excluded_job_ids": self.history.blocked_job_ids(),
            }

    def resume_delivery(self, payload):
        if payload.get("review") != "both_missing" or payload.get("include_resume") is not True:
            raise ValueError("请先核对本会话确实没有图片和招呼语")
        return self.reserve(payload, recovering=True)

    def reserve(self, payload, recovering=False):
        with self.lock:
            job = self.report.jobs.get(payload.get("job_id"))
            match = self.report.matches.get(payload.get("job_id"))
            if (
                not job
                or job.metadata.get("archived")
                or job.metadata.get("recruitment_status") == "closed"
                or not any(job.location.startswith(CITY_CODES[c]) for c in self.preferences["cities"])
                or eligibility(job, self.profile)[0] != "eligible"
                or not match
                or match.status != "ok"
                or match.score is None
                or match.score < self.preferences["minimum_score"] / 100
            ):
                raise ValueError("岗位未达到发送条件")
            if (
                not match.greeting
                or len(match.greeting) > MAX_GREETING_LENGTH
                or payload.get("greeting") != match.greeting
            ):
                raise ValueError("确认文本已变化，请刷新后重新核对")
            if recovering:
                if self.history.status(job.id) != "pending_review":
                    raise ValueError("只有待核验记录可以人工核对后继续")
                if any(record[0] == job.id for record in self.reservations.values()):
                    raise ValueError("此岗位已有操作正在进行，不能重复开始")
                if any(a.job_id == job.id and (a.extra.get("resume_verified") or a.extra.get("greeting_sent") or
                       a.status == ApplicationStatus.SUBMITTED) for a in self.report.applications):
                    raise ValueError("此岗位已有确认发送的内容，不能重新发送整套材料")
            elif self.history.is_applied(job.id):
                raise ValueError("岗位已发送或待核验，禁止重复发送")
            if self.history.today_count() >= get_settings().boss_daily_limit:
                raise ValueError("已达到每日发送上限")
            resume = self.resume_image() if payload.get("include_resume") is True else None
            reservation = secrets.token_urlsafe(24)
            self.history.mark_applied(job.id, "pending_review")
            self.reservations[reservation] = (job.id, match.greeting, resume["sha256"] if resume else None)
            self.report.applications.append(
                Application(
                    job_id=job.id,
                    source=JobSource.BOSS,
                    status=ApplicationStatus.PENDING_REVIEW,
                    extra={"reason": "reserved_before_action", "recovery_review": "both_missing" if recovering else ""},
                )
            )
            self.report.save()
            return {
                "reservation": reservation,
                "job": job.model_dump(mode="json"),
                "greeting": match.greeting,
                "resume": resume,
            }

    def delivery(self, payload):
        with self.lock:
            record = self.reservations.pop(payload.get("reservation"), None)
            if not record:
                raise ValueError("发送凭据不存在或已处理")
            job_id, greeting, resume_hash = record
            confirmed = payload.get("status") == "submitted" and payload.get("evidence") == greeting
            if resume_hash:
                confirmed = confirmed and payload.get("resume_evidence") == resume_hash
            status = ApplicationStatus.SUBMITTED if confirmed else ApplicationStatus.PENDING_REVIEW
            self.history.mark_applied(job_id, status.value)
            self.report.applications.append(
                Application(
                    job_id=job_id,
                    source=JobSource.BOSS,
                    status=status,
                    extra={
                        "reason": "visible_outgoing_message"
                        if confirmed
                        else "delivery_not_verified",
                        "greeting_sent": greeting if confirmed else "",
                        "resume_sha256": resume_hash,
                        "resume_verified": bool(resume_hash and payload.get("resume_evidence") == resume_hash),
                        "resume_verification": payload.get("resume_verification")
                        if payload.get("resume_verification") in ("exact_image_bytes", "new_image_delivery_receipt")
                        else "",
                        "failure_stage": payload.get("failure_stage")
                        if not confirmed and payload.get("failure_stage") in (
                            "opening_job", "starting_conversation", "locating_conversation",
                            "preparing_editor", "verifying_image", "sending_greeting") else "",
                    },
                )
            )
            self.report.save()
            return {"status": status.value}

    def manual_confirm(self, payload):
        """Record a user-confirmed manual application without sending anything."""
        job_id = payload.get("job_id")
        with self.lock:
            job = self.report.jobs.get(job_id)
            if not job:
                raise ValueError("岗位不存在")
            if self.history.status(job_id) != "pending_review":
                raise ValueError("只有待核验岗位可以人工解除")
            self.history.mark_applied(job_id, "submitted")
            job.metadata["manual_application_confirmed_at"] = datetime.now(timezone.utc).isoformat()
            self.report.applications.append(Application(
                job_id=job_id, source=JobSource.BOSS, status=ApplicationStatus.SUBMITTED,
                extra={"reason": "user_confirmed_manual_application", "manual_confirmation": True},
            ))
            self.report.save()
        return {"status": "submitted", "manual": True}

    def close(self):
        def close_loop():
            if self._runner is not None:
                self._runner.close()

        self.pool.submit(close_loop).result()
        self.pool.shutdown(wait=True)
        with self.lock:
            self.report.save()


def create_server(bridge, port=9224):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass  # Never log authentication headers or request bodies.

        def origin_allowed(self):
            origin = self.headers.get("Origin", "")
            return not origin or re.fullmatch(r"chrome-extension://[a-p]{32}", origin) is not None

        def reply(self, code, payload):
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            origin = self.headers.get("Origin", "")
            if origin and self.origin_allowed():
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def authorized(self):
            expected_host = f"127.0.0.1:{self.server.server_port}"
            if self.headers.get("Host") != expected_host or not self.origin_allowed():
                self.reply(403, {"error": "来源不允许"})
                return False
            auth = self.headers.get("Authorization", "")
            if not hmac.compare_digest(auth, "Bearer " + bridge.token):
                self.reply(401, {"error": "连接文件无效，请重新选择本次启动生成的连接文件"})
                return False
            origin = self.headers.get("Origin", "")
            if re.fullmatch(r"chrome-extension://[a-p]{32}", origin):
                with bridge.lock:
                    if getattr(bridge, "client_origin", None) != origin:
                        client_file = bridge.root / ".jobclaw/extension-client.json"
                        client_file.parent.mkdir(exist_ok=True)
                        temp = client_file.with_suffix(".tmp")
                        temp.write_text(json.dumps({"extension_id": origin.split("://")[1]}), encoding="utf-8")
                        temp.replace(client_file)
                        bridge.client_origin = origin
            return True

        def do_OPTIONS(self):
            if not self.origin_allowed():
                return self.reply(403, {"error": "来源不允许"})
            self.send_response(204)
            if self.headers.get("Origin"):
                self.send_header("Access-Control-Allow-Origin", self.headers["Origin"])
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.end_headers()

        def do_GET(self):
            if not self.authorized():
                return
            if self.path == "/autostart":
                from jobclaw.launcher import autostart
                return self.reply(200, autostart(root=bridge.root))
            if self.path == "/health":
                return self.reply(200, {"ok": True, "resume_first": True})
            if self.path == "/settings":
                return self.reply(200, bridge.search_settings())
            if self.path == "/results":
                return self.reply(200, bridge.snapshot())
            if self.path == "/resume":
                try:
                    return self.reply(200, bridge.resume_image())
                except ValueError as exc:
                    return self.reply(400, {"error": str(exc)})
            self.reply(404, {"error": "unknown route"})

        def do_POST(self):
            if not self.authorized():
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 2_000_000:
                    return self.reply(413, {"error": "请求过大或为空"})
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise ValueError("请求必须为JSON对象")
                action = {
                    "/autostart": bridge.autostart_settings,
                    "/jobs": bridge.ingest,
                    "/retry": bridge.retry_failed,
                    "/reserve": bridge.reserve,
                    "/resume-delivery": bridge.resume_delivery,
                    "/delivery": bridge.delivery,
                    "/manual-confirm": bridge.manual_confirm,
                    "/diagnostics": bridge.save_diagnostics,
                    "/settings": bridge.save_settings,
                    "/archive": bridge.archive_jobs,
                    "/job-status": bridge.job_status,
                    "/contacted": bridge.contacted,
                }.get(self.path)
                if not action:
                    return self.reply(404, {"error": "unknown route"})
                self.reply(200, action(data))
            except (ValueError, TypeError, KeyError, AttributeError) as exc:
                self.reply(
                    400,
                    {"error": str(exc) if self.path in ("/settings", "/resume-delivery") and isinstance(exc, ValueError)
                     else "请求不合法、岗位不符合发送条件，或已发送/待核验；请刷新结果核对。"},
                )
            except Exception:
                logger.exception("Bridge request failed")
                self.reply(500, {"error": "本地服务异常，请查看日志；不要重复尝试发送"})

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def latest_saved_report(root):
    """Ignore empty startup reports when recovering the last working session."""
    paths = sorted((Path(root) / "outputs").glob("*/results.json"),
                   key=lambda path: path.stat().st_mtime, reverse=True)
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("jobs"):
                return path
        except (OSError, ValueError):
            logger.warning("Skipping unreadable saved report: %s", path.name)
    return None


def serve(profile_path, port=9224, resume=None):
    root = Path(__file__).resolve().parents[1]
    pair_file = root / ".jobclaw" / "extension-pairing.json"
    token = None
    if pair_file.exists():
        token = json.loads(pair_file.read_text(encoding="utf-8")).get("token")
    resume = resume or latest_saved_report(root)
    bridge = Bridge(root, load_profile(profile_path), token=token)
    if resume:
        bridge.restore(resume)
    server = create_server(bridge, port)
    pair_file = root / ".jobclaw" / "extension-pairing.json"
    pair_file.parent.mkdir(parents=True, exist_ok=True)
    pair_file.write_text(
        json.dumps({"endpoint": f"http://127.0.0.1:{port}", "token": bridge.token}),
        encoding="utf-8",
    )
    print(
        f"本地扩展服务已启动：127.0.0.1:{port}\n在扩展中选择连接文件：{pair_file}\n报告目录：{bridge.report.folder}",
        flush=True,
    )
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        bridge.close()
