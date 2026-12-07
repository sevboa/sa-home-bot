import json

from sa_home_bot.devlab.agent.model import ModelReply, ToolCall
from sa_home_bot.devlab.agent.textmode import text_reply
from sa_home_bot.devlab.agent.tools import TOOL_EXECUTE


def test_single_tool_call_entry_converted_to_execute():
    body = (
        "<tool_call>\n"
        "<function=read>\n"
        "<parameter=path>\n"
        "src/x.py\n"
        "</parameter>\n"
        "<parameter=start>\n"
        "1\n"
        "</parameter>\n"
        "</function>\n"
        "</tool_call>"
    )
    reply = ModelReply(body, tokens_in=100, tokens_out=10)
    result = text_reply(reply, 0)
    assert len(result.tool_calls) == 1
    call = result.tool_calls[0]
    assert call.name == TOOL_EXECUTE
    args = json.loads(call.arguments)
    assert args['code'] == "print(read(path='src/x.py', start=1))"


def test_two_tool_call_entries_produce_two_print_lines():
    body = (
        "<tool_call>\n"
        "<function=read>\n"
        "<parameter=path>\n"
        "src/a.py\n"
        "</parameter>\n"
        "</function>\n"
        "</tool_call>\n"
        "<tool_call>\n"
        "<function=read>\n"
        "<parameter=path>\n"
        "src/b.py\n"
        "</parameter>\n"
        "</function>\n"
        "</tool_call>"
    )
    reply = ModelReply(body, tokens_in=100, tokens_out=10)
    result = text_reply(reply, 0)
    assert len(result.tool_calls) == 1
    args = json.loads(result.tool_calls[0].arguments)
    code_lines = args['code'].splitlines()
    assert len(code_lines) == 2
    assert code_lines[0] == "print(read(path='src/a.py'))"
    assert code_lines[1] == "print(read(path='src/b.py'))"


def test_python_block_takes_priority_over_tool_call_entry():
    body = (
        "<tool_call>\n"
        "<function=read>\n"
        "<parameter=path>\n"
        "src/x.py\n"
        "</parameter>\n"
        "</function>\n"
        "</tool_call>\n"
        "```python\n"
        "print(42)\n"
        "```"
    )
    reply = ModelReply(body, tokens_in=100, tokens_out=10)
    result = text_reply(reply, 0)
    assert len(result.tool_calls) == 1
    args = json.loads(result.tool_calls[0].arguments)
    assert args['code'] == 'print(42)\n'


def test_broken_tool_call_entry_yields_empty_tool_calls():
    body = '<tool_call>\n<function='
    reply = ModelReply(body, tokens_in=100, tokens_out=10)
    result = text_reply(reply, 0)
    assert result.tool_calls == ()


def test_existing_tool_calls_not_modified():
    original_call = ToolCall('tc1', TOOL_EXECUTE, json.dumps({'code': 'print(1)'}))
    reply = ModelReply(
        'some text',
        tool_calls=(original_call,),
        tokens_in=100,
        tokens_out=10,
    )
    result = text_reply(reply, 0)
    assert result.tool_calls == (original_call,)
