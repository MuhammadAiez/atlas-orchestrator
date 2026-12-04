"""The Hub of Agents example, from agent-atlas, executing under test.

This is the first of the 40 catalogued systems to run on Atlas, so what is
worth pinning is not that the script completes but that it *refuses* the right
things. The Charter's load-bearing rule - "data must pass validation before it
is pushed to storage" - is easy to appear to implement and easy to get wrong:
the first version of this example asserted that validation had *run* and
happily stored a record that failed it.
"""
from __future__ import annotations

import contextlib
import importlib.resources
import importlib.util
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path

def load():
    """A fresh copy of the module, so a test may patch it without leaking.

    It lives in the package now (atlas/systems/hub_of_agents.py) rather than in
    examples/, which is what lets `atlas systems run` reach it from an
    ordinary pip install.
    """
    source = importlib.resources.files("atlas.systems").joinpath("hub_of_agents.py")
    spec = importlib.util.spec_from_file_location(
        "atlas.systems._hub_of_agents_under_test", str(source))
    module = importlib.util.module_from_spec(spec)
    # Loading by path drops the package context, and the module uses relative
    # imports; naming its package restores them.
    module.__package__ = "atlas.systems"
    spec.loader.exec_module(module)
    return module


@contextlib.contextmanager
def run_example(*extra: str):
    """Run it to completion and hand back the code, workspace and output."""
    module = load()
    buffer = io.StringIO()
    with tempfile.TemporaryDirectory() as workspace:
        with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
            code = module.main(["--workspace", workspace, *extra])
        yield code, Path(workspace), buffer.getvalue()


def stored_refs(workspace: Path) -> list[str]:
    connection = sqlite3.connect(workspace / "approved.sqlite")
    try:
        return [row[0] for row in connection.execute(
            "SELECT ref FROM approved_repositories ORDER BY ref")]
    finally:
        connection.close()


class TestTheCharterHolds(unittest.TestCase):
    def test_it_exits_zero(self):
        """Every reference took the outcome the Charter says it should."""
        with run_example() as (code, _, output):
            self.assertEqual(code, 0, output[-3000:])

    def test_only_valid_records_reach_the_database(self):
        with run_example() as (_, workspace, _):
            self.assertEqual(stored_refs(workspace),
                             ["git:acme/app", "json:catalog", "sql:orders"])

    def test_the_unrepairable_record_is_not_stored(self):
        """`sql:ghost` has no payload. A fix would have to invent one."""
        with run_example() as (_, workspace, output):
            self.assertNotIn("sql:ghost", stored_refs(workspace))
            self.assertIn("fix stage did not yield a valid record", output)
            self.assertIn("missing payload", output)

    def test_an_unregistered_repository_type_is_refused_and_audited(self):
        with run_example() as (_, _, output):
            self.assertIn("no route for capability 'mercurial'", output)

    def test_every_write_to_the_central_database_was_approved(self):
        with run_example() as (_, workspace, output):
            self.assertIn("approvals requested: 3", output)
            self.assertEqual(len(stored_refs(workspace)), 3)

    def test_a_hub_outside_storage_cannot_write(self):
        """The db_lock boundary, with a record that is otherwise perfect."""
        with run_example() as (_, _, output):
            self.assertIn("capability 'git' may not call 'push_record'", output)

    def test_the_echo_flag_works(self):
        with run_example("--echo") as (code, _, _):
            self.assertEqual(code, 0)


class TestTheCharterRuleIsLoadBearing(unittest.TestCase):
    """Drop the postcondition and an invalid record must reach storage.

    Without this test the example could silently go back to reporting on
    validation instead of enforcing it, which is the bug it shipped with.
    """

    def test_without_the_postcondition_the_bad_record_is_stored(self):
        module = load()
        original = module.build

        def build_without_the_rule(workspace, approvals, echo):
            atlas = original(workspace, approvals, echo)
            atlas.verifier._scoped = [
                rule for rule in atlas.verifier._scoped
                if rule.action != "fix_record"]
            return atlas

        module.build = build_without_the_rule
        buffer = io.StringIO()
        with tempfile.TemporaryDirectory() as workspace:
            with contextlib.redirect_stdout(buffer), \
                    contextlib.redirect_stderr(buffer):
                code = module.main(["--workspace", workspace])
            refs = stored_refs(Path(workspace))

        # The unrepairable record now lands in the "approved" database, and the
        # script notices that it did.
        self.assertIn("sql:ghost", refs)
        self.assertNotEqual(code, 0)
        self.assertIn("MISMATCH", buffer.getvalue())


class TestTheRepairsAreHonest(unittest.TestCase):
    """The fix stage may refetch, close a delimiter or fill a documented
    default. It may not conjure data that was never there."""

    def setUp(self):
        self.module = load()

    def fix(self, record):
        report = self.module.validate_record(record)
        return self.module.fix_record(record, report)

    def test_a_truncated_json_payload_is_closed_not_guessed(self):
        fixed = self.fix({"ref": "json:catalog", "kind": "json",
                          "payload": '{"items": [1, 2, 3]', "owner": "acme",
                          "crc": self.module.crc32_of('{"items": [1, 2, 3]')})
        self.assertEqual(fixed["payload"], '{"items": [1, 2, 3]}')
        self.assertTrue(self.module.validate_record(fixed)["valid"])

    def test_an_empty_payload_is_left_empty(self):
        fixed = self.fix({"ref": "sql:ghost", "kind": "sql", "payload": "",
                          "owner": None, "crc": 0})
        self.assertEqual(fixed["payload"], "")
        self.assertFalse(self.module.validate_record(fixed)["valid"])

    def test_a_repair_that_would_not_parse_is_refused(self):
        fixed = self.fix({"ref": "json:broken", "kind": "json",
                          "payload": '{"items": [1, 2,', "owner": "acme",
                          "crc": self.module.crc32_of('{"items": [1, 2,')})
        self.assertIn("not repairable", " ".join(fixed["fixes"]))
        self.assertFalse(self.module.validate_record(fixed)["valid"])

    def test_repairing_a_payload_re_checksums_it(self):
        """A fix that changed the bytes must not leave a stale CRC behind."""
        payload = '{"items": [1, 2, 3]'
        fixed = self.fix({"ref": "json:catalog", "kind": "json",
                          "payload": payload, "owner": "acme",
                          "crc": self.module.crc32_of(payload)})
        self.assertEqual(fixed["crc"], self.module.crc32_of(fixed["payload"]))

    def test_a_wrong_checksum_on_a_good_payload_is_recomputed(self):
        payload = "INSERT INTO orders VALUES (1);"
        fixed = self.fix({"ref": "sql:orders", "kind": "sql", "payload": payload,
                          "owner": "acme", "crc": 999999})
        self.assertEqual(fixed["crc"], self.module.crc32_of(payload))
        self.assertEqual(fixed["payload"], payload)

    def test_git_commit_repair_is_declared_unimplemented(self):
        """libgit2 is not a dependency; the example must not imply otherwise."""
        fixed = self.fix({"ref": "git:acme/app", "kind": "git",
                          "payload": "{}", "owner": "acme",
                          "crc": self.module.crc32_of("{}")})
        self.assertIn("libgit2 absent", " ".join(fixed["fixes"]))


class TestValidation(unittest.TestCase):
    def setUp(self):
        self.module = load()

    def test_a_crc_mismatch_is_caught(self):
        report = self.module.validate_record(
            {"ref": "r", "kind": "sql", "payload": "x", "owner": "o", "crc": 1})
        self.assertFalse(report["crc_ok"])
        self.assertFalse(report["valid"])

    def test_missing_required_fields_are_named(self):
        report = self.module.validate_record(
            {"ref": "r", "kind": "sql", "payload": "", "owner": None, "crc": 0})
        self.assertEqual(sorted(report["missing"]), ["owner", "payload"])

    def test_malformed_json_is_caught_only_for_json_records(self):
        bad = {"ref": "r", "kind": "json", "payload": "{", "owner": "o",
               "crc": self.module.crc32_of("{")}
        self.assertFalse(self.module.validate_record(bad)["schema_ok"])
        # The same bytes are a perfectly good SQL dump as far as this layer goes.
        self.assertTrue(
            self.module.validate_record({**bad, "kind": "sql"})["schema_ok"])

    def test_validation_has_no_side_effects(self):
        record = {"ref": "r", "kind": "json", "payload": "{", "owner": "o",
                  "crc": 0}
        before = dict(record)
        self.module.validate_record(record)
        self.assertEqual(record, before)


if __name__ == "__main__":
    unittest.main()
