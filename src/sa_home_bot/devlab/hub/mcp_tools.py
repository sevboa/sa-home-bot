from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from sa_home_bot.devlab import protocol
from sa_home_bot.devlab.hub import joblogs, repos
from sa_home_bot.devlab.hub.errors import HubError
from sa_home_bot.devlab.hub.queue import wire_job
from sa_home_bot.devlab.hub.store import HubStore
from sa_home_bot.devlab.hub.task_parts import (
    CHECK_EXIT_HINT,
    CHECK_PROFILES,
    DESCRIPTIONS,
    FORBIDDEN_NOTE,
    LEGACY_TASK_HINT,
    LONG_TASK_COUNTED,
    TITLE_DESCRIPTION,
    check_files_of,
    compose_task,
    part_reasons,
    title_of,
    title_reasons,
)

RESOURCES_DIR = Path(__file__).parent / "resources"
MARKDOWN_MIME = "text/markdown"
JSON_TYPES: dict[str, type] = {"string": str, "integer": int, "array": list, "object": dict}
ARRAY_OF_STRINGS = {"type": "string"}


@dataclass(frozen=True)
class Context:
    store: HubStore
    client: str
    session: str = ""


@dataclass(frozen=True)
class Param:
    name: str
    type: str
    description: str
    required: bool = False
    items: dict[str, Any] | None = None


Handler = Callable[..., Awaitable[Any]]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    params: tuple[Param, ...]
    handler: Handler
    retired: dict[str, str] = field(default_factory=dict)

    def schema(self) -> dict[str, Any]:
        properties: dict[str, Any] = {}
        for param in self.params:
            spec: dict[str, Any] = {"type": param.type, "description": param.description}
            if param.type == "array":
                spec["items"] = param.items or ARRAY_OF_STRINGS
            properties[param.name] = spec
        return {
            "type": "object",
            "properties": properties,
            "required": [p.name for p in self.params if p.required],
        }

    def check(self, arguments: dict[str, Any]) -> dict[str, Any]:
        known = {param.name: param for param in self.params}
        for name in arguments:
            if name in self.retired:
                raise HubError(f"{self.name}: {self.retired[name]}")
            if name not in known:
                raise HubError(f"{self.name}: неизвестный параметр {name!r}")
        for param in self.params:
            if param.required and param.name not in arguments:
                raise HubError(f"{self.name}: нужен параметр {param.name}")
        for name, value in arguments.items():
            param = known[name]
            expected = JSON_TYPES[param.type]
            bad = isinstance(value, bool) or not isinstance(value, expected)
            if param.type == "array":
                item_type = JSON_TYPES[(param.items or ARRAY_OF_STRINGS)["type"]]
                bad = not isinstance(value, list) or not all(
                    isinstance(v, item_type) for v in value
                )
            if bad:
                raise HubError(f"{self.name}: параметр {name} — {param.type}")
        return arguments


def job_view(job: Any, with_task: bool = True) -> dict[str, Any]:
    data = wire_job(job)
    data[protocol.FIELD_ACTIVE_S] = job.active_s()
    data[protocol.FIELD_TITLE] = title_of(job.task)
    if not with_task:
        del data["task"]
    return data


def live_fields(job: Any, live: dict[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {
        protocol.PAYLOAD_TOKENS: max(job.tokens, live.get(protocol.PAYLOAD_TOKENS, 0))
    }
    for key in protocol.LIVE_VIEW_FIELDS:
        if key in live:
            fields[key] = live[key]
    if job.status == protocol.STATUS_RUNNING and live.get(protocol.FIELD_PHASE):
        fields[protocol.FIELD_PHASE] = live[protocol.FIELD_PHASE]
    if not live.get(protocol.FIELD_USAGE_KNOWN, True) and not fields[protocol.PAYLOAD_TOKENS]:
        fields[protocol.FIELD_USAGE_KNOWN] = False
    return fields


async def model_warnings(ctx: Context, model: str) -> list[str]:
    names = {entry[protocol.MODEL_NAME] for entry in await ctx.store.models()}
    if model.strip() in names:
        return []
    return [
        f"Модели {model.strip()!r} сейчас нет в каталоге devlab_models:"
        " задание будет ждать в очереди,"
        " пока шлюз с этой моделью не станет онлайн."
    ]


def check_task_length(task: str) -> None:
    if len(task) > protocol.TASK_LONG_CHARS:
        raise HubError(
            f"Задача не поставлена: собранный текст {len(task)} знаков, предел"
            f" {protocol.TASK_LONG_CHARS}; {LONG_TASK_COUNTED}."
        )


async def models(ctx: Context) -> Any:
    return await ctx.store.models()


async def project_add(ctx: Context, name: str) -> Any:
    await ctx.store.add_project(name)
    name = name.strip()
    return {"name": name, "git_path": f"{protocol.HTTP_GIT_PREFIX}{name}{protocol.GIT_REPO_SUFFIX}"}


async def projects(ctx: Context) -> Any:
    return await ctx.store.queue.projects()


async def submit(
    ctx: Context,
    project: str,
    model: str,
    goal: str,
    bounds: str,
    example: str = "",
    sources: str = "",
    base_branch: str = "",
    priority: int = 0,
    profile: str = protocol.DEFAULT_PROFILE,
    purpose: str = protocol.PURPOSE_DEV,
    depends_on: list[str] | None = None,
    fallback: str = "",
    title: str = "",
) -> Any:
    parts = {
        protocol.TASK_GOAL: goal,
        protocol.TASK_EXAMPLE: example,
        protocol.TASK_SOURCES: sources,
        protocol.TASK_BOUNDS: bounds,
    }
    reasons = [*title_reasons(title), *part_reasons(parts)]
    if reasons:
        raise HubError(f"{protocol.TOOL_SUBMIT}: " + "; ".join(reasons))
    task = compose_task(parts, title)
    if purpose != protocol.PURPOSE_BENCH:
        check_task_length(task)
    if not base_branch and len(depends_on or []) != 1:
        raise HubError("base_branch: обязателен, если зависимостей не ровно одна")
    if (
        base_branch
        and await ctx.store.queue.has_project(project)
        and not await repos.branch_exists(ctx.store.git_root, project, base_branch)
    ):
        raise HubError(
            f"в хабе нет ветки {base_branch!r}: запушь её, "
            f"git push {protocol.HTTP_GIT_PREFIX}{project}{protocol.GIT_REPO_SUFFIX} "
            f"HEAD:{base_branch}"
        )
    deps = depends_on or []
    files = check_files_of(bounds) if profile in CHECK_PROFILES else []
    for file in files:
        base = base_branch or protocol.AGENT_BRANCH_PREFIX + deps[0]
        name = PurePosixPath(file).name
        listing = []
        if await repos.branch_exists(ctx.store.git_root, project, base):
            listing = await repos.tests_listing(ctx.store.git_root, project, base)
        ready = file in listing or name in {PurePosixPath(p).name for p in listing}
        if not ready:
            for dep in deps:
                job = await ctx.store.queue.get_job(dep)
                if job.params.get(protocol.PARAM_PROFILE, protocol.DEFAULT_PROFILE) != (
                    protocol.PROFILE_TESTER
                ):
                    continue
                if file in job.task or name in job.task:
                    ready = True
                    break
        if not ready:
            raise HubError(
                f"Проверка: {file}: файла нет в базе ветки {base!r} и в задачах тестера из "
                f"depends_on; выход: {CHECK_EXIT_HINT}"
            )
    job = await ctx.store.queue.submit(
        ctx.client,
        project,
        model,
        task,
        priority=priority,
        base_branch=base_branch or None,
        profile=profile,
        purpose=purpose,
        depends_on=depends_on or (),
        fallback=fallback,
        session=ctx.session,
    )
    return {
        "job": job_view(job, with_task=False),
        "warnings": [*await model_warnings(ctx, model)],
    }


async def epic_submit(
    ctx: Context,
    project: str,
    base_branch: str,
    tasks: list[dict[str, Any]],
    notes: str = "",
    replaces: str = "",
    priority: int = 0,
) -> Any:
    carried = ""
    carried_red: list[str] | None = None
    if replaces:
        carried = (await ctx.store.epics.view(ctx.client, replaces))[protocol.FIELD_NOTES]
        carried_red = await ctx.store.epics.collect_carried_red(replaces)
    view = await ctx.store.epics.submit(
        ctx.client,
        project,
        base_branch,
        tasks,
        notes=notes or carried,
        priority=priority,
        carried_red=carried_red,
        session=ctx.session,
    )
    if replaces:
        await ctx.store.epics.delete(replaces)
    models = sorted({t["model"] for t in tasks if isinstance(t.get("model"), str)})
    warnings = [w for name in models for w in await model_warnings(ctx, name)]
    return {"epic": view, "warnings": warnings}


async def epic(ctx: Context, id: str) -> Any:
    return await ctx.store.epics.view(ctx.client, id)


async def epic_resume(ctx: Context, id: str) -> Any:
    await ctx.store.epics.view(ctx.client, id)
    return await ctx.store.epics.resume(id)


async def epic_stop(ctx: Context, id: str) -> Any:
    await ctx.store.epics.view(ctx.client, id)
    return await ctx.store.epics.stop(id)


async def epic_delete(ctx: Context, id: str) -> Any:
    await ctx.store.epics.view(ctx.client, id)
    return await ctx.store.epics.delete(id)


async def test_outcome(ctx: Context, job: Any) -> Any:
    if job.status == protocol.STATUS_DONE:
        message = await ctx.store.queue.last_message(job.id, protocol.MSG_TEST_DONE)
    elif job.status in protocol.TERMINAL_STATUSES:
        message = await ctx.store.queue.last_message(job.id, job.status)
    else:
        message = None
    return message.payload if message else None


async def test(
    ctx: Context,
    project: str,
    ref: str = "",
    cmd: str = "",
    args: list[str] | None = None,
    wait: int = 0,
    depends_on: list[str] | None = None,
    fix_model: str = "",
) -> Any:
    if not 0 <= wait <= protocol.TEST_WAIT_MAX_S:
        raise HubError(f"wait: от 0 до {protocol.TEST_WAIT_MAX_S} секунд")
    if not depends_on and await ctx.store.queue.has_project(project) and not await repos.ref_exists(
        ctx.store.git_root, project, ref
    ):
        raise HubError(
            f"в хабе нет ref {ref!r}: запушь снимок, "
            f"git push {protocol.HTTP_GIT_PREFIX}{project}{protocol.GIT_REPO_SUFFIX} "
            f"HEAD:{protocol.TEST_BRANCH_PREFIX}{ctx.client}/<n>"
        )
    job = await ctx.store.queue.submit_test(
        ctx.client, project, ref, cmd, args, depends_on=depends_on or (), fix_model=fix_model
    )
    if wait:
        job = await ctx.store.queue.wait_terminal(job.id, wait)
    return {"job": job_view(job, with_task=False), "result": await test_outcome(ctx, job)}


async def test_log(ctx: Context, id: str, file: str = protocol.LOG_FILE_OUTPUT) -> Any:
    job = await ctx.store.queue.get_job(id, ctx.client)
    allowed = (
        protocol.AGENT_LOG_FILES if job.kind == protocol.JOB_KIND_AGENT else protocol.TEST_LOG_FILES
    )
    if file not in allowed:
        raise HubError(f"у задания {id} ({job.kind}) файлы лога: {', '.join(allowed)}")
    tail = joblogs.read_tail(ctx.store.logs_root, id, file, protocol.LOG_TAIL_MAX_BYTES)
    if tail is None:
        raise HubError(f"у задания {id} (статус {job.status}) нет файла {file}")
    text, size = tail
    view = {
        "id": id,
        "file": file,
        "bytes": size,
        "truncated": size > protocol.LOG_TAIL_MAX_BYTES,
        "text": text,
    }
    if job.kind == protocol.JOB_KIND_TEST:
        view[protocol.FIELD_REF] = job.params[protocol.FIELD_REF]
    return view


async def list_jobs(ctx: Context, statuses: list[str] | None = None) -> Any:
    if statuses is not None:
        unknown = [s for s in statuses if s not in protocol.STATUSES]
        if unknown:
            raise HubError(f"неизвестные статусы {unknown}, есть: {', '.join(protocol.STATUSES)}")
    jobs = await ctx.store.queue.list_jobs(ctx.client, statuses)
    return [job_view(job, with_task=False) for job in jobs]


async def status(ctx: Context, id: str) -> Any:
    job = await ctx.store.queue.get_job(id, ctx.client)
    view = job_view(job)
    lives = await ctx.store.queue.live_views([job.id])
    view.update(live_fields(job, lives.get(job.id, {})))
    if job.kind == protocol.JOB_KIND_TEST:
        view["result"] = await test_outcome(ctx, job)
    return view


async def inbox(ctx: Context, since: int = 0, limit: int = 100) -> Any:
    if since < 0 or limit < 1:
        raise HubError("inbox: since не меньше 0, limit не меньше 1")
    messages = await ctx.store.queue.inbox(ctx.client, since, limit)
    return {
        protocol.FIELD_MESSAGES: [asdict(m) for m in messages],
        protocol.FIELD_CURSOR: messages[-1].seq if messages else since,
    }


async def ack(ctx: Context, upto: int) -> Any:
    return {"acked": await ctx.store.queue.ack(ctx.client, upto)}


async def send(ctx: Context, kind: str, job_id: str, payload: dict[str, Any]) -> Any:
    message = await ctx.store.queue.post_from_client(ctx.client, job_id, kind, payload)
    job = await ctx.store.queue.get_job(job_id, ctx.client)
    return {protocol.FIELD_SEQ: message.seq, "status": job.status}


async def answer(ctx: Context, id: str, text: str) -> Any:
    if not text.strip():
        raise HubError("ответ не должен быть пустым")
    return await send(ctx, protocol.MSG_ANSWER, id, {protocol.PAYLOAD_TEXT: text})


async def resume(
    ctx: Context,
    id: str,
    text: str = "",
    model: str | None = None,
    unlock: list[str] | None = None,
) -> Any:
    payload: dict[str, Any] = {}
    if unlock:
        payload[protocol.PAYLOAD_UNLOCK] = unlock
    if text.strip():
        payload[protocol.PAYLOAD_TEXT] = text
    if model is not None:
        payload[protocol.PAYLOAD_MODEL] = model
    result = await send(ctx, protocol.MSG_RESUME, id, payload)
    result["warnings"] = await model_warnings(ctx, model) if model else []
    return result


async def stop(ctx: Context, id: str) -> Any:
    return await send(ctx, protocol.MSG_STOP, id, {})


async def release(ctx: Context, id: str) -> Any:
    return await send(ctx, protocol.MSG_RELEASE, id, {})


async def review(
    ctx: Context,
    id: str,
    verdict: str,
    issues: list[dict[str, str]] | None = None,
    fix_commit: str = "",
    tests: str = "",
) -> Any:
    return await ctx.store.queue.add_review(
        ctx.client, id, verdict, issues or [], fix_commit, tests
    )


async def reviews(ctx: Context, model: str = "", since: str = "") -> Any:
    return {"reviews": await ctx.store.queue.reviews(model, since)}


ID = Param("id", "string", "Номер задания из devlab_submit.", required=True)
TASK_PART_PARAMS = tuple(
    Param(name, "string", DESCRIPTIONS[name], required=name in protocol.TASK_REQUIRED_PARTS)
    for name in protocol.TASK_PARTS
)
EPIC_TASK_ITEM: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "description": TITLE_DESCRIPTION},
        **{
            name: {"type": "string", "description": DESCRIPTIONS[name]}
            for name in protocol.TASK_PARTS
        },
        "model": {"type": "string", "description": "Имя модели из devlab_models."},
        "profile": {"type": "string", "description": "Профиль роли агента."},
        "paths": {"type": "array", "items": {"type": "string"}},
        "depends_on": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["title", *protocol.TASK_REQUIRED_PARTS, "model", "paths"],
}

TOOLS: tuple[Tool, ...] = (
    Tool(
        protocol.TOOL_MODELS,
        "Каталог живых моделей: имя, шлюз, цена, окно, остаток лимита. Показывает только модели"
        " шлюзов, приславших heartbeat за последние 2 минуты.",
        (),
        models,
    ),
    Tool(
        protocol.TOOL_PROJECT_ADD,
        "Зарегистрировать проект и создать для него пустой git-репозиторий на хабе. Путь для"
        " git-обмена вернётся в git_path.",
        (
            Param(
                "name",
                "string",
                "Имя проекта: a-z, 0-9, дефис, подчёркивание, до 64 символов.",
                required=True,
            ),
        ),
        project_add,
    ),
    Tool(protocol.TOOL_PROJECTS, "Список зарегистрированных проектов.", (), projects),
    Tool(
        protocol.TOOL_SUBMIT,
        "Поставить задание агенту в очередь. Базу нужно заранее запушить в ветку base/<имя>."
        " Если модели нет в каталоге, задание всё равно встанет в очередь и будет ждать её;"
        " ответ предупредит об этом в warnings."
        " Задача ставится четырьмя полями, хаб собирает из них task.md с разделами «## Цель»,"
        " «## Образец», «## Источники», «## Границы»; требования к полям — в их описаниях."
        f" {FORBIDDEN_NOTE}"
        f" Собранный текст длиннее {protocol.TASK_LONG_CHARS} знаков отклоняется.",
        (
            Param("project", "string", "Имя зарегистрированного проекта.", required=True),
            Param("model", "string", "Имя модели из devlab_models.", required=True),
            Param(protocol.FIELD_TITLE, "string", TITLE_DESCRIPTION),
            *TASK_PART_PARAMS,
            Param(
                "base_branch",
                "string",
                "Ветка базы в репозитории проекта, уже запушенная: base/<имя>. "
                "Можно не указывать при ровно одной зависимости: база — её ветка agent/<id>.",
            ),
            Param("priority", "integer", "Приоритет, больше — раньше. По умолчанию 0."),
            Param(
                "profile",
                "string",
                "Профиль роли агента: executor (по умолчанию), executor-xs, tester, docs, devops.",
            ),
            Param(
                "purpose",
                "string",
                "Назначение: fix (срочная правка, раньше dev), dev (разработка, по умолчанию) "
                "или bench (замер на стенде, уступает dev).",
            ),
            Param(
                "depends_on",
                "array",
                "Список id заданий, которые должны завершиться (done) до начала этого.",
            ),
            Param(
                "fallback",
                "string",
                "Запасная удалённая модель: берётся, если основная занята или недоступна.",
            ),
        ),
        submit,
        retired={protocol.FIELD_TASK: LEGACY_TASK_HINT},
    ),
    Tool(
        protocol.TOOL_EPIC_SUBMIT,
        "Поставить эпик: план из задач, которые идут строго по очереди в ветке epic/<id>"
        " от base_branch. Каждое done вливается в ветку эпика, следующее берёт её новую голову."
        " План сначала проверяется кодом (длина задач, граф depends_on, paths, уникальные"
        " тест-файлы); отказ перечисляет причины. Провал задачи останавливает эпик: он ждёт"
        " владельца, вопрос приходит в ящик (epic_waiting).",
        (
            Param("project", "string", "Имя зарегистрированного проекта.", required=True),
            Param(
                "base_branch",
                "string",
                "Уже запушенная базовая ветка: base/<имя>.",
                required=True,
            ),
            Param(
                "tasks",
                "array",
                "Задачи по порядку: объекты {title, goal, example, sources, bounds, model,"
                " profile, paths, depends_on}; goal, example, sources, bounds — как в"
                " devlab_submit, хаб собирает из них task.md; paths — непустой список путей,"
                " depends_on — индексы прежних задач с нуля."
                f" {FORBIDDEN_NOTE}",
                required=True,
                items=EPIC_TASK_ITEM,
            ),
            Param(
                "replaces",
                "string",
                "Номер своего прежнего эпика: после постановки нового он удаляется"
                " (как devlab_epic_delete).",
            ),
            Param(
                "notes",
                "string",
                "Записка архитектора эпику: видна в devlab_epic, пока эпик идёт, стирается на"
                " done/stopped; без неё переносится от заменяемого эпика.",
            ),
            Param("priority", "integer", "Приоритет, больше — раньше. По умолчанию 0."),
        ),
        epic_submit,
    ),
    Tool(
        protocol.TOOL_EPIC,
        "Состояние своего эпика: статус, вопрос владельцу, текущая задача и отметки по каждой"
        " (задание, итог, коммит, время).",
        (Param("id", "string", "Номер эпика.", required=True),),
        epic,
    ),
    Tool(
        protocol.TOOL_EPIC_RESUME,
        "Продолжить свой эпик: вернуть в очередь текущую задачу (провалилась или остановлена)"
        " и снять ожидание владельца; остановленный эпик снова идёт.",
        (Param("id", "string", "Номер эпика.", required=True),),
        epic_resume,
    ),
    Tool(
        protocol.TOOL_EPIC_STOP,
        "Остановить свой эпик: текущее задание останавливается, следующие задачи не стартуют.",
        (Param("id", "string", "Номер эпика.", required=True),),
        epic_stop,
    ),
    Tool(
        protocol.TOOL_EPIC_DELETE,
        "Удалить свой эпик: текущее задание останавливается, эпик и ветка epic/<id> удаляются"
        " из хаба; задания и их ветки agent/* остаются.",
        (Param("id", "string", "Номер эпика.", required=True),),
        epic_delete,
    ),
    Tool(
        protocol.TOOL_TEST,
        "Прогнать тесты проекта на исполнителе. Снимок рабочей копии заранее пушится в ветку"
        " test/<ваше имя>/<n>, её (или ветку, или sha) передайте в ref. Задания test идут раньше"
        " заданий агентов. Если wait > 0, ждём результат до этого срока, иначе (или если не"
        " дождались) вернётся задание, а результат test_done придёт в devlab_inbox.",
        (
            Param("project", "string", "Имя зарегистрированного проекта.", required=True),
            Param("ref", "string", "Ветка или коммит в репозитории проекта."),
            Param("cmd", "string", "Команда; пусто: из .devlab.toml проекта."),
            Param("args", "array", "Аргументы команды: пути, -k, -x."),
            Param(
                "wait",
                "integer",
                f"Сколько секунд ждать результата, до {protocol.TEST_WAIT_MAX_S}. По умолчанию 0.",
            ),
            Param(
                "depends_on",
                "array",
                "Список id заданий, которые должны завершиться (done) до прогона. "
                "С одной зависимостью и пустым ref гоняется её ветка agent/<id>.",
            ),
            Param(
                "fix_model",
                "string",
                "Модель для автоматического fix при красном прогоне.",
            ),
        ),
        test,
    ),
    Tool(
        protocol.TOOL_TEST_LOG,
        "Хвост полного лога (или junit.xml) своего задания test: последние 64 КиБ, размер файла"
        " и ref задания. Для задания agent: file=steps.jsonl, журнал шагов агента (по строке на"
        " шаг: вызовы инструментов, итоги, токены, стоп-краны).",
        (
            ID,
            Param(
                "file",
                "string",
                "output.log (по умолчанию) или junit.xml; для agent — steps.jsonl.",
            ),
        ),
        test_log,
    ),
    Tool(
        protocol.TOOL_LIST,
        "Ваши задания (без текста task.md): id, проект, модель, статус, расход.",
        (
            Param(
                "statuses",
                "array",
                "Только эти статусы: queued, running, waiting_owner, done, failed, stopped.",
            ),
        ),
        list_jobs,
    ),
    Tool(
        protocol.TOOL_STATUS,
        "Подробности вашего задания, включая task.md. У test-задания поле result: итог теста"
        " (как у devlab_test), null пока задание не завершено.",
        (ID,),
        status,
    ),
    Tool(
        protocol.TOOL_INBOX,
        "Новые сообщения агентов по вашим заданиям с номером больше since. Курсор в ответе"
        " передайте в следующий вызов и в devlab_ack.",
        (
            Param(
                "since", "integer", "Курсор: номер последнего виденного сообщения, по умолчанию 0."
            ),
            Param("limit", "integer", "Сколько сообщений вернуть, по умолчанию 100."),
        ),
        inbox,
    ),
    Tool(
        protocol.TOOL_ACK,
        "Отметить сообщения с номерами до upto прочитанными. Непрочитанные хаб хранит без срока.",
        (Param("upto", "integer", "Номер последнего прочитанного сообщения.", required=True),),
        ack,
    ),
    Tool(
        protocol.TOOL_ANSWER,
        "Ответить на вопрос агента. Задание должно быть в статусе waiting_owner; оно вернётся в"
        " running.",
        (ID, Param("text", "string", "Текст ответа.", required=True)),
        answer,
    ),
    Tool(
        protocol.TOOL_RESUME,
        "Вернуть завершённое, упавшее, остановленное или ждущее задание в очередь, например с"
        " замечаниями после ревью. Можно сменить модель: новый агент начнёт с wip/<id>, task.md и"
        " журнала шагов, диалог старой модели не переносится.",
        (
            ID,
            Param("text", "string", "Замечания или указания для агента."),
            Param("model", "string", "Другая модель из devlab_models, если нужно сменить."),
            Param(
                "unlock",
                "array",
                "Пути тест-файлов тестера, которые следующий круг этого задания может править.",
                items={"type": "string"},
            ),
        ),
        resume,
    ),
    Tool(
        protocol.TOOL_STOP,
        "Остановить задание в статусе queued, running или waiting_owner.",
        (ID,),
        stop,
    ),
    Tool(
        protocol.TOOL_RELEASE,
        "Сказать исполнителю не держать машину бодрой в ожидании вашего ответа. Только для"
        " задания в статусе waiting_owner; статус не меняется.",
        (ID,),
        release,
    ),
    Tool(
        protocol.TOOL_REVIEW,
        "Записать оценку принятого задания. Вердикт и метки проблем только из списков протокола.",
        (
            ID,
            Param(
                "verdict",
                "string",
                "Вердикт: " + ", ".join(protocol.REVIEW_VERDICTS),
                required=True,
            ),
            Param(
                "issues",
                "array",
                "Список объектов {tag, note}; tag из: " + ", ".join(protocol.REVIEW_ISSUE_TAGS),
                items={
                    "type": "object",
                    "properties": {
                        protocol.FIELD_TAG: {"type": "string", "description": "Метка проблемы"},
                        protocol.FIELD_NOTE: {"type": "string", "description": "Пояснение"},
                    },
                    "required": [protocol.FIELD_TAG, protocol.FIELD_NOTE],
                },
            ),
            Param(
                "fix_commit",
                "string",
                "Хеш коммита с правками, если verdict=accepted_with_fixes.",
            ),
            Param(
                "tests", "string", "Идентификатор прогона тестов (job id test-задания)."
            ),
        ),
        review,
    ),
    Tool(
        protocol.TOOL_REVIEWS,
        "Журнал оценок: свои или по модели/дате. since — дата ISO, «с какого дня».",
        (
            Param("model", "string", "Фильтр по имени модели."),
            Param("since", "string", "Начальная дата ISO (с какого дня), включительно."),
        ),
        reviews,
    ),
)

TOOLS_BY_NAME = {tool.name: tool for tool in TOOLS}


@dataclass(frozen=True)
class ResourceSpec:
    uri: str
    name: str
    description: str
    filename: str


RESOURCES: tuple[ResourceSpec, ...] = (
    ResourceSpec(
        protocol.RESOURCE_TASK_TEMPLATE,
        "Шаблон task.md",
        "Разделы task.md, которые хаб собирает из полей задачи: цель, образец, источники, границы.",
        "task-template.md",
    ),
    ResourceSpec(
        protocol.RESOURCE_USAGE,
        "Как пользоваться мастерской",
        "Цикл: проект, push базы, задание, ящик, ревью, приём.",
        "usage.md",
    ),
)

RESOURCES_BY_URI = {resource.uri: resource for resource in RESOURCES}


def read_resource(spec: ResourceSpec) -> str:
    return (RESOURCES_DIR / spec.filename).read_text(encoding="utf-8")
