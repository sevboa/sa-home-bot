from __future__ import annotations

from pathlib import Path

from sa_home_bot.devlab.hub.task_parts import requirements_text

TEMPLATE_PATH = Path(__file__).parent / "hub" / "resources" / "task-template.md"
ARCHITECT_HEADER = "## Требования к задаче разработчика (шаблон task.md)"


def architect_section() -> str:
    template = TEMPLATE_PATH.read_text(encoding="utf-8").strip()
    return f"{ARCHITECT_HEADER}\n\n{template}\n\n{requirements_text()}"
