"""
MCP-сервер знаний по 1С:Enterprise (BSL) для AI-агентов.

Даёт агенту, работающему с любой (легаси или новой) конфигурацией 1С, инструменты:
  - search_knowledge   — поиск паттернов синтаксиса и готовых решений по корпусу
                          из ~450k реальных процедур/функций + документации its.1c.ru/Habr
  - search_project     — полнотекстовый поиск по индексу конкретной подключенной
                          конфигурации (переиспользование существующего кода проекта)
  - get_code_unit      — получить процедуру/функцию из общего корпуса по id
  - list_projects      — какие конфигурации сейчас подключены к серверу
  - reindex_project     — переиндексировать проект после правок (агент вызывает сам)

Мультипроектность: пути к конфигурациям и их алиасы описаны в projects.yaml.
Каждый проект — свой SQLite FTS5-индекс в data/projects/<name>.db, общий корпус
знаний — единый data/knowledge.db. Индексы читаются, не блокируют друг друга.
"""
import os
import sqlite3
import subprocess
import sys

import yaml
from mcp.server import MCPServer

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(BASE, "data")
KNOWLEDGE_DB = os.path.join(DATA, "knowledge.db")
PROJECTS_DB_DIR = os.path.join(DATA, "projects")
PROJECTS_YAML = os.path.join(BASE, "projects.yaml")

server = MCPServer(
    name="1c-bsl-knowledge",
    version="0.1.0",
    instructions=(
        "Инструменты для работы с легаси и новой разработкой на 1С:Enterprise (BSL). "
        "Перед написанием нового кода ВСЕГДА сначала вызови search_project по текущему "
        "проекту и search_knowledge — проверь, нет ли уже готового решения или "
        "устоявшегося паттерна, прежде чем писать процедуру/функцию с нуля."
    ),
)


def _load_projects() -> dict:
    if not os.path.exists(PROJECTS_YAML):
        return {}
    with open(PROJECTS_YAML, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    return cfg.get("projects", {})


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _fts_query(raw: str) -> str:
    # оборачиваем в кавычки токены, чтобы избежать поломки FTS5-синтаксиса
    # спецсимволами из пользовательского запроса
    tokens = raw.replace('"', " ").split()
    return " ".join(f'"{t}"' for t in tokens) if tokens else raw


@server.tool(
    description=(
        "Поиск по общему корпусу знаний 1С:BSL (~450k реальных процедур/функций из "
        "открытых репозиториев + документация its.1c.ru и Habr). Используй, чтобы "
        "найти готовый пример реализации, узнать стандартный паттерн именования, "
        "или проверить синтаксис перед написанием нового кода."
    )
)
def search_knowledge(query: str, kind: str = "code", limit: int = 8) -> str:
    """
    query: поисковый запрос (по-русски, как называются процедуры в 1С)
    kind: 'code' — искать по коду, 'docs' — искать по методологии/документации
    limit: сколько результатов вернуть (1-30)
    """
    limit = max(1, min(limit, 30))
    fts = _fts_query(query)
    conn = _connect(KNOWLEDGE_DB)
    try:
        if kind == "docs":
            rows = conn.execute(
                """SELECT d.source, d.path, d.title, snippet(docs_fts, 1, '>>', '<<', '...', 40) AS snip
                   FROM docs_fts JOIN docs d ON d.id = docs_fts.rowid
                   WHERE docs_fts MATCH ? ORDER BY rank LIMIT ?""",
                (fts, limit),
            ).fetchall()
            if not rows:
                return "Ничего не найдено в документации."
            out = []
            for r in rows:
                out.append(f"[{r['source']}] {r['title']}\n  {r['path']}\n  ...{r['snip']}...")
            return "\n\n".join(out)
        else:
            rows = conn.execute(
                """SELECT c.id, c.repo, c.file, c.module_type, c.directive, c.kind,
                          c.name, c.params, c.export, c.dup_repo_count,
                          snippet(code_units_fts, 3, '>>', '<<', '...', 25) AS snip
                   FROM code_units_fts JOIN code_units c ON c.id = code_units_fts.rowid
                   WHERE code_units_fts MATCH ?
                   ORDER BY c.dup_repo_count DESC, rank LIMIT ?""",
                (fts, limit),
            ).fetchall()
            if not rows:
                return "Ничего не найдено. Попробуй другие ключевые слова (на русском, как в 1С)."
            out = []
            for r in rows:
                tag = f"used in {r['dup_repo_count']} repos" if r["dup_repo_count"] and r["dup_repo_count"] > 1 else ""
                out.append(
                    f"#{r['id']} {r['kind']} {r['name']}({r['params']}) [{r['module_type']}"
                    f"{' ' + r['directive'] if r['directive'] else ''}]"
                    f"{' export' if r['export'] else ''} {tag}\n"
                    f"  repo: {r['repo']} / {r['file']}\n"
                    f"  ...{r['snip']}...\n"
                    f"  (полное тело: get_code_unit({r['id']}))"
                )
            return "\n\n".join(out)
    finally:
        conn.close()


@server.tool(description="Получить полное тело процедуры/функции из общего корпуса знаний по id (см. search_knowledge).")
def get_code_unit(unit_id: int) -> str:
    conn = _connect(KNOWLEDGE_DB)
    try:
        r = conn.execute("SELECT * FROM code_units WHERE id = ?", (unit_id,)).fetchone()
        if not r:
            return f"Не найдено code_unit с id={unit_id}"
        return (
            f"{r['kind']} {r['name']}({r['params']}) — {r['module_type']} "
            f"{r['directive'] or ''} {'export' if r['export'] else ''}\n"
            f"repo: {r['repo']} / {r['file']}\n"
            f"doc: {r['doc'] or '(нет)'}\n\n{r['body']}"
        )
    finally:
        conn.close()


@server.tool(
    description=(
        "Список 1С-конфигураций/проектов, подключенных к этому серверу прямо сейчас, "
        "с их алиасами для search_project."
    )
)
def list_projects() -> str:
    projects = _load_projects()
    if not projects:
        return "Проекты не настроены. Добавь их в projects.yaml и переиндексируй."
    lines = []
    for alias, cfg in projects.items():
        db = os.path.join(PROJECTS_DB_DIR, f"{alias}.db")
        status = "проиндексирован" if os.path.exists(db) else "НЕ проиндексирован (запусти reindex_project)"
        lines.append(f"- {alias}: {cfg.get('path')} [{status}] — {cfg.get('description', '')}")
    return "\n".join(lines)


@server.tool(
    description=(
        "Полнотекстовый поиск по коду конкретного подключенного проекта (алиас из "
        "list_projects). Используй ПЕРЕД написанием нового кода в этом проекте — "
        "чтобы найти уже существующую процедуру/функцию для переиспользования "
        "вместо дублирования логики."
    )
)
def search_project(project: str, query: str, limit: int = 10) -> str:
    limit = max(1, min(limit, 30))
    db_path = os.path.join(PROJECTS_DB_DIR, f"{project}.db")
    if not os.path.exists(db_path):
        return f"Проект '{project}' не проиндексирован. Вызови reindex_project('{project}') или проверь list_projects()."
    fts = _fts_query(query)
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """SELECT u.id, u.file, u.kind, u.name, u.params, u.export,
                      snippet(units_fts, 2, '>>', '<<', '...', 25) AS snip
               FROM units_fts JOIN units u ON u.id = units_fts.rowid
               WHERE units_fts MATCH ? ORDER BY rank LIMIT ?""",
            (fts, limit),
        ).fetchall()
        if not rows:
            return "Совпадений в проекте не найдено — похоже, такого кода ещё нет."
        out = []
        for r in rows:
            out.append(
                f"#{r['id']} {r['kind']} {r['name']}({r['params']}){' export' if r['export'] else ''}\n"
                f"  {r['file']}\n  ...{r['snip']}..."
            )
        return "\n\n".join(out)
    finally:
        conn.close()


@server.tool(
    description=(
        "Переиндексировать подключенный проект после изменений в его исходниках "
        "(например, после того как агент отредактировал код). Путь берётся из projects.yaml."
    )
)
def reindex_project(project: str) -> str:
    projects = _load_projects()
    if project not in projects:
        return f"Проект '{project}' не описан в projects.yaml."
    path = projects[project]["path"]
    script = os.path.join(BASE, "src", "build_project_index.py")
    result = subprocess.run(
        [sys.executable, script, project, path],
        capture_output=True, text=True, cwd=BASE,
    )
    if result.returncode != 0:
        return f"Ошибка переиндексации:\n{result.stderr[-2000:]}"
    return result.stdout.strip() or "Готово."


if __name__ == "__main__":
    # По умолчанию поднимаем streamable-http на 0.0.0.0:8765, чтобы Claude Code
    # с любой машины мог подключиться к серверу на домашнем серваке по сети.
    # Для локальной отладки через stdio: TRANSPORT=stdio python3 src/server.py
    transport = os.environ.get("TRANSPORT", "streamable-http")
    if transport == "stdio":
        server.run("stdio")
    else:
        server.run(
            "streamable-http",
            host=os.environ.get("HOST", "0.0.0.0"),
            port=int(os.environ.get("PORT", "8765")),
        )
