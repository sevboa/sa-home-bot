from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sa_home_bot.devlab.executor.spec import ResourceSpec

RESOURCE_DIR = "ref/"
RESOURCES_HEAD = {
    "ru": "Ресурсы только для чтения (исходники зависимостей, не часть проекта):",
    "en": "Read-only resources (dependency sources, not part of the project):",
}
RESOURCES_TAIL = {
    "ru": (
        "Читай их read/grep/ls/glob по этим путям, как файлы проекта; править нельзя, в дифф "
        "они не попадают. Имени, которого нет ни в проекте, ни в ресурсах, ещё нет: если задача "
        "его вводит, искать его не нужно."
    ),
    "en": (
        "Read them with read/grep/ls/glob at these paths like project files; they cannot be edited "
        "and are not in the diff. A name found neither in the project nor in the resources does "
        "not exist yet: if the task introduces it, do not search for it."
    ),
}


@dataclass(frozen=True)
class AgentResource:
    name: str
    package: str
    about: str = ""

    @property
    def prefix(self) -> str:
        return f"{RESOURCE_DIR}{self.name}/"

    @classmethod
    def from_spec(cls, spec: ResourceSpec) -> AgentResource:
        return cls(spec.name, spec.package, spec.about)


def resources_text(resources: Sequence[AgentResource], lang: str) -> str:
    if not resources:
        return ""
    key = lang if lang in RESOURCES_HEAD else "ru"
    lines = [RESOURCES_HEAD[key]]
    for resource in resources:
        about = f" ({resource.about})" if resource.about else ""
        lines.append(f"- {resource.prefix} — {resource.package}{about}")
    lines.append(RESOURCES_TAIL[key])
    return "\n".join(lines)


def resources_config(resources: Sequence[AgentResource]) -> list[dict[str, str]]:
    return [{"prefix": resource.prefix, "package": resource.package} for resource in resources]
