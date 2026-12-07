from __future__ import annotations

import json
import re
from dataclasses import replace
from typing import Any

from sa_home_bot.devlab.agent.loop import CODE_NUDGE_TEXT, TEXT_CALL_TEXT
from sa_home_bot.devlab.agent.model import ChatModel, ModelReply, ToolCall
from sa_home_bot.devlab.agent.tools import TOOL_EXECUTE

PROTOCOL_TEXT = "text"
OBSERVATION = "Observation:"
FUNCTIONS_HEAD = "## Functions inside the python code block"
NO_CODE_TEXT = (
    "not executed: there is no python code block in your reply. "
    'Reply with "Thought:" and exactly one python code block.'
)
CODE_BLOCK = re.compile(r"```(?:python|py)?[ \t]*\n(.*?)```", re.S)
OPEN_BLOCK = re.compile(r"```(?:python|py)?[ \t]*\n(.*)\Z", re.S)
TAG = "tool" + "_call"
OPEN = "<" + TAG + ">"
CLOSE = "</" + TAG + ">"
TOOL_CALL_RE = re.compile(
    rf"{re.escape(OPEN)}\s*<function=(\w+)>"
    r"((?:\s*<parameter=(\w+)>.*?</parameter>)*)"
    rf"\s*</function>\s*{re.escape(CLOSE)}",
    re.S,
)
PARAM_RE = re.compile(r"<parameter=(\w+)>(.*?)</parameter>", re.S)


def _functions(tools: list[dict[str, Any]]) -> str:
    for tool in tools:
        function = tool.get("function", {})
        if function.get("name") == TOOL_EXECUTE:
            return str(function.get("description") or "")
    return ""


def _user_text(content: str) -> str:
    if content.startswith((CODE_NUDGE_TEXT, TEXT_CALL_TEXT)):
        return f"{OBSERVATION}\n{NO_CODE_TEXT}"
    return content


def text_messages(
    messages: list[dict[str, Any]], tools: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    functions = _functions(tools)
    shaped: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role")
        content = str(message.get("content") or "")
        if role == "system" and functions:
            shaped.append({**message, "content": f"{content}\n\n{FUNCTIONS_HEAD}\n{functions}"})
        elif role == "assistant":
            shaped.append({key: value for key, value in message.items() if key != "tool_calls"})
        elif role in ("tool", "user"):
            text = f"{OBSERVATION}\n{content}" if role == "tool" else _user_text(content)
            if shaped and shaped[-1].get("role") == "user":
                shaped[-1] = {"role": "user", "content": f"{shaped[-1]['content']}\n\n{text}"}
            else:
                shaped.append({"role": "user", "content": text})
        else:
            shaped.append(message)
    return shaped


def reply_code(content: str) -> str | None:
    blocks = CODE_BLOCK.findall(content)
    if blocks:
        code = blocks[-1]
    else:
        opened = OPEN_BLOCK.search(content)
        code = opened.group(1) if opened else ""
    return code if code.strip() else None


def _parse_tool_calls(content: str) -> str | None:
    matches = TOOL_CALL_RE.findall(content)
    if not matches:
        return None
    lines = []
    for match in matches:
        func_name = match[0]
        params_str = match[1]
        params = PARAM_RE.findall(params_str)
        if not params:
            return None
        args = []
        for key, value in params:
            value = value.strip()
            if value.isdigit():
                args.append(f"{key}={value}")
            else:
                args.append(f"{key}={value!r}")
        lines.append(f"print({func_name}({', '.join(args)}))")
    return '\n'.join(lines)


def text_reply(reply: ModelReply, step: int) -> ModelReply:
    if reply.tool_calls:
        return reply
    code = reply_code(reply.content)
    if code is None:
        code = _parse_tool_calls(reply.content)
    if code is None:
        return reply
    call = ToolCall(f"text_{step}", TOOL_EXECUTE, json.dumps({"code": code}, ensure_ascii=False))
    return replace(reply, tool_calls=(call,))


class TextProtocolChat:
    def __init__(self, inner: ChatModel) -> None:
        self._inner = inner

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        extra: dict[str, Any] | None = None,
    ) -> ModelReply:
        params = {**(extra or {}), "stop": [OBSERVATION]}
        reply = await self._inner.complete(text_messages(messages, tools), [], extra=params)
        return text_reply(reply, len(messages))
