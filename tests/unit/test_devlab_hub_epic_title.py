from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sa_home_bot.devlab import protocol
from sa_home_bot.devlab.hub.service import owner_job_view


@dataclass
class FakeJob:
    id: str = "abc123"
    kind: str = protocol.JOB_KIND_TEST
    project: str = "test"
    client: str = "owner"
    model: str = "test-model"
    task: str = "# Цель epic task\nВторая строка"
    base_branch: str = "main"
    priority: int = 0
    status: str = "pending"
    executor: str | None = None
    created: str = "2025-01-01T00:00:00Z"
    started: str | None = None
    finished: str | None = None
    tokens: int = 0
    cost_usd: float = 0.0
    params: dict[str, Any] | None = None
    active_seconds: float = 0.0
    active_since: str | None = None

    def active_s(self) -> int:
        return 0


def test_owner_job_view_uses_epic_title_when_provided():
    job = FakeJob()
    view = owner_job_view(job, epic_title="Название задачи")
    assert view[protocol.FIELD_TITLE] == "Название задачи"


def test_owner_job_view_falls_back_to_task_title_without_epic_title():
    job = FakeJob(task="# Заголовок\nТело")
    view = owner_job_view(job)
    assert view[protocol.FIELD_TITLE] == "Заголовок"


def test_owner_job_view_falls_back_to_task_title_when_epic_title_is_none():
    job = FakeJob(task="Первая строка\nВторая")
    view = owner_job_view(job, epic_title=None)
    assert view[protocol.FIELD_TITLE] == "Первая строка"
