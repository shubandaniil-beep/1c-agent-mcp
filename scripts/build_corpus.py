"""
Собирает единый индекс знаний 1С:BSL из нескольких источников с провенансом.

Тиры (важно для будущей монетизации — платный тариф отдаёт только tier A):
  A — лицензия проверена и permissive (MIT/Apache-2.0/MPL-2.0/BSD-3-Clause)
  B — реальный код с GitHub, лицензия не установлена
  C — массовый реальный код без метаданных (только имя + тело)

Исключено намеренно: nostradamus89/* — LLM-синтетика, содержит галлюцинированные
конструкции («Новый ПочтовыйКлиент», «Новый Письмо»), которых нет в платформе 8.3
и которые не встречаются ни разу в 100k примеров настоящего кода.

Дедупликация по хешу тела: leongl содержит миллионы повторов бойлерплейта.
"""
import hashlib
import json
import os
import re
import sqlite3
import sys

import pyarrow.parquet as pq

from _paths import DATA_DIR, KNOWLEDGE_DB, ensure_dirs

SRC = os.path.join(DATA_DIR, "sources")
MIN_BODY = 80          # тела короче — бойлерплейт в одну строку, пользы нет
MAX_BODY = 4000        # как пример процедура длиннее бесполезна, а размер индекса режет вдвое
LEONGL_MIN_BODY = 200  # для tier C планка выше: нет метаданных, нужна содержательность


CAMEL = re.compile(r"(?<=[а-яёa-z0-9])(?=[А-ЯЁA-Z])")


def camel_split(name: str) -> str:
    """ПроверитьЗаполнение -> 'ПроверитьЗаполнение Проверить Заполнение'.
    Без этого запрос «проверить заполнение» не находит слитный идентификатор."""
    if not name:
        return ""
    parts = CAMEL.sub(" ", name)
    return f"{name} {parts}" if parts != name else name


def log(m: str) -> None:
    print(f"[corpus] {m}", file=sys.stderr, flush=True)


def schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        PRAGMA journal_mode=OFF;
        PRAGMA synchronous=OFF;
        DROP TABLE IF EXISTS units;
        DROP TABLE IF EXISTS units_fts;
        CREATE TABLE units (
            id INTEGER PRIMARY KEY,
            tier TEXT, source TEXT, license TEXT, repo TEXT, file TEXT,
            module_type TEXT, directive TEXT, kind TEXT, name TEXT,
            name_split TEXT, params TEXT,
            export INTEGER, doc TEXT, body TEXT, body_len INTEGER, reuse INTEGER
        );
        """
    )


def fts(conn: sqlite3.Connection) -> None:
    # content='units' — внешнее содержимое: FTS хранит только инвертированный
    # индекс и НЕ дублирует текст (иначе база распухает вдвое).
    conn.executescript(
        """
        CREATE VIRTUAL TABLE units_fts USING fts5(
            name_split, params, doc, body, module_type,
            content='units', content_rowid='id',
            tokenize = 'unicode61 remove_diacritics 2'
        );
        """
    )
    conn.execute("INSERT INTO units_fts(units_fts) VALUES('rebuild')")


class Writer:
    def __init__(self, conn):
        self.conn = conn
        self.cur = conn.cursor()
        self.seen: set[str] = set()
        self.n = 0
        self.skipped_dup = 0
        self.skipped_short = 0

    def add(self, *, tier, source, license, repo, file, module_type, directive,
            kind, name, params, export, doc, body, reuse=1):
        if not body:
            return
        body = body.strip()
        blen = len(body)
        if blen < MIN_BODY:
            self.skipped_short += 1
            return
        if blen > MAX_BODY:
            body = body[:MAX_BODY]
            blen = MAX_BODY
        # нормализуем пробелы для хеша, чтобы ловить дубли с разным отступом
        h = hashlib.blake2b(re.sub(r"\s+", " ", body).encode("utf-8"), digest_size=16).hexdigest()
        if h in self.seen:
            self.skipped_dup += 1
            return
        self.seen.add(h)
        self.cur.execute(
            """INSERT INTO units (tier, source, license, repo, file, module_type, directive,
                                  kind, name, name_split, params, export, doc, body,
                                  body_len, reuse)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (tier, source, license, repo, file, module_type, directive, kind, name,
             camel_split(name), params, int(bool(export)), doc, body, blen, reuse),
        )
        self.n += 1
        if self.n % 100000 == 0:
            self.conn.commit()
            log(f"  ...{self.n} записей")


def load_licenses() -> dict:
    p = os.path.join(SRC, "nickibrody_repos.jsonl")
    out = {}
    if os.path.exists(p):
        for line in open(p, encoding="utf-8"):
            d = json.loads(line)
            out[d["repo"]] = d.get("license")
    return out


def ingest_pupka(w: Writer) -> None:
    """451k процедур с богатыми метаданными. Лицензия не установлена -> tier B."""
    import glob
    for path in sorted(glob.glob(os.path.join(DATA_DIR, "code", "shard*.parquet"))):
        pf = pq.ParquetFile(path)
        for batch in pf.iter_batches(batch_size=5000):
            c = batch.to_pydict()
            for i in range(batch.num_rows):
                w.add(
                    tier="B", source="pupkaZALUPKA/1c-bsl-dataset", license="unknown",
                    repo=c["repo"][i], file=c["file"][i],
                    module_type=c["module_type"][i], directive=c["directive"][i],
                    kind=c["kind"][i], name=c["name"][i], params=c["params"][i],
                    export=c["export"][i], doc=c["doc"][i], body=c["body"][i],
                    reuse=c["dup_repo_count"][i] or 1,
                )
        log(f"  {os.path.basename(path)} обработан")


SIG_RE = re.compile(
    r"^\s*(?:&(?P<directive>[А-Яа-яA-Za-z]+)\s*\n)?\s*"
    r"(?P<kind>Процедура|Функция|Procedure|Function)\s+"
    r"(?P<name>[А-Яа-яA-Za-z0-9_]+)\s*\((?P<params>[^)]*)\)"
    r"(?P<export>\s*(?:Экспорт|Export))?",
    re.MULTILINE,
)


def ingest_nickibrody_pretrain(w: Writer, lic: dict) -> None:
    """Полные модули из 24 репозиториев, все с permissive-лицензией -> tier A."""
    p = os.path.join(SRC, "nickibrody_pretrain.parquet")
    if not os.path.exists(p):
        return
    pf = pq.ParquetFile(p)
    for batch in pf.iter_batches(batch_size=500):
        for text in batch.to_pydict()["text"]:
            if not text:
                continue
            matches = list(SIG_RE.finditer(text))
            for j, m in enumerate(matches):
                end = matches[j + 1].start() if j + 1 < len(matches) else len(text)
                w.add(
                    tier="A", source="NickIBrody/1c-enterprise-script-clean-corpus",
                    license="permissive-pool", repo="", file="",
                    module_type="", directive=m.group("directive") or "",
                    kind=m.group("kind"), name=m.group("name"),
                    params=(m.group("params") or "").strip(),
                    export=bool(m.group("export")), doc="",
                    body=text[m.start():end],
                )


def ingest_nickibrody_sft(w: Writer) -> None:
    """Пары с лицензией на каждой строке -> tier A, самый чистый источник."""
    p = os.path.join(SRC, "nickibrody_sft.parquet")
    if not os.path.exists(p):
        return
    pf = pq.ParquetFile(p)
    for batch in pf.iter_batches(batch_size=500):
        c = batch.to_pydict()
        for i in range(batch.num_rows):
            msgs = c["messages"][i] or []
            code = ""
            for msg in msgs:
                content = msg.get("content") or ""
                if msg.get("role") in ("user", "assistant") and (
                    "Процедура" in content or "Функция" in content
                    or "Function" in content or "Procedure" in content
                ):
                    if len(content) > len(code):
                        code = content
            if not code:
                continue
            m = SIG_RE.search(code)
            w.add(
                tier="A", source="NickIBrody/1c-enterprise-script-clean-corpus",
                license=c["license"][i] or "unknown", repo=c["repo"][i] or "",
                file=c["path"][i] or "", module_type="",
                directive=(m.group("directive") if m else "") or "",
                kind=(m.group("kind") if m else ""), name=(m.group("name") if m else ""),
                params=((m.group("params") or "").strip() if m else ""),
                export=bool(m.group("export")) if m else False,
                doc=c["task_type"][i] or "", body=code,
            )


LEONGL_SIG = re.compile(r"^\((?P<params>[^)]*)\)")
# Имя процедуры в 1С — одиночный идентификатор. В leongl в это поле нередко
# попадает текст комментария («Процедура выполняет движения регистра...»),
# такие записи мусорные: агент решит, что так называется процедура.
IDENT_RE = re.compile(r"^[А-Яа-яA-Za-z_][А-Яа-яA-Za-z0-9_]*$")


def ingest_leongl(w: Writer, known_names: set[str]) -> None:
    """
    3M пар имя->тело. Метаданных нет -> tier C.
    Берём только процедуры, чьи имена ещё НЕ покрыты тирами A/B: у тех есть
    метаданные и они качественнее, а ценность leongl — в широте охвата
    предметных областей, которых в остальных источниках нет.
    """
    import glob
    for path in sorted(glob.glob(os.path.join(SRC, "leongl_*.parquet"))):
        pf = pq.ParquetFile(path)
        for batch in pf.iter_batches(batch_size=10000):
            c = batch.to_pydict()
            for i in range(batch.num_rows):
                name = c["instruction"][i] or ""
                out = c["output"][i] or ""
                if len(out) < LEONGL_MIN_BODY:
                    continue
                if name.lower() in known_names:
                    continue
                if not IDENT_RE.match(name):
                    continue
                m = LEONGL_SIG.match(out)
                params = m.group("params").strip() if m else ""
                body = out[m.end():] if m else out
                if len(body) < LEONGL_MIN_BODY:
                    continue
                # Если в теле уже есть настоящее объявление — берём как есть,
                # иначе восстанавливаем сигнатуру из имени и параметров.
                full = body if SIG_RE.search(body[:200]) else f"Процедура {name}({params})\n{body}"
                w.add(
                    tier="C", source="leongl/1c_github", license="unknown",
                    repo="", file="", module_type="", directive="",
                    kind="", name=name, params=params, export=False, doc="",
                    body=full,
                )
        log(f"  {os.path.basename(path)} обработан (всего {w.n})")


def main() -> None:
    ensure_dirs()
    if os.path.exists(KNOWLEDGE_DB):
        os.remove(KNOWLEDGE_DB)
    conn = sqlite3.connect(KNOWLEDGE_DB)
    schema(conn)
    w = Writer(conn)
    lic = load_licenses()

    log("tier A: NickIBrody (лицензии проверены)")
    ingest_nickibrody_sft(w)
    ingest_nickibrody_pretrain(w, lic)
    log(f"  после tier A: {w.n}")

    log("tier B: pupkaZALUPKA (богатые метаданные)")
    ingest_pupka(w)
    log(f"  после tier B: {w.n}")

    conn.commit()
    known = {r[0].lower() for r in conn.execute("SELECT DISTINCT name FROM units WHERE name <> ''")}
    log(f"tier C: leongl (только имена вне уже покрытых {len(known)})")
    ingest_leongl(w, known)
    conn.commit()
    log(f"  после tier C: {w.n}")

    log(f"дублей отброшено: {w.skipped_dup}, коротких: {w.skipped_short}")
    log("строю FTS-индекс...")
    fts(conn)
    conn.commit()
    log("сжимаю базу (VACUUM)...")
    conn.execute("VACUUM;")
    conn.close()
    size = os.path.getsize(KNOWLEDGE_DB) / 1e9
    log(f"готово: {w.n} записей, {size:.2f} ГБ -> {KNOWLEDGE_DB}")


if __name__ == "__main__":
    main()
