from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from sa_home_bot.devlab.agent.context import (
    FOLDED_OUTPUT_PREFIX,
    estimate_tokens,
    fold_old_results,
    pinned_report,
    set_notes_block,
    shrink_arguments,
    task_text,
)
from sa_home_bot.devlab.agent.dialog import Dialog
from sa_home_bot.devlab.agent.guard import FinishGuard, red_tests_block
from sa_home_bot.devlab.agent.markup import task_steps
from sa_home_bot.devlab.agent.model import (
    ChatModel,
    ModelError,
    ModelReply,
    PaidFreeModelError,
    ToolCall,
)
from sa_home_bot.devlab.agent.sandbox import FAILED_LINE
from sa_home_bot.devlab.agent.script import SCRIPT_FAILED_HEAD, TestCounts
from sa_home_bot.devlab.agent.tools import (
    READ_ONLY_TOOLS,
    TOOL_ASK_OWNER,
    TOOL_EXECUTE,
    TOOL_FINISH,
    TOOL_STEP_DONE,
    UNKNOWN_TOOL_EXAMPLE,
    ControlRequest,
    ToolBox,
    ToolError,
)
from sa_home_bot.devlab.agent.trace import TraceSink

log = logging.getLogger(__name__)

NUDGE_TEXT = (
    "Ответ без вызова инструмента не выполняется: работа идёт только вызовами инструментов, "
    f"задание закрывает {TOOL_FINISH}."
)
FINISH_REJECTED_HEAD = "финал отклонён"
FINISH_REJECTED = (
    f"{FINISH_REJECTED_HEAD}: причины ниже, это полный вывод стража; {TOOL_FINISH} "
    "принимается, когда страж не находит причин:"
)
STEP_REJECTED_HEAD = "шаг не принят"
STEP_REJECTED = (
    f"{STEP_REJECTED_HEAD}: причины ниже, это полный вывод стража; {TOOL_STEP_DONE} "
    "принимается, когда страж не находит причин; шаг, который по заданию заканчивается "
    "красным тестом, закрывается вместе с правкой:"
)
CODE_NUDGE_TEXT = (
    "Ответ без вызова инструмента не выполняется: код выполняется только вызовом execute, "
    'задание закрывает finish("итог") внутри него.'
)
TEXT_CALL = re.compile(r"<tool_call>|^\s*[A-Za-z_]\w*\s*\(", re.MULTILINE)
TEXT_CALL_TEXT = (
    "Вызов пришёл текстом в ответе, а должен прийти вызовом инструмента (tool_calls); "
    "текст ответа не выполняется"
)
CODE_FINISH_REJECTED = (
    f"{FINISH_REJECTED_HEAD}: причины ниже, это полный вывод стража; finish() принимается, "
    "когда страж не находит причин:"
)
CODE_STEP_REJECTED = (
    f"{STEP_REJECTED_HEAD}: скрипт остановлен (StepRejected), причины ниже, это полный вывод "
    "стража; step_done() принимается, когда страж не находит причин. step_done() "
    "необязателен: finish() закрывает все шаги сам:"
)
FINISH_NUDGE = (
    "Ты несколько шагов без правок после зелёного прогона. "
    "Если работа закончена — вызови finish, иначе продолжай правки."
)
FINISH_LOOP_LIMIT = 3
FINISH_LOOP_QUESTION = (
    "Финиш отклонён {count} раза подряд по одной и той же причине, правки не помогают:\n{reason}\n"
    "Принять работу как есть, продолжить или остановить?"
)
FINISH_LOOP_REASON_CHARS = 600
FINISH_ACCEPTED = "принято"
FINISH_ACCEPTED_BASE_RED = "принято; красные на базе, не блокируют: {tests}"
BASE_RED_SUMMARY = "\n\nКрасные на базе (не блокировали финиш): {tests}"
STEP_ACCEPTED = "шаг принят"
CODE_COUNTER = "[вызов {number} · контекст {thousands} тыс. токенов]"
SCRIPT_REJECTED = re.compile(
    rf"^(?:{TOOL_FINISH}: |StepRejected: )"
    rf"(?:{STEP_REJECTED_HEAD}|{FINISH_REJECTED_HEAD})",
    re.MULTILINE,
)
TRACE_TEXT_CHARS = 300
STEP_TITLE_NUMBERS = re.compile(r"^\s*(\d+(?:\s*(?:[–-]|,)\s*\d+)*)")
FINISH_STEP_TITLE = "{number}: закрыт на finish: {summary}"
FINISH_STEP_SUMMARY_CHARS = 200
ASK_SKIPPED = "не выполнено: задан вопрос владельцу"
CRANE_QUESTION = (
    "Стоп-кран: {reason}. Продолжить (тогда выдаётся новый отрезок лимитов) или остановить?"
)
PARK_QUESTION = (
    "Парковка исполнителя: агент остановлен между вызовами модели и продолжит сам. Остановить?"
)
PARK_REASON = "парковка исполнителя"
NUMBERS = re.compile(r"\d+")
SPACES = re.compile(r"\s+")
NUMBER_PLACEHOLDER = "#"
REPEAT_TURN = (
    "Вызов не выполнен: он повторяет вызов {number}, файлы с тех пор не менялись — "
    "содержимое выше, ответ тот же.\nПовтор выполняется, когда меняются файлы или вывод "
    "того вызова свёрнут."
)
CODE_REPEAT_TURN = (
    "Вызов не выполнен: он повторяет вызов {number} (повтором считается и тот же код с другими "
    "числами), файлы с тех пор не менялись — содержимое выше, ответ тот же."
    "\nПовтор выполняется, когда меняются файлы или вывод того вызова свёрнут."
)
REFUSAL_REPEAT_TURN = (
    "Вызов повторяет отказ вызова {number}, файлы с тех пор не менялись, ответ тот же:\n{refusal}"
)
REPEAT_REASON = "модель повторяет {call}"
REFUSAL_REPEAT_REASON = "модель повторяет вызов, на который среда отказала"
REPEAT_SKIPPED = "не выполнено: стоп-кран на повторах"
PLAN_FINISHED_ON_REPEAT = (
    "План в plans/ прошёл проверку стража; модель повторяла вызовы вместо finish(), "
    "задание завершено средой."
)
UNKNOWN_TOOL_LIMIT = 3
UNKNOWN_TOOL_REASON = "модель шлёт вызовы неизвестных инструментов"
RECENT_CALLS_WINDOW = 6
REPEAT_TURNS = 2
OVERFLOW_REASON = (
    "{pinned}, схемы инструментов {tools} ток.; бюджет диалога {budget} ток. "
    "при окне {window} ток.: "
    "сократи [agent] rules или task.md"
)


class Crane(StrEnum):
    RED_RUNS = "red_runs"
    STEPS = "steps"
    WALL = "wall"
    COST = "cost"
    TOKENS = "tokens"
    PAID_FREE = "paid_free"
    PARK = "park"
    REPEAT = "repeat"


class AgentStatus(StrEnum):
    FINISHED = "finished"
    ASKED = "asked"
    MODEL_FAILED = "model_failed"
    CONTEXT_OVERFLOW = "context_overflow"
    STUCK = "stuck"


@dataclass(frozen=True)
class AgentLimits:
    max_steps: int = 60
    max_wall_s: float = 8 * 3600.0
    max_red_runs: int = 5
    max_cost_usd: float = 2.0
    max_tokens: int = 0
    max_idle_replies: int = 3
    max_repeats: int = 3
    max_near_repeats: int = 6
    finish_nudge_after: int = 0
    context_tokens: int = 16000
    reply_tokens: int = 2000
    reply_cap_tokens: int = 0
    keep_recent: int = 4
    quick_steps: int = 0
    quick_params: dict[str, Any] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AgentResult:
    status: AgentStatus
    summary: str = ""
    reason: str = ""
    steps: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    dialog: Dialog | None = None
    crane: Crane | None = None


ChangeListener = Callable[[str], Awaitable[None]]
StepListener = Callable[[str], Awaitable[None]]
DeviationListener = Callable[[str, str], Awaitable[None]]
SpendMeter = Callable[[], float]
TokenMeter = Callable[[], int]


@dataclass
class Segment:
    messages: list[dict[str, Any]]
    started: float
    steps: int = 0
    idle: int = 0
    red_runs: int = 0
    best_runs: dict[str, tuple[int, int]] = field(default_factory=dict)
    tokens_in: int = 0
    tokens_out: int = 0
    asked: tuple[str, str | None] | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)
    skipped: int = 0
    recent_calls: list[tuple[str, str]] = field(default_factory=list)
    first_numbers: dict[tuple[str, str], int] = field(default_factory=dict)
    first_calls: dict[tuple[str, str], str] = field(default_factory=dict)
    refusals: dict[tuple[str, str], tuple[int, int]] = field(default_factory=dict)
    refusal: str | None = None
    repeated: int = 0
    near_entry: tuple[str, str] | None = None
    near_count: int = 0
    near_number: int = 0
    near_hit: bool = False
    near_output: str = ""
    turn_number: int = 0
    turn_message: dict[str, Any] | None = None
    repeat_reason: str | None = None
    tree_fingerprint: str | None = None
    context_tokens: int = 0
    unknown_calls: int = 0
    green_run_steps: int = -1
    edits_since_green: int = 0
    nudged: bool = False


def _red_streak(seg: Segment, green: bool, tests: TestCounts | None) -> int:
    if green:
        seg.best_runs.clear()
        return 0
    if tests is None:
        return seg.red_runs + 1
    best = seg.best_runs.get(tests.key)
    if best is None:
        seg.best_runs[tests.key] = (tests.failed, tests.passed)
        return seg.red_runs + 1
    seg.best_runs[tests.key] = (min(best[0], tests.failed), max(best[1], tests.passed))
    if tests.failed < best[0] or tests.passed > best[1]:
        return 0
    return seg.red_runs + 1


def _finish_signature(failures: list[str]) -> str:
    text = "\n".join(failures)
    failed = [line[:120] for line in text.splitlines() if FAILED_LINE.match(line)]
    return "\n".join(failed) if failed else SPACES.sub(" ", NUMBERS.sub("", text))[:300]


def _rejected(name: str, text: str) -> bool:
    if name == TOOL_EXECUTE:
        return SCRIPT_REJECTED.search(text) is not None
    return text.startswith(
        (FINISH_REJECTED, STEP_REJECTED, CODE_FINISH_REJECTED, CODE_STEP_REJECTED)
    )


def _title_numbers(title: str) -> set[int]:
    found = STEP_TITLE_NUMBERS.match(title)
    if not found:
        return set()
    text = found.group(1)
    numbers: set[int] = set()
    for part in text.split(","):
        bounds = [int(n) for n in re.findall(r"\d+", part)]
        if len(bounds) == 2 and bounds[0] <= bounds[1]:
            numbers.update(range(bounds[0], bounds[1] + 1))
        else:
            numbers.update(bounds)
    return numbers


def _script_code(arguments: str) -> str:
    try:
        code = json.loads(arguments).get("code", "")
    except (ValueError, AttributeError):
        return ""
    return code if isinstance(code, str) else ""


def _output_shown(seg: Segment, entry: tuple[str, str]) -> bool:
    call_id = seg.first_calls.get(entry)
    for message in reversed(seg.messages):
        if message.get("role") == "tool" and message.get("tool_call_id") == call_id:
            return not str(message.get("content") or "").startswith(FOLDED_OUTPUT_PREFIX)
    return call_id is None


def _near_key(code: str | None) -> str | None:
    if code is None:
        return None
    return SPACES.sub(" ", NUMBERS.sub(NUMBER_PLACEHOLDER, code)).strip()


def _call_label(name: str, args: dict[str, Any]) -> str:
    target = args.get("path") or args.get("command") or ""
    return f"{name} {target}".strip()


_COUNTER_RE = re.compile(r"\[вызов (\d+) · контекст")


def _live_script_calls(messages: list[dict[str, Any]]) -> set[int]:
    calls: set[int] = set()
    for message in messages:
        if message.get("role") != "tool":
            continue
        content = str(message.get("content") or "")
        if content.startswith(FOLDED_OUTPUT_PREFIX):
            continue
        match = _COUNTER_RE.search(content)
        if match:
            calls.add(int(match.group(1)))
    return calls


class AgentLoop:
    def __init__(
        self,
        model: ChatModel,
        tools: ToolBox,
        guard: FinishGuard,
        limits: AgentLimits | None = None,
        on_change: ChangeListener | None = None,
        on_step: StepListener | None = None,
        on_deviation: DeviationListener | None = None,
        spend: SpendMeter | None = None,
        tokens: TokenMeter | None = None,
        trace: TraceSink | None = None,
        clock: Callable[[], float] = time.monotonic,
        overflow_hint: str = "",
        on_fold: Callable[[], None] | None = None,
        park: Callable[[], bool] | None = None,
    ) -> None:
        self._on_fold = on_fold
        self._park = park
        self._model = model
        self._tools = tools
        self._guard = guard
        self._limits = limits or AgentLimits()
        self._on_change = on_change
        self._on_step = on_step
        self._on_deviation = on_deviation
        self._spend = spend
        self._tokens = tokens
        self._trace = trace
        self._clock = clock
        self._overflow_hint = overflow_hint
        self._script_calls = 0
        self._task_steps: list[int] = []
        self._closed_steps: set[int] = set()
        self._finish_signature = ""
        self._finish_repeats = 0

    def _emit(self, **entry: Any) -> None:
        if self._trace is not None:
            self._trace({"t": int(time.time()), **entry})

    async def _emit_deviation(self, kind: str, text: str) -> None:
        if self._on_deviation is not None:
            await self._on_deviation(kind, text[:200])

    def _emit_step(
        self,
        seg: Segment,
        reply: ModelReply,
        window: int,
        folded: bool,
        model_s: float,
        quick: bool = False,
    ) -> None:
        reasoning = "\n\n".join(str(value) for value in reply.reasoning.values() if value)
        self._emit(
            **({"quick": True} if quick else {}),
            step=seg.steps,
            model_s=model_s,
            tokens_in=reply.tokens_in,
            tokens_out=reply.tokens_out,
            cost_usd=reply.cost_usd,
            window=window,
            folded=folded,
            reasoning=reasoning,
            text=reply.content[:TRACE_TEXT_CHARS] if not reply.tool_calls else "",
            calls=seg.calls,
            skipped=seg.skipped,
        )

    def _result(self, status: AgentStatus, seg: Segment, **fields: Any) -> AgentResult:
        crane = fields.get("crane")
        self._emit(
            event="end",
            status=status.value,
            reason=str(fields.get("reason", ""))[:TRACE_TEXT_CHARS],
            crane=crane.value if crane else None,
            steps=seg.steps,
        )
        return AgentResult(
            status,
            steps=seg.steps,
            tokens_in=seg.tokens_in,
            tokens_out=seg.tokens_out,
            **fields,
        )

    def _crane_result(
        self, seg: Segment, messages: list[dict[str, Any]], crane: Crane, reason: str
    ) -> AgentResult:
        question = CRANE_QUESTION.format(reason=reason)
        return self._result(
            AgentStatus.ASKED,
            seg,
            reason=reason,
            dialog=Dialog(messages=messages, question=question),
            crane=crane,
        )

    def _crane(self, seg: Segment) -> tuple[Crane, str] | None:
        limits = self._limits
        if limits.max_red_runs and seg.red_runs >= limits.max_red_runs:
            return Crane.RED_RUNS, f"{seg.red_runs} красных прогонов тестов подряд без улучшения"
        if seg.steps >= limits.max_steps:
            return Crane.STEPS, f"исчерпан лимит шагов {limits.max_steps}"
        if self._clock() - seg.started >= limits.max_wall_s:
            return Crane.WALL, f"исчерпан бюджет времени {limits.max_wall_s:g} с"
        if self._spend is not None and self._spend() >= limits.max_cost_usd:
            return Crane.COST, f"исчерпан потолок расхода ${limits.max_cost_usd:g}"
        spent_tokens = self._tokens() if self._tokens else seg.tokens_in + seg.tokens_out
        if limits.max_tokens and spent_tokens >= limits.max_tokens:
            return Crane.TOKENS, f"исчерпан потолок токенов {limits.max_tokens}"
        return None

    async def run(self, system: str, task: str, resume: Dialog | None = None) -> AgentResult:
        limits = self._limits
        messages: list[dict[str, Any]] = (
            resume.resumed_messages()
            if resume is not None
            else [{"role": "system", "content": system}, {"role": "user", "content": task}]
        )
        seg = Segment(messages, self._clock())
        opening = task_text(messages)
        await self._tools.open_segment(opening)
        set_notes_block(messages, self._tools.notes_text())
        self._task_steps = [number for number, _ in task_steps(opening)]
        if resume is not None:
            self._tools.sync_reads(_live_script_calls(messages))
        self._emit(event="start", resumed=resume is not None)
        tools_tokens = estimate_tokens(self._tools.definitions)
        budget = limits.context_tokens - limits.reply_tokens - tools_tokens
        while True:
            crane = self._crane(seg)
            if crane is not None:
                return self._crane_result(seg, messages, *crane)
            if self._park is not None and self._park():
                return self._result(
                    AgentStatus.ASKED,
                    seg,
                    reason=PARK_REASON,
                    dialog=Dialog(messages=messages, question=PARK_QUESTION, parked=True),
                    crane=Crane.PARK,
                )
            before = (
                estimate_tokens(messages)
                if self._trace is not None or self._on_fold is not None
                else 0
            )
            window = fold_old_results(
                messages,
                budget,
                limits.keep_recent,
                self._tools.notes_text,
                self._tools.reset_reads,
            )
            if self._on_fold is not None and window < before:
                self._on_fold()
            if window < before:
                self._tools.sync_reads(_live_script_calls(messages))
            if window > budget:
                reason = OVERFLOW_REASON.format(
                    pinned=pinned_report(messages),
                    tools=tools_tokens,
                    budget=budget,
                    window=limits.context_tokens,
                ) + self._overflow_hint
                await self._emit_deviation("context_overflow", reason)
                return self._result(
                    AgentStatus.CONTEXT_OVERFLOW,
                    seg,
                    reason=reason,
                )
            if (
                limits.finish_nudge_after
                and seg.green_run_steps >= limits.finish_nudge_after
                and seg.edits_since_green == 0
                and not seg.nudged
            ):
                seg.nudged = True
                messages.append({"role": "user", "content": FINISH_NUDGE})
            seg.steps += 1
            if seg.green_run_steps >= 0:
                seg.green_run_steps += 1
            else:
                seg.green_run_steps = -1
            seg.calls = []
            seg.skipped = 0
            seg.repeat_reason = None
            seg.near_hit = False
            seg.repeated = 0
            asked_at = self._clock()
            quick = bool(limits.quick_params) and seg.steps <= limits.quick_steps
            extra = {**limits.params, **(limits.quick_params if quick else {})}
            if limits.reply_cap_tokens:
                extra = {**extra, "max_tokens": limits.reply_cap_tokens}
            try:
                reply = await (
                    self._model.complete(messages, self._tools.definitions, extra=extra)
                    if extra
                    else self._model.complete(messages, self._tools.definitions)
                )
            except PaidFreeModelError as exc:
                return self._crane_result(seg, messages, Crane.PAID_FREE, str(exc))
            except ModelError as exc:
                await self._emit_deviation("model_failed", str(exc))
                return self._result(AgentStatus.MODEL_FAILED, seg, reason=str(exc))
            model_s = round(self._clock() - asked_at, 2)
            seg.tokens_in += reply.tokens_in
            seg.context_tokens = reply.tokens_in
            seg.tokens_out += reply.tokens_out
            messages.append(reply.as_message())
            if not reply.tool_calls:
                self._emit_step(seg, reply, window, window < before, model_s, quick)
                seg.idle += 1
                if seg.idle > limits.max_idle_replies:
                    reason = f"модель {seg.idle} раз ответила без инструментов"
                    await self._emit_deviation("stuck", reason)
                    return self._result(
                        AgentStatus.STUCK,
                        seg,
                        reason=reason,
                    )
                messages.append({"role": "user", "content": self._nudge(reply.content)})
                continue
            seg.idle = 0
            reply_index = len(messages) - 1
            finished = await self._handle_calls(reply.tool_calls, seg)
            self._emit_step(seg, reply, window, window < before, model_s, quick)
            if (
                finished is None
                and seg.repeat_reason is None
                and seg.asked is None
                and seg.repeated == len(reply.tool_calls)
            ):
                self._collapse_repeat(messages, reply_index, seg)
                continue
            if finished is not None:
                return self._result(AgentStatus.FINISHED, seg, summary=finished)
            if seg.repeat_reason is not None:
                if self._guard.plan_check and not await self._guard.verify():
                    return self._result(
                        AgentStatus.FINISHED, seg, summary=PLAN_FINISHED_ON_REPEAT
                    )
                if seg.near_hit:
                    template = CODE_REPEAT_TURN if self._tools.code_mode else REPEAT_TURN
                    messages.append(
                        {"role": "user", "content": template.format(number=seg.near_number)}
                    )
                return self._crane_result(seg, messages, Crane.REPEAT, seg.repeat_reason)
            if seg.asked is not None:
                question, call_id = seg.asked
                return self._result(
                    AgentStatus.ASKED,
                    seg,
                    reason=question,
                    dialog=Dialog(messages=messages, question=question, call_id=call_id),
                )

    def _nudge(self, content: str | None) -> str:
        if TEXT_CALL.search(content or ""):
            return TEXT_CALL_TEXT + (UNKNOWN_TOOL_EXAMPLE if self._tools.code_mode else "")
        return CODE_NUDGE_TEXT if self._tools.code_mode else NUDGE_TEXT

    def _collapse_repeat(self, messages: list[dict[str, Any]], index: int, seg: Segment) -> None:
        del messages[index:]
        if seg.turn_message is not None and messages and messages[-1] is seg.turn_message:
            messages.pop()
        template = CODE_REPEAT_TURN if self._tools.code_mode else REPEAT_TURN
        seg.turn_message = {"role": "user", "content": template.format(number=seg.turn_number)}
        messages.append(seg.turn_message)

    async def _handle_calls(self, calls: tuple[ToolCall, ...], seg: Segment) -> str | None:
        for index, call in enumerate(calls):
            text, summary = await self._execute(call, seg)
            self._note_call(call, text, seg)
            if seg.repeat_reason is not None:
                seg.skipped = len(calls) - index - 1
                seg.messages.append({"role": "tool", "tool_call_id": call.id, "content": text})
                for skipped in calls[index + 1 :]:
                    seg.messages.append(
                        {"role": "tool", "tool_call_id": skipped.id, "content": REPEAT_SKIPPED}
                    )
                return None
            if seg.asked is not None:
                seg.asked = (seg.asked[0], call.id)
                seg.skipped = len(calls) - index - 1
                for skipped in calls[index + 1 :]:
                    seg.messages.append(
                        {"role": "tool", "tool_call_id": skipped.id, "content": ASK_SKIPPED}
                    )
                return None
            seg.messages.append({"role": "tool", "tool_call_id": call.id, "content": text})
            if summary is not None:
                return summary
        return None

    def _note_call(self, call: ToolCall, text: str, seg: Segment) -> None:
        if self._trace is None:
            return
        try:
            args = json.loads(shrink_arguments(call.arguments))
        except ValueError:
            args = {}
        entry = {
            "name": call.name,
            "args": args,
            "result": text[:TRACE_TEXT_CHARS],
            "result_chars": len(text),
            "rejected": _rejected(call.name, text),
        }
        if call.name == TOOL_EXECUTE:
            code = _script_code(call.arguments)
            entry["code"] = code
            entry["code_chars"] = len(code)
            entry["script_failed"] = text.startswith(SCRIPT_FAILED_HEAD)
        seg.calls.append(entry)

    async def _execute(self, call: ToolCall, seg: Segment) -> tuple[str, str | None]:
        try:
            args = json.loads(call.arguments)
        except ValueError:
            return "ошибка: аргументы не являются JSON", None
        if not isinstance(args, dict):
            return "ошибка: аргументы должны быть JSON-объектом", None
        if call.name == TOOL_FINISH:
            return await self._finish(args, seg)
        if call.name == TOOL_STEP_DONE:
            return await self._step_done(args, seg), None
        if call.name == TOOL_ASK_OWNER:
            return self._ask(args, seg), None
        if not self._tools.knows(call.name):
            return self._unknown_tool(call.name, seg), None
        seg.unknown_calls = 0
        repeats, entry = await self._count_repeats(call, args, seg)
        if self._count_near(call, args, seg):
            seg.near_hit = True
            seg.repeat_reason = REPEAT_REASON.format(call=_call_label(call.name, args))
            return REPEAT_SKIPPED, None
        if repeats and entry in seg.first_numbers and _output_shown(seg, entry):
            if repeats + 1 >= self._limits.max_repeats + REPEAT_TURNS:
                seg.repeat_reason = REPEAT_REASON.format(call=_call_label(call.name, args))
                return REPEAT_SKIPPED, None
            seg.repeated += 1
            seg.turn_number = seg.first_numbers[entry]
            template = CODE_REPEAT_TURN if self._tools.code_mode else REPEAT_TURN
            return template.format(number=seg.turn_number), None
        seg.refusal = None
        text, summary = await self._run_tool(call, args, seg)
        self._note_near_output(text, seg)
        if call.name not in READ_ONLY_TOOLS:
            seg.tree_fingerprint = None
        repeated = self._refusal_repeat(seg, entry)
        if repeated is not None:
            return repeated, None
        number = seg.steps
        if call.name == TOOL_EXECUTE:
            self._script_calls += 1
            number = self._script_calls
            counter = CODE_COUNTER.format(number=number, thousands=round(seg.context_tokens / 1000))
            text = f"{text}\n{counter}" if text else counter
        seg.first_numbers[entry] = number
        seg.first_calls[entry] = call.id
        if seg.refusal is not None:
            seg.refusals[(seg.refusal, entry[1])] = (number, 0)
        if seg.near_count == 1:
            seg.near_number = number
        return text, summary

    def _refusal_repeat(self, seg: Segment, entry: tuple[str, str]) -> str | None:
        if seg.refusal is None:
            return None
        if seg.refusal.startswith("Чтение не выполнено"):
            return None
        key = (seg.refusal, entry[1])
        known = seg.refusals.get(key)
        if known is None:
            return None
        number, count = known[0], known[1] + 1
        seg.refusals[key] = (number, count)
        if count + 1 >= self._limits.max_repeats + REPEAT_TURNS:
            seg.repeat_reason = REFUSAL_REPEAT_REASON
            return REPEAT_SKIPPED
        return REFUSAL_REPEAT_TURN.format(number=number, refusal=seg.refusal)

    def _unknown_tool(self, name: str, seg: Segment) -> str:
        seg.unknown_calls += 1
        if seg.unknown_calls >= UNKNOWN_TOOL_LIMIT:
            seg.repeat_reason = UNKNOWN_TOOL_REASON
            return REPEAT_SKIPPED
        return f"ошибка: {self._tools.unknown_text(name)}"

    async def _count_repeats(
        self, call: ToolCall, args: dict[str, Any], seg: Segment
    ) -> tuple[int, tuple[str, str]]:
        key = f"{call.name} {json.dumps(args, sort_keys=True, ensure_ascii=False)}"
        if seg.tree_fingerprint is None:
            seg.tree_fingerprint = await self._tools.tree_fingerprint()
        entry = (key, seg.tree_fingerprint)
        repeats = seg.recent_calls.count(entry)
        seg.recent_calls = [*seg.recent_calls, entry][-RECENT_CALLS_WINDOW:]
        return repeats, entry

    def _note_near_output(self, text: str, seg: Segment) -> None:
        output = NUMBERS.sub("", text)
        if seg.near_count > 1 and output != seg.near_output:
            seg.near_count = 1
        seg.near_output = output

    def _count_near(self, call: ToolCall, args: dict[str, Any], seg: Segment) -> bool:
        near = _near_key(self._tools.script_code(call.name, args))
        if near is None or seg.tree_fingerprint is None:
            seg.near_entry, seg.near_count = None, 0
            return False
        entry = (near, seg.tree_fingerprint)
        seg.near_count = seg.near_count + 1 if entry == seg.near_entry else 1
        seg.near_entry = entry
        return seg.near_count >= self._limits.max_near_repeats

    async def _run_tool(
        self, call: ToolCall, args: dict[str, Any], seg: Segment
    ) -> tuple[str, str | None]:
        try:
            outcome = await self._tools.call(
                call.name, args, step_gate=lambda step_args: self._check_step(step_args, seg)
            )
        except ToolError as exc:
            return f"ошибка: {exc}", None
        except Exception as exc:
            log.warning("Инструмент %s упал: %s", call.name, type(exc).__name__)
            return f"ошибка инструмента: {type(exc).__name__}: {exc}", None
        if outcome.green is not None:
            seg.red_runs = _red_streak(seg, outcome.green, outcome.tests)
            if outcome.green:
                seg.green_run_steps = 0
                seg.edits_since_green = 0
                seg.nudged = False
        seg.refusal = outcome.refusal
        if outcome.mutating:
            seg.edits_since_green += 1
            if self._on_change is not None:
                await self._on_change(f"{call.name}: {(outcome.text.splitlines() or [''])[0]}")
        if outcome.control is None:
            return outcome.text, None
        return await self._close_from_script(outcome.text, outcome.control, seg)

    async def _close_from_script(
        self, text: str, control: ControlRequest, seg: Segment
    ) -> tuple[str, str | None]:
        summary = None
        if control.tool == TOOL_FINISH:
            result, summary = await self._finish(control.args, seg)
        else:
            result = self._ask(control.args, seg)
        parts = [text, f"{control.label}: {result}" if result else ""]
        return "\n".join(part for part in parts if part), summary

    def _ask(self, args: dict[str, Any], seg: Segment) -> str:
        question = args.get("question")
        if not isinstance(question, str) or not question.strip():
            return "ошибка: ask_owner требует непустой question"
        seg.asked = (question.strip(), None)
        return ""

    async def _step_done(self, args: dict[str, Any], seg: Segment) -> str:
        return await self._check_step(args, seg) or STEP_ACCEPTED

    async def _check_step(self, args: dict[str, Any], seg: Segment) -> str:
        title = args.get("title")
        if not isinstance(title, str) or not title.strip():
            return "ошибка: step_done требует непустой title"
        failures = await self._guard.verify_step()
        if failures:
            seg.red_runs += 1
            rejected = CODE_STEP_REJECTED if self._tools.code_mode else STEP_REJECTED
            text = rejected + "\n" + "\n".join(failures)
            await self._emit_deviation("step_rejected", text)
            return text
        seg.red_runs = 0
        self._closed_steps |= _title_numbers(title)
        self._tools.close_steps(self._closed_steps)
        if self._on_step is not None:
            await self._on_step(title.strip())
        return ""

    def _finish_looped(self, failures: list[str], seg: Segment) -> str | None:
        signature = _finish_signature(failures)
        same = signature == self._finish_signature
        self._finish_repeats = self._finish_repeats + 1 if same else 1
        self._finish_signature = signature
        if self._finish_repeats < FINISH_LOOP_LIMIT:
            return None
        count = self._finish_repeats
        self._finish_repeats = 0
        reason = "\n".join(failures)[-FINISH_LOOP_REASON_CHARS:]
        question = FINISH_LOOP_QUESTION.format(count=count, reason=reason)
        seg.asked = (question, None)
        return ASK_SKIPPED

    async def _finish(self, args: dict[str, Any], seg: Segment) -> tuple[str, str | None]:
        summary = args.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            return "ошибка: finish требует непустой summary", None
        failures = self._guard.verify_summary(summary) or await self._guard.verify()
        if failures:
            looped = self._finish_looped(failures, seg)
            if looped is not None:
                return looped, None
            rejected = CODE_FINISH_REJECTED if self._tools.code_mode else FINISH_REJECTED
            text = rejected + "\n" + "\n".join(failures)
            await self._emit_deviation("finish_rejected", text)
            return text, None
        self._finish_signature, self._finish_repeats = "", 0
        await self._close_open_steps(summary.strip())
        final = summary.strip() + red_tests_block(self._guard.red_tests)
        excused = ", ".join(self._guard.excused)
        if not excused:
            return FINISH_ACCEPTED, final
        return FINISH_ACCEPTED_BASE_RED.format(tests=excused), final + BASE_RED_SUMMARY.format(
            tests=excused
        )

    async def _close_open_steps(self, summary: str) -> None:
        if not self._tools.code_mode or self._on_step is None:
            return
        head = (summary.splitlines() or [""])[0][:FINISH_STEP_SUMMARY_CHARS]
        for number in self._task_steps:
            if number in self._closed_steps:
                continue
            self._closed_steps.add(number)
            self._tools.close_steps(self._closed_steps)
            await self._on_step(FINISH_STEP_TITLE.format(number=number, summary=head))
