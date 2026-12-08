from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel, Field

from sa_home_bot.config import DevlabProfileConfig
from sa_home_bot.devlab import protocol, task_template
from sa_home_bot.devlab.agent.context import estimate_tokens
from sa_home_bot.devlab.agent.dialog import Dialog
from sa_home_bot.devlab.agent.guard import FinishGuard
from sa_home_bot.devlab.agent.loop import AgentLimits, AgentLoop, AgentResult, AgentStatus, Crane
from sa_home_bot.devlab.agent.model import ModelFactory
from sa_home_bot.devlab.agent.notes import NOTES_SUFFIX, AgentNotes, prune_notes
from sa_home_bot.devlab.agent.paths import tracked_but_closed
from sa_home_bot.devlab.agent.prompt import build_system, build_task, is_glm
from sa_home_bot.devlab.agent.remote import REMOTE_R1
from sa_home_bot.devlab.agent.repo import PUSH_INTERVAL_S, AgentRepo, agent_author
from sa_home_bot.devlab.agent.resources import resources_text
from sa_home_bot.devlab.agent.sandbox import LocalSandbox, ManagedSandbox
from sa_home_bot.devlab.agent.spec import AgentSpec
from sa_home_bot.devlab.agent.spend import JobSpend, MeteredChat, SpendState
from sa_home_bot.devlab.agent.task_paths import draft_path, free_read_paths
from sa_home_bot.devlab.agent.textmode import PROTOCOL_TEXT, TextProtocolChat
from sa_home_bot.devlab.agent.tools import ToolBox, read_max_lines
from sa_home_bot.devlab.agent.trace import StepTrace
from sa_home_bot.devlab.executor.agent_sandbox import SandboxFactory, SandboxRequest
from sa_home_bot.devlab.executor.busy import BusyTracker
from sa_home_bot.devlab.executor.hub import ExecutorHub, HubRequestError
from sa_home_bot.devlab.executor.mirror import (
    GitError,
    ProjectMirror,
    check_project_name,
    remote_url,
)
from sa_home_bot.devlab.executor.routing import MODELS_ANY, Catalog, CatalogEntry
from sa_home_bot.devlab.executor.spec import (
    SPEC_FILE,
    ProjectSpec,
    load_project_spec,
    read_external_rule,
)
from sa_home_bot.devlab.executor.worker import WorkerLoops, WorkerSettings, refused_as_final
from sa_home_bot.devlab.hub.queue import Job, Message
from sa_home_bot.utils.files import load_model, save_model

log = logging.getLogger(__name__)

T = TypeVar("T")

AGENT_STATE_FILE = "agent-state.json"
OUTBOX_FILE = "agent-outbox.json"
DIALOG_FILE = "dialog.json"
STEPS_FILE = protocol.LOG_FILE_STEPS
AGENT_DIR = "agent"
NOTES_DIR = "agent-notes"
NOTES_KEEP_S = 14 * 86400.0
MIRROR_DIR = "mirror.git"
WORK_DIR = "work"
GIT_DIR = "git"
BASE_DIR = "base"
RETRY_INTERVAL_S = 5.0
STEPS_UPLOAD_INTERVAL_S = 60.0
SANDBOX_STOP_TIMEOUT_S = 120.0
ABANDON_ATTEMPTS = 3
FAILED_TEXT_CHARS = 1000
STOPPED_REASON = "остановлено владельцем"
REMOTE_FORBIDDEN_REASON = (
    "модель {model!r} внешняя, а проект запрещает внешние модели (allow_remote_models = false)"
)
MODEL_MISSING_REASON = "модели {model!r} нет на живых шлюзах"
SPEND_CRANES = (Crane.COST, Crane.TOKENS)
CLOSED_TRACKED_SHOWN = 5
CLOSED_TRACKED_WARNING = (
    "secret_paths закрывает {count} файлов, отслеживаемых в git базы (агент их не видит, "
    "тесты в песочнице могут падать): {paths}"
)
LOST_DIALOG_REASON = "диалог агента потерян, ответ владельца некуда вернуть"
FAILURE_PREFIX = {
    AgentStatus.MODEL_FAILED: "модель",
    AgentStatus.CONTEXT_OVERFLOW: "контекст",
    AgentStatus.STUCK: "агент застрял",
}


CATALOG_WINDOW_SHARE = 0.9


class SlotRegistry:
    def __init__(self) -> None:
        self._bases: Counter[str] = Counter()
        self._lock = asyncio.Lock()
        self.heavy = asyncio.Lock()

    @property
    def busy_bases(self) -> list[str]:
        return sorted(self._bases)

    async def claim(self, take: Callable[[list[str]], Awaitable[Job | None]]) -> Job | None:
        async with self._lock:
            job = await take(self.busy_bases)
            if job is not None:
                self.occupy(job.base_branch)
            return job

    def occupy(self, base: str) -> None:
        self._bases[base] += 1

    def release(self, base: str) -> None:
        self._bases[base] -= 1
        if self._bases[base] <= 0:
            del self._bases[base]


def rules_hint(rules: list[tuple[str, str]]) -> str:
    if not rules:
        return ""
    sizes = ", ".join(
        f"{name}: {len(text)} симв. (~{estimate_tokens(text)} ток.)" for name, text in rules
    )
    return f"; файлы правил: {sizes}"


def window_tokens(entries: list[CatalogEntry], local_cap: int) -> int:
    windows = [
        local_cap
        if entry.context <= 0
        else int(entry.context * CATALOG_WINDOW_SHARE)
        if entry.remote
        else min(int(entry.context * CATALOG_WINDOW_SHARE), local_cap)
        for entry in entries
    ]
    return min(windows, default=local_cap)


def token_ceiling(entries: list[CatalogEntry], max_tokens: int) -> int:
    if entries and all(entry.free and entry.remote for entry in entries):
        return 0
    return max_tokens


def read_profile_file(name: str, label: str, configured: str) -> str | None:
    if not configured:
        return None
    path = Path(configured).expanduser()
    try:
        return path.read_text().strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise ModelUnavailable(f"профиль {name}: {label} {path} не читается: {exc}") from None


class ModelUnavailable(Exception):
    pass


class ParkedEntry(BaseModel):
    job: dict[str, Any]
    answered: bool = False
    released: bool = False
    asked_at: float = Field(default_factory=time.time)
    parked_for_restart: bool = False


class AgentState(BaseModel):
    cursor: int = 0
    job: dict[str, Any] | None = None
    parked: dict[str, ParkedEntry] = Field(default_factory=dict)
    spend: dict[str, SpendState] = Field(default_factory=dict)


class OutboxItem(BaseModel):
    job_id: str
    kind: str
    payload: dict[str, Any] = Field(default_factory=dict)


class Outbox(BaseModel):
    items: list[OutboxItem] = Field(default_factory=list)


@dataclass(frozen=True)
class AgentSettings(WorkerSettings):
    limits: AgentLimits = AgentLimits()
    profiles: dict[str, DevlabProfileConfig] = field(default_factory=dict)
    push_interval_s: float = PUSH_INTERVAL_S
    retry_interval_s: float = RETRY_INTERVAL_S
    steps_upload_interval_s: float = STEPS_UPLOAD_INTERVAL_S
    slots: SlotRegistry = field(default_factory=SlotRegistry)
    models_kind: str = MODELS_ANY


@dataclass
class JobRun:
    job: Job
    root: Path
    mirror: ProjectMirror
    repo: AgentRepo | None = None
    sandbox: ManagedSandbox | None = None
    parked: bool = False


class AgentWorker(WorkerLoops):
    def __init__(
        self,
        hub: ExecutorHub,
        models: ModelFactory,
        sandboxes: SandboxFactory,
        settings: AgentSettings,
        catalog: Catalog,
        busy: BusyTracker | None = None,
    ) -> None:
        super().__init__(hub, settings, busy)
        self._settings: AgentSettings = settings
        self._models = models
        self._sandboxes = sandboxes
        self._catalog = catalog
        self._spends: dict[str, JobSpend] = {}
        self._phases: dict[str, str] = {}
        prune_notes(settings.work_dir / NOTES_DIR, NOTES_KEEP_S)
        self._state_path = settings.work_dir / AGENT_STATE_FILE
        self._outbox_path = settings.work_dir / OUTBOX_FILE
        self._state = load_model(AgentState, self._state_path)
        self._outbox = load_model(Outbox, self._outbox_path)
        self._resume = Job(**self._state.job) if self._state.job else None
        self._current = self._resume.id if self._resume else None
        self._busy.outbox_size = lambda: len(self._outbox.items)
        self._busy.restore(
            {
                key: entry.asked_at
                for key, entry in self._state.parked.items()
                if not entry.answered and not entry.released
            }
        )
        for key, entry in self._state.parked.items():
            if entry.answered and not entry.parked_for_restart:
                self._busy.started(key)
        if self._resume:
            self._busy.started(self._resume.id)
        self._task: asyncio.Task[None] | None = None
        self._stopped: set[str] = set()
        self._parked_sandboxes: dict[str, ManagedSandbox] = {}
        self._drain_lock = asyncio.Lock()

    @property
    def cursor(self) -> int:
        return self._state.cursor

    @property
    def held_jobs(self) -> list[str]:
        current = [self._resume.id] if self._resume else []
        return [*current, *self._state.parked]

    @property
    def parked_jobs(self) -> list[str]:
        return list(self._state.parked)

    @property
    def pending_messages(self) -> list[OutboxItem]:
        return list(self._outbox.items)

    def _save(self, **changes: Any) -> None:
        self._state = self._state.model_copy(update=changes)
        save_model(self._state, self._state_path)

    def _save_outbox(self) -> None:
        save_model(self._outbox, self._outbox_path)

    async def send(self, job_id: str, kind: str, payload: dict[str, Any]) -> None:
        self._outbox.items.append(OutboxItem(job_id=job_id, kind=kind, payload=payload))
        self._save_outbox()
        await self.drain()

    async def send_deviation(self, job_id: str, kind: str, text: str) -> None:
        await self.send(job_id, protocol.MSG_DEVIATION, {protocol.PAYLOAD_TEXT: text[:200]})

    async def drain(self) -> None:
        async with self._drain_lock:
            while self._outbox.items:
                item = self._outbox.items[0]
                try:
                    await self._hub.post(item.job_id, item.kind, item.payload)
                except HubRequestError as exc:
                    text = self.scrub(str(exc))
                    if not exc.permanent:
                        log.info(
                            "Сообщение %s по заданию %s задержано: %s", item.kind, item.job_id, text
                        )
                        return
                    log.warning(
                        "Сообщение %s по заданию %s отвергнуто: %s", item.kind, item.job_id, text
                    )
                    if (
                        item.job_id == self._current
                        and refused_as_final(exc)
                        and item.job_id not in self._stopped
                    ):
                        log.warning("Задание %s закрыто на хабе, снимаю", item.job_id)
                        self._stopped.add(item.job_id)
                        if self._task is not None:
                            self._task.cancel()
                self._outbox.items.pop(0)
                self._save_outbox()

    async def poll_once(self) -> None:
        messages, cursor = await self._hub.poll(self._state.cursor)
        for message in messages:
            await self._on_message(message)
        if cursor != self._state.cursor:
            self._save(cursor=cursor)

    async def _on_message(self, message: Message) -> None:
        job_id = message.job_id
        text = message.payload.get(protocol.PAYLOAD_TEXT)
        text = text if isinstance(text, str) else ""
        if message.kind == protocol.MSG_STOP:
            if job_id == self._current:
                self._stopped.add(job_id)
                if self._task is not None:
                    self._task.cancel()
            elif job_id in self._state.parked:
                await self._close_parked(job_id, protocol.MSG_STOPPED, STOPPED_REASON)
        elif message.kind == protocol.MSG_ANSWER and job_id in self._state.parked:
            await self._accept_answer(job_id, text)
        elif message.kind == protocol.MSG_RELEASE and job_id in self._state.parked:
            self._release_hold(job_id)
        elif message.kind == protocol.MSG_RESUME:
            if job_id in self._state.parked:
                await self._forget(job_id)

    def _release_hold(self, job_id: str) -> None:
        entry = self._state.parked[job_id].model_copy(update={"released": True})
        self._save(parked={**self._state.parked, job_id: entry})
        self._busy.released(job_id)

    def _job_root(self, job_id: str) -> Path:
        return self._settings.work_dir / AGENT_DIR / job_id

    async def _accept_answer(self, job_id: str, text: str) -> None:
        path = self._job_root(job_id) / DIALOG_FILE
        if not path.exists():
            await self._close_parked(job_id, protocol.MSG_FAILED, LOST_DIALOG_REASON)
            return
        dialog = load_model(Dialog, path)
        save_model(dialog.model_copy(update={"answer": text}), path)
        entry = self._state.parked[job_id].model_copy(update={"answered": True})
        self._busy.started(job_id)
        self._save(parked={**self._state.parked, job_id: entry})

    def _without_parked(self, job_id: str) -> dict[str, ParkedEntry]:
        return {key: value for key, value in self._state.parked.items() if key != job_id}

    @property
    def progress(self) -> dict[str, int]:
        return {
            job_id: self._spends[job_id].replies() for job_id in self.jobs if job_id in self._spends
        }

    @property
    def live(self) -> dict[str, dict[str, Any]]:
        live = {}
        for job_id in self.jobs:
            if job_id not in self._spends:
                continue
            entry = self._spends[job_id].live()
            if job_id in self._phases:
                entry[protocol.FIELD_PHASE] = self._phases[job_id]
            live[job_id] = entry
        return live

    def _set_phase(self, job_id: str, phase: str | None) -> None:
        if phase is None:
            self._phases.pop(job_id, None)
        else:
            self._phases[job_id] = phase

    def _spend_of(self, job: Job) -> JobSpend:
        spend = self._spends.get(job.id)
        if spend is None:
            state = self._state.spend.get(job.id) or SpendState(
                base_cost=job.cost_usd, base_tokens=job.tokens
            )
            spend = JobSpend(state, lambda saved: self._save_spend(job.id, saved))
            self._spends[job.id] = spend
        return spend

    def _save_spend(self, job_id: str, state: SpendState) -> None:
        self._save(spend={**self._state.spend, job_id: state})

    def _drop_spend(self, job_id: str) -> None:
        self._spends.pop(job_id, None)
        if job_id in self._state.spend:
            self._save(spend={k: v for k, v in self._state.spend.items() if k != job_id})

    async def _forget(self, job_id: str) -> None:
        self._busy.finished(job_id)
        self._drop_spend(job_id)
        self._save(parked=self._without_parked(job_id))
        sandbox = self._parked_sandboxes.pop(job_id, None)
        if sandbox is not None:
            with contextlib.suppress(Exception):
                await asyncio.shield(sandbox.aclose())
        shutil.rmtree(self._job_root(job_id), ignore_errors=True)

    async def _close_parked(self, job_id: str, kind: str, text: str) -> None:
        job = Job(**self._state.parked[job_id].job)
        self._save(parked=self._without_parked(job_id))
        root = self._job_root(job_id)
        run = JobRun(job, root, self._mirror(job, root))
        run.repo = self._make_repo(run)
        try:
            await run.repo.open()
            await self._abandon(run, text)
        except (GitError, HubRequestError, OSError) as exc:
            log.warning("wip задания %s не закрыта: %s", job_id, self.scrub(str(exc)))
        finally:
            await run.repo.aclose()
        await self._upload_steps(job_id, root)
        await self._forget(job_id)
        payload = {protocol.PAYLOAD_TEXT: text} if kind == protocol.MSG_FAILED else {}
        await self.send(job_id, kind, payload)

    async def claim_once(self) -> bool:
        if self._settings.park.active:
            return False
        resumed, self._resume = self._resume, None
        if resumed is None:
            ready = next(
                (
                    key
                    for key, entry in self._state.parked.items()
                    if entry.answered or entry.parked_for_restart
                ),
                None,
            )
            if ready is not None:
                resumed = Job(**self._state.parked[ready].job)
        available: list[str] = []
        if resumed is None:
            try:
                available = await self._catalog.names(self._settings.models_kind)
            except HubRequestError as exc:
                log.info("Каталог моделей недоступен: %s", self.scrub(str(exc)))
                return False
        if resumed is not None:
            self._settings.slots.occupy(resumed.base_branch)
            job = resumed
        else:
            job = await self._settings.slots.claim(
                lambda busy: self._hub.claim([protocol.JOB_KIND_AGENT], available, busy)
            )
        if job is None:
            return False
        await self.handle(job, resumed=resumed is not None)
        return True

    async def handle(self, job: Job, resumed: bool = False) -> None:
        self._current = job.id
        self._save(job=asdict(job), parked=self._without_parked(job.id))
        root = self._job_root(job.id)
        if not resumed:
            await self._forget(job.id)
        self._busy.started(job.id)
        await self.send(job.id, protocol.MSG_STARTED, {protocol.PAYLOAD_MODEL: job.model})
        try:
            if job.id in self._stopped:
                await self.send(job.id, protocol.MSG_STOPPED, {})
            else:
                self._task = asyncio.create_task(self._work(job, root))
                try:
                    await self._task
                finally:
                    self._task = None
        finally:
            self._settings.slots.release(job.base_branch)
        if job.id not in self._state.parked:
            self._busy.finished(job.id)
            shutil.rmtree(root, ignore_errors=True)
            self._drop_spend(job.id)
        self._stopped.discard(job.id)
        self._current = None
        self._save(job=None)

    def _mirror(self, job: Job, root: Path) -> ProjectMirror:
        name = check_project_name(job.project)
        return ProjectMirror(
            root / MIRROR_DIR, remote_url(self._settings.hub_url, name), self._settings.token
        )

    async def _work(self, job: Job, root: Path) -> None:
        run = JobRun(job, root, self._mirror(job, root))
        try:
            result = await self._execute(run)
            await self._conclude(run, result)
        except asyncio.CancelledError:
            if job.id not in self._stopped:
                await asyncio.shield(self._suspend(run))
                raise
            await self._fail_or_stop(run, protocol.MSG_STOPPED, STOPPED_REASON)
        except ModelUnavailable as exc:
            await self._fail_or_stop(run, protocol.MSG_FAILED, str(exc))
        except Exception as exc:
            text = self.scrub(f"{type(exc).__name__}: {exc}")[:FAILED_TEXT_CHARS]
            log.warning("Задание %s не выполнено: %s", job.id, text)
            await self._fail_or_stop(run, protocol.MSG_FAILED, text)
        finally:
            await self._release(run)

    def _make_repo(self, run: JobRun) -> AgentRepo:
        job = run.job
        return AgentRepo(
            run.mirror,
            run.root / WORK_DIR,
            run.root / GIT_DIR,
            job.id,
            agent_author(job.model),
            push_interval_s=self._settings.push_interval_s,
            base_branch=job.base_branch,
        )

    async def _execute(self, run: JobRun) -> AgentResult:
        job = run.job
        repo = self._make_repo(run)
        run.repo = repo
        await repo.open()
        project, external = await load_project_spec(
            self._settings.specs_dir,
            job.project,
            lambda: run.mirror.read_file(repo.base, SPEC_FILE),
        )
        spec = AgentSpec.from_project(project)
        await self._check_model(job, project)
        profile_name, profile = self._profile_of(job)
        if profile is not None:
            spec = replace(
                spec,
                write_prefixes=tuple(profile.write_prefixes),
                allow_no_changes=profile.allow_no_changes,
                expect_red=profile.expect_red,
                write_new_only=profile.write_new_only,
                plan_check=profile.plan_check,
                draft_after_reads=profile.draft_after_reads,
                require_verdict=profile.require_verdict,
                code_mode=profile.code_mode,
                prompt_lang=profile.prompt_lang,
                prompt_style=profile.prompt_style,
                remote_style=REMOTE_R1 if is_glm(job.model) else profile.remote_style,
            )
        spec = replace(
            spec,
            locked_paths=tuple(job.params.get(protocol.PARAM_EPIC_LOCKED) or ()),
            skip_tests=tuple(job.params.get(protocol.PARAM_EPIC_SKIP_TESTS) or ()),
            free_reads=tuple(sorted(free_read_paths(job.task))),
            draft_path=draft_path(job.task, spec.write_prefixes),
        )
        role_text = self._role_text(profile_name, profile)
        intro_text, reminder_text = self._code_mode_overrides(profile_name, profile)
        await self._warn_closed_tracked(run, repo.base, spec)
        baseline = await self._baseline(run, repo.base)
        base_dir = run.root / BASE_DIR
        held = self._parked_sandboxes.pop(job.id, None)
        sandbox = held or self._sandboxes(
            SandboxRequest(job.id, repo.workdir, project, spec, baseline, base_dir)
        )
        run.sandbox = sandbox
        await (sandbox.resume() if held else sandbox.start())
        spend = self._spend_of(job)
        spend.switch_model(job.model)
        entries = await self._catalog.entries(job.model)
        rules = await self._rules(run, project, repo.base, external)
        limits = self._limits_for(spend, entries, profile)
        spend.set_context_limit(limits.context_tokens)
        chat = self._models(
            job.model,
            job.id,
            spec.chat_style,
            reminder_text,
            lambda active: self._set_phase(job.id, protocol.PHASE_MODEL_WAIT if active else None),
        )
        if profile is not None and profile.code_mode and profile.protocol == PROTOCOL_TEXT:
            chat = TextProtocolChat(chat)
        loop = AgentLoop(
            MeteredChat(chat, spend),
            ToolBox(
                sandbox,
                spec,
                read_max_lines(limits.context_tokens),
                self._notes_of(job.id),
                limits.context_tokens,
            ),
            FinishGuard(
                sandbox,
                spec,
                self._settings.slots.heavy,
                lambda active: self._set_phase(
                    job.id, protocol.PHASE_FINISH_TESTS if active else None
                ),
                task=job.task,
            ),
            limits,
            on_change=repo.on_change,
            on_step=lambda title: self._step_done(run, title),
            on_deviation=lambda kind, text: self.send_deviation(run.job.id, kind, text),
            spend=spend.total_cost,
            tokens=spend.segment_tokens,
            trace=self._steps_trace(run.root).record,
            overflow_hint=rules_hint(rules),
            on_fold=spend.note_fold,
            park=lambda: self._settings.park.active,
        )
        system = build_system(
            rules,
            job.model,
            spec.allowed_commands,
            code_mode=spec.code_mode,
            lang=spec.prompt_lang,
            style=spec.chat_style,
            intro=intro_text,
        )
        if role_text is not None:
            system = system + "\n\n" + role_text
        resources = resources_text(spec.resources, spec.prompt_lang)
        if resources:
            system = system + "\n\n" + resources
        dialog = self._answered_dialog(run)
        uploads = asyncio.create_task(self._upload_steps_while_running(job.id, run.root))
        try:
            if dialog is not None:
                return await loop.run(system, job.task, resume=dialog)
            task = build_task(
                job.task,
                await sandbox.changed_paths(),
                await repo.milestones(),
                job.params.get(protocol.PARAM_REMARKS, ""),
            )
            return await loop.run(system, task)
        finally:
            uploads.cancel()

    def _notes_of(self, job_id: str) -> AgentNotes:
        return AgentNotes(self._settings.work_dir / NOTES_DIR / f"{job_id}{NOTES_SUFFIX}")

    def _steps_trace(self, root: Path) -> StepTrace:
        return StepTrace(root / STEPS_FILE, scrub=self.scrub)

    async def _upload_steps(self, job_id: str, root: Path) -> None:
        try:
            data = self._steps_trace(root).tail(protocol.STEPS_MAX_BYTES)
            if data:
                await self._hub.upload_log(job_id, protocol.LOG_FILE_STEPS, data)
        except (HubRequestError, OSError) as exc:
            log.warning("Журнал шагов задания %s не выгружен: %s", job_id, self.scrub(str(exc)))

    async def _upload_steps_while_running(self, job_id: str, root: Path) -> None:
        while True:
            await asyncio.sleep(self._settings.steps_upload_interval_s)
            await self._upload_steps(job_id, root)

    def _answered_dialog(self, run: JobRun) -> Dialog | None:
        path = run.root / DIALOG_FILE
        if not path.exists():
            return None
        dialog = load_model(Dialog, path)
        return dialog if dialog.answer is not None or dialog.parked else None

    def _profile_of(self, job: Job) -> tuple[str, DevlabProfileConfig | None]:
        name = job.params.get(protocol.PARAM_PROFILE, protocol.DEFAULT_PROFILE)
        return name, self._settings.profiles.get(name)

    def _role_text(self, name: str, profile: DevlabProfileConfig | None) -> str | None:
        if profile is None or not profile.prompt_file:
            return None
        role = read_profile_file(name, "файл роли", profile.prompt_file)
        if not profile.plan_check:
            return role
        return f"{role}\n\n{task_template.architect_section()}"

    def _code_mode_overrides(
        self, name: str, profile: DevlabProfileConfig | None
    ) -> tuple[str | None, str | None]:
        if profile is None or not profile.code_mode:
            return None, None
        intro = read_profile_file(name, "файл вводного текста", profile.intro_file)
        reminder = read_profile_file(name, "файл напоминания", profile.reminder_file)
        return intro, reminder

    def _limits_for(
        self,
        spend: JobSpend,
        entries: list[CatalogEntry],
        profile: DevlabProfileConfig | None = None,
    ) -> AgentLimits:
        limits = self._settings.limits
        factor = 1 + spend.extensions
        if profile is not None and profile.max_steps is not None:
            limits = replace(limits, max_steps=profile.max_steps)
        if profile is not None and profile.max_wall_s is not None:
            limits = replace(limits, max_wall_s=profile.max_wall_s)
        if profile is not None and profile.max_tokens is not None:
            limits = replace(limits, max_tokens=profile.max_tokens)
        if profile is not None:
            limits = replace(
                limits,
                quick_steps=profile.quick_steps,
                quick_params=dict(profile.quick_params),
                params=dict(profile.params),
                max_red_runs=0 if profile.expect_red else limits.max_red_runs,
            )
        return replace(
            limits,
            context_tokens=window_tokens(entries, limits.context_tokens),
            max_cost_usd=limits.max_cost_usd * factor,
            max_tokens=token_ceiling(entries, limits.max_tokens) * factor,
        )

    async def _check_model(self, job: Job, project: ProjectSpec) -> None:
        entries = await self._catalog.entries(job.model)
        if not entries:
            raise ModelUnavailable(MODEL_MISSING_REASON.format(model=job.model))
        if not project.agent.allow_remote_models and any(e.remote for e in entries):
            raise ModelUnavailable(REMOTE_FORBIDDEN_REASON.format(model=job.model))

    async def _warn_closed_tracked(self, run: JobRun, base: str, spec: AgentSpec) -> None:
        if not spec.secret_paths or (run.root / DIALOG_FILE).exists():
            return
        closed = tracked_but_closed(await run.mirror.tracked_files(base), spec.secret_paths)
        if not closed:
            return
        shown = ", ".join(closed[:CLOSED_TRACKED_SHOWN])
        text = CLOSED_TRACKED_WARNING.format(count=len(closed), paths=shown)
        log.warning("Задание %s: %s", run.job.id, text)
        self._steps_trace(run.root).record({"event": "warning", "text": text})
        await self.send(run.job.id, protocol.MSG_STEP_DONE, {protocol.PAYLOAD_TEXT: text})

    async def _step_done(self, run: JobRun, title: str) -> None:
        assert run.repo is not None
        await self._retry(lambda: run.repo.milestone(title), ABANDON_ATTEMPTS)
        report = self._spend_of(run.job).take_report()
        await self.send(
            run.job.id, protocol.MSG_STEP_DONE, {protocol.PAYLOAD_TEXT: title, **report}
        )

    async def _baseline(self, run: JobRun, base: str) -> dict[str, str]:
        target = run.root / BASE_DIR
        shutil.rmtree(target, ignore_errors=True)
        await run.mirror.export(base, target)
        return await asyncio.to_thread(LocalSandbox(target).snapshot)

    async def _rules(
        self, run: JobRun, project: ProjectSpec, base: str, external: Path | None
    ) -> list[tuple[str, str]]:
        rules = []
        for name in project.agent.rules:
            if external is None:
                data = await run.mirror.read_file(base, name)
            else:
                data = read_external_rule(self._settings.specs_dir, name)
            if data is not None:
                text = data.decode("utf-8", errors="replace")
                log.info("Файл правил %s: %d симв.", name, len(text))
                rules.append((name, text))
        return rules

    async def _conclude(self, run: JobRun, result: AgentResult) -> None:
        job = run.job
        assert run.repo is not None
        spend = self._spend_of(job)
        await self._upload_steps(job.id, run.root)
        if result.status is AgentStatus.ASKED:
            assert result.dialog is not None
            if result.crane in SPEND_CRANES:
                spend.extend()
            if result.crane is Crane.PARK:
                await self._park_for_restart(run, result.dialog)
            else:
                usage = {**spend.take_report(), protocol.PAYLOAD_MODEL: job.model}
                await self._park(run, result.dialog, usage, result.crane)
            return
        if result.status is AgentStatus.FINISHED:
            self._notes_of(job.id).discard()
            await self._retry(lambda: run.repo.finish(result.summary), None)
            usage = {**spend.take_report(), protocol.PAYLOAD_MODEL: job.model}
            await self.send(
                job.id, protocol.MSG_DONE, {protocol.PAYLOAD_SUMMARY: result.summary, **usage}
            )
            return
        usage = {**spend.take_report(), protocol.PAYLOAD_MODEL: job.model}
        reason = f"{FAILURE_PREFIX[result.status]}: {result.reason}"
        if result.status is AgentStatus.MODEL_FAILED:
            await self._retry(lambda: run.repo.flush(), None)
            await self.send(job.id, protocol.MSG_REQUEUE, {protocol.PAYLOAD_TEXT: reason, **usage})
            return
        await self._abandon(run, reason)
        await self.send(job.id, protocol.MSG_FAILED, {protocol.PAYLOAD_TEXT: reason, **usage})

    async def _stop_parked_sandbox(self, run: JobRun) -> None:
        assert run.sandbox is not None
        try:
            await asyncio.wait_for(run.sandbox.stop(), SANDBOX_STOP_TIMEOUT_S)
        except TimeoutError:
            log.warning("Остановка песочницы задания %s не уложилась в предел", run.job.id)
        except Exception as exc:
            log.warning("Контейнер задания %s не остановлен: %s", run.job.id, self.scrub(str(exc)))

    async def _park(
        self, run: JobRun, dialog: Dialog, usage: dict[str, Any], result_crane: Crane | None = None
    ) -> None:
        job = run.job
        assert run.repo is not None and run.sandbox is not None
        save_model(dialog, run.root / DIALOG_FILE)
        await self._stop_parked_sandbox(run)
        await self._retry(run.repo.flush, None)
        self._parked_sandboxes[job.id] = run.sandbox
        run.parked = True
        self._busy.waiting_owner(job.id)
        asked_at = self._busy.waiting_since()[job.id]
        parked = {**self._state.parked, job.id: ParkedEntry(job=asdict(job), asked_at=asked_at)}
        self._save(job=None, parked=parked)
        crane_payload = {protocol.PAYLOAD_CRANE: True} if result_crane else {}
        await self.send(
            job.id,
            protocol.MSG_QUESTION,
            {protocol.PAYLOAD_TEXT: dialog.question, **usage, **crane_payload},
        )

    async def _park_for_restart(self, run: JobRun, dialog: Dialog) -> None:
        job = run.job
        assert run.repo is not None and run.sandbox is not None
        save_model(dialog, run.root / DIALOG_FILE)
        await self._stop_parked_sandbox(run)
        await self._retry(lambda: run.repo.milestone("парковка перед рестартом"), None)
        self._parked_sandboxes[job.id] = run.sandbox
        run.parked = True
        parked = {
            **self._state.parked,
            job.id: ParkedEntry(job=asdict(job), answered=True, parked_for_restart=True),
        }
        self._save(job=None, parked=parked)
        self._busy.finished(job.id)

    async def _fail_or_stop(self, run: JobRun, kind: str, text: str) -> None:
        await self._upload_steps(run.job.id, run.root)
        await self._abandon(run, text)
        payload = {protocol.PAYLOAD_TEXT: text} if kind == protocol.MSG_FAILED else {}
        payload.update(self._spend_of(run.job).take_report())
        await self.send(run.job.id, kind, payload)

    async def _abandon(self, run: JobRun, reason: str) -> None:
        repo = run.repo
        if repo is None:
            return
        try:
            await self._retry(lambda: repo.abandon(reason), ABANDON_ATTEMPTS)
        except (GitError, HubRequestError, OSError) as exc:
            log.warning("wip задания %s не закрыта: %s", run.job.id, self.scrub(str(exc)))

    async def _retry(self, operation: Callable[[], Awaitable[T]], attempts: int | None) -> T:
        tried = 0
        while True:
            tried += 1
            try:
                return await operation()
            except (GitError, HubRequestError, OSError) as exc:
                if attempts is not None and tried >= attempts:
                    raise
                log.warning(
                    "Повтор через %g с: %s", self._settings.retry_interval_s, self.scrub(str(exc))
                )
            await asyncio.sleep(self._settings.retry_interval_s)

    async def _suspend(self, run: JobRun) -> None:
        if run.repo is not None:
            with contextlib.suppress(Exception):
                await run.repo.flush()

    async def _release(self, run: JobRun) -> None:
        if run.repo is not None:
            await asyncio.shield(run.repo.aclose())
        if run.sandbox is not None and not run.parked:
            await asyncio.shield(run.sandbox.aclose())

    async def run(self, heartbeat: bool = True) -> None:
        await self.drain()
        await self.run_loops(extra=[(self.drain, "Исходящие сообщения")], heartbeat=heartbeat)
