"""sqlguard: the words of a query, SQLite, the limits, the log and the
command. ``test_sqlguard_postgres`` has the same for PostgreSQL."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import random
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from atlas.errors import AtlasError
from atlas.mcp import McpClient
from atlas.pii import Personal
from atlas.redact import Redactor
from atlas.systems import agent_engineering_concepts as aec
from atlas.systems import agentgate_audit as audit
from atlas.systems import sqlguard as sg
from atlas.systems import sqlguard_check as check
from atlas.systems.sqlguard_check import (POSTGRES, SQLITE, QueryRefused,
                                          checked, read)

ROOT = Path(__file__).resolve().parent.parent


class TestTheWords(unittest.TestCase):
    def refused(self, sql: str, dialect: str = SQLITE) -> str:
        with self.assertRaises(QueryRefused) as caught:
            checked(sql, dialect)
        return caught.exception.kind

    def test_what_reads(self):
        for sql in ("select 1", "SELECT 1 ;; ", "with a as (select 1) select "
                    "* from a", "values (1), (2)", "(select 1) union select 2",
                    "select replace(name, 'a', 'b') from t",
                    "select 'drop table x; --'", 'select "drop", "a;b" from t',
                    "select 1 -- drop table x", "select 1 /* ; alter */",
                    "select case when a then b end from t",
                    "select dropped, updated_at, created from t"):
            for dialect in (SQLITE, POSTGRES):
                with self.subTest(sql, dialect=dialect):
                    checked(sql, dialect)

    def test_what_does_not(self):
        for sql, kind in (
                ("drop table t", "changes data"), ("DrOp table t",
                                                   "changes data"),
                ("alter table t add x", "changes data"),
                ("select 1 from t where drop", "changes data"),
                ("with x as (insert into t values (1) returning *) select * "
                 "from x", "changes data"),
                ("select * into y from t", "changes data"),
                ("select * from t for update", "changes data"),
                ("replace into t values (1)", "changes data"),
                ("select drop (1)", "changes data"),
                ("select 1 from t where update(x)", "changes data"),
                ("truncate t", "changes data"), ("vacuum", "changes data"),
                ("select 1; select 2", "two statements"),
                ("select 1;drop table t", "two statements"),
                ("select 1/**/;/**/select 2", "two statements"),
                ("explain select 1", "not a query"),
                ("set x = 1", "not a query"), ("begin", "not a query"),
                ("()", "not a query"), ("table t", "not a query"),
                ("", "unreadable"), (" \n", "unreadable"),
                ("select 'a", "unreadable"), ('select "a', "unreadable"),
                ("select 1 /* a", "unreadable"),
                ("select\u00a01", "unreadable"), ("select 1\0", "unreadable"),
                ("select '" + "a" * 20_000 + "'", "unreadable"),
                ("select \u200b1", "unreadable")):
            for dialect in (SQLITE, POSTGRES):
                with self.subTest(sql[:40], dialect=dialect):
                    self.assertEqual(self.refused(sql, dialect), kind)

    def test_a_refusal_names_the_word(self):
        for sql, words in (
                ("with x as (insert into t values (1)) select 1",
                 "INSERT is not allowed: this only reads. If it is the name "
                 "of a column, write \"insert\""),
                ("DROP table t", "DROP is not allowed: this only reads")):
            with self.assertRaises(QueryRefused) as caught:
                checked(sql, SQLITE)
            self.assertEqual(caught.exception.reason, words)

    def test_where_the_two_databases_differ(self):
        """A text that one of them reads as a comment or a string, and the
        other as a command."""
        for sql, sqlite, postgres in (
                ("select 1 /* a /* b */ , drop */", "changes data", ""),
                (r"select E'\'; drop table t; --'", "two statements", ""),
                (r"select e '\'; drop table t; --'", "two statements",
                 "two statements"),
                ("select $$ ; drop $$", "two statements", ""),
                ("select $a$ $$ ; drop $a$", "two statements", ""),
                ("select [a;drop] from t", "", "two statements"),
                ("select `a;drop` from t", "", "two statements"),
                ("select 1 -- a\rdrop", "", "changes data"),
                ('select U&"\\0070g_sleep"(1)', "unreadable", "unreadable"),
                ("select $a$ x", "", "unreadable")):
            for dialect, kind in ((SQLITE, sqlite), (POSTGRES, postgres)):
                with self.subTest(sql, dialect=dialect):
                    if kind:
                        self.assertEqual(self.refused(sql, dialect), kind)
                    else:
                        checked(sql, dialect)

    def test_what_runs_is_what_was_read(self):
        query = checked(" select/*x*/a,'it''s' , 5e3 from t -- drop\n;", SQLITE)
        self.assertEqual(query.sql, "select a,'it''s' , 5e3 from t")
        self.assertEqual(query.shape, "select a,?, ... from t")
        self.assertEqual(query.hash, hashlib.sha256(
            query.sql.encode()).hexdigest())
        for sql in ("select a.\"b\"\"c\", [d], `e` from t where x>=-.5e-3",
                    "select 0xFF, 1_000, a||b"):
            self.assertEqual("".join(t.text for t in read(sql, SQLITE)), sql)

    def test_the_functions_it_names(self):
        query = checked('select pg_catalog . "Pg_Sleep" (1), COUNT(*), a.b '
                        'from t where a in (1)', POSTGRES)
        self.assertEqual(query.calls, (("pg_catalog", "Pg_Sleep"), (
            "", "count"), ("", "in")))

    def test_a_mark_becomes_its_value(self):
        values = {"[NAME_1]": "O'Hara", "[X_1]": "a\\b"}.get
        self.assertEqual(checked("select '[NAME_1]', '[NAME_2]'", SQLITE,
                                 values).sql,
                         "select 'O''Hara', '[NAME_2]'")
        with self.assertRaises(QueryRefused):
            checked("select '[X_1]'", SQLITE, values)

    def test_short_names(self):
        query = checked("select * from orders o join lines as l on 1 join "
                        "\"orders\" p, t where x", SQLITE)
        self.assertEqual(query.aliases(["Orders", "lines", "t"]), {
            "o": {"Orders"}, "l": {"lines"}, "p": {"Orders"}})

    def test_a_limit_that_ends_the_reading(self):
        for sql, rows in (
                ("select * from t limit 5", 5),
                ("select lower(a) from t limit 5 offset 7", 12),
                ("select a from t limit 7, 5", 12),
                ("select a from t limit 0", 1),
                ("select a from t where b limit 5", 0),
                ("select a from t order by b limit 5", 0),
                ("select distinct a from t limit 5", 0),
                ("select count(*) from t limit 5", 0),
                ("select a from t limit 5 + 5", 0),
                ("select a from t limit x", 0), ("select a from t", 0),
                ("select (select a from t limit 5) from t", 0)):
            with self.subTest(sql):
                self.assertEqual(checked(sql, SQLITE).first_rows, rows)


#: Pieces of queries, and of what makes one text look like another.
_PIECES = """select 1|select a from t|drop table t|delete from t|insert into t
values(9)|update t set a=7|with x as (delete from t returning a) select * from
x|with y as (select 1) delete from t|with y as (select 1) insert into t
values(2)|with y as (select 1) replace into t values(3)|with y as (select 1)
update t set a=5|create table q(a int)|replace into t values(3)|union select a from t|where a in (select a
from t)|'|\"|`|[|]|--|/*|*/|;|$$|$1|E'|\\|x'00'|(|)|,|as|values(1)|::text|t|/*/|
*/*|"drop"|lower('x')|{|#|:a|?""".replace("\n", " ").split("|") + ["\n", "\r"]


def written_by(seed: int, count: int) -> tuple[int, list[str]]:
    """Twisted queries, of which each that passes the words is run where it
    could write. How many ran, and those that did write."""
    rng, ran, wrote = random.Random(seed), 0, []
    with contextlib.closing(sqlite3.connect(":memory:", isolation_level=None)
                            ) as line:
        line.executescript("CREATE TABLE t(a int); INSERT INTO t VALUES(1);")
        before = line.total_changes
        for _ in range(count):
            text = "".join(rng.choice(_PIECES) + rng.choice((" ", " ", ""))
                           for _ in range(rng.randint(1, 7)))
            try:
                query = checked(text, SQLITE)
                line.execute(query.sql).fetchall()
            except (QueryRefused, sqlite3.Error, sqlite3.Warning):
                pass
            else:
                ran += 1
            names = [n for n, in line.execute("SELECT name FROM "
                                              "sqlite_master")]
            if line.total_changes != before or names != ["t"]:
                wrote.append(text)
                break
    return ran, wrote


class TestNothingIsWritten(unittest.TestCase):
    def test_what_passes_the_words_writes_nothing(self):
        ran, wrote = written_by(1, 30_000)
        self.assertEqual(wrote, [])
        self.assertGreater(ran, 200)

    def test_and_this_would_notice(self):
        for word in ({"delete"}, {"update"}, {"insert", "into"}):
            with mock.patch.object(check, "CHANGES",
                                   check.CHANGES - word), \
                    mock.patch.object(check, "BOTH", frozenset()):
                self.assertTrue(written_by(1, 60_000)[1], word)


class Shop(unittest.TestCase):
    """A file with 400 customers, 6,000 orders and 120,000 clicks."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.folder = Path(os.path.realpath(tempfile.mkdtemp()))
        cls.path = cls.folder / "a shop?#.db"
        if os.name == "nt":
            cls.path = cls.folder / "a shop#.db"
        aec.write_shop(cls.path, 7)
        with contextlib.closing(sqlite3.connect(cls.path)) as line:
            line.executescript(
                "CREATE VIEW pay AS SELECT * FROM salaries;"
                "CREATE TABLE odd(\"a \"\"b\" TEXT, raw BLOB, n INTEGER);"
                "INSERT INTO odd VALUES('x', x'00ff', 9223372036854775807),"
                "(NULL, 1e999, 3);")

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.folder, ignore_errors=True)

    def guard(self, hide=("salaries",), **more) -> sg.Guard:
        return sg.Guard(sg.SQLite(self.path, hide), **more)

    def why(self, sql: str, guard: sg.Guard | None = None) -> str:
        with self.assertRaises(QueryRefused) as caught:
            (guard or self.guard()).ask(sql)
        return f"{caught.exception.kind}: {caught.exception.reason}"


class TestSQLite(Shop):
    def test_an_answer(self):
        self.assertEqual(self.guard().ask(
            "select id, city from customers where id = 1"),
            {"columns": ["id", "city"], "rows": [[1, "Oslo"]]})
        self.assertEqual(self.guard().ask("select * from odd")["rows"], [
            ["x", "(2 bytes)", "9223372036854775807"], [None, "inf", 3]])

    def test_what_is_hidden(self):
        for sql in ("select * from salaries", "select * from pay",
                    "select (select max(amount) from Salaries)",
                    "select 1 where exists (select 1 from salaries)"):
            self.assertIn("hidden: the table salaries", self.why(sql))
        for sql in ("select * from sqlite_master",
                    "select * from sqlite_schema",
                    "select * from pragma_table_info('orders')"):
            self.assertRegex(self.why(sql), "hidden|mistaken|not allowed")
        guard = self.guard()
        self.assertNotIn("salaries", guard.tables())
        self.assertIn("id INTEGER", guard.tables()["orders"])
        with self.assertRaisesRegex(AtlasError, "no table 'nope'"):
            self.guard(["nope"])

    def test_nothing_can_be_written(self):
        """Straight at the database, past the words."""
        before = self.path.read_bytes()
        base = sg.SQLite(self.path)
        for sql in ("delete from orders", "create table x(a)",
                    "attach ':memory:' as m", "pragma query_only = off",
                    "create temp table x(a)"):
            with self.subTest(sql), self.assertRaises(QueryRefused):
                with base._reading(1.0) as (line, _):
                    line.execute(sql)
        with contextlib.closing(base._open()) as line:
            line.execute("pragma query_only = off")
            with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                line.execute("delete from orders")
        self.assertEqual(self.path.read_bytes(), before)

    def test_how_much_it_would_go_through(self):
        guard = self.guard(limit=10 ** 12)
        for sql, rows, table in (
                ("select count(*) from orders", 6000, "orders"),
                ("select * from orders where id = 5", 1, "orders"),
                ("select * from orders where customer_id = 5", 10, "orders"),
                ("select * from clicks limit 3", 3, "clicks"),
                ("select * from clicks c limit 3", 3, "clicks"),
                ("select page from clicks where page = 'x' limit 3", 120_000,
                 "clicks"),
                ("select count(*) from customers a, customers b", 160_000,
                 "customers"),
                ("select c.city, sum(o.total) from customers c join orders o "
                 "on o.customer_id = c.id group by 1", 6000, "orders"),
                ("select (select count(*) from orders o where o.customer_id "
                 "= c.id) from customers c", 4000, "orders"),
                ("select count(*) from (select page from clicks)", 120_000,
                 "clicks"),
                ("select max(id) from clicks", 1, "clicks"),
                ("select max(page) from clicks", 120_000, "clicks"),
                ("select max(id) from clicks where page = 'x'", 120_000,
                 "clicks"),
                ("select 1", 1, "")):
            with self.subTest(sql):
                plan = guard.check(sql)[1]
                self.assertEqual((plan.rows, plan.table), (rows, table))

    def test_the_limit_is_where_it_says(self):
        with contextlib.closing(sqlite3.connect(self.path)) as line:
            line.executescript(
                "CREATE TABLE IF NOT EXISTS edge(n); DELETE FROM edge;"
                "INSERT INTO edge SELECT id FROM clicks LIMIT 100000;")
        guard = self.guard()
        self.assertEqual(guard.check("select max(n) from edge")[1].rows,
                         100_000)
        with contextlib.closing(sqlite3.connect(self.path)) as line:
            line.executescript("INSERT INTO edge VALUES (0);")
        self.assertIn("about 100,001 rows of edge", self.why(
            "select max(n) from edge"))

    def test_a_refusal_says_what_would_help(self):
        self.assertEqual(self.why("select sum(total) from orders", self.guard(
            limit=100)), "too large: it would go through about 6,000 rows of "
            "orders, and the limit is 100. Narrow it with WHERE on id or "
            "customer_id, which the table is indexed by, or ask for less "
            "with LIMIT")
        self.assertIn("mistaken: SQLite says: no such column: nope",
                      self.why("select nope from orders"))

    def test_it_ends_in_time(self):
        started = time.monotonic()
        self.assertIn("too slow", self.why(
            "with recursive c(x) as (select 1 union all select x + 1 from c) "
            "select count(*) from c", self.guard(seconds=0.4)))
        self.assertLess(time.monotonic() - started, 5)

    def test_functions_that_reach_out(self):
        self.assertRegex(self.why("select load_extension('x')"),
                         "not allowed|mistaken")
        self.assertRegex(self.why("select readfile('/etc/passwd')"),
                         "not allowed|mistaken")

    def test_no_more_than_was_asked_for(self):
        told = self.guard(rows=3).ask("select id from orders order by id")
        self.assertEqual(told["rows"], [[1], [2], [3]])
        self.assertIn("first 3 rows", told["note"])
        self.assertNotIn("note", self.guard(rows=3).ask(
            "select id from orders where id < 4"))
        told = self.guard().ask("select printf('%.*c', 5000, 'x') from "
                                "orders where id < 60")
        self.assertIn("(5,000 characters)", told["rows"][0][0])
        self.assertLess(len(json.dumps(told)), 70_000)
        self.assertIn("there are more", told["note"])

    def test_what_is_not_a_database(self):
        bad = self.folder / "x.txt"
        bad.write_text("hello" * 500, encoding="utf-8")
        with self.assertRaisesRegex(AtlasError, "cannot be read"):
            sg.SQLite(bad)
        with self.assertRaisesRegex(AtlasError, "there is no file"):
            sg.SQLite(self.folder / "none")


class TestPeople(Shop):
    def told(self, sql: str, people: Personal | None = None) -> list:
        return self.guard(people=people or Personal()).ask(sql)["rows"]

    def test_marks_in_place_of_people(self):
        self.assertEqual(self.told(
            "select id, name, email, city from customers where id = 1"),
            [[1, "[NAME_1]", "[EMAIL_1]", "Oslo"]])

    def test_a_name_under_another_name(self):
        """SQLite does not say where a column came from, so any text may be
        somebody's, unless it is a plain column under its own name."""
        for sql in ("select name as town from customers where id = 1",
                    "select upper(name) from customers where id = 1",
                    "select name || ' ' || email as x from customers where "
                    "id = 1", "select max(name) from customers",
                    "select x from (select name as x from customers) where "
                    "x like 'Ada%'"):
            with self.subTest(sql):
                [[value]] = self.told(sql)
                self.assertRegex(value, r"^\[TEXT_1\]$")

    def test_what_is_nobodys_is_shown(self):
        self.assertEqual(self.told("select city || '!', length(city) from "
                                   "customers where id = 1"), [["Oslo!", 4]])
        self.assertEqual(self.told("select count(name) from customers"),
                         [[400]])

    def test_a_mark_can_be_asked_about(self):
        people = Personal()
        self.told("select email from customers where id = 1", people)
        self.assertEqual(self.told("select id from customers where email = "
                                   "'[EMAIL_1]'", people), [[1]])

    def test_without_it_all_is_shown(self):
        self.assertEqual(self.guard().ask("select name from customers where "
                                          "id = 1")["rows"], [["Ada Park"]])


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


class TestTheGuard(Shop):
    def test_a_passing_fault_is_tried_three_times(self):
        for faults, tries, ok in ((2, 3, True), (3, 3, False)):
            waits: list[float] = []
            guard = self.guard(sleep=waits.append)
            real, left = guard.database.plan, [faults]

            def plan(*given):
                if left[0]:
                    left[0] -= 1
                    raise sg.Passing("busy")
                return real(*given)
            with mock.patch.object(guard.database, "plan", side_effect=plan
                                   ) as asked:
                if ok:
                    guard.ask("select 1")
                else:
                    self.assertIn("away: the database did not answer, and it "
                                  "was asked 3 times", self.why("select 1",
                                                                guard))
                self.assertEqual(asked.call_count, tries)
            self.assertEqual([round(w, 3) for w in waits], [0.1, 0.3])

    def test_no_try_begins_after_the_time(self):
        guard = self.guard(seconds=0.05)
        with mock.patch.object(guard.database, "plan",
                               side_effect=sg.Passing("busy")) as asked:
            self.assertIn("asked 1 times", self.why("select 1", guard))
            self.assertEqual(asked.call_count, 1)

    def test_a_file_that_is_being_written(self):
        """What SQLite itself says when another program has it."""
        base = sg.SQLite(self.path)
        with contextlib.closing(sqlite3.connect(
                self.path, isolation_level=None)) as other:
            other.execute("BEGIN EXCLUSIVE")
            with self.assertRaises(sg.Passing):
                with base._reading(1.0) as (line, _):
                    line.execute("select * from orders").fetchone()
            other.execute("ROLLBACK")

    def test_more_than_three_tries_are_not_to_be_had(self):
        for tries in (0, 4):
            with self.assertRaisesRegex(AtlasError, "between 1 and 3"):
                self.guard(backoff=sg.Backoff(tries=tries))

    def test_an_answer_is_kept(self):
        clock = Clock()
        guard = self.guard(cache=sg.MemoryCache(clock=clock))
        with mock.patch.object(guard.database, "run",
                               wraps=guard.database.run) as ran:
            for later, count, kept in ((0, 1, False), (299, 1, True),
                                       (300, 2, False)):
                clock.now = 1000.0 + later
                told = guard.ask("select count(*) from orders")
                self.assertEqual((ran.call_count, "age_seconds" in told,
                                  told["rows"]), (count, kept, [[6000]]))
            guard.ask("select /* x */ count(*)\nfrom orders")
            guard.ask("select  /* y */ count(*) from orders;")
            self.assertEqual(ran.call_count, 2, "how it is spaced makes no "
                                                "difference")

    def test_what_is_kept_is_still_checked(self):
        cache = sg.MemoryCache()
        sql = "select amount from salaries"
        self.guard([], cache=cache).ask(sql)
        self.assertIn("hidden", self.why(sql, self.guard(cache=cache)))

    def test_the_cache_does_not_grow(self):
        cache = sg.MemoryCache(most=2)
        for key in "abc":
            cache.put(key, key)
        self.assertEqual([cache.get(k) for k in "abc"], [None, "b", "c"])

    def test_the_log(self):
        log = audit.AuditLog(self.folder / f"{self.id()}.jsonl", Redactor())
        guard = self.guard(log=log, people=Personal())
        sql = "select id from customers where email = 'p7@mail.example'"
        for text in (sql, sql, "drop table orders", "select 'x", "select "
                     "count(*) from clicks"):
            with contextlib.suppress(QueryRefused):
                guard.ask(text)
        entries = audit.read(log.path)
        self.assertEqual([e["event"] for e in entries], [
            "ran", "kept", "refused", "refused", "refused"])
        self.assertEqual(entries[0]["sha256"], hashlib.sha256(
            sql.encode()).hexdigest())
        self.assertEqual((entries[0]["shape"], entries[0]["rows"],
                          entries[0]["tables"]), (
            "select id from customers where email = ?", 1, ["customers"]))
        self.assertEqual([e.get("kind") for e in entries[2:]], [
            "changes data", "unreadable", "too large"])
        self.assertNotIn("p7@", log.path.read_text(encoding="utf-8"))


@unittest.skipUnless(shutil.which("redis-server"), "needs Redis")
class TestWithRedisItself(Shop):
    def setUp(self) -> None:
        with contextlib.closing(__import__("socket").socket()) as spare:
            spare.bind(("127.0.0.1", 0))
            self.port = spare.getsockname()[1]
        self.word = os.urandom(8).hex()
        self.server = subprocess.Popen(
            ["redis-server", "--port", str(self.port), "--save", "",
             "--requirepass", self.word], stdout=subprocess.DEVNULL)
        self.addCleanup(self.server.wait)
        self.addCleanup(self.server.terminate)
        self.url = f"redis://:{self.word}@127.0.0.1:{self.port}/2"
        for _ in range(100):
            with contextlib.suppress(OSError):
                if sg.RedisCache(self.url).ask("DBSIZE") is None:
                    break
            time.sleep(0.05)

    def test_it_keeps_and_forgets(self):
        cache = sg.RedisCache(self.url)
        cache.put("a", "é\r\n$5")
        self.assertEqual((cache.get("a"), cache.get("b")), ("é\r\n$5", None))
        self.assertEqual(cache.ask("EVAL", "return tostring(redis.call('pttl'"
                                   ",'a') > 299000)", "0"), b"true")
        short = sg.RedisCache(self.url, ttl=0.05)
        short.put("c", "x")
        time.sleep(0.2)
        self.assertIsNone(short.get("c"))
        guard = self.guard(cache=cache)
        guard.ask("select count(*) from orders")
        self.assertIn("age_seconds", self.guard(cache=sg.RedisCache(
            self.url)).ask("select count(*) from orders"))
        self.assertIsNone(sg.RedisCache(self.url.replace(self.word, "no")
                                        ).get("a"))


class TestWithoutRedis(Shop):
    def test_a_query_is_answered_all_the_same(self):
        with contextlib.closing(__import__("socket").socket()) as spare:
            spare.bind(("127.0.0.1", 0))
            port = spare.getsockname()[1]
        guard = self.guard(cache=sg.RedisCache(f"redis://127.0.0.1:{port}",
                                               timeout=0.2))
        self.assertEqual(guard.ask("select 1 as a")["rows"], [[1]])
        for url in ("http://x", "redis://"):
            with self.assertRaisesRegex(AtlasError, "looks like"):
                sg.RedisCache(url)


class TestTheCommand(Shop):
    def run_(self, *words: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"SQLGUARD_LOG": str(
                self.folder / "log.jsonl")}), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = sg.main(list(words))
        return code, out.getvalue(), err.getvalue()

    def test_for_a_person(self):
        base = str(self.path)
        code, out, _ = self.run_("tables", base, "--hide", "salaries")
        self.assertEqual(code, 0)
        self.assertIn("orders\n  id INTEGER\n", out)
        self.assertNotIn("salaries", out)
        code, out, _ = self.run_("check", base, "select id from orders")
        self.assertEqual((code, "about 6,000 rows" in out), (0, True))
        code, out, _ = self.run_("query", base, "select id, name from "
                                 "customers order by id", "--rows", "1")
        self.assertEqual(out, "id\tname\n1\t[NAME_1]\n(these are the first 1 "
                              "rows, and there are more)\n")
        code, out, _ = self.run_("query", base, "select name from customers "
                                 "where id = 1", "--show-personal-data")
        self.assertIn("Ada Park", out)
        code, _, err = self.run_("check", base, "drop table orders")
        self.assertEqual((code, err.startswith("Refused, changes data")),
                         (1, True))
        for words, said in (
                (("tables", "none.db"), "there is no file"),
                (("tables", base, "--limit", "0"), "above 0"),
                (("tables", "mysql://x"), "only SQLite files and"),
                (("tables", "env:NOT_THERE_31"), "no environment variable"),
                (("tables", "postgres://a:b@h/d"), "password in a command")):
            code, _, err = self.run_(*words)
            self.assertEqual((code, said in err), (2, True), err)

    def test_setup_says_what_an_app_needs(self):
        code, out, _ = self.run_("setup", str(self.path), "--name", "shop",
                                 "--hide", "salaries", "--rows", "50")
        self.assertEqual(code, 0)
        entry = json.loads(out[out.index("{"):out.rindex("}") + 1])[
            "mcpServers"]["shop"]
        rest = entry["args"][entry["args"].index("serve"):]
        self.assertEqual(rest, ["serve", str(self.path.resolve()), "--hide",
                                "salaries", "--rows", "50"])
        self.assertNotIn("PGPASSWORD", out)
        with McpClient([sys.executable, "-m", sg.MODULE, *rest], env={
                "PYTHONPATH": str(ROOT), "SQLGUARD_LOG": str(
                    self.folder / "app.jsonl")}) as client:
            self.assertEqual(set(client.tools), {"list_tables", "query"})
            for tool in client.tools.values():
                for word in ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER"):
                    self.assertIn(word, tool["description"])
            self.assertNotIn("salaries", client.call("list_tables", {}).text)
            self.assertEqual(client.call("query", {
                "sql": "select email from customers where id = 1"}
                ).structured["rows"], [["[EMAIL_1]"]])
            self.assertEqual(client.call("query", {
                "sql": "select count(*) n from customers where email = "
                       "'[EMAIL_1]'"}).structured["rows"], [[1]])
            bad = client.call("query", {"sql": "delete from orders"})
            self.assertTrue(bad.is_error)
            self.assertIn("DELETE is not allowed", bad.text)


if __name__ == "__main__":
    unittest.main()
