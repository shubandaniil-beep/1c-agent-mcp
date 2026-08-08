"""
Индексирует исходники конкретной 1С-конфигурации (выгрузка EDT/Конфигуратор в XML,
т.е. дерево *.bsl / *.os файлов) в свой SQLite FTS5-индекс, отдельный от общей базы знаний.

Используется для мульти-проектности: каждая подключенная конфигурация/проект
получает свой data/projects/<name>.db, который MCP-сервер открывает по запросу
инструмента search_project(project, query) — так агент может искать и переиспользовать
код внутри конкретной легаси-базы, не смешивая её с чужими проектами.

Запуск:
    python3 src/build_project_index.py <project_name> <path_to_source_tree>

Пути проектов и их доступность агенту описываются в projects.yaml (см. пример в репо).
"""
import os
import re
import sqlite3
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECTS_DB_DIR = os.path.join(BASE, "data", "projects")

MODULE_HEADER_RE = re.compile(
    r"(?P<directive>&На[А-Яа-я]+\s*\n)?"
    r"(?P<kind>Процедура|Функция)\s+"
    r"(?P<name>[А-Яа-яA-Za-z0-9_]+)\s*\((?P<params>[^)]*)\)"
    r"(?P<export>\s*Экспорт)?",
    re.MULTILINE,
)

BSL_EXTENSIONS = (".bsl", ".os")


def split_units(text: str, file_rel: str):
    """Грубое разбиение bsl-файла на процедуры/функции по сигнатурам."""
    matches = list(MODULE_HEADER_RE.finditer(text))
    for i, m in enumerate(matches):
        start = m.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[start:end].rstrip()
        yield {
            "file": file_rel,
            "kind": m.group("kind"),
            "name": m.group("name"),
            "params": m.group("params").strip(),
            "export": bool(m.group("export")),
            "directive": (m.group("directive") or "").strip(),
            "body": body,
            "body_len": len(body),
        }


def build(project_name: str, source_path: str):
    if not os.path.isdir(source_path):
        raise SystemExit(f"Путь не найден или не директория: {source_path}")

    os.makedirs(PROJECTS_DB_DIR, exist_ok=True)
    db_path = os.path.join(PROJECTS_DB_DIR, f"{project_name}.db")
    if os.path.exists(db_path):
        os.remove(db_path)

    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE units (
            id INTEGER PRIMARY KEY,
            file TEXT, kind TEXT, name TEXT, params TEXT,
            export INTEGER, directive TEXT, body TEXT, body_len INTEGER
        );
        CREATE VIRTUAL TABLE units_fts USING fts5(
            name, params, body,
            content='units', content_rowid='id',
            tokenize = 'unicode61 remove_diacritics 2'
        );
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        """
    )

    n_files = 0
    n_units = 0
    cur = conn.cursor()
    for root, _, files in os.walk(source_path):
        if "/.git" in root or "/.git" == root[-4:]:
            continue
        for fn in files:
            if not fn.lower().endswith(BSL_EXTENSIONS):
                continue
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, source_path)
            try:
                with open(full, "r", encoding="utf-8-sig", errors="ignore") as f:
                    text = f.read()
            except OSError:
                continue
            n_files += 1
            for u in split_units(text, rel):
                cur.execute(
                    "INSERT INTO units (file, kind, name, params, export, directive, body, body_len) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (u["file"], u["kind"], u["name"], u["params"], int(u["export"]),
                     u["directive"], u["body"], u["body_len"]),
                )
                n_units += 1

    conn.commit()
    cur.execute(
        "INSERT INTO units_fts(rowid, name, params, body) SELECT id, name, params, body FROM units"
    )
    cur.execute(
        "INSERT INTO meta (key, value) VALUES ('source_path', ?), ('files', ?), ('units', ?)",
        (source_path, str(n_files), str(n_units)),
    )
    conn.commit()
    conn.close()
    print(f"[{project_name}] files={n_files} units={n_units} -> {db_path}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: build_project_index.py <project_name> <path_to_source_tree>")
    build(sys.argv[1], sys.argv[2])
