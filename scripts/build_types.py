"""
Строит таблицу известных конструкций платформы по частоте их появления
в корпусе реального кода.

Идея: валидатор-линтер не проверяет существование типов (проверено: он молча
пропускает «Новый ПочтовыйКлиент»). Зато 638k процедур настоящего кода — сами
по себе доказательство: если объект встречается в сотнях репозиториев, он
существует; если ноль раз — это выдумка модели.
"""
import os
import re
import sqlite3
import sys

DB = sys.argv[1] if len(sys.argv) > 1 else os.path.expanduser("~/.cache/bslkb/knowledge.db")

NEW_RE = re.compile(r"\bНовый\s+([А-Яа-яЁёA-Za-z][А-Яа-яЁёA-Za-z0-9_]*)", re.UNICODE)
# Обращения к менеджерам: Справочники.Номенклатура, РегистрыСведений.Курсы и т.п.
MGR_RE = re.compile(r"\b([А-ЯЁ][А-Яа-яЁёA-Za-z]+)\s*\.\s*([А-ЯЁ][А-Яа-яЁёA-Za-z0-9_]*)", re.UNICODE)

conn = sqlite3.connect(DB)
conn.execute("PRAGMA journal_mode=OFF")
conn.execute("PRAGMA synchronous=OFF")
conn.executescript(
    """
    DROP TABLE IF EXISTS known_types;
    CREATE TABLE known_types (name TEXT PRIMARY KEY, n INTEGER);
    """
)

counts = {}
total = conn.execute("SELECT COUNT(*) FROM units").fetchone()[0]
print(f"сканирую {total} процедур...")
done = 0
for (body,) in conn.execute("SELECT body FROM units"):
    if not body:
        continue
    for m in NEW_RE.finditer(body):
        t = m.group(1)
        counts[t] = counts.get(t, 0) + 1
    done += 1
    if done % 100000 == 0:
        print(f"  {done}...")

cur = conn.cursor()
cur.executemany("INSERT OR REPLACE INTO known_types (name, n) VALUES (?,?)",
                counts.items())
conn.commit()
print(f"уникальных конструкций «Новый X»: {len(counts)}")
top = sorted(counts.items(), key=lambda kv: -kv[1])[:12]
print("самые частые:", ", ".join(f"{k}({v})" for k, v in top))
for probe in ("ПочтовыйКлиент", "Письмо", "ЗапросSQL", "ИнтернетПочта",
              "ИнтернетПочтовыйПрофиль", "Запрос", "ТаблицаЗначений"):
    print(f"  проверка {probe}: {counts.get(probe, 0)}")
conn.execute("VACUUM")
conn.close()
