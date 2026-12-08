# Канал devlab для Claude Code

MCP-сервер с способностью claude/channel, который читает шину ноды, фильтрует события по сессии и уровню детализации, и отправляет их в сессию Claude Code.

## Архитектура

- ChannelServer — основной класс, принимает события из шины и фильтрует их.
- stdio-сервер — читает события из stdin (шина ноды), фильтрует и отправляет в stdout.

## Фильтрация

События фильтруются по двум критериям:

1. Сессия (DEVLAB_SESSION) — событие должно содержать ту же сессию, что и канал.
2. Уровень детализации (DEVLAB_DETAIL):
   - low — только события с level=low (question, stalled, executor_offline, epic_waiting, failed, stopped, done последнего задания в эпике)
   - high — все события (low + high: started, step_done, deviation и т.п.)

## Инструменты

### devlab_set_detail

Изменяет уровень детализации на лету.

Параметры:
- level — новый уровень: low или high

Ошибка ValueError при недопустимом уровне.

## Запуск

python -m sa_home_bot.devlab.channel

Переменные окружения:
- DEVLAB_SESSION — идентификатор сессии (обязательно)
- DEVLAB_DETAIL — уровень детализации: low (по умолчанию) или high
- DEVLAB_NODE_ENDPOINT — endpoint ноды (задай абсолютный путь к сокету или cwd каталога ноды)
- DEVLAB_NODE_TOKEN — токен для аутентификации на ноде

## Конфигурация .mcp.json

Для интеграции с Claude Code создайте файл .mcp.json с двумя серверами:

{
  "mcpServers": {
    "devlab": {
      "type": "http",
      "url": "http://<хаб>:8720/mcp",
      "headers": {
        "Authorization": "Bearer <токен>",
        "X-Devlab-Session": "your-session-id"
      }
    },
    "devlab-events": {
      "command": "/home/<user>/.local/share/pipx/venvs/sa-home-bot/bin/python",
      "args": ["-m", "sa_home_bot.devlab.channel"],
      "env": {
        "DEVLAB_SESSION": "your-session-id",
        "DEVLAB_DETAIL": "low",
        "DEVLAB_NODE_ENDPOINT": "/home/<user>/.local/share/sa-home-bot/data/node.sock"
      }
    }
  }
}

Заголовок `X-Devlab-Session` ставит клиент в headers HTTP-сервера devlab (то же имя, что DEVLAB_SESSION). Сервер devlab-events — stdio, headers ему не нужны. Все пути в .mcp.json абсолютные (без ~).

Сессия есть только у агентных заданий и эпиков. `devlab_test` сессию не несёт — его события
фильтруются только по `job_id` и `project`.

## Запуск с Claude Code

Для загрузки канала разработки используйте флаг:

claude --dangerously-load-development-channels server:devlab-events

Этот флаг загружает MCP-сервер devlab-events из конфигурации .mcp.json.

## Формат события

Канал получает плоский dict с полями:
- job_id — идентификатор задания
- kind — вид события (step_done, question, done, failed и т.д.)
- project — имя проекта
- epic — идентификатор эпика (пустая строка, если не в эпике)
- profile — профиль исполнителя
- text — текст события (до 300 знаков)
- session — идентификатор сессии
- level — уровень события: low или high
- type (опционально) — тип события; если есть и не равен devlab_job, событие отбрасывается
- Поля job_id и kind обязательны; если их нет, событие отбрасывается

## Формат отправляемой строки

devlab_job job_id=<id> kind=<kind> project=<project> epic=<epic> profile=<profile> text=<text> session=<session> level=<level>

## Интеграция с шиной

Канал читает события из шины ноды в формате конверта:
{"event": "devlab_job", "data": {...}}

Перед передачей в on_event конверт распаковывается: data добавляется поле type со значением из event.
