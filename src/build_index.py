"""
Собирает локальный SQLite FTS5-индекс знаний по 1С:BSL из двух источников:
  - data/code/shard*.parquet  -> таблица code_units (процедуры/функции из открытых репозиториев)
  - data/docs/data_its, data/docs/data_habr -> таблица docs (методология + практика)

Индекс кладётся в data/knowledge.db и переиспользуется MCP-сервером (src/server.py).
Отдельный индекс на проект строится build_project_index.py.
"""
import glob
import os
import re
import sqlite3

import pyarrow.parquet as pq
from bs4 import BeautifulSoup

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(BASE, "data")
DB_PATH = os.path.join(DATA, "knowledge.db")


def html_to_text(path: str) -> str:
    with open(path, "rb") as f:
        raw = f.read()
    soup = BeautifulSoup(raw, "lxml")
    for tag in soup(["script", "style"]):
        tag.decompose()
    text = soup.get_text("\n")
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text


def build_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        DROP TABLE IF EXISTS code_units;
        DROP TABLE IF EXISTS code_units_fts;
        DROP TABLE IF EXISTS docs;
        DROP TABLE IF EXISTS docs_fts;

        CREATE TABLE code_units (
            id INTEGER PRIMARY KEY,
            repo TEXT,
            file TEXT,
            module_type TEXT,
            directive TEXT,
            kind TEXT,
            name TEXT,
            params TEXT,
            export INTEGER,
            doc TEXT,
            body TEXT,
            body_len INTEGER,
            dup_repo_count INTEGER
        );
        CREATE VIRTUAL TABLE code_units_fts USING fts5(
            name, params, doc, body, module_type,
            content='code_units', content_rowid='id',
            tokenize = 'unicode61 remove_diacritics 2'
        );

        CREATE TABLE docs (
            id INTEGER PRIMARY KEY,
            source TEXT,
            path TEXT,
            title TEXT,
            text TEXT
        );
        CREATE VIRTUAL TABLE docs_fts USING fts5(
            title, text,
            content='docs', content_rowid='id',
            tokenize = 'unicode61 remove_diacritics 2'
        );
        """
    )


def ingest_code(conn: sqlite3.Connection) -> int:
    n = 0
    cur = conn.cursor()
    shard_paths = sorted(glob.glob(os.path.join(DATA, "code", "shard*.parquet")))
    for shard_path in shard_paths:
        pf = pq.ParquetFile(shard_path)
        for batch in pf.iter_batches(batch_size=5000):
            cols = batch.to_pydict()
            rows = zip(
                cols["repo"], cols["file"], cols["module_type"], cols["directive"],
                cols["kind"], cols["name"], cols["params"], cols["export"],
                cols["doc"], cols["body"], cols["body_len"], cols["dup_repo_count"],
            )
            cur.executemany(
                """INSERT INTO code_units
                   (repo, file, module_type, directive, kind, name, params, export, doc, body, body_len, dup_repo_count)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                rows,
            )
            n += batch.num_rows
        print(f"  {os.path.basename(shard_path)}: ok (total so far {n})")
    conn.commit()
    cur.execute(
        "INSERT INTO code_units_fts(rowid, name, params, doc, body, module_type) "
        "SELECT id, name, params, doc, body, module_type FROM code_units"
    )
    conn.commit()
    return n


def ingest_docs(conn: sqlite3.Connection) -> int:
    n = 0
    cur = conn.cursor()
    for source, folder in (("its.1c.ru", "data_its"), ("habr", "data_habr")):
        root = os.path.join(DATA, "docs", folder)
        if not os.path.isdir(root):
            continue
        for path in glob.glob(os.path.join(root, "**", "*.htm*"), recursive=True):
            try:
                text = html_to_text(path)
            except Exception as e:
                print(f"  skip {path}: {e}")
                continue
            if len(text) < 50:
                continue
            title = text.splitlines()[0][:200] if text else os.path.basename(path)
            cur.execute(
                "INSERT INTO docs (source, path, title, text) VALUES (?,?,?,?)",
                (source, os.path.relpath(path, DATA), title, text),
            )
            n += 1
    conn.commit()
    cur.execute(
        "INSERT INTO docs_fts(rowid, title, text) SELECT id, title, text FROM docs"
    )
    conn.commit()
    return n


def main():
    os.makedirs(DATA, exist_ok=True)
    if os.path.exists(DB_PATH):
        os.remove(DB_PATH)
    conn = sqlite3.connect(DB_PATH)
    build_schema(conn)

    print("Ingesting code units from parquet shards...")
    n_code = ingest_code(conn)
    print(f"  code units indexed: {n_code}")

    print("Ingesting docs (its.1c.ru + habr)...")
    n_docs = ingest_docs(conn)
    print(f"  docs indexed: {n_docs}")

    conn.execute("PRAGMA optimize;")
    conn.commit()
    conn.close()
    print(f"Done. DB at {DB_PATH}")


if __name__ == "__main__":
    main()
