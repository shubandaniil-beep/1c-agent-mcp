# 1c-bsl-knowledge

MCP-сервер знаний по 1С:Enterprise (BSL) для AI-агентов (Claude Code и др.).
Работает на любом сервере в вашей сети, отдаёт агенту готовые паттерны кода и
переиспользуемые решения — не привязан к одной конфигурации, обслуживает
несколько проектов одновременно (легаси и новая разработка).

## Из чего состоит

- **Общая база знаний** (`data/knowledge.db`) — ~450k реальных процедур/функций
  из открытых репозиториев 1С + документация its.1c.ru и статьи Habr.
  Собирается один раз из `pupkaZALUPKA/1c-bsl-dataset` (Hugging Face).
- **Индексы проектов** (`data/projects/<alias>.db`) — по одному на каждую
  подключённую конфигурацию. Строятся из её исходников (bsl-файлы, выгруженные
  в текст через 1C:EDT или Конфигуратор). Позволяют агенту искать и
  переиспользовать код внутри конкретного проекта.
- **MCP-сервер** (`src/server.py`) — отдаёт всё это через streamable-http,
  инструменты: `search_knowledge`, `get_code_unit`, `list_projects`,
  `search_project`, `reindex_project`.

## Деплой на сервер

```bash
git clone https://github.com/shubandaniil-beep/1c-agent-mcp.git
cd 1c-agent-mcp
./fetch_data.sh                 # тянет ~390MB данных с Hugging Face
./venv/bin/python3 -m venv venv && venv/bin/pip install -r requirements.txt
venv/bin/python3 src/build_index.py   # собирает data/knowledge.db (займёт пару минут)
docker compose up -d --build
```

Сервер поднимется на `http://<адрес-сервера>:8765/mcp`. Порт 8765 — поменяйте
в `docker-compose.yml`, если занят другими сервисами, которые уже крутятся на
серваке.

## Подключение своих 1С-конфигураций (мультипроектность)

1. Выгрузите конфигурацию в текстовые исходники (1C:EDT или "Выгрузить
   конфигурацию в файлы" в Конфигураторе) в `source_projects/<alias>/`.
2. Добавьте проект в `projects.yaml`:
   ```yaml
   projects:
     my_erp:
       path: /data/source_projects/my_erp
       description: "Основная ERP-конфигурация"
   ```
3. Постройте индекс: `venv/bin/python3 src/build_project_index.py my_erp source_projects/my_erp`
   (или попросите агента вызвать инструмент `reindex_project("my_erp")` — он
   сделает то же самое сам, например после серии правок).

Так можно подключить сколько угодно конфигураций — каждая получает свой
изолированный индекс, агент ищет по нужной через `search_project(alias, query)`.

## Подключение к Claude Code

### Вариант A — как плагин (проще всего)
```
/plugin marketplace add shubandaniil-beep/1c-agent-mcp
/plugin install 1c-bsl-knowledge@1c-bsl-tools
```
URL сервера плагин берёт из переменной окружения `ONEC_MCP_URL`
(по умолчанию — адрес вашего домашнего сервера, см. `.claude-plugin/plugin.json`).

### Вариант B — вручную через MCP
```bash
claude mcp add --transport http 1c-bsl-knowledge http://<адрес-сервера>:8765/mcp
```

## Как это использует агент

В инструкциях сервера (`instructions` в `src/server.py`) явно сказано: перед
написанием нового кода агент должен сначала проверить `search_project` (нет ли
уже готового решения в текущем проекте) и `search_knowledge` (есть ли
устоявшийся паттерн в корпусе). Это и есть механизм "не выдумывать синтаксис
из головы, а писать по образцу реальных примеров + официальным рекомендациям".
