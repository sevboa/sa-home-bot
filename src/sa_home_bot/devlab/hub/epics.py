from __future__ import annotations

import asyncio
import json
import logging
import secrets
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiosqlite

from sa_home_bot.db.connection import Database
from sa_home_bot.devlab import protocol
from sa_home_bot.devlab.hub import joblogs, repos
from sa_home_bot.devlab.hub.epic_plan import (
    PlanTask,
    check_plan,
    later_test_files,
    neighbors_note,
    parse_red_tests,
    red_tests_note,
    tester_locked_files,
)
from sa_home_bot.devlab.hub.errors import HubError
from sa_home_bot.devlab.hub.queue import (
    JOB_ID_ALPHABET,
    JOB_ID_LENGTH,
    PROJECT_NAME_RE,
    HubQueue,
    Job,
    _valid_base_branch,
)
from sa_home_bot.devlab.hub.task_parts import compose_task, part_reasons
from sa_home_bot.utils.clock import utc_now

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS epics (
    id TEXT PRIMARY KEY,
    client TEXT NOT NULL,
    project TEXT NOT NULL,
    base_branch TEXT NOT NULL,
    branch TEXT NOT NULL,
    status TEXT NOT NULL,
    question TEXT NOT NULL DEFAULT '',
    created TEXT NOT NULL,
    finished TEXT,
    notes TEXT NOT NULL DEFAULT '',
    priority INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS epic_tasks (
    epic_id TEXT NOT NULL REFERENCES epics(id),
    idx INTEGER NOT NULL,
    title TEXT NOT NULL,
    task TEXT NOT NULL,
    model TEXT NOT NULL,
    profile TEXT NOT NULL,
    paths TEXT NOT NULL,
    depends_on TEXT NOT NULL,
    job_id TEXT,
    outcome TEXT NOT NULL DEFAULT '',
    commit_sha TEXT NOT NULL DEFAULT '',
    marked TEXT,
    failures INTEGER NOT NULL DEFAULT 0,
    architect_job_id TEXT,
    architect_answers INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (epic_id, idx)
);
"""

OUTCOME_DONE = "done"
OUTCOME_FAILED = "failed"
OUTCOME_STOPPED = "stopped"
EPIC_ID_ATTEMPTS = 20
RESUME_AFTER_TEST_FIX = "Продолжение после ТЕСТ НЕВЕРЕН: тестер завершился."
NOTES_COLUMN = "notes"
ADD_NOTES_COLUMN = "ALTER TABLE epics ADD COLUMN notes TEXT NOT NULL DEFAULT ''"
PRIORITY_COLUMN = "priority"
ARCHITECT_LIVE_STATUSES = (
    protocol.STATUS_QUEUED,
    protocol.STATUS_RUNNING,
    protocol.STATUS_WAITING_OWNER,
)
ADD_PRIORITY_COLUMN = "ALTER TABLE epics ADD COLUMN priority INTEGER NOT NULL DEFAULT 0"
CARRIED_RED_COLUMN = "carried_red"
ADD_CARRIED_RED_COLUMN = "ALTER TABLE epics ADD COLUMN carried_red TEXT NOT NULL DEFAULT ''"
SESSION_COLUMN = "session"
ADD_SESSION_COLUMN = "ALTER TABLE epics ADD COLUMN session TEXT NOT NULL DEFAULT ''"
EPIC_TASKS_COLUMNS = (
    ("architect_job_id", "architect_job_id TEXT"),
    ("architect_answers", "architect_answers INTEGER NOT NULL DEFAULT 0"),
)
ADD_EPIC_TASKS_COLUMNS = tuple(
    (name, f"ALTER TABLE epic_tasks ADD COLUMN {column}") for name, column in EPIC_TASKS_COLUMNS
)


@dataclass(frozen=True)
class EpicTask:
    idx: int
    title: str
    task: str
    model: str
    profile: str
    paths: list[str]
    depends_on: list[int]
    job_id: str | None
    outcome: str
    commit: str
    marked: str | None
    failures: int
    architect_job_id: str | None
    architect_answers: int


@dataclass(frozen=True)
class Epic:
    id: str
    client: str
    project: str
    base_branch: str
    branch: str
    status: str
    question: str
    created: str
    finished: str | None
    notes: str = ""
    priority: int = 0
    carried_red: str = ""
    session: str = ""


def _epic(row: aiosqlite.Row) -> Epic:
    keys = set(row.keys())
    data = {key: row[key] for key in keys}
    if PRIORITY_COLUMN not in keys:
        data[PRIORITY_COLUMN] = 0
    if CARRIED_RED_COLUMN not in keys:
        data[CARRIED_RED_COLUMN] = ""
    if SESSION_COLUMN not in keys:
        data[SESSION_COLUMN] = ""
    return Epic(**data)


def _epic_task(row: aiosqlite.Row) -> EpicTask:
    return EpicTask(
        idx=row["idx"],
        title=row["title"],
        task=row["task"],
        model=row["model"],
        profile=row["profile"],
        paths=json.loads(row["paths"]),
        depends_on=json.loads(row["depends_on"]),
        job_id=row["job_id"],
        outcome=row["outcome"],
        commit=row["commit_sha"],
        marked=row["marked"],
        failures=row["failures"],
        architect_job_id=row["architect_job_id"],
        architect_answers=row["architect_answers"],
    )


def _str_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def parse_tasks(raw: Sequence[Any]) -> list[PlanTask]:
    reasons: list[str] = []
    tasks: list[PlanTask] = []
    if not raw:
        raise HubError("эпик без задач")
    if len(raw) > protocol.EPIC_MAX_TASKS:
        raise HubError(f"в эпике больше {protocol.EPIC_MAX_TASKS} задач")
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            reasons.append(f"задача {i}: ожидался объект")
            continue
        unknown = sorted(set(item) - {*protocol.EPIC_TASK_KEYS, protocol.FIELD_TASK})
        if unknown:
            reasons.append(f"задача {i}: неизвестные поля {', '.join(unknown)}")
        parts = part_reasons(item)
        reasons.extend(f"задача {i}: {reason}" for reason in parts)
        title, model = item.get("title", ""), item.get("model", "")
        profile = item.get("profile", protocol.DEFAULT_PROFILE)
        paths, deps = item.get("paths", []), item.get("depends_on", [])
        if not all(isinstance(v, str) for v in (title, model, profile)):
            reasons.append(f"задача {i}: title, model, profile — строки")
            continue
        if not model.strip() or not title.strip():
            reasons.append(f"задача {i}: нужны title и model")
        if parts:
            continue
        if not PROJECT_NAME_RE.match(profile.strip()):
            reasons.append(f"задача {i}: профиль {profile!r} недопустим")
        if not _str_list(paths):
            reasons.append(f"задача {i}: paths — список строк")
            continue
        if not isinstance(deps, list) or not all(
            isinstance(d, int) and not isinstance(d, bool) for d in deps
        ):
            reasons.append(f"задача {i}: depends_on — список целых индексов")
            continue
        tasks.append(
            PlanTask(
                title.strip(),
                compose_task(item),
                model.strip(),
                profile.strip(),
                tuple(p.strip() for p in paths),
                tuple(deps),
            )
        )
    if reasons:
        raise HubError("план отклонён:\n- " + "\n- ".join(reasons))
    return tasks


def architect_task_text(
    epic: Epic, task: EpicTask, tasks: Sequence[EpicTask], job: Job, reason: str, tail: str
) -> str:
    lines = [
        f"Эпик {epic.id}, задача {task.idx} ({task.title}), задание {job.id}",
        "",
        reason,
        "",
        f"Заметка владельца: {epic.notes}",
        "",
        "План эпика:",
    ]
    lines += [f"- {t.title}" for t in tasks]
    lines += [
        "",
        "Текущая задача:",
        task.task,
        "",
        tail,
    ]
    return "\n".join(lines)


def _tester_idx(task: EpicTask, tasks: Sequence[EpicTask]) -> int | None:
    return next((i for i in task.depends_on if tasks[i].profile == protocol.PROFILE_TESTER), None)


class HubEpics:
    def __init__(self, db: Database, queue: HubQueue, git_root: Path) -> None:
        self._db = db
        self._queue = queue
        self._git_root = git_root
        self._lock = asyncio.Lock()
        queue.observers.append(self.sync)

    async def submit(
        self,
        client: str,
        project: str,
        base_branch: str,
        raw_tasks: Sequence[Any],
        notes: str = "",
        priority: int = 0,
        carried_red: list[str] | None = None,
        session: str = "",
    ) -> dict[str, Any]:
        if isinstance(priority, bool) or not isinstance(priority, int):
            raise HubError("priority: целое число")
        tasks = parse_tasks(raw_tasks)
        if not await self._queue.has_project(project):
            raise HubError(f"проекта {project!r} нет")
        if not _valid_base_branch(base_branch):
            raise HubError(
                f"базовая ветка: {protocol.BASE_BRANCH_PREFIX}<имя>, "
                f"{protocol.AGENT_BRANCH_PREFIX}<id> или {protocol.EPIC_BRANCH_PREFIX}<id>"
            )
        if not await repos.branch_exists(self._git_root, project, base_branch):
            raise HubError(f"в хабе нет ветки {base_branch!r}")
        existing = await repos.tests_listing(self._git_root, project, base_branch)
        reasons = check_plan(tasks, existing)
        if reasons:
            raise HubError("план отклонён:\n- " + "\n- ".join(reasons))
        async with self._lock:
            epic_id = await self._free_id()
            branch = protocol.EPIC_BRANCH_PREFIX + epic_id
            await repos.create_branch(self._git_root, project, branch, base_branch)
            try:
                async with self._db.transaction() as conn:
                    carried_red_json = json.dumps(carried_red or [], ensure_ascii=False)
                    await conn.execute(
                        "INSERT INTO epics (id, client, project, base_branch, branch, status,"
                        " created, notes, priority, carried_red, session)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            epic_id,
                            client,
                            project,
                            base_branch,
                            branch,
                            protocol.EPIC_RUNNING,
                            utc_now().isoformat(),
                            notes,
                            priority,
                            carried_red_json,
                            session,
                        ),
                    )
                    for i, t in enumerate(tasks):
                        await conn.execute(
                            "INSERT INTO epic_tasks (epic_id, idx, title, task, model, profile,"
                            " paths, depends_on) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (
                                epic_id,
                                i,
                                t.title,
                                t.task,
                                t.model,
                                t.profile,
                                json.dumps(list(t.paths), ensure_ascii=False),
                                json.dumps(list(t.depends_on)),
                            ),
                        )
            except BaseException:
                await repos.delete_branch(self._git_root, project, branch)
                raise
            await self._advance(epic_id)
        return await self.view(client, epic_id)

    async def _free_id(self) -> str:
        for _ in range(EPIC_ID_ATTEMPTS):
            epic_id = "".join(secrets.choice(JOB_ID_ALPHABET) for _ in range(JOB_ID_LENGTH))
            cur = await self._db.conn.execute("SELECT 1 FROM epics WHERE id = ?", (epic_id,))
            if not await cur.fetchone():
                return epic_id
        raise HubError("не удалось подобрать свободный id эпика")

    async def _load(self, epic_id: str) -> Epic:
        cur = await self._db.conn.execute("SELECT * FROM epics WHERE id = ?", (epic_id,))
        row = await cur.fetchone()
        if row is None:
            raise HubError(f"эпика {epic_id!r} нет")
        return _epic(row)

    async def _tasks(self, epic_id: str) -> list[EpicTask]:
        cur = await self._db.conn.execute(
            "SELECT * FROM epic_tasks WHERE epic_id = ? ORDER BY idx", (epic_id,)
        )
        return [_epic_task(row) for row in await cur.fetchall()]

    async def view(self, client: str, epic_id: str) -> dict[str, Any]:
        epic = await self._load(epic_id)
        if epic.client != client:
            raise HubError(f"эпика {epic_id!r} нет")
        tasks = await self._tasks(epic_id)
        statuses = await self._queue.job_statuses([t.job_id for t in tasks if t.job_id])
        current = next((t.idx for t in tasks if t.outcome != OUTCOME_DONE), None)
        return {
            "id": epic.id,
            "project": epic.project,
            "base_branch": epic.base_branch,
            "branch": epic.branch,
            "status": epic.status,
            "question": epic.question,
            "created": epic.created,
            "finished": epic.finished,
            protocol.FIELD_NOTES: epic.notes,
            "current": current,
            "tasks": [
                {
                    "index": t.idx,
                    "title": t.title,
                    "model": t.model,
                    "profile": t.profile,
                    "paths": t.paths,
                    "depends_on": t.depends_on,
                    "job_id": t.job_id,
                    "job_status": statuses.get(t.job_id or "", ""),
                    "outcome": t.outcome,
                    "commit": t.commit,
                    "marked": t.marked,
                    "failures": t.failures,
                    "architect_job_id": t.architect_job_id,
                    "architect_answers": t.architect_answers,
                }
                for t in tasks
            ],
        }

    async def task_totals(self, epic_ids: Collection[str]) -> dict[str, int]:
        if not epic_ids:
            return {}
        marks = ", ".join("?" for _ in epic_ids)
        cur = await self._db.conn.execute(
            f"SELECT epic_id, COUNT(*) AS total FROM epic_tasks WHERE epic_id IN ({marks})"
            " GROUP BY epic_id",
            tuple(epic_ids),
        )
        return {row["epic_id"]: row["total"] for row in await cur.fetchall()}

    async def task_titles_by_job(self, job_ids: Collection[str]) -> dict[str, str]:
        if not job_ids:
            return {}
        marks = ", ".join("?" for _ in job_ids)
        cur = await self._db.conn.execute(
            f"SELECT job_id, title FROM epic_tasks WHERE job_id IN ({marks})",
            tuple(job_ids),
        )
        return {row["job_id"]: row["title"] for row in await cur.fetchall()}

    async def active_summaries(self) -> list[dict[str, Any]]:
        cur = await self._db.conn.execute(
            "SELECT id FROM epics WHERE status IN (?, ?) ORDER BY created",
            (protocol.EPIC_RUNNING, protocol.EPIC_WAITING_OWNER),
        )
        summaries = []
        for row in await cur.fetchall():
            epic = await self._load(row["id"])
            tasks = await self._tasks(epic.id)
            current = next((t for t in tasks if t.outcome != OUTCOME_DONE), None)
            summaries.append(
                {
                    protocol.FIELD_ID: epic.id,
                    protocol.FIELD_TITLE: tasks[0].title if tasks else "",
                    "project": epic.project,
                    protocol.FIELD_STATUS: epic.status,
                    protocol.FIELD_QUESTION: epic.question,
                    "done": sum(1 for t in tasks if t.outcome == OUTCOME_DONE),
                    "total": len(tasks),
                    "current_title": current.title if current else "",
                    "current_job": current.job_id if current else None,
                }
            )
        return summaries

    async def resume(self, epic_id: str) -> dict[str, Any]:
        async with self._lock:
            epic = await self._load(epic_id)
            if epic.status == protocol.EPIC_DONE:
                raise HubError(f"эпик {epic_id!r} уже завершён")
            tasks = await self._tasks(epic_id)
            current = next((t for t in tasks if t.outcome != OUTCOME_DONE), None)
            if current is not None and current.job_id is not None:
                job = await self._queue.get_job(current.job_id)
                if job.status in (protocol.STATUS_FAILED, protocol.STATUS_STOPPED):
                    await self._queue.post_from_client(
                        job.client,
                        job.id,
                        protocol.MSG_RESUME,
                        {protocol.PAYLOAD_TEXT: "Продолжение по слову владельца."},
                        observe=False,
                    )
                if current.architect_job_id:
                    await self._stop_live_architect(job.client, current.architect_job_id)
                await self._update_task(
                    epic_id,
                    current.idx,
                    outcome="",
                    marked=None,
                    failures=0,
                    architect_job_id=None,
                )
            await self._set_epic(epic_id, protocol.EPIC_RUNNING)
            await self._advance(epic_id)
            status = (await self._load(epic_id)).status
            return {protocol.FIELD_ID: epic_id, protocol.FIELD_STATUS: status}

    async def stop(self, epic_id: str) -> dict[str, Any]:
        async with self._lock:
            epic = await self._load(epic_id)
            if epic.status == protocol.EPIC_DONE:
                raise HubError(f"эпик {epic_id!r} уже завершён")
            await self._set_epic(epic_id, protocol.EPIC_STOPPED)
            await self._stop_current(epic_id)
            return {protocol.FIELD_ID: epic_id, protocol.FIELD_STATUS: protocol.EPIC_STOPPED}

    async def delete(self, epic_id: str) -> dict[str, Any]:
        async with self._lock:
            epic = await self._load(epic_id)
            await self._stop_current(epic_id)
            async with self._db.transaction() as conn:
                await conn.execute("DELETE FROM epic_tasks WHERE epic_id = ?", (epic_id,))
                await conn.execute("DELETE FROM epics WHERE id = ?", (epic_id,))
            await repos.delete_branch(self._git_root, epic.project, epic.branch)
            return {protocol.FIELD_ID: epic_id, protocol.FIELD_STATUS: protocol.EPIC_DELETED}

    async def _stop_current(self, epic_id: str) -> None:
        tasks = await self._tasks(epic_id)
        current = next((t for t in tasks if t.outcome != OUTCOME_DONE), None)
        if current is None or current.job_id is None:
            return
        job = await self._queue.get_job(current.job_id)
        if job.status in (
            protocol.STATUS_QUEUED,
            protocol.STATUS_RUNNING,
            protocol.STATUS_WAITING_OWNER,
        ):
            await self._queue.post_from_client(job.client, job.id, protocol.MSG_STOP, observe=False)

    async def sync(self, job_id: str) -> None:
        cur = await self._db.conn.execute(
            "SELECT epic_id, idx, job_id, architect_job_id FROM epic_tasks"
            " WHERE job_id = ? OR architect_job_id = ?",
            (job_id, job_id),
        )
        row = await cur.fetchone()
        if row is None:
            return
        trigger = None if row["job_id"] == job_id else row["architect_job_id"]
        async with self._lock:
            if trigger is None and await self._remerge(row["epic_id"], row["idx"], job_id):
                return
            await self._advance(row["epic_id"], trigger)

    async def _remerge(self, epic_id: str, idx: int, job_id: str) -> bool:
        epic = await self._load(epic_id)
        if epic.status == protocol.EPIC_STOPPED:
            return False
        task = next(t for t in await self._tasks(epic_id) if t.idx == idx)
        if task.outcome != OUTCOME_DONE:
            return False
        job = await self._queue.get_job(job_id)
        if job.status != protocol.STATUS_DONE:
            return True
        try:
            sha = await repos.merge_branch(
                self._git_root,
                epic.project,
                epic.branch,
                protocol.AGENT_BRANCH_PREFIX + job.id,
                f"epic {epic.id}: задача {task.idx} ({task.title}), повтор задания {job.id}",
            )
        except HubError as exc:
            log.warning("эпик %s: итог повторного круга %s не слит: %s", epic.id, job.id, exc)
            return True
        if sha != task.commit:
            await self._update_task(epic.id, task.idx, commit_sha=sha, marked=utc_now().isoformat())
        return True

    async def resume_all(self) -> None:
        cur = await self._db.conn.execute(
            "SELECT id FROM epics WHERE status NOT IN (?, ?)",
            (protocol.EPIC_DONE, protocol.EPIC_STOPPED),
        )
        async with self._lock:
            for row in await cur.fetchall():
                await self._advance(row["id"], None)

    async def _set_epic(
        self, epic_id: str, status: str, question: str = "", finished: str | None = None
    ) -> None:
        erase = status in (protocol.EPIC_DONE, protocol.EPIC_STOPPED)
        async with self._db.transaction() as conn:
            notes = ""
            if not erase:
                cur = await conn.execute("SELECT notes FROM epics WHERE id = ?", (epic_id,))
                row = await cur.fetchone()
                notes = row[protocol.FIELD_NOTES] if row else ""
            await conn.execute(
                "UPDATE epics SET status = ?, question = ?, finished = ?, notes = ? WHERE id = ?",
                (status, question, finished, notes, epic_id),
            )

    async def _update_task(self, epic_id: str, idx: int, **fields: Any) -> None:
        columns = ", ".join(f"{name} = ?" for name in fields)
        async with self._db.transaction() as conn:
            await conn.execute(
                f"UPDATE epic_tasks SET {columns} WHERE epic_id = ? AND idx = ?",
                (*fields.values(), epic_id, idx),
            )

    async def _epic_tasks_columns(self) -> list[str]:
        cur = await self._db.conn.execute("PRAGMA table_info(epic_tasks)")
        return [row["name"] for row in await cur.fetchall()]

    async def _red_tests_before(self, task: EpicTask, tasks: Sequence[EpicTask]) -> list[str]:
        red: list[str] = []
        for earlier in (tasks[i] for i in task.depends_on):
            if earlier.profile != protocol.PROFILE_TESTER or earlier.job_id is None:
                continue
            message = await self._queue.last_message(earlier.job_id, protocol.MSG_DONE)
            summary = message.payload.get(protocol.PAYLOAD_SUMMARY) if message else None
            if isinstance(summary, str):
                red += parse_red_tests(summary)
        return list(dict.fromkeys(red))

    async def collect_carried_red(self, epic_id: str) -> list[str]:
        await self._load(epic_id)
        tasks = await self._tasks(epic_id)
        red: list[str] = []
        for task in tasks:
            if task.profile != protocol.PROFILE_TESTER or task.outcome != OUTCOME_DONE:
                continue
            has_unfinished_dev = False
            for other in tasks:
                if other.profile == protocol.PROFILE_TESTER:
                    continue
                if task.idx in other.depends_on and other.outcome != OUTCOME_DONE:
                    has_unfinished_dev = True
                    break
            if not has_unfinished_dev:
                continue
            if task.job_id is None:
                continue
            message = await self._queue.last_message(task.job_id, protocol.MSG_DONE)
            summary = message.payload.get(protocol.PAYLOAD_SUMMARY) if message else None
            if isinstance(summary, str):
                red += parse_red_tests(summary)
        return list(dict.fromkeys(red))

    async def _enqueue(self, epic: Epic, task: EpicTask, tasks: Sequence[EpicTask]) -> None:
        is_tester = task.profile == protocol.PROFILE_TESTER
        red = [] if is_tester else await self._red_tests_before(task, tasks)
        if not is_tester:
            current_red = await self.collect_carried_red(epic.id)
            stored_red = json.loads(epic.carried_red) if epic.carried_red else []

            tester_files = set()
            for t in tasks:
                if t.profile == protocol.PROFILE_TESTER and t.outcome == OUTCOME_DONE:
                    tester_files.update(t.paths)

            current_set = set(current_red)
            filtered_stored = [
                test
                for test in stored_red
                if test in current_set or not any(f in test for f in tester_files)
            ]

            all_red = list(dict.fromkeys(filtered_stored + current_red + red))
            red = all_red
        plan_tasks = [
            PlanTask(t.title, t.task, t.model, t.profile, t.paths, t.depends_on) for t in tasks
        ]
        extra = neighbors_note(plan_tasks, task.idx) if is_tester else ""
        async with self._db.transaction() as conn:
            job = await HubQueue._insert_agent_job(
                conn,
                epic.client,
                epic.project,
                task.model,
                task.task + red_tests_note(red) + extra,
                epic.branch,
                epic.priority,
                task.profile,
                protocol.PURPOSE_DEV,
                extra_params={
                    protocol.PARAM_EPIC: epic.id,
                    protocol.PARAM_EPIC_INDEX: task.idx,
                    protocol.PARAM_PATHS: task.paths,
                    protocol.PARAM_EPIC_SKIP_TESTS: later_test_files(tasks, task.idx),
                    protocol.PARAM_EPIC_LOCKED: tester_locked_files(tasks, task.idx),
                    protocol.PARAM_EPIC_RED_TESTS: red,
                    protocol.PARAM_SESSION: epic.session,
                },
            )
            await conn.execute(
                "UPDATE epic_tasks SET job_id = ? WHERE epic_id = ? AND idx = ?",
                (job.id, epic.id, task.idx),
            )

    async def _stop_live_architect(self, client: str, architect_job_id: str) -> None:
        architect = await self._queue.get_job(architect_job_id)
        if architect.status in ARCHITECT_LIVE_STATUSES:
            await self._queue.post_from_client(
                client, architect_job_id, protocol.MSG_STOP, {}, observe=False
            )

    async def _job_tail(self, job: Job) -> str:
        steps = joblogs.read_tail(
            self._queue.logs_root,
            job.id,
            protocol.LOG_FILE_STEPS,
            protocol.EPIC_ARCHITECT_TAIL_BYTES,
        )
        text = steps[0] if steps else ""
        lines = text.splitlines() if text else []
        if len(lines) > protocol.EPIC_ARCHITECT_TAIL_STEPS:
            lines = lines[-protocol.EPIC_ARCHITECT_TAIL_STEPS :]
        tail = "\n".join(lines[-protocol.EPIC_ARCHITECT_TAIL_LINES :])
        return tail[-protocol.EPIC_ARCHITECT_TAIL_CHARS :]

    async def _architect_job(
        self, epic: Epic, task: EpicTask, tasks, job: Job, reason: str
    ) -> None:
        tail = await self._job_tail(job)
        wip_branch = protocol.WIP_BRANCH_PREFIX + job.id
        wip_ref = protocol.HEADS_REF_PREFIX + wip_branch
        base = (
            wip_branch
            if await repos.ref_exists(self._git_root, epic.project, wip_ref)
            else epic.branch
        )
        async with self._db.transaction() as conn:
            arch = await HubQueue._insert_agent_job(
                conn,
                epic.client,
                epic.project,
                task.model,
                architect_task_text(epic, task, tasks, job, reason, tail),
                base,
                epic.priority,
                protocol.PROFILE_ARCHITECT_ANSWER,
                protocol.PURPOSE_DEV,
                executor=job.executor,
                extra_params={
                    protocol.PARAM_EPIC: epic.id,
                    protocol.PARAM_EPIC_INDEX: task.idx,
                    protocol.PARAM_ARCHITECT_ANSWERS: task.architect_answers,
                    protocol.PARAM_EPIC_LOCKED: ["*"],
                },
            )
            await conn.execute(
                "UPDATE epic_tasks SET architect_job_id = ? WHERE epic_id = ? AND idx = ?",
                (arch.id, epic.id, task.idx),
            )

    async def _architect_done(
        self, epic: Epic, task: EpicTask, tasks: Sequence[EpicTask], job: Job, arch_id: str
    ) -> None:
        message = await self._queue.last_message(arch_id, protocol.MSG_DONE)
        summary = message.payload.get(protocol.PAYLOAD_SUMMARY) if message else None
        if not isinstance(summary, str):
            return await self._architect_unclear(epic, task, job, summary or "")
        first_line = summary.splitlines()[0].strip() if summary else ""
        if first_line.startswith(protocol.ANSWER_REPLY):
            answer_text = summary[len(protocol.ANSWER_REPLY) :].lstrip()
            await self._architect_answer(epic, task, job, answer_text)
            return
        if first_line.startswith(protocol.ANSWER_BAD_TEST):
            remark = summary[len(protocol.ANSWER_BAD_TEST) :].lstrip()
            await self._architect_test_wrong(epic, task, tasks, job, remark)
            return
        await self._architect_unclear(epic, task, job, summary)

    async def _architect_answer(
        self, epic: Epic, task: EpicTask, job: Job, answer_text: str
    ) -> None:
        answers = task.architect_answers + 1
        if job.status == protocol.STATUS_WAITING_OWNER:
            await self._update_task(
                epic.id, task.idx, architect_answers=answers, architect_job_id=None
            )
            await self._queue.post_from_client(
                job.client,
                job.id,
                protocol.MSG_ANSWER,
                {protocol.PAYLOAD_TEXT: answer_text},
                observe=False,
            )
            await self._ensure_running(epic)
            return
        if job.status in (protocol.STATUS_FAILED, protocol.STATUS_STOPPED):
            await self._update_task(
                epic.id,
                task.idx,
                architect_answers=answers,
                architect_job_id=None,
                outcome="",
                marked=None,
                failures=0,
            )
            await self._queue.post_from_client(
                job.client,
                job.id,
                protocol.MSG_RESUME,
                {protocol.PAYLOAD_TEXT: answer_text},
                observe=False,
            )
            await self._ensure_running(epic)
            return
        await self._set_epic(epic.id, protocol.EPIC_RUNNING)

    async def _architect_test_wrong(
        self,
        epic: Epic,
        task: EpicTask,
        tasks: Sequence[EpicTask],
        job: Job,
        remark: str,
    ) -> None:
        tester_idx = _tester_idx(task, tasks)
        if tester_idx is None:
            await self._architect_unclear(epic, task, job, remark)
            return
        tester_task = tasks[tester_idx]
        if tester_task.job_id is None:
            await self._architect_unclear(epic, task, job, remark)
            return
        if job.status in (protocol.STATUS_RUNNING, protocol.STATUS_WAITING_OWNER):
            await self._queue.post_from_client(
                job.client,
                job.id,
                protocol.MSG_STOP,
                {},
                observe=False,
            )
        await self._update_task(
            epic.id,
            tester_idx,
            job_id=None,
            outcome="",
            marked=None,
            failures=0,
        )
        if remark:
            new_task_text = tester_task.task + "\n\n" + remark
            await self._update_task(epic.id, tester_idx, task=new_task_text)
        await self._set_epic(epic.id, protocol.EPIC_RUNNING)
        updated_tester_task = (await self._tasks(epic.id))[tester_idx]
        await self._enqueue(epic, updated_tester_task, tasks)
        enqueued_tester_task = (await self._tasks(epic.id))[tester_idx]
        await self._update_task(
            epic.id,
            task.idx,
            architect_answers=task.architect_answers + 1,
            architect_job_id=enqueued_tester_task.job_id,
            outcome="",
            marked=None,
            failures=0,
        )

    async def _ensure_running(self, epic: Epic) -> None:
        if epic.status != protocol.EPIC_RUNNING or epic.question:
            await self._set_epic(epic.id, protocol.EPIC_RUNNING)

    async def _resume_after_test_fix(self, job: Job) -> None:
        await self._queue.post_from_client(
            job.client,
            job.id,
            protocol.MSG_RESUME,
            {protocol.PAYLOAD_TEXT: RESUME_AFTER_TEST_FIX},
            observe=False,
        )

    async def _architect_unclear(self, epic: Epic, task: EpicTask, job: Job, summary: str) -> None:
        answers = task.architect_answers + 1
        await self._update_task(epic.id, task.idx, architect_answers=answers, architect_job_id=None)
        msg = await self._queue.last_message(job.id, protocol.MSG_QUESTION)
        original = msg.payload.get(protocol.PAYLOAD_TEXT, "") if msg else ""
        if original:
            combined = f"Вопрос работника: {original}\n\nРазбор архитектора:\n{summary}"
        else:
            combined = summary
        await self._wait(epic, job, combined)

    async def _architect_failed(self, epic: Epic, task: EpicTask, tasks, job: Job) -> None:
        return await self._react(epic, task, tasks, job, architect=False)

    async def _wait(self, epic: Epic, job: Job, question: str) -> None:
        if epic.status == protocol.EPIC_WAITING_OWNER and epic.question == question:
            return
        await self._set_epic(epic.id, protocol.EPIC_WAITING_OWNER, question)
        await self._queue.notify_client(
            job.id,
            protocol.MSG_EPIC_WAITING,
            {protocol.PAYLOAD_TEXT: question, protocol.PARAM_EPIC: epic.id},
        )

    async def _advance(self, epic_id: str, trigger: str | None = None) -> None:
        while True:
            epic = await self._load(epic_id)
            if epic.status == protocol.EPIC_DONE:
                return
            tasks = await self._tasks(epic_id)
            current = next((t for t in tasks if t.outcome != OUTCOME_DONE), None)
            if epic.status == protocol.EPIC_STOPPED:
                return
            if current is None:
                await self._set_epic(epic_id, protocol.EPIC_DONE, finished=utc_now().isoformat())
                return
            if current.job_id is None:
                await self._enqueue(epic, current, tasks)
                return
            job = await self._queue.get_job(current.job_id)
            if trigger and trigger == current.architect_job_id:
                arch = await self._queue.get_job(trigger)
                if arch.status in (protocol.STATUS_QUEUED, protocol.STATUS_RUNNING):
                    return
                if arch.status == protocol.STATUS_DONE:
                    await self._architect_done(epic, current, tasks, job, trigger)
                    fresh = next(t for t in await self._tasks(epic_id) if t.idx == current.idx)
                    if fresh.architect_job_id != trigger:
                        return
                    continue
                await self._architect_failed(epic, current, tasks, job)
                return
            if job.status == protocol.STATUS_DONE:
                if not await self._merge(epic, current, job):
                    return
                continue
            await self._react(epic, current, tasks, job)
            return

    async def _merge(self, epic: Epic, task: EpicTask, job: Job) -> bool:
        source = protocol.AGENT_BRANCH_PREFIX + job.id
        try:
            sha = await repos.merge_branch(
                self._git_root,
                epic.project,
                epic.branch,
                source,
                f"epic {epic.id}: задача {task.idx} ({task.title}), задание {job.id}",
            )
        except HubError as exc:
            await self._wait(
                epic,
                job,
                f"Эпик {epic.id}, задача {task.idx}: слить {source} в {epic.branch} не "
                f"вышло ({exc}). Исправь ветку и верни задание в очередь или останови.",
            )
            return False
        await self._update_task(
            epic.id,
            task.idx,
            outcome=OUTCOME_DONE,
            commit_sha=sha,
            marked=utc_now().isoformat(),
        )
        await self._ensure_running(epic)
        return True

    async def _react(
        self, epic: Epic, task: EpicTask, tasks, job: Job, architect: bool = True
    ) -> None:
        if job.status in (
            protocol.STATUS_QUEUED,
            protocol.STATUS_RUNNING,
            protocol.STATUS_WAITING_OWNER,
        ):
            if job.status == protocol.STATUS_WAITING_OWNER:
                msg = await self._queue.last_message(job.id, protocol.MSG_QUESTION)
                text = msg.payload.get(protocol.PAYLOAD_TEXT, "") if msg else ""
                is_crane = bool(msg and msg.payload.get(protocol.PAYLOAD_CRANE))
                if (
                    architect
                    and not is_crane
                    and epic.notes
                    and task.architect_answers < protocol.EPIC_MAX_ARCHITECT_ANSWERS
                    and task.architect_job_id is None
                ):
                    await self._architect_job(epic, task, tasks, job, text)
                elif not architect or is_crane:
                    await self._wait(epic, job, text)
            if task.architect_job_id and job.status != protocol.STATUS_WAITING_OWNER:
                await self._stop_live_architect(job.client, task.architect_job_id)
                await self._update_task(epic.id, task.idx, architect_job_id=None)
            if task.outcome:
                await self._update_task(epic.id, task.idx, outcome="", marked=None)
            if epic.status == protocol.EPIC_WAITING_OWNER:
                await self._update_task(epic.id, task.idx, failures=0)
                await self._set_epic(epic.id, protocol.EPIC_RUNNING)
            return
        if architect and task.architect_job_id is not None:
            if job.status in (protocol.STATUS_STOPPED, protocol.STATUS_FAILED):
                arch_job_id = task.architect_job_id
                arch_job = await self._queue.get_job(arch_job_id)
                if arch_job and arch_job.status == protocol.STATUS_DONE:
                    await self._resume_after_test_fix(job)
                    await self._update_task(epic.id, task.idx, architect_job_id=None, failures=0)
                    await self._ensure_running(epic)
                    return
            return
        if (
            job.status in (protocol.STATUS_STOPPED, protocol.STATUS_FAILED)
            and not task.outcome
            and task.architect_job_id is None
            and task.architect_answers > 0
        ):
            tester_idx = _tester_idx(task, tasks)
            if tester_idx is not None:
                tester_task = tasks[tester_idx]
                if not tester_task.outcome and tester_task.job_id is not None:
                    await self._resume_after_test_fix(job)
                    await self._update_task(epic.id, task.idx, failures=0)
                    await self._ensure_running(epic)
                    return
        outcome = OUTCOME_FAILED if job.status == protocol.STATUS_FAILED else OUTCOME_STOPPED
        failures = task.failures
        if task.outcome != outcome:
            failures += 1 if outcome == OUTCOME_FAILED else 0
            await self._update_task(
                epic.id,
                task.idx,
                outcome=outcome,
                failures=failures,
                marked=utc_now().isoformat(),
            )
        number = f"Эпик {epic.id}, задача {task.idx} ({task.title}), задание {job.id}"
        stop_text = f"{number}: остановлено. Верни в очередь (devlab_resume) или правь план."
        failure_text = (
            f"{number}: провал {failures} раз подряд. Остальные задачи не стартуют: "
            "смени модель или поправь задачу и верни задание (devlab_resume)."
        )
        allowed = (
            architect
            and epic.notes
            and task.architect_answers < protocol.EPIC_MAX_ARCHITECT_ANSWERS
            and task.architect_job_id is None
        )
        if outcome == OUTCOME_STOPPED:
            if allowed:
                await self._architect_job(epic, task, tasks, job, stop_text)
                return
            await self._wait(epic, job, stop_text)
            return
        if failures < protocol.EPIC_MAX_TASK_FAILURES:
            await self._queue.post_from_client(
                job.client,
                job.id,
                protocol.MSG_RESUME,
                {protocol.PAYLOAD_TEXT: "Повтор после провала: прошлая попытка не удалась."},
                observe=False,
            )
            await self._update_task(epic.id, task.idx, outcome="", marked=None)
            return
        if allowed:
            await self._architect_job(epic, task, tasks, job, failure_text)
            return
        await self._wait(epic, job, failure_text)
