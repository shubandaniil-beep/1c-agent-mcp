#!/usr/bin/env python3
"""
bslkb — база знаний и валидатор для разработки на 1С:Предприятие 8.3.

Самодостаточный CLI: только стандартная библиотека Python 3.9+, никаких pip-зависимостей.
Всё работает локально, без сервера. Данные качаются один раз с GitHub Releases.

Команды:
  bootstrap        скачать корпус знаний и валидатор (идемпотентно)
  status           что установлено и в каком состоянии
  search <запрос>  найти примеры в корпусе (1.2M процедур реального кода)
  show <id>        полный текст найденной процедуры
  index            проиндексировать текущую 1С-конфигурацию
  find <запрос>    искать в текущей конфигурации (переиспользование кода)
  validate <путь>  проверить BSL-код валидатором (диагностики платформы 8.3)
"""
import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile

# --- Расположение данных -----------------------------------------------------
# Кэш вне папки плагина: плагин переустанавливается/обновляется, данные остаются.
CACHE = os.environ.get(
    "BSLKB_HOME", os.path.join(os.path.expanduser("~"), ".cache", "bslkb")
)
KNOWLEDGE_DB = os.path.join(CACHE, "knowledge.db")
PROJECTS_DIR = os.path.join(CACHE, "projects")
TOOLS_DIR = os.path.join(CACHE, "tools")
BSL_LS_DIR = os.path.join(TOOLS_DIR, "bsl-language-server")

# Корпус раздаётся через GitHub Releases: 2 ГБ на файл, безлимитный трафик,
# бесплатно для публичных репозиториев. Сейчас архив ~380 МБ, запас большой.
# Если корпус перерастёт лимит — переключите на Hugging Face (он для больших
# датасетов и потолка не имеет) через переменную окружения, код менять не нужно:
#   export BSLKB_CORPUS_URL="https://huggingface.co/datasets/<repo>/resolve/main/knowledge.db.gz"
CORPUS_URL = os.environ.get(
    "BSLKB_CORPUS_URL",
    "https://github.com/shubandaniil-beep/onec-bsl/releases/download/data-v1/knowledge.db.gz",
)
BSL_LS_VERSION = "1.0.7"
BSL_LS_BASE = f"https://github.com/1c-syntax/bsl-language-server/releases/download/v{BSL_LS_VERSION}"

BSL_EXT = (".bsl", ".os")
SKIP_DIRS = {".git", ".svn", "node_modules", "venv", ".venv", "__pycache__", ".idea"}


def err(msg):
    print(msg, file=sys.stderr)


# --- Установка ---------------------------------------------------------------
def _download(url, dest, label):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    err(f"Качаю {label}...")
    tmp = dest + ".part"

    state = {"last": -1}

    def hook(blocks, bs, total):
        if total <= 0:
            return
        pct = min(100, blocks * bs * 100 // total)
        # печатаем каждые 10%, но ровно один раз на отметку
        step = pct - pct % 10
        if step > state["last"]:
            state["last"] = step
            err(f"  {step}% из {total // 1_000_000} МБ")

    try:
        urllib.request.urlretrieve(url, tmp, reporthook=hook)
    except urllib.error.HTTPError as e:
        raise SystemExit(
            f"Не удалось скачать {label}: HTTP {e.code}\n  {url}\n"
            "Если релиз ещё не опубликован — соберите корпус локально:\n"
            "  python3 scripts/build_corpus.py"
        )
    os.replace(tmp, dest)


def bootstrap(force=False):
    os.makedirs(CACHE, exist_ok=True)
    os.makedirs(PROJECTS_DIR, exist_ok=True)

    if force or not os.path.exists(KNOWLEDGE_DB):
        gz = KNOWLEDGE_DB + ".gz"
        _download(CORPUS_URL, gz, "корпус знаний 1С (~700 МБ)")
        err("Распаковываю...")
        import gzip

        with gzip.open(gz, "rb") as fin, open(KNOWLEDGE_DB, "wb") as fout:
            shutil.copyfileobj(fin, fout, length=8 * 1024 * 1024)
        os.remove(gz)
        err("Корпус готов.")
    else:
        err("Корпус уже установлен.")

    if force or not _bsl_ls_binary():
        _install_bsl_ls()
    else:
        err("Валидатор уже установлен.")
    return 0


def _install_bsl_ls():
    plat = sys.platform
    name = {"darwin": "mac", "win32": "win"}.get(plat, "nix")
    url = f"{BSL_LS_BASE}/bsl-language-server_{name}.zip"
    zp = os.path.join(TOOLS_DIR, "bsl.zip")
    _download(url, zp, f"валидатор BSL для {name} (~170 МБ)")
    err("Распаковываю валидатор...")
    os.makedirs(BSL_LS_DIR, exist_ok=True)
    with zipfile.ZipFile(zp) as z:
        z.extractall(BSL_LS_DIR)
    os.remove(zp)
    b = _bsl_ls_binary()
    if not b:
        raise SystemExit("Валидатор распакован, но исполняемый файл не найден — "
                         f"проверьте содержимое {BSL_LS_DIR}")
    os.chmod(b, 0o755)
    # Бандл тащит свою JRE — ей тоже нужны права на запуск, иначе валидатор
    # стартует и падает.
    for root, dirs, files in os.walk(BSL_LS_DIR):
        if os.path.basename(root) in ("bin", "MacOS", "lib"):
            for f in files:
                p = os.path.join(root, f)
                if not f.endswith((".jar", ".txt", ".json", ".properties")):
                    try:
                        os.chmod(p, 0o755)
                    except OSError:
                        pass
    # снимаем карантин macOS, иначе Gatekeeper заблокирует запуск
    if plat == "darwin":
        subprocess.run(["xattr", "-dr", "com.apple.quarantine", BSL_LS_DIR],
                       capture_output=True)
    err("Валидатор готов.")


def _bsl_ls_binary():
    """
    Ищем строго по имени, без проверки X_OK: zipfile в Python не сохраняет
    бит исполняемости, поэтому сразу после распаковки файл не executable.
    Права выставляются отдельно в _install_bsl_ls().
    """
    if not os.path.isdir(BSL_LS_DIR):
        return None
    for root, dirs, files in os.walk(BSL_LS_DIR):
        for f in files:
            if f in ("bsl-language-server", "bsl-language-server.exe"):
                return os.path.join(root, f)
    return None


# --- Проект ------------------------------------------------------------------
def project_root():
    return os.path.abspath(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())


def project_db(root=None):
    root = root or project_root()
    import hashlib

    h = hashlib.sha1(root.encode()).hexdigest()[:10]
    base = re.sub(r"\W+", "_", os.path.basename(root.rstrip(os.sep))) or "project"
    os.makedirs(PROJECTS_DIR, exist_ok=True)
    return os.path.join(PROJECTS_DIR, f"{base}-{h}.db")


SIG = re.compile(
    r"^[ \t]*(?:&(?P<directive>[А-Яа-яA-Za-z]+)[ \t]*\r?\n)?[ \t]*"
    r"(?P<kind>Процедура|Функция|Procedure|Function)[ \t]+"
    r"(?P<name>[А-Яа-яA-Za-z0-9_]+)[ \t]*\((?P<params>[^)]*)\)"
    r"(?P<export>[ \t]*(?:Экспорт|Export))?",
    re.MULTILINE,
)


def cmd_index(args):
    root = args.path and os.path.abspath(args.path) or project_root()
    if not os.path.isdir(root):
        err(f"Нет такой папки: {root}")
        return 1
    db = project_db(root)
    if os.path.exists(db):
        os.remove(db)
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE units (id INTEGER PRIMARY KEY, file TEXT, kind TEXT, name TEXT,
                            name_split TEXT, params TEXT, export INTEGER,
                            directive TEXT, body TEXT);
        CREATE VIRTUAL TABLE fts USING fts5(name_split, params, body,
            tokenize='unicode61 remove_diacritics 2');
        CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);
        """
    )
    cur = conn.cursor()
    nf = nu = 0
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for fn in files:
            if not fn.lower().endswith(BSL_EXT):
                continue
            full = os.path.join(dirpath, fn)
            try:
                text = open(full, encoding="utf-8-sig", errors="ignore").read()
            except OSError:
                continue
            nf += 1
            ms = list(SIG.finditer(text))
            for i, m in enumerate(ms):
                end = ms[i + 1].start() if i + 1 < len(ms) else len(text)
                body = text[m.start():end].rstrip()
                cur.execute(
                    "INSERT INTO units (file, kind, name, name_split, params, export,"
                    " directive, body) VALUES (?,?,?,?,?,?,?,?)",
                    (os.path.relpath(full, root), m.group("kind"), m.group("name"),
                     camel_split(m.group("name")),
                     (m.group("params") or "").strip(), 1 if m.group("export") else 0,
                     m.group("directive") or "", body),
                )
                nu += 1
    conn.commit()
    cur.execute("INSERT INTO fts(rowid, name_split, params, body) "
                "SELECT id, name_split, params, body FROM units")
    cur.execute("INSERT INTO meta VALUES ('root',?),('files',?),('units',?)",
                (root, str(nf), str(nu)))
    conn.commit()
    conn.close()
    print(f"Проиндексировано: {nf} файлов, {nu} процедур/функций")
    print(f"Конфигурация: {root}")
    if nu == 0:
        print("\nВ папке нет .bsl-файлов. Если конфигурация пока пустая — это нормально.")
        print("Если нет — выгрузите её в текст: Конфигуратор → Выгрузить конфигурацию в файлы,")
        print("или 1C:EDT (проект в формате EDT уже содержит .bsl).")
    return 0


CAMEL = re.compile(r"(?<=[а-яёa-z0-9])(?=[А-ЯЁA-Z])")


def camel_split(name):
    """
    ПроверитьЗаполнение -> "ПроверитьЗаполнение Проверить Заполнение".
    В 1С имена — слитный CamelCase, а ищут обычными словами; без разбиения
    запрос «проверить заполнение» не находит ПроверитьЗаполнение.
    """
    if not name:
        return ""
    parts = CAMEL.sub(" ", name)
    return f"{name} {parts}" if parts != name else name


def fts_query(raw, mode="and"):
    """
    Сначала пробуем AND (все слова) — это даёт точные попадания.
    Если пусто, вызывающий повторяет с OR: лучше нерелевантное, чем ничего.
    """
    toks = re.findall(r"[\w]+", raw, re.UNICODE)
    if not toks:
        return '""'
    joiner = " AND " if mode == "and" else " OR "
    return joiner.join(f'"{t}"' for t in toks)


# Веса колонок для bm25: совпадение в ИМЕНИ процедуры важнее, чем где-то в теле.
# Порядок колонок FTS: name, params, doc, body, module_type
BM25_W = "10.0, 2.0, 4.0, 1.0, 1.0"


def cmd_find(args):
    db = project_db()
    if not os.path.exists(db):
        err("Конфигурация не проиндексирована. Сначала: bslkb.py index")
        return 1
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    sql = """SELECT u.id, u.file, u.kind, u.name, u.params, u.export,
                    snippet(fts, 2, '>>', '<<', '...', 20) s
             FROM fts JOIN units u ON u.id = fts.rowid
             WHERE fts MATCH ? ORDER BY bm25(fts, 10.0, 2.0, 1.0) LIMIT ?"""
    rows = conn.execute(sql, (fts_query(args.query, "and"), args.limit)).fetchall()
    if not rows:
        rows = conn.execute(sql, (fts_query(args.query, "or"), args.limit)).fetchall()
    if not rows:
        print("В этой конфигурации ничего похожего нет — код придётся писать с нуля.")
        print("Сначала посмотрите образец в корпусе:  bslkb.py search " + repr(args.query))
        return 0
    print(f"Найдено в текущей конфигурации ({len(rows)}):\n")
    for r in rows:
        print(f"  {r['kind']} {r['name']}({r['params']}){' Экспорт' if r['export'] else ''}")
        print(f"    {r['file']}")
        print(f"    ...{r['s']}...\n")
    return 0


# --- Корпус ------------------------------------------------------------------
def _need_corpus():
    if not os.path.exists(KNOWLEDGE_DB):
        err("Корпус не установлен. Выполните: bslkb.py bootstrap")
        sys.exit(1)


def cmd_search(args):
    _need_corpus()
    conn = sqlite3.connect(f"file:{KNOWLEDGE_DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    where = "units_fts MATCH ?"
    if args.licensed:
        where += " AND u.tier = 'A'"
    sql = f"""SELECT u.id, u.tier, u.license, u.repo, u.module_type, u.directive,
                     u.kind, u.name, u.params, u.export, u.reuse, u.body_len,
                     snippet(units_fts, 3, '>>', '<<', '...', 20) s
              FROM units_fts JOIN units u ON u.id = units_fts.rowid
              WHERE {where}
              ORDER BY bm25(units_fts, {BM25_W}), u.reuse DESC LIMIT ?"""
    rows = conn.execute(sql, [fts_query(args.query, "and"), args.limit]).fetchall()
    if not rows:  # ни одного документа со всеми словами — ослабляем до OR
        rows = conn.execute(sql, [fts_query(args.query, "or"), args.limit]).fetchall()
    if not rows:
        print("Ничего не найдено. Попробуйте другие слова (имена в 1С обычно русские).")
        return 0
    print(f"Примеры из корпуса ({len(rows)}):\n")
    for r in rows:
        head = f"#{r['id']} {r['kind'] or 'Процедура'} {r['name']}({r['params']})"
        meta = []
        if r["module_type"]:
            meta.append(r["module_type"])
        if r["directive"]:
            meta.append("&" + r["directive"])
        if r["export"]:
            meta.append("Экспорт")
        if r["reuse"] and r["reuse"] > 1:
            meta.append(f"встречается в {r['reuse']} репозиториях")
        print(f"  {head}")
        if meta:
            print(f"    [{', '.join(meta)}]")
        src = r["repo"] or r["license"]
        print(f"    tier {r['tier']} · лицензия {r['license']}" + (f" · {r['repo']}" if r["repo"] else ""))
        print(f"    ...{r['s']}...")
        print(f"    полный текст:  bslkb.py show {r['id']}\n")
    return 0


def cmd_show(args):
    _need_corpus()
    conn = sqlite3.connect(f"file:{KNOWLEDGE_DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    r = conn.execute("SELECT * FROM units WHERE id=?", (args.id,)).fetchone()
    if not r:
        err(f"Нет записи #{args.id}")
        return 1
    print(f"# tier {r['tier']} · лицензия {r['license']} · источник {r['source']}")
    if r["repo"]:
        print(f"# репозиторий {r['repo']} {r['file'] or ''}")
    if r["module_type"]:
        print(f"# тип модуля: {r['module_type']}")
    if r["doc"]:
        print(f"# {r['doc']}")
    print()
    print(r["body"])
    return 0


# --- Валидация ---------------------------------------------------------------
NEW_RE = re.compile(r"\bНовый\s+([А-Яа-яЁёA-Za-z][А-Яа-яЁёA-Za-z0-9_]*)", re.UNICODE)


def check_invented_types(paths):
    """
    Ловит выдуманные объекты платформы по корпусу реального кода.

    Линтер этого НЕ умеет — проверено: «Новый ПочтовыйКлиент» он пропускает молча.
    Зато в 638k процедур настоящего кода несуществующий объект не встречается
    ни разу, а настоящий — сотни раз. Это и есть критерий.
    """
    if not os.path.exists(KNOWLEDGE_DB):
        return []
    conn = sqlite3.connect(f"file:{KNOWLEDGE_DB}?mode=ro", uri=True)
    try:
        conn.execute("SELECT 1 FROM known_types LIMIT 1")
    except sqlite3.OperationalError:
        return []  # старый корпус без таблицы типов
    findings = []
    for p in paths:
        try:
            text = open(p, encoding="utf-8-sig", errors="ignore").read()
        except OSError:
            continue
        for m in NEW_RE.finditer(text):
            t = m.group(1)
            row = conn.execute("SELECT n FROM known_types WHERE name=?", (t,)).fetchone()
            n = row[0] if row else 0
            if n == 0:
                line = text.count("\n", 0, m.start()) + 1
                findings.append((p, line, "Error", t, n))
            elif n <= 2:
                line = text.count("\n", 0, m.start()) + 1
                findings.append((p, line, "Warning", t, n))
    conn.close()
    return findings


def _bsl_files(target):
    if os.path.isfile(target):
        return [target]
    out = []
    for root, dirs, files in os.walk(target):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        out += [os.path.join(root, f) for f in files if f.lower().endswith(BSL_EXT)]
    return out


def cmd_validate(args):
    binary = _bsl_ls_binary()
    if not binary:
        err("Валидатор не установлен. Выполните: bslkb.py bootstrap")
        return 1
    target = os.path.abspath(args.path or project_root())
    if os.path.isfile(target):
        srcdir = os.path.dirname(target)
        only = os.path.basename(target)
    else:
        srcdir, only = target, None

    out_dir = os.path.join(CACHE, "reports")
    os.makedirs(out_dir, exist_ok=True)
    proc = subprocess.run(
        [binary, "--analyze", "--srcDir", srcdir, "--reporter", "json"],
        capture_output=True, text=True, cwd=out_dir,
    )
    report = os.path.join(out_dir, "bsl-json.json")
    if not os.path.exists(report):
        err("Валидатор не создал отчёт.")
        err(proc.stderr[-1500:])
        return 1
    data = json.load(open(report, encoding="utf-8"))
    os.remove(report)

    total = 0
    shown = 0
    for fi in data.get("fileinfos", []):
        # путь приходит как file:///... с процентным кодированием кириллицы
        raw = fi.get("path") or ""
        path = urllib.parse.unquote(urllib.parse.urlparse(raw).path or raw)
        path = os.path.realpath(path)
        if only and os.path.basename(path) != only:
            continue
        diags = fi.get("diagnostics", [])
        if not diags:
            continue
        real_src = os.path.realpath(srcdir)
        rel = os.path.relpath(path, real_src) if path.startswith(real_src) else path
        # Deprecated* показываем всегда, хотя платформа метит их как Information:
        # устаревшая конструкция 8.3 — это то, что обязательно надо исправить.
        def important(d):
            return (d.get("severity") in ("Error", "Warning")
                    or "Deprecated" in (d.get("code") or ""))

        errors = [d for d in diags if important(d)]
        rest = [d for d in diags if not important(d)]
        ordered = errors + (rest if args.all else [])
        if not ordered:
            continue
        print(f"\n{rel}")
        for d in ordered:
            line = (d.get("range", {}).get("start", {}).get("line", 0)) + 1
            print(f"  {d.get('severity','?'):11} строка {line:<5} {d.get('code')}: {d.get('message')}")
            shown += 1
        total += len(diags)

    # Вторая проверка: несуществующие объекты платформы. Линтер их не ловит.
    invented = check_invented_types(_bsl_files(target))
    if invented:
        print("\nВыдуманные объекты платформы (нет в 638k процедур реального кода):")
        base = os.path.realpath(srcdir)
        for p, line, sev, t, n in invented:
            rp = os.path.realpath(p)
            rel = os.path.relpath(rp, base) if rp.startswith(base) else rp
            if n == 0:
                print(f"  Error       строка {line:<5} «Новый {t}» — такого объекта не существует")
            else:
                print(f"  Warning     строка {line:<5} «Новый {t}» — встречается всего {n} раз, проверьте")
            print(f"              {rel}")
        print("  Найдите верное имя:  bslkb.py search \"<что нужно сделать>\"")

    if shown == 0 and not invented:
        print("Замечаний нет — код проходит проверку платформы 8.3.")
    elif shown:
        hidden = total - shown
        tail = f" (ещё {hidden} рекомендаций, покажет --all)" if hidden > 0 and not args.all else ""
        print(f"\nВсего замечаний линтера: {shown}{tail}")
    return 0


def cmd_status(args):
    print(f"Кэш:      {CACHE}")
    if os.path.exists(KNOWLEDGE_DB):
        conn = sqlite3.connect(f"file:{KNOWLEDGE_DB}?mode=ro", uri=True)
        n = conn.execute("SELECT COUNT(*) FROM units").fetchone()[0]
        tiers = dict(conn.execute("SELECT tier, COUNT(*) FROM units GROUP BY tier").fetchall())
        gb = os.path.getsize(KNOWLEDGE_DB) / 1e9
        print(f"Корпус:   {n:,} процедур, {gb:.2f} ГБ  {tiers}")
    else:
        print("Корпус:   НЕ УСТАНОВЛЕН (bslkb.py bootstrap)")
    print(f"Валидатор: {'установлен' if _bsl_ls_binary() else 'НЕ УСТАНОВЛЕН (bslkb.py bootstrap)'}")
    root = project_root()
    db = project_db(root)
    print(f"Проект:   {root}")
    if os.path.exists(db):
        conn = sqlite3.connect(db)
        meta = dict(conn.execute("SELECT k, v FROM meta").fetchall())
        print(f"          проиндексирован: {meta.get('files')} файлов, {meta.get('units')} процедур")
    else:
        print("          НЕ проиндексирован (bslkb.py index)")
    return 0


def main():
    p = argparse.ArgumentParser(prog="bslkb", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("bootstrap", help="скачать корпус и валидатор")
    b.add_argument("--force", action="store_true")
    b.set_defaults(func=lambda a: bootstrap(a.force))

    sub.add_parser("status", help="что установлено").set_defaults(func=cmd_status)

    s = sub.add_parser("search", help="искать примеры в корпусе")
    s.add_argument("query")
    s.add_argument("-n", "--limit", type=int, default=8)
    s.add_argument("--licensed", action="store_true",
                   help="только tier A (проверенные permissive-лицензии)")
    s.set_defaults(func=cmd_search)

    sh = sub.add_parser("show", help="полный текст процедуры из корпуса")
    sh.add_argument("id", type=int)
    sh.set_defaults(func=cmd_show)

    i = sub.add_parser("index", help="проиндексировать конфигурацию")
    i.add_argument("path", nargs="?")
    i.set_defaults(func=cmd_index)

    f = sub.add_parser("find", help="искать в текущей конфигурации")
    f.add_argument("query")
    f.add_argument("-n", "--limit", type=int, default=10)
    f.set_defaults(func=cmd_find)

    v = sub.add_parser("validate", help="проверить код валидатором 8.3")
    v.add_argument("path", nargs="?")
    v.add_argument("--all", action="store_true", help="показать и Information")
    v.set_defaults(func=cmd_validate)

    a = p.parse_args()
    sys.exit(a.func(a))


if __name__ == "__main__":
    main()
