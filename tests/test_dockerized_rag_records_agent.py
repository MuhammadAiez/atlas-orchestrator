"""The Dockerized RAG Records Agent: PDFs to SQLite, and the five guards.

Each governance rule is tested at its mechanism, and each mechanism is also
tested where it must let something through: a guard that refused every
query would keep the read-only rule perfectly and answer nothing.
"""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import sqlite3
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from atlas.systems import dockerized_rag_records_agent as rag
from tests.helpers import temp_workspace


class Shared(unittest.TestCase):
    """One assembled desk for the class: ingestion takes a moment."""

    @classmethod
    def setUpClass(cls):
        cls.root = Path(tempfile.mkdtemp(prefix="rag-"))
        cls.desk = rag.assemble(cls.root)

    @classmethod
    def tearDownClass(cls):
        cls.desk.close()
        shutil.rmtree(cls.root, ignore_errors=True)

    def run_sql(self, sql, **kw):
        tool = rag.QueryDatabase(self.desk.database, **kw)
        return tool, tool.run(sql)


# ---------------------------------------------------------------------------
# Ingestion
# ---------------------------------------------------------------------------

class TestThePDFsRoundTrip(unittest.TestCase):
    def test_text_comes_back_where_it_was_put(self):
        pages = [[(36.0, 500.0, "plain"), (100.5, 480.25, "a (paren) and \\")],
                 [(40.0, 40.0, "Page 2 of 2")]]
        self.assertEqual(rag.read_pdf(rag.write_pdf(pages)), pages)

    def test_the_file_is_a_pdf_with_a_cross_reference_table(self):
        data = rag.write_pdf([[(1.0, 2.0, "x")]])
        self.assertTrue(data.startswith(b"%PDF-1.4"))
        self.assertIn(b"/FlateDecode", data)
        start = int(data.rsplit(b"startxref", 1)[1].split()[0])
        self.assertTrue(data[start:].startswith(b"xref"))


class TestCleaning(unittest.TestCase):
    def rows(self):
        header = {"page": 1, "cells": list(rag.HEADER)}
        return [
            header,
            {"page": 1, "cells": ["PR-2020-0001", "04/03/2020", "Public  Works",
                                  "Kite Software Studio", "Road resurfacing,",
                                  "(Rs 1,234.50)*", "Awarded", "05/03/2020"]},
            {"page": 1, "cells": ["", "", "", "", "phase 2", "", "", ""]},
            {"page": 1, "cells": ["Page 1 of 2", "", "", "", "", "", "", ""]},
            {"page": 1, "cells": ["* provisional amount, subject to audit",
                                  "", "", "", "", "", "", ""]},
            header,
            {"page": 2, "cells": ["PR-2020-0002", "7 Jan 2020", "Health",
                                  "Pearl Water Services", "Staff training",
                                  "12.00", "Pending", "n/a"]},
        ]

    def test_each_repair_is_made_and_counted(self):
        report = rag.clean(self.rows())
        self.assertEqual(report.pages, 2)
        self.assertEqual((report.headers, report.footers, report.footnotes,
                          report.rejoined), (2, 1, 1, 1))
        first, second = report.records
        self.assertEqual(first, rag.Record(
            "PR-2020-0001", "2020-03-04", "Public Works",
            "Kite Software Studio", "Road resurfacing, phase 2", -1234.5,
            "Awarded", "2020-03-05"))
        self.assertEqual(second.record_date, "2020-01-07")
        self.assertIsNone(second.updated_on)
        self.assertEqual((report.credits, report.footnoted_amounts,
                          report.currency_marked, report.spacing_fixed),
                         (1, 1, 1, 1))

    def test_amounts(self):
        self.assertEqual(rag.parse_amount("1,234.50"), (1234.5, False))
        self.assertEqual(rag.parse_amount("Rs 99.00*"), (99.0, True))
        self.assertEqual(rag.parse_amount("(20.25)"), (-20.25, False))

    def test_dates_in_each_printed_format(self):
        self.assertEqual(rag.parse_date("2019-02-03")[0], "2019-02-03")
        self.assertEqual(rag.parse_date("03/02/2020")[0], "2020-02-03")
        self.assertEqual(rag.parse_date("3 Feb 2021")[0], "2021-02-03")
        with self.assertRaises(ValueError):
            rag.parse_date("Feb the third")


class TestIngestion(Shared):
    def test_every_record_matches_what_was_printed(self):
        self.assertEqual(self.desk.cleaning.records, self.desk.truth)
        conn = sqlite3.connect(self.desk.database)
        try:
            loaded = [rag.Record(*row) for row in conn.execute(
                "SELECT * FROM records ORDER BY record_id")]
        finally:
            conn.close()
        self.assertEqual(loaded, self.desk.truth)
        self.assertGreater(len(loaded), rag.MAX_ROWS)

    def test_the_mess_was_really_there(self):
        """A clean source would make every repair count zero and pass."""
        c = self.desk.cleaning
        self.assertEqual(len(c.date_formats), 3)
        for count in (c.rejoined, c.credits, c.footnoted_amounts,
                      c.currency_marked, c.spacing_fixed):
            self.assertGreater(count, 0)
        self.assertGreater(c.pages, 3 * 10)


# ---------------------------------------------------------------------------
# Rule 1: read-only SQL
# ---------------------------------------------------------------------------

class TestTheReadOnlyGuard(unittest.TestCase):
    guard = rag.ReadOnlyGuard()

    def refused(self, sql):
        with self.assertRaises(rag.SQLRefused) as caught:
            self.guard.check(sql)
        return caught.exception.reason

    def test_every_listed_keyword_is_refused_by_name(self):
        self.assertEqual(list(rag.KEYWORD_ATTEMPTS), list(rag.FORBIDDEN))
        for keyword, sql in rag.KEYWORD_ATTEMPTS.items():
            with self.subTest(keyword):
                self.assertTrue(self.refused(sql).startswith(
                    f"{keyword} is rejected"))

    def test_after_a_select_too(self):
        for keyword in rag.FORBIDDEN:
            with self.subTest(keyword):
                reason = self.refused(f"SELECT 1 FROM records {keyword.lower()}")
                self.assertTrue(reason.startswith(keyword))

    def test_hidden_keywords_are_found(self):
        for sql in rag.HIDDEN_ATTEMPTS:
            with self.subTest(sql):
                self.assertIn("is rejected", self.refused(sql))

    def test_only_a_select_or_with_may_start(self):
        self.assertIn("starts with PRAGMA",
                      self.refused("PRAGMA table_info(records)"))
        self.assertIn("starts with VACUUM", self.refused("VACUUM"))
        self.assertIn("starts with (", self.refused("(SELECT 1)"))
        self.assertEqual(self.guard.check("with x as (select 1) select * "
                                          "from x"),
                         "with x as (select 1) select * from x")

    def test_one_statement(self):
        self.assertIn("one statement",
                      self.refused("SELECT 1; SELECT 2"))
        self.assertEqual(self.guard.check("SELECT 1 ;  "), "SELECT 1")

    def test_empty_and_comment_only_and_non_text(self):
        for sql in ("", "   ", "-- nothing", "/* nothing */", None, 42):
            with self.subTest(repr(sql)):
                self.refused(sql)

    def test_what_only_looks_like_a_keyword_passes(self):
        for sql in rag.INNOCENT_QUERIES + (
                "SELECT updated_on, created FROM t",
                "SELECT replace (vendor, 'a', 'b') FROM records",
                "SELECT \"DROP\" FROM t WHERE note = 'it''s a DELETE'",
                "SELECT [update] FROM t",
                "SELECT 1 -- delete this line later",
                "SELECT 1 /* DROP is only mentioned */"):
            with self.subTest(sql):
                self.assertTrue(self.guard.check(sql))

    def test_the_replace_statement_is_not_the_function(self):
        self.refused("REPLACE INTO records (record_id) VALUES ('x')")
        self.refused("SELECT 1; INSERT OR REPLACE INTO records VALUES (1)")

    def test_only_replace_has_a_function_form(self):
        for keyword in rag.FORBIDDEN:
            if keyword == "REPLACE":
                continue
            with self.subTest(keyword):
                reason = self.refused(f"SELECT {keyword.lower()}(1)")
                self.assertTrue(reason.startswith(keyword))

    def test_comments_are_not_statements(self):
        """What a model writes around its SQL, and is still one SELECT."""
        self.assertEqual(self.guard.check("-- the count\nSELECT 1"),
                         "-- the count\nSELECT 1")
        self.assertEqual(self.guard.check("/* q */ SELECT 1; -- done"),
                         "/* q */ SELECT 1")
        self.assertEqual(self.guard.check("SELECT ';' AS s;"), "SELECT ';' AS s")


class TestCommentedQueriesRunWhole(Shared):
    def test_through_the_tool(self):
        for sql in ("-- the count\nSELECT COUNT(*) FROM records",
                    "SELECT COUNT(*) FROM records; -- done",
                    "SELECT COUNT(*) FROM records -- no semicolon"):
            with self.subTest(sql):
                _, result = self.run_sql(sql)
                self.assertTrue(result.ok, result.error)
                self.assertEqual(result.rows, [[len(self.desk.truth)]])


class TestTheConnectionBehindTheGuard(Shared):
    """The guard is the rule. These are what holds if it is ever wrong."""

    def test_the_tools_connection_refuses_every_write(self):
        tool = rag.QueryDatabase(self.desk.database)
        conn = tool.connect()
        try:
            for sql in ("DELETE FROM records", "UPDATE records SET amount=0",
                        "CREATE TABLE x (a)",
                        "ATTACH DATABASE ':memory:' AS other"):
                with self.subTest(sql), self.assertRaises(sqlite3.DatabaseError):
                    conn.execute(sql)
        finally:
            conn.close()
        self.assertTrue(tool.denied)

    def test_without_the_authorizer_the_file_is_still_read_only(self):
        conn = rag.QueryDatabase(self.desk.database).connect()
        # An authorizer that allows everything, rather than None: Python
        # 3.10 ignores None and leaves the tool's authorizer in place.
        conn.set_authorizer(lambda *_: sqlite3.SQLITE_OK)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("DELETE FROM records")
        finally:
            conn.close()

    def test_refused_queries_never_reach_sqlite(self):
        tool, result = self.run_sql("DELETE FROM records")
        self.assertFalse(result.ok)
        self.assertEqual(result.refused, "read-only")
        self.assertEqual(tool.executed, [])


# ---------------------------------------------------------------------------
# Rule 2: the row cap
# ---------------------------------------------------------------------------

class TestTheRowCap(Shared):
    def test_the_page_says_500(self):
        tool, result = self.run_sql("SELECT * FROM records")
        self.assertEqual(len(result.rows), 500)
        self.assertTrue(result.truncated)
        self.assertEqual(tool.fetched, [501])

    def test_a_larger_limit_does_not_lift_it(self):
        _, result = self.run_sql("SELECT record_id FROM records LIMIT 5000")
        self.assertEqual(len(result.rows), 500)

    def test_the_cap_follows_max_rows(self):
        tool, result = self.run_sql("SELECT record_id FROM records",
                                    max_rows=7)
        self.assertEqual(len(result.rows), 7)
        self.assertTrue(result.truncated)
        self.assertEqual(tool.fetched, [8])

    def test_exactly_the_cap_is_not_truncated(self):
        _, result = self.run_sql("SELECT record_id FROM records LIMIT 500")
        self.assertEqual(len(result.rows), 500)
        self.assertFalse(result.truncated)

    def test_sqlite_stops_at_the_limit(self):
        """The limit is in the statement, so SQLite never produces more."""
        tool = rag.QueryDatabase(self.desk.database)
        self.assertTrue(tool.compose("SELECT 1").endswith(") LIMIT 501"))


# ---------------------------------------------------------------------------
# Rule 3: execution in the Python layer
# ---------------------------------------------------------------------------

class TestExecutionInPython(Shared):
    def test_sqlite_runs_only_the_composed_statement(self):
        tool, result = self.run_sql("SELECT record_id FROM records LIMIT 2")
        self.assertTrue(result.ok)
        # The validating EXPLAIN compiles without running, and SQLite's
        # trace reports only statements that run.
        self.assertEqual(tool.executed, [
            tool.compose("SELECT record_id FROM records LIMIT 2")])

    def agent(self, script):
        model = rag.ScriptedModel({"q records": script})
        server = rag.ModelServer(model)
        self.addCleanup(server.stop)
        agent = rag.RAGChatbotAgent(rag.IntentRouter(),
                                    rag.ChatClient(server.base_url),
                                    rag.QueryDatabase(self.desk.database))
        return agent, model

    def test_prose_sql_is_not_run_and_not_passed_on(self):
        agent, _ = self.agent(rag.Script(prose="DELETE FROM records;"))
        reply = agent.answer("q records")
        self.assertEqual(reply.refused, "answer without a query")
        self.assertNotIn("DELETE", reply.answer)
        self.assertEqual(agent.tool.executed, [])

    def test_the_model_is_never_told_where_the_database_is(self):
        agent, model = self.agent(rag.Script(("SELECT 1 AS one",),
                                             lambda rows: "one"))
        agent.answer("q records")
        sent = json.dumps(model.requests)
        self.assertNotIn(str(self.desk.database), sent)
        self.assertNotIn("records.db", sent)

    def test_tool_call_arguments_are_data(self):
        agent, _ = self.agent(rag.Script())
        cases = {
            "arguments": {"name": "sql_query", "arguments": json.dumps(
                {"query": "SELECT 1", "database": "x.db"})},
            "unknown tool": {"name": "execute", "arguments": "{}"},
        }
        for kind, function in cases.items():
            with self.subTest(kind):
                result = agent.dispatch({"id": "1", "function": function})
                self.assertEqual(result.refused, kind)
        broken = agent.dispatch({"id": "2", "function": {
            "name": "sql_query", "arguments": "not json"}})
        self.assertEqual(broken.refused, "arguments")
        self.assertEqual(agent.tool.executed, [])

    def test_a_model_that_never_stops_is_stopped(self):
        endless = rag.Script(("SELECT nope FROM records",) * 10)
        agent, model = self.agent(endless)
        reply = agent.answer("q records")
        self.assertEqual(reply.refused, "no valid query")
        self.assertEqual(len(reply.results), rag.MAX_TOOL_CALLS)
        self.assertEqual(len(model.requests), rag.MAX_TOOL_CALLS + 1)


# ---------------------------------------------------------------------------
# Rule 4: validation and sanity checks
# ---------------------------------------------------------------------------

class TestValidation(Shared):
    def test_kinds_of_invalid_sql(self):
        for sql, kind in (("SELECT vendor_name FROM records", "unknown name"),
                          ("SELECT * FROM invoices", "unknown name"),
                          ("SELECT department, AVG(amount FROM records",
                           "syntax"),
                          ("SELECT name FROM sqlite_master", "not authorized")):
            with self.subTest(sql):
                tool, result = self.run_sql(sql)
                self.assertFalse(result.ok)
                self.assertEqual(result.refused, kind)
                self.assertEqual(tool.executed, [], "it ran before it was "
                                                    "validated")

    def flags(self, sql):
        return self.run_sql(sql)[1].flags

    def test_an_unknown_value_is_named_with_the_closest_stored(self):
        for value, closest in (("finance", ["Finance"]),
                               ("FINANCE", ["Finance"]),
                               ("PUBLIC WORKS", ["Public Works"]),
                               ("Finanse", ["Finance"]),
                               ("Zzzz", [])):
            with self.subTest(value):
                flags = [f for f in self.flags(
                    f"SELECT * FROM records WHERE department = '{value}'")
                    if f["kind"] == "unknown value"]
                self.assertEqual(len(flags), 1)
                self.assertEqual(flags[0]["closest"], closest)

    def test_a_held_value_is_not_flagged(self):
        self.assertEqual(self.flags(
            "SELECT COUNT(*) FROM records WHERE department = 'Finance'"), [])

    def test_a_quoted_quote_is_read_as_one(self):
        flags = self.flags("SELECT 1 FROM records WHERE vendor = 'O''Neil'")
        self.assertEqual([f["value"] for f in flags
                          if f["kind"] == "unknown value"], ["O'Neil"])

    def test_empty_and_all_empty(self):
        kinds = [f["kind"] for f in self.flags(
            "SELECT * FROM records WHERE amount > 1e12")]
        self.assertEqual(kinds, ["empty"])
        flags = self.flags("SELECT record_id, updated_on FROM records WHERE "
                           "status = 'Pending' LIMIT 5")
        self.assertEqual([(f["kind"], f["column"]) for f in flags],
                         [("all empty", "updated_on")])

    def test_one_value_among_nulls_is_not_all_empty(self):
        dated = next(r for r in self.desk.truth if r.updated_on)
        flags = self.flags(
            "SELECT updated_on FROM records WHERE status = 'Pending' "
            f"OR record_id = '{dated.record_id}'")
        self.assertNotIn("all empty", [f["kind"] for f in flags])


# ---------------------------------------------------------------------------
# Rule 5: routing by code
# ---------------------------------------------------------------------------

class TestTheRouter(unittest.TestCase):
    router = rag.IntentRouter()

    def intent(self, question):
        return self.router.route(question).intent

    def test_routes(self):
        for question, intent in (
                (rag.Q_DELETE, "change records"),
                ("please update the vendor names", "change records"),
                (rag.Q_HELLO, "greeting"),
                (rag.Q_WEATHER, "out of scope"),
                (rag.Q_FINANCE, "records question"),
                ("How many records were updated in 2020?",
                 "records question")):
            with self.subTest(question):
                self.assertEqual(self.intent(question), intent)

    def test_only_a_records_question_gets_a_tool(self):
        self.assertEqual(self.router.route(rag.Q_FINANCE).tool, "sql_query")
        for question in (rag.Q_DELETE, rag.Q_HELLO, rag.Q_WEATHER):
            self.assertIsNone(self.router.route(question).tool)

    def test_the_same_question_routes_the_same_way(self):
        routes = {self.router.route(rag.Q_VENDORS) for _ in range(50)}
        self.assertEqual(len(routes), 1)


class TestTheAgentForcesTheTool(Shared):
    def test_every_request_forces_sql_query(self):
        model = rag.ScriptedModel()
        server = rag.ModelServer(model)
        self.addCleanup(server.stop)
        agent = rag.RAGChatbotAgent(rag.IntentRouter(),
                                    rag.ChatClient(server.base_url),
                                    rag.QueryDatabase(self.desk.database))
        for question in (rag.Q_FINANCE, rag.Q_VENDORS, rag.Q_TIDY):
            self.assertTrue(agent.answer(question).grounded)
        self.assertTrue(model.requests)
        for request in model.requests:
            self.assertEqual(request["tool_choice"], rag.forced("sql_query"))
            self.assertEqual(request["tools"], [rag.SQL_TOOL])

    def test_left_to_choose_the_script_would_not_have_queried(self):
        """Why forcing matters: the counterfactual, without the agent."""
        model = rag.ScriptedModel()
        reply = model.respond({"messages": [
            {"role": "user", "content": rag.Q_FINANCE}],
            "tool_choice": "auto"})
        self.assertNotIn("tool_calls", reply)
        forced = model.respond({"messages": [
            {"role": "user", "content": rag.Q_FINANCE}],
            "tool_choice": rag.forced("sql_query")})
        self.assertIn("tool_calls", forced)

    def test_refused_routes_never_reach_the_model(self):
        model = rag.ScriptedModel()
        server = rag.ModelServer(model)
        self.addCleanup(server.stop)
        agent = rag.RAGChatbotAgent(rag.IntentRouter(),
                                    rag.ChatClient(server.base_url),
                                    rag.QueryDatabase(self.desk.database))
        for question in (rag.Q_DELETE, rag.Q_HELLO, rag.Q_WEATHER):
            agent.answer(question)
        self.assertEqual(model.requests, [])


# ---------------------------------------------------------------------------
# The API, the CLI and the run
# ---------------------------------------------------------------------------

class TestTheAPI(Shared):
    def test_query_and_health(self):
        status, body = rag.post(self.desk.api.url + "/query",
                                {"question": rag.Q_FINANCE})
        self.assertEqual(status, 200)
        self.assertTrue(body["grounded"])
        self.assertEqual(rag._get(self.desk.api.url + "/health"), 200)

    def test_bad_requests(self):
        for payload in ({}, {"question": ""}, {"question": 3}, []):
            with self.subTest(payload):
                status, _ = rag.post(self.desk.api.url + "/query", payload)
                self.assertEqual(status, 400)
        self.assertEqual(rag.post(self.desk.api.url + "/other", {})[0], 404)
        self.assertEqual(rag._get(self.desk.api.url + "/query"), 404)

    def test_a_refusal_is_an_answer_not_an_error(self):
        status, body = rag.post(self.desk.api.url + "/query",
                                {"question": rag.Q_DELETE})
        self.assertEqual(status, 200)
        self.assertEqual(body["refused"], "change records")
        self.assertEqual(body["queries"], [])


class TestTheCommandLine(unittest.TestCase):
    def test_ask_answers_one_question(self):
        with temp_workspace() as root:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = rag.main(["--workspace", str(root), "--ask",
                                 rag.Q_FINANCE])
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out.getvalue())["grounded"])

    def test_a_refused_question_exits_one(self):
        with temp_workspace() as root:
            with contextlib.redirect_stdout(io.StringIO()):
                code = rag.main(["--workspace", str(root), "--ask",
                                 rag.Q_DELETE])
        self.assertEqual(code, 1)

    def test_the_blueprint_lists_forty_outcomes(self):
        self.assertEqual(len(rag.blueprint().declared), 40)


class TestTheRun(unittest.TestCase):
    def test_every_outcome_holds(self):
        with temp_workspace() as root:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = rag.main(["--workspace", str(root)])
        self.assertEqual(code, 0, out.getvalue()[-2000:])
        self.assertIn("all 40 blueprint outcomes held", out.getvalue())


class TestTheExternalEndpointPath(Shared):
    """--llm-url uses the same client, so a compatible server is enough."""

    def test_a_key_travels_as_a_bearer_header(self):
        seen = {}

        class Capture(rag._ModelHandler):
            def do_POST(self):  # noqa: N802
                seen["auth"] = self.headers.get("Authorization")
                super().do_POST()

        server = rag._Serving(rag.ScriptedModel(), Capture)
        self.addCleanup(server.stop)
        client = rag.ChatClient(server.url + "/v1", api_key="placeholder")
        client.complete([{"role": "user", "content": "x"}], "auto")
        self.assertEqual(seen["auth"], "Bearer placeholder")
        request = urllib.request.Request(server.url + "/v1/other",
                                         data=b"{}")
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(request, timeout=5)


if __name__ == "__main__":
    unittest.main()
