"""The PostgreSQL client and guard. Where PostgreSQL is installed, against a
server that these tests start for themselves; and everywhere, against one that
lies."""

from __future__ import annotations

import contextlib
import functools
import glob
import os
import secrets
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from atlas.errors import AtlasError
from atlas.pii import Personal
from atlas.systems import sqlguard as sg
from atlas.systems import sqlguard_postgres as pg
from atlas.systems.sqlguard_check import QueryRefused

FILL = """
SET password_encryption = 'scram-sha-256';
CREATE ROLE scram LOGIN PASSWORD '{pw}'; CREATE ROLE plain LOGIN PASSWORD '{pw}';
CREATE ROLE owner LOGIN PASSWORD '{pw}';
SET password_encryption = 'md5'; CREATE ROLE md5er LOGIN PASSWORD '{pw}';
GRANT CREATE ON SCHEMA public TO owner;
GRANT CREATE ON DATABASE postgres TO owner;
SET ROLE owner;
CREATE TABLE customers(id int PRIMARY KEY, name text, email text, city text,
                       joined date);
INSERT INTO customers SELECT g, 'Person ' || g, 'p' || g || '@mail.example',
  (ARRAY['Lahore','Oslo'])[g % 2 + 1], date '2026-01-01' + g % 90
  FROM generate_series(1, 2000) g;
CREATE TABLE orders(id int PRIMARY KEY, customer_id int, total numeric(9,2));
INSERT INTO orders SELECT g, g % 2000 + 1, g % 100 + 0.25
  FROM generate_series(1, 120000) g;
CREATE INDEX ON orders(customer_id);
CREATE TABLE salaries(person text, amount int);
INSERT INTO salaries VALUES ('Person 1', 90001);
CREATE VIEW pay AS SELECT * FROM salaries;
CREATE FUNCTION boom() RETURNS int LANGUAGE plpgsql AS
  $$ BEGIN DELETE FROM salaries; RETURN 1; END $$;
CREATE FUNCTION sly() RETURNS bigint LANGUAGE sql STABLE AS
  'SELECT amount::bigint FROM salaries';
CREATE SCHEMA other; CREATE TABLE other.things(a int);
RESET ROLE; SET default_statistics_target = 1000; ANALYZE;
"""
# With that target every row is counted. From a sample, PostgreSQL's estimates
# differ a little each time, and once in ninety times by more than was allowed.


def programs() -> Path | None:
    """Where PostgreSQL's own programs are, if it is installed."""
    if os.name != "posix":
        return None
    found = shutil.which("initdb")
    if found:
        return Path(found).parent
    places = sorted(glob.glob("/usr/lib/postgresql/*/bin/initdb"))
    return Path(places[-1]).parent if places else None


class Server:
    """A throwaway server. It will not run as root, so root lends it to the
    user that PostgreSQL came with."""

    def __init__(self, home: Path):
        self.folder, self.word = home, "p\u00e4 s'%" + secrets.token_hex(5)
        self.shell: list[str] = []
        home.chmod(0o755)
        if os.geteuid() == 0:
            shutil.chown(home, "postgres")
            self.shell = ["setpriv", "--reuid=postgres", "--regid=postgres",
                          "--clear-groups"]
        with contextlib.closing(socket.socket()) as spare:
            spare.bind(("127.0.0.1", 0))
            self.port = spare.getsockname()[1]
        place = programs()
        assert place is not None
        self.bin, self.data = place, home / "data"
        self.cert = home / "c.pem"
        self._run("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                  "-days", "2", "-subj", "/CN=127.0.0.1", "-addext",
                  "subjectAltName=IP:127.0.0.1", "-keyout",
                  str(home / "k.pem"), "-out", str(self.cert))
        self._run(str(place / "initdb"), "-D", str(self.data), "-A", "trust",
                  "-U", "postgres", "--no-sync", "-E", "UTF8")
        settings = (f"port={self.port}\nlisten_addresses='127.0.0.1'\n"
                    f"unix_socket_directories=''\nfsync=off\nssl=on\n"
                    f"ssl_cert_file='{self.cert}'\n"
                    f"ssl_key_file='{home / 'k.pem'}'\n")
        rules = "".join(f"host all {user} 127.0.0.1/32 {how}\n" for user, how
                        in (("scram", "scram-sha-256"), ("md5er", "md5"),
                            ("plain", "password"),
                            ("owner", "scram-sha-256"), ("all", "trust")))
        for name, text, mode in (("postgresql.conf", settings, "a"),
                                 ("pg_hba.conf", rules, "w")):
            with open(self.data / name, mode, encoding="utf-8") as handle:
                handle.write(text)
        self._run(str(place / "pg_ctl"), "-D", str(self.data), "-l",
                  str(home / "log"), "-w", "start")

    def _run(self, *words: str) -> None:
        subprocess.run([*self.shell, *words], check=True, timeout=60,
                       cwd=self.folder, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                       env={**os.environ, "LC_ALL": "C"})

    def fill(self) -> None:
        with self.connect("postgres") as line:
            line.run("SET default_transaction_read_only = off")
            for part in _statements(FILL.replace("{pw}", self.word.replace(
                    "'", "''"))):
                line.run(part)

    def url(self, user: str, extra: str = "", word: str | None = None) -> str:
        word = self.word if word is None else word
        return (f"postgres://{user}:{urllib.parse.quote(word, safe='')}"
                f"@127.0.0.1:{self.port}/postgres{extra}")

    def connect(self, user: str, extra: str = "",
                **more) -> pg.Connection:
        return pg.connect(self.url(user, extra), {}, **more)

    def stop(self) -> None:
        with contextlib.suppress(subprocess.SubprocessError):
            self._run(str(self.bin / "pg_ctl"), "-D", str(self.data), "-m",
                      "immediate", "stop")


def _statements(text: str) -> list[str]:
    from atlas.systems.sqlguard_check import POSTGRES, read
    out = [""]
    for token in read(text, POSTGRES):
        if token.text == ";":
            out.append("")
        else:
            out[-1] += token.text
    return [s for s in out if s.strip()]


_KEPT: dict[str, Server] = {}


def server() -> Server:
    """One for all the tests here: starting it takes a second or two."""
    if "it" not in _KEPT:
        folder = Path(tempfile.mkdtemp(prefix="pg-", dir="/tmp"))
        _KEPT["folder"] = folder            # type: ignore[assignment]
        _KEPT["it"] = Server(folder)
        _KEPT["it"].fill()
    return _KEPT["it"]


def tearDownModule() -> None:
    if "it" in _KEPT:
        _KEPT["it"].stop()
    if "folder" in _KEPT:
        shutil.rmtree(_KEPT["folder"], ignore_errors=True)  # type: ignore


needs = functools.partial(unittest.skipUnless, programs() is not None,
                          "needs PostgreSQL")


@needs()
class TestLogin(unittest.TestCase):
    def test_each_kind_of_password(self):
        it = server()
        for user in ("scram", "md5er", "plain"):
            for extra in ("", "?sslmode=require",
                          f"?sslmode=verify-full&sslrootcert={it.cert}"):
                with self.subTest(user, extra=extra[:20]):
                    with it.connect(user, extra) as line:
                        self.assertEqual(line.run(
                            "SELECT current_user, (SELECT ssl FROM "
                            "pg_stat_ssl WHERE pid = pg_backend_pid())").rows,
                            [[user, bool(extra)]])
        with pg.connect(f"postgres://scram@127.0.0.1:{it.port}/postgres",
                        {"PGPASSWORD": it.word}) as line:
            self.assertEqual(line.run("SELECT 1").rows, [[1]])

    def test_who_is_not_let_in(self):
        it = server()
        for url, words in (
                (it.url("scram", word="no"), "password authentication failed"),
                (it.url("scram", word="").replace(":@", "@"),
                 "Give it in PGPASSWORD"),
                (it.url("scram", "?sslmode=verify-full"),
                 "not one to trust.*sslrootcert"),
                (it.url("scram").replace("/postgres", "/nope"),
                 "does not exist")):
            with self.subTest(words):
                with self.assertRaisesRegex(pg.PostgresError, words) as said:
                    pg.connect(url, {})
                self.assertNotIn(it.word, str(said.exception))


@needs()
class TestAsking(unittest.TestCase):
    def test_values(self):
        with server().connect("scram") as line:
            found = line.run(
                "SELECT NULL, true, 7::int8, 1.50::numeric, 0.1::numeric, "
                "123456789012345678.25::numeric, 'NaN'::float8, 1e30::float8, "
                "'\u00e9\u2713', '', date '2026-08-02', $1, $2::int + 1",
                ["'; DROP TABLE x --", 4])
            self.assertEqual(found.rows, [[
                None, True, 7, 1.5, 0.1, "123456789012345678.25", "NaN", 1e30,
                "\u00e9\u2713", "", "2026-08-02", "'; DROP TABLE x --", 5]])

    def test_where_a_column_came_from(self):
        with server().connect("owner") as line:
            one, two = line.run("SELECT name AS x, upper(name) FROM "
                                "customers LIMIT 1").columns
            self.assertEqual((one.name, one.number, two.table), ("x", 2, 0))
            self.assertGreater(one.table, 0)

    def test_no_more_than_most(self):
        with server().connect("scram") as line:
            for most, count, more in ((3, 3, True), (5, 5, True),
                                      (6, 5, False), (0, 5, False)):
                found = line.run("SELECT generate_series(1, 5)", most=most)
                self.assertEqual((len(found.rows), found.more),
                                 (count, more))

    def test_it_only_reads(self):
        with server().connect("owner") as line:
            for sql, code in (("DELETE FROM salaries", "25006"),
                              ("SELECT boom()", "25006"),
                              ("CREATE TABLE x(a int)", "25006"),
                              ("SELECT 1; SELECT 2", "42601"),
                              ("SELEC", "42601")):
                with self.subTest(sql):
                    with self.assertRaises(pg.PostgresError) as said:
                        line.run(sql)
                    self.assertEqual(said.exception.code, code)
            self.assertEqual(line.run("SELECT count(*) FROM salaries").rows,
                             [[1]], "an error leaves the line in order")
            with self.assertRaisesRegex(pg.PostgresError, "null character"):
                line.run("SELECT 1\0; DROP")

    def test_a_query_that_is_given_up_is_ended_over_there(self):
        it = server()
        with it.connect("owner", timeout=0.4) as line:
            with self.assertRaises(pg.PostgresError) as said:
                line.run("SELECT pg_sleep(30)")
            self.assertEqual((said.exception.code, line.broken),
                             ("57014", True))
        with it.connect("postgres") as line:
            for _ in range(50):
                left = line.run("SELECT count(*) FROM pg_stat_activity WHERE "
                                "query LIKE 'SELECT pg_sleep(30)%' AND state "
                                "= 'active'").rows[0][0]
                if not left:
                    break
                time.sleep(0.1)
            self.assertEqual(left, 0)


@needs()
class TestTheGuard(unittest.TestCase):
    def guard(self, user: str = "owner", hide=("salaries",),
              **more) -> sg.Guard:
        base = sg.Postgres(pg.address(server().url(user), {}), hide)
        self.addCleanup(base.close)
        return sg.Guard(base, **more)

    def why(self, sql: str, guard: sg.Guard | None = None) -> str:
        with self.assertRaises(QueryRefused) as caught:
            (guard or self.guard()).ask(sql)
        return f"{caught.exception.kind}: {caught.exception.reason}"

    def test_an_answer(self):
        guard = self.guard()
        self.assertEqual(guard.ask("select id, city, joined from customers "
                                   "where id = 1")["rows"],
                         [[1, "Oslo", "2026-01-02"]])
        tables = guard.tables()
        self.assertEqual(set(tables), {"customers", "orders", "pay",
                                       "other.things"})
        self.assertIn("total numeric(9,2)", tables["orders"])

    def test_how_much_it_would_go_through(self):
        guard = self.guard(limit=10 ** 12)
        for sql, low, high in (
                ("select count(*) from orders", 110_000, 130_000),
                ("select * from orders limit 5", 5, 5),
                ("select * from orders order by total limit 5", 110_000,
                 130_000),
                ("select * from orders where id = 5", 1, 1),
                ("select * from orders where customer_id = 5", 60, 60),
                ("select count(*) from customers a, customers b", 4_000_000,
                 4_000_000),
                ("select (select count(*) from orders o where o.customer_id ="
                 " c.id) from customers c limit 2", 60, 180),
                ("select (select count(*) from orders o where o.customer_id ="
                 " c.id) from customers c", 60_000, 180_000),
                ("with x as (select * from orders) select count(*) from x",
                 110_000, 130_000), ("select 1", 1, 1)):
            with self.subTest(sql):
                rows = guard.check(sql)[1].rows
                self.assertTrue(low <= rows <= high, rows)

    def test_a_refusal_says_what_would_help(self):
        said = self.why("select sum(total) from orders")
        self.assertRegex(said, "too large: .*rows of orders, and the limit is "
                               "100,000. Narrow it with WHERE on customer_id "
                               "or id, which")

    def test_what_is_hidden(self):
        guard = self.guard("postgres")
        for sql in ("select * from salaries", "select * from pay",
                    "select (select max(amount) from public.salaries)",
                    "select * from pg_authid", "select * from pg_stats",
                    "select * from information_schema.columns"):
            self.assertIn("hidden: ", self.why(sql, guard), sql)
        with self.assertRaisesRegex(AtlasError, "no table 'nope'"):
            self.guard(hide=["nope"])
        self.assertIn("hidden: the table things", self.why(
            "select * from other.things", self.guard(hide=["other.things"])))

    def test_functions(self):
        guard = self.guard("postgres")
        for sql, words in (
                ("select pg_sleep(0)", "does not promise"),
                ("select set_config('a.b', 'c', false)", "does not promise"),
                ("select boom()", "does not promise"),
                ('select "boom"()', "does not promise"),
                ("select sly()", "not one of PostgreSQL's own"),
                ("select public.sly()", "not one of PostgreSQL's own"),
                ("select pg_read_file('/etc/passwd')", "not allowed"),
                ("select table_to_xml('salaries', true, true, '')",
                 "what no plan shows"),
                ("select current_setting('data_directory')",
                 "what no plan shows"),
                ("select nextval('x')", "does not promise")):
            with self.subTest(sql):
                self.assertIn(words, self.why(sql, guard))
        self.assertEqual(guard.ask("select lower('A'), coalesce(null, 2), "
                                   "random() < 2")["rows"], [["a", 2, True]])

    def test_it_stays_in_a_transaction_that_reads(self):
        guard = self.guard()
        base = guard.database
        for sql in ("DELETE FROM salaries", "SELECT boom()"):
            with self.assertRaisesRegex(QueryRefused, "read-only"):
                with base._reading(5.0) as line:
                    line.run(sql)
        with self.assertRaises(QueryRefused):
            with base._reading(5.0) as line:
                line.run("SELECT 1")
                line.run("SET TRANSACTION READ WRITE")
        self.assertEqual(guard.ask("select 1 as a")["rows"], [[1]])

    def test_marks_in_place_of_people(self):
        for sql, told in (
                ("select name, email, city from customers where id = 1",
                 ["[NAME_1]", "[EMAIL_1]", "Oslo"]),
                ("select name as town from customers where id = 1",
                 ["[NAME_1]"]),
                ("select upper(name) || email from customers where id = 1",
                 ["[TEXT_1]"]),
                ("select row_to_json(c) from customers c where id = 1",
                 ["[TEXT_1]"]),
                ("select x.u from (select lower(name) u from customers offset "
                 "0) x limit 1", ["[TEXT_1]"]),
                ("select city || '!', count(*) from customers where id = 1 "
                 "group by city", ["Oslo!", 1]),
                ("select to_char(joined, 'YYYY-MM') from customers where id "
                 "= 1", ["2026-01"])):
            with self.subTest(sql):
                self.assertEqual(self.guard(people=Personal()).ask(sql)[
                    "rows"], [told])

    def test_an_error_does_not_quote_a_value(self):
        said = self.why("select name::int from customers where id = 7")
        self.assertIn("invalid input syntax", said)
        self.assertNotIn("Person", said)
        self.assertIn('"nope" does not exist', self.why("select nope from "
                                                        "customers"))

    def test_it_ends_in_time(self):
        started = time.monotonic()
        self.assertIn("too slow", self.why(
            "with recursive c(x) as (select 1 union all select x + 1 from c) "
            "select count(*) from c", self.guard(seconds=0.5)))
        self.assertLess(time.monotonic() - started, 6)

    def test_a_connection_that_was_cut_is_made_again(self):
        guard, waits = self.guard(), []
        guard.sleep = waits.append
        guard.ask("select 1 as a")
        with server().connect("postgres") as line:
            line.run("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                     "WHERE usename = 'owner'")
        self.assertEqual(guard.ask("select 2 as a")["rows"], [[2]])
        self.assertEqual(len(waits), 1)

    def test_a_database_that_is_away(self):
        with contextlib.closing(socket.socket()) as spare:
            spare.bind(("127.0.0.1", 0))
            where = f"postgres://a@127.0.0.1:{spare.getsockname()[1]}/x"
        with self.assertRaises(AtlasError) as said:
            sg.opened(where, {})
        self.assertIn("cannot be reached", str(said.exception))


def step(kind: str, rows: int, *below: dict, **more) -> dict:
    return {"Node Type": kind, "Plan Rows": rows, "Plans": list(below),
            **{k.replace("_", " "): v for k, v in more.items()}}


class TestPlans(unittest.TestCase):
    """What is made of a plan, for plans that PostgreSQL seldom makes."""

    def test_the_largest_step(self):
        def scan(rows, how="Outer", kind="Seq Scan", name="t"):
            return step(kind, rows, Parent_Relationship=how,
                        Relation_Name=name)
        for plan, rows, table in (
                (scan(7), 7, "t"),
                # each row of a is looked up in b, and few are left over
                (step("Nested Loop", 3, scan(500), scan(40, "Inner",
                                                        "Index Scan", "b")),
                 20_000, "b"),
                (step("Limit", 5, step("Nested Loop", 500, scan(500), scan(
                    40, "Inner", "Index Scan", "b"))), 200, "b"),
                (step("Limit", 5, step("Sort", 900, scan(900))), 900, "t"),
                # the inner side of a hash join is read whole
                (step("Limit", 1, step("Hash Join", 100, scan(100), step(
                    "Hash", 800, scan(800, name="b"),
                    Parent_Relationship="Inner"))), 800, "b"),
                (step("Gather", 100, scan(100), Workers_Planned=2), 240, "t"),
                (step("Result", 10, scan(50, "InitPlan")), 50, "t"),
                (step("Result", 10, scan(50, "SubPlan")), 500, "t")):
            with self.subTest(plan["Node Type"], rows=rows):
                self.assertEqual(sg._largest(plan), (rows, table))


class TestAddresses(unittest.TestCase):
    def test_what_an_address_says(self):
        got = pg.address("postgres://a%40b:p%2Fw@db.example:6000/sh%20op", {})
        self.assertEqual((got.user, got.password, got.host, got.port,
                          got.database, got.tls), (
            "a@b", "p/w", "db.example", 6000, "sh op", "verify"))
        self.assertEqual(got.label, "postgres://a@b@db.example:6000/sh op")
        self.assertNotIn("p/w", repr(got) + got.label)
        got = pg.address("postgres://", {"PGUSER": "u", "PGHOST": "h.example",
                                         "PGPORT": "1", "PGDATABASE": "d",
                                         "PGPASSWORD": "w", "PGSSLMODE":
                                         "require"})
        self.assertEqual((got.user, got.host, got.port, got.database,
                          got.password, got.tls), ("u", "h.example", 1, "d",
                                                   "w", "require"))
        self.assertEqual(pg.address("postgres://a@localhost", {}).tls, "off")

    def test_what_is_refused(self):
        for url, words in (
                ("postgres://a@h/d?sslmode=prefer", "without encryption"),
                ("postgres://a@h/d?sslmode=allow", "without encryption"),
                ("postgres://a@h/d?options=-c%20x", "not known here"),
                ("postgres://h/d", "names no user"),
                ("postgres://a@h:x/d", "not a URL")):
            with self.assertRaisesRegex(AtlasError, words):
                pg.address(url, {})


class TestScram(unittest.TestCase):
    #: The exchange in RFC 7677, section 3.
    FIRST = (b"r=rOprNGfwEbeRWgbNEkqO%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0,"
             b"s=W22ZaJ0SNY7soEsUEjb6gQ==,i=4096")

    def scram(self) -> pg.Scram:
        found = pg.Scram("pencil", "rOprNGfwEbeRWgbNEkqO")
        found.first = "n=user,r=rOprNGfwEbeRWgbNEkqO"
        return found

    def test_the_example_of_the_standard(self):
        scram = self.scram()
        self.assertTrue(scram.answer(self.FIRST).endswith(
            b"p=dHzbZapWIk4jUhN+Ute9ytag9zjfMHgsqmmiz7AndVQ="))
        scram.check(b"v=6rriTRBi23WpRR/wtup+mMhUZUn/dB5nLTJRsjl95G4=")
        with self.assertRaisesRegex(pg.PostgresError, "could not show"):
            scram.check(b"v=7rriTRBi23WpRR/wtup+mMhUZUn/dB5nLTJRsjl95G4=")

    def test_a_server_that_makes_it_easy(self):
        for old, new in ((b"i=4096", b"i=1"), (b"r=rOpr", b"r=xOpr"),
                         (b"%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0", b"")):
            with self.assertRaisesRegex(pg.PostgresError, "not one to trust"):
                self.scram().answer(self.FIRST.replace(old, new))
        with self.assertRaises(pg.PostgresError):
            self.scram().check(b"v=")

    def test_passwords_as_the_standard_prepares_them(self):
        for given, wanted in (("I\u00adX", "IX"), ("user", "user"),
                              ("\u00aa", "a"), ("\u2168", "IX"),
                              ("a\u00a0b", "a b"), ("a\x07", "a\x07"),
                              ("\u0627\u0031", "\u0627\u0031"), ("", "")):
            self.assertEqual(pg.prepared(given), wanted)


class Liar:
    """A server that says what it is told to, whatever it hears."""

    def __init__(self, *parts: bytes):
        self.line = socket.create_server(("127.0.0.1", 0))
        self.port = self.line.getsockname()[1]
        self.heard = b""

        def serve() -> None:
            with contextlib.suppress(OSError):
                other, _ = self.line.accept()
                with other:
                    for part in parts:
                        self.heard += other.recv(65536)
                        other.sendall(part)
                    other.settimeout(2)
                    while more := other.recv(65536):
                        self.heard += more
        self.thread = threading.Thread(target=serve, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.line.close()
        self.thread.join(timeout=5)


def said(kind: bytes, body: bytes) -> bytes:
    return kind + struct.pack("!i", len(body) + 4) + body


class TestAServerThatLies(unittest.TestCase):
    def meet(self, *parts: bytes, extra: str = "") -> str:
        liar = Liar(*parts)
        self.addCleanup(liar.stop)
        with self.assertRaises(pg.PostgresError) as caught:
            pg.connect(f"postgres://a:secret-word@127.0.0.1:{liar.port}/x"
                       f"{extra}", {}, timeout=1.0)
        self.heard = liar.heard
        return str(caught.exception)

    def test_it_says_that_a_login_is_done_without_its_proof(self):
        sasl = said(b"R", struct.pack("!i", 10) + b"SCRAM-SHA-256\0\0")
        done = said(b"R", struct.pack("!i", 0)) + said(b"Z", b"I")
        self.assertIn("left out its proof", self.meet(sasl, done))
        self.assertNotIn(b"secret-word", self.heard)

    def test_it_does_not_encrypt(self):
        self.assertIn("does not encrypt", self.meet(
            b"N", extra="?sslmode=require"))

    def test_it_is_something_else(self):
        for parts in ((b"HTTP/1.1 400 Bad Request\r\n\r\n",), (b"",),
                      (said(b"X", b"?"),), (b"R\xff\xff\xff\xff",),
                      (b"R\x7f\xff\xff\xff",),
                      (said(b"R", struct.pack("!i", 7)),),
                      (said(b"R", struct.pack("!i", 10) + b"PLAIN\0\0"),),
                      (said(b"R", b"\0"),)):
            with self.subTest(parts[0][:12]):
                heard = self.meet(*parts)
                self.assertNotIn(b"secret-word", self.heard)
                if parts[0][1:2] in (b"\x7f", b"\xff"):
                    self.assertIn("does not speak PostgreSQL", heard,
                                  "it does not wait for two gigabytes")

    def test_a_password_is_not_sent_in_the_open(self):
        asks = said(b"R", struct.pack("!i", 3))
        with mock.patch.object(pg, "is_loopback", return_value=False):
            self.assertIn("in the open", self.meet(
                asks, extra="?sslmode=disable"))
        self.assertNotIn(b"secret-word", self.heard)


if __name__ == "__main__":
    unittest.main()
