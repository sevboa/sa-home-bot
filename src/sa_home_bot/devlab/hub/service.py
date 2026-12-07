from __future__ import annotations

import socket
from dataclasses import asdict
from typing import Any

from sa_home_bot import __version__
from sa_home_bot.devlab import protocol
from sa_home_bot.devlab.hub.errors import HubError
from sa_home_bot.devlab.hub.mcp_tools import job_view, live_fields
from sa_home_bot.devlab.hub.nodes import NodeDirectory
from sa_home_bot.devlab.hub.queue import DEFAULT_PAGE, Job
from sa_home_bot.devlab.hub.store import HubStore
from sa_home_bot.proto.messages import (
    ERR_BAD_REQUEST,
    ActionParam,
    ActionSpec,
    ProtoError,
    ServiceDescription,
    ServiceInfo,
)
from sa_home_bot.proto.server import undeclared_action
from sa_home_bot.utils.text import clip

TITLE_MAX_CHARS = 120
OWNER_INBOX_MAX_LIMIT = 200
OWNER_JOBS_MAX_LIMIT = 50
OWNER_JOBS_DEFAULT_LIMIT = 20
LAST_STEP_CHARS = 200

NAME_PARAM = ActionParam(name="name", title="Имя токена")
TOKEN_ACTIONS = (
    ActionSpec(
        id=protocol.ACTION_ISSUE_TOKEN,
        title="Выпустить токен",
        params=(NAME_PARAM, ActionParam(name="role", title="Роль", choices=protocol.ROLES)),
    ),
    ActionSpec(
        id=protocol.ACTION_REVOKE_TOKEN,
        title="Отозвать токен",
        params=(
            NAME_PARAM,
            ActionParam(name="role", title="Роль", required=False, choices=protocol.ROLES),
        ),
    ),
)
OWNER_ACTIONS = (
    ActionSpec(
        id=protocol.ACTION_OWNER_INBOX,
        title="Ящик всех клиентов (владелец)",
        params=(
            ActionParam(name=protocol.FIELD_SINCE, title="Курсор", required=False),
            ActionParam(name=protocol.FIELD_LIMIT, title="Сколько сообщений", required=False),
        ),
    ),
    ActionSpec(
        id=protocol.ACTION_OWNER_JOB,
        title="Задание (владелец)",
        params=(ActionParam(name=protocol.FIELD_ID, title="Номер задания"),),
    ),
    ActionSpec(
        id=protocol.ACTION_OWNER_TASK,
        title="Текст задачи (владелец)",
        params=(ActionParam(name=protocol.FIELD_ID, title="Номер задания"),),
    ),
    ActionSpec(
        id=protocol.ACTION_OWNER_POST,
        title="Сообщение за клиента задания (владелец)",
        params=(
            ActionParam(name=protocol.FIELD_ID, title="Номер задания"),
            ActionParam(name=protocol.FIELD_KIND, title="Вид", choices=protocol.CLIENT_MESSAGES),
            ActionParam(name=protocol.PAYLOAD_TEXT, title="Текст", required=False),
            ActionParam(name=protocol.PAYLOAD_MODEL, title="Модель", required=False),
        ),
    ),
    ActionSpec(
        id=protocol.ACTION_OWNER_EPIC_POST,
        title="Сообщение эпику (владелец)",
        params=(
            ActionParam(name=protocol.FIELD_ID, title="Номер эпика"),
            ActionParam(
                name=protocol.FIELD_KIND,
                title="Вид",
                choices=(protocol.MSG_RESUME, protocol.MSG_STOP),
            ),
        ),
    ),
    ActionSpec(
        id=protocol.ACTION_OWNER_JOBS,
        title="Активные задания (владелец)",
        params=(
            ActionParam(name=protocol.FIELD_OFFSET, title="Смещение", required=False),
            ActionParam(name=protocol.FIELD_LIMIT, title="Сколько заданий", required=False),
        ),
    ),
)


def task_title(task: str) -> str:
    for line in task.splitlines():
        title = line.lstrip("#").strip()
        if title:
            return clip(title, TITLE_MAX_CHARS)
    return ""


def owner_job_view(job: Job, epic_title: str | None = None) -> dict[str, Any]:
    view = job_view(job, with_task=False)
    view[protocol.FIELD_TITLE] = epic_title if epic_title else task_title(job.task)
    return view


def _int_arg(args: dict[str, Any], name: str, default: int) -> int:
    value = args.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int | str):
        raise HubError(f"{name}: целое число")
    try:
        return int(value)
    except ValueError as exc:
        raise HubError(f"{name}: целое число") from exc


class HubService:
    def __init__(self, store: HubStore, nodes: NodeDirectory) -> None:
        self._store = store
        self._nodes = nodes
        self._node = socket.gethostname()

    def describe(self) -> ServiceDescription:
        return ServiceDescription(
            info=ServiceInfo(node=self._node, service=protocol.SERVICE_NAME, version=__version__),
            actions=TOKEN_ACTIONS + OWNER_ACTIONS,
        )

    async def get_state(self) -> dict[str, Any]:
        return {
            "node": self._node,
            "service": protocol.SERVICE_NAME,
            "active_tokens": await self._store.count_active(),
        }

    async def run_command(self, action: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            return await self._dispatch(action, args)
        except HubError as exc:
            raise ProtoError(ERR_BAD_REQUEST, str(exc)) from exc

    async def _owner_inbox(self, args: dict[str, Any]) -> dict[str, Any]:
        queue = self._store.queue
        since = _int_arg(args, protocol.FIELD_SINCE, 0)
        limit = _int_arg(args, protocol.FIELD_LIMIT, DEFAULT_PAGE)
        if since < 0:
            return {protocol.FIELD_MESSAGES: [], protocol.FIELD_CURSOR: await queue.max_seq()}
        if limit < 1:
            raise HubError("limit не меньше 1")
        pairs = await queue.inbox_all(since, min(limit, OWNER_INBOX_MAX_LIMIT))
        job_ids = [job.id for _, job in pairs]
        epic_task_titles = await self._store.epics.task_titles_by_job(job_ids)
        messages = [
            {
                **asdict(message),
                protocol.FIELD_JOB: owner_job_view(
                    job, epic_title=epic_task_titles.get(job.id)
                ),
            }
            for message, job in pairs
        ]
        return {
            protocol.FIELD_MESSAGES: messages,
            protocol.FIELD_CURSOR: pairs[-1][0].seq if pairs else since,
        }

    async def _owner_views(self, jobs: list[Job]) -> list[dict[str, Any]]:
        queue = self._store.queue
        job_ids = [job.id for job in jobs]
        step_stats = await queue.step_stats(job_ids) if job_ids else {}
        running_agent_ids = [
            job.id
            for job in jobs
            if job.status == protocol.STATUS_RUNNING and job.kind == protocol.JOB_KIND_AGENT
        ]
        waiting = await queue.slot_waiting(running_agent_ids) if running_agent_ids else set()
        lives = await queue.live_views(job_ids)
        epic_ids = {
            job.params[protocol.PARAM_EPIC] for job in jobs if protocol.PARAM_EPIC in job.params
        }
        epic_totals = await self._store.epics.task_totals(epic_ids)
        epic_task_titles = await self._store.epics.task_titles_by_job(job_ids)
        dep_ids_all: list[str] = []
        for job in jobs:
            dep_ids_all.extend(job.params.get(protocol.PARAM_DEPENDS_ON, []))
        dep_statuses = await queue.job_statuses(dep_ids_all) if dep_ids_all else {}
        views: list[dict[str, Any]] = []
        for job in jobs:
            view = owner_job_view(job, epic_title=epic_task_titles.get(job.id))
            cnt, last = step_stats.get(job.id, (0, ""))
            view[protocol.FIELD_STEPS] = cnt
            view[protocol.FIELD_LAST_STEP] = clip(last, LAST_STEP_CHARS) if last else ""
            dep_ids = job.params.get(protocol.PARAM_DEPENDS_ON, [])
            view[protocol.FIELD_DEPS] = [
                {protocol.FIELD_ID: dep_id, protocol.FIELD_STATUS: dep_statuses.get(dep_id, "")}
                for dep_id in dep_ids
            ]
            view[protocol.FIELD_SLOT_WAIT] = job.id in waiting
            view.update(live_fields(job, lives.get(job.id, {})))
            epic_id = job.params.get(protocol.PARAM_EPIC)
            if epic_id in epic_totals:
                view[protocol.FIELD_EPIC_TOTAL] = epic_totals[epic_id]
            views.append(view)
        return views

    async def _owner_job(self, args: dict[str, Any]) -> dict[str, Any]:
        queue = self._store.queue
        job = await queue.get_job(str(args.get(protocol.FIELD_ID, "")))
        question = await queue.last_message(job.id, protocol.MSG_QUESTION)
        text = question.payload.get(protocol.PAYLOAD_TEXT, "") if question else ""
        view = (await self._owner_views([job]))[0]
        return {**view, protocol.FIELD_QUESTION: text}

    async def _owner_task(self, args: dict[str, Any]) -> dict[str, Any]:
        queue = self._store.queue
        job = await queue.get_job(str(args.get(protocol.FIELD_ID, "")))
        epic_task_titles = await self._store.epics.task_titles_by_job([job.id])
        return {
            protocol.FIELD_ID: job.id,
            protocol.FIELD_TITLE: epic_task_titles.get(job.id) or task_title(job.task),
            protocol.FIELD_TASK: job.task,
        }

    async def _owner_post(self, args: dict[str, Any]) -> dict[str, Any]:
        queue = self._store.queue
        job = await queue.get_job(str(args.get(protocol.FIELD_ID, "")))
        kind = str(args.get(protocol.FIELD_KIND, ""))
        text = str(args.get(protocol.PAYLOAD_TEXT) or "")
        if kind == protocol.MSG_ANSWER and not text.strip():
            raise HubError("ответ не должен быть пустым")
        payload: dict[str, Any] = {protocol.PAYLOAD_VIA: protocol.VIA_TELEGRAM}
        if text.strip():
            payload[protocol.PAYLOAD_TEXT] = text
        if args.get(protocol.PAYLOAD_MODEL) is not None:
            payload[protocol.PAYLOAD_MODEL] = args[protocol.PAYLOAD_MODEL]
        message = await queue.post_from_client(job.client, job.id, kind, payload)
        after = await queue.get_job(job.id)
        return {protocol.FIELD_SEQ: message.seq, protocol.FIELD_STATUS: after.status}

    async def _owner_epic_post(self, args: dict[str, Any]) -> dict[str, Any]:
        epics = self._store.epics
        epic_id = str(args.get(protocol.FIELD_ID, ""))
        kind = str(args.get(protocol.FIELD_KIND, ""))
        if kind == protocol.MSG_RESUME:
            return await epics.resume(epic_id)
        if kind == protocol.MSG_STOP:
            return await epics.stop(epic_id)
        raise HubError(f"для эпика вид {kind!r} не подходит: resume или stop")

    async def _owner_jobs(self, args: dict[str, Any]) -> dict[str, Any]:
        queue = self._store.queue
        offset = _int_arg(args, protocol.FIELD_OFFSET, 0)
        limit = _int_arg(args, protocol.FIELD_LIMIT, OWNER_JOBS_DEFAULT_LIMIT)
        if offset < 0:
            raise HubError("offset не меньше 0")
        if limit < 1:
            raise HubError("limit не меньше 1")
        jobs, total = await queue.active_jobs(offset, min(limit, OWNER_JOBS_MAX_LIMIT))
        enriched = await self._owner_views(jobs)
        return {
            protocol.FIELD_JOBS: enriched,
            protocol.FIELD_EPICS: await self._store.epics.active_summaries(),
            protocol.FIELD_TOTAL: total,
            protocol.FIELD_OFFSET: offset,
        }

    async def _dispatch(self, action: str, args: dict[str, Any]) -> dict[str, Any]:
        if action == protocol.ACTION_OWNER_INBOX:
            return await self._owner_inbox(args)
        if action == protocol.ACTION_OWNER_JOB:
            return await self._owner_job(args)
        if action == protocol.ACTION_OWNER_TASK:
            return await self._owner_task(args)
        if action == protocol.ACTION_OWNER_POST:
            return await self._owner_post(args)
        if action == protocol.ACTION_OWNER_EPIC_POST:
            return await self._owner_epic_post(args)
        if action == protocol.ACTION_OWNER_JOBS:
            return await self._owner_jobs(args)
        name = str(args.get("name", ""))
        if action == protocol.ACTION_ISSUE_TOKEN:
            role = str(args.get("role", ""))
            known = await self._nodes.addresses()
            if len(known) > 1 and name.strip() not in known:
                nodes = ", ".join(sorted(known))
                raise HubError(f"имя токена должно быть нодой роя: {name!r} нет среди {nodes}")
            return {"name": name, "role": role, "token": await self._store.issue_token(name, role)}
        if action == protocol.ACTION_REVOKE_TOKEN:
            await self._store.revoke_token(name, str(args.get("role", "")))
            return {"name": name, "revoked": True}
        raise undeclared_action(action)
