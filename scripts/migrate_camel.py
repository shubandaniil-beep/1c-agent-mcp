"""Добавляет колонку name_split в готовый корпус и пересобирает FTS.
Быстрее полной пересборки: parquet заново не читаем."""
import os
import re
import sqlite3
import sys

DB = sys.argv[1] if len(sys.argv) > 1 else os.path.expanduser(
    "~/.cache/1c-bsl-knowledge/data/knowledge.db")

CAMEL = re.compile(r"(?<=[а-яёa-z0-9])(?=[А-ЯЁA-Z])")


def camel_split(name):
    if not name:
        return ""
    p = CAMEL.sub(" ", name)
    return f"{name} {p}" if p != name else name


conn = sqlite3.connect(DB)
conn.execute("PRAGMA journal_mode=OFF")
conn.execute("PRAGMA synchronous=OFF")

cols = [r[1] for r in conn.execute("PRAGMA table_info(units)")]
if "name_split" not in cols:
    print("добавляю колонку name_split...")
    conn.execute("ALTER TABLE units ADD COLUMN name_split TEXT")

print("заполняю...")
conn.create_function("camel", 1, camel_split, deterministic=True)
conn.execute("UPDATE units SET name_split = camel(name)")
conn.commit()

print("пересобираю FTS...")
conn.execute("DROP TABLE IF EXISTS units_fts")
conn.execute(
    """CREATE VIRTUAL TABLE units_fts USING fts5(
         name_split, params, doc, body, module_type,
         content='units', content_rowid='id',
         tokenize='unicode61 remove_diacritics 2')"""
)
conn.execute("INSERT INTO units_fts(units_fts) VALUES('rebuild')")
conn.commit()
print("VACUUM...")
conn.execute("VACUUM")
conn.close()
print(f"готово: {os.path.getsize(DB)/1e9:.2f} ГБ")
