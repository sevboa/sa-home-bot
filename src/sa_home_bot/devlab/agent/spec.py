from __future__ import annotations

import shlex
from dataclasses import dataclass

from sa_home_bot.devlab.agent.remote import DEFAULT_REMOTE_STYLE, REMOTE_R2, REMOTE_R3
from sa_home_bot.devlab.agent.resources import AgentResource
from sa_home_bot.devlab.executor.spec import (
    DEFAULT_COMMAND_TIMEOUT_S,
    DEFAULT_NARROW_TEST_TIMEOUT_S,
    DEFAULT_OUTPUT_CHARS,
    ProjectSpec,
)

DEFAULT_TEST_TIMEOUT_S = 3600.0
SCRIPT_TIMEOUT_EXTRA_S = 30.0


@dataclass(frozen=True)
class AgentSpec:
    test_argv: tuple[str, ...] = ()
    checks: tuple[tuple[str, ...], ...] = ()
    allowed_commands: tuple[str, ...] = ()
    forbidden_paths: tuple[str, ...] = ()
    secret_paths: tuple[str, ...] = ()
    locked_paths: tuple[str, ...] = ()
    skip_tests: tuple[str, ...] = ()
    diff_prefixes: tuple[str, ...] = ()
    write_prefixes: tuple[str, ...] = ()
    resources: tuple[AgentResource, ...] = ()
    allow_no_changes: bool = False
    scoped_tests: bool = False
    expect_red: bool = False
    write_new_only: bool = False
    plan_check: bool = False
    draft_after_reads: int = 0
    free_reads: tuple[str, ...] = ()
    draft_path: str | None = None
    require_verdict: bool = False
    code_mode: bool = False
    prompt_lang: str = "ru"
    prompt_style: str = "cb_v3"
    remote_style: str = DEFAULT_REMOTE_STYLE
    command_timeout_s: float = DEFAULT_COMMAND_TIMEOUT_S
    test_timeout_s: float = DEFAULT_TEST_TIMEOUT_S
    narrow_test_timeout_s: float = DEFAULT_NARROW_TEST_TIMEOUT_S
    output_chars: int = DEFAULT_OUTPUT_CHARS

    @property
    def chat_style(self) -> str:
        return (
            self.remote_style
            if self.remote_style in (REMOTE_R2, REMOTE_R3)
            else self.prompt_style
        )

    @property
    def script_timeout_s(self) -> float:
        return self.command_timeout_s + self.narrow_test_timeout_s + SCRIPT_TIMEOUT_EXTRA_S

    @classmethod
    def from_project(cls, project: ProjectSpec) -> AgentSpec:
        section = project.agent
        test = project.test
        return cls(
            test_argv=tuple(shlex.split(test.cmd)) + tuple(test.args) if test.cmd.strip() else (),
            checks=tuple(tuple(shlex.split(check)) for check in section.checks if check.strip()),
            allowed_commands=tuple(section.allowed_commands),
            forbidden_paths=tuple(section.forbidden_paths),
            secret_paths=tuple(section.secret_paths),
            diff_prefixes=tuple(section.diff_prefixes),
            scoped_tests=section.scoped_tests,
            write_prefixes=(),
            resources=tuple(AgentResource.from_spec(item) for item in section.resources),
            command_timeout_s=section.command_timeout_s,
            test_timeout_s=test.timeout_s,
            narrow_test_timeout_s=section.narrow_test_timeout_s,
            output_chars=section.output_chars,
        )
