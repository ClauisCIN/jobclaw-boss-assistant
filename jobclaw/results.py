"""Eligibility and durable human-readable reports."""

import json
import re
from pathlib import Path
from datetime import datetime

from jobclaw.models import Job, Profile


def eligibility(job: Job, profile: Profile) -> tuple[str, str]:
    text = " ".join([job.title, *job.tags, job.metadata.get("detail_requirements", "")])
    if profile.internship_only:
        if re.search(r"非实习|不招实习|仅限全职", text):
            return "excluded", "明确不招实习"
        if "实习" not in text and not re.search(r"\bintern(?:ship)?\b", text, re.I):
            return "pending", "实习性质不明"
    if profile.minimum_daily_salary is not None:
        salary = job.salary
        if not salary or salary.unit != "day" or salary.minimum is None:
            return "pending", "未注明可核实的日薪"
        if salary.minimum < profile.minimum_daily_salary:
            return "excluded", "日薪下限低于要求"
    searched_city = job.metadata.get("search_city")
    if searched_city and job.location and not job.location.startswith(searched_city):
        return "pending", "岗位实际城市与搜索城市不一致"
    if not job.location or not job.metadata.get("detail_complete", False):
        return "pending", "城市或岗位详情不完整"
    return "eligible", "符合实习和薪资条件"


class Report:
    def __init__(self, output: Path):
        self.folder = output / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        self.folder.mkdir(parents=True, exist_ok=True)
        self.jobs = {}
        self.matches = {}
        self.applications = []
        self.errors = []

    def save(self):
        data = {
            "jobs": [j.model_dump(mode="json") for j in self.jobs.values()],
            "matches": [m.model_dump(mode="json") for m in self.matches.values()],
            "applications": [a.model_dump(mode="json") for a in self.applications],
            "errors": self.errors,
        }
        lines = ["# JobClaw 岗位报告", ""]
        for job in self.jobs.values():
            match = self.matches.get(job.id)
            lines.extend(
                [
                    f"## {job.title} — {job.company}",
                    "",
                    f"城市：{job.location or '待确认'}｜薪资：{job.salary.raw if job.salary else '未注明'}",
                    f"链接：{job.url}",
                    f"筛选：{job.metadata.get('eligibility_reason', '尚未筛选')}",
                ]
            )
            if match:
                lines.append(
                    f"评分：{match.score:.0%}"
                    if match.status == "ok" and match.score is not None
                    else "评分失败（不是零分）"
                )
                lines.extend(f"- {r}" for r in match.reasoning)
                lines.extend(
                    [
                        f"匹配技能：{', '.join(match.matched_skills)}",
                        f"缺少技能：{', '.join(match.missing_skills)}",
                        f"招呼语：{match.greeting}",
                    ]
                )
            lines.extend(["", "岗位描述：", job.description, ""])
        if self.applications:
            lines.extend(["## 发送记录", ""])
            lines.extend(
                f"- {a.job_id}: {a.status.value} ({a.extra.get('reason', '')})"
                for a in self.applications
            )
        if self.errors:
            lines.extend(["## 运行提示", "", *self.errors])
        for name, text in [
            ("results.json", json.dumps(data, ensure_ascii=False, indent=2)),
            ("report.md", "\n\n".join(lines)),
        ]:
            target = self.folder / name
            temporary = target.with_suffix(target.suffix + ".tmp")
            temporary.write_text(text, encoding="utf-8")
            temporary.replace(target)
