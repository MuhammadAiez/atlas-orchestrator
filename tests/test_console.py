"""Output a console cannot encode, reproduced away from that console.

The Windows CI job died on the first line of Urdu the run printed, because
Windows defaults stdout to cp1252 and cp1252 has no Arabic script. Linux
never reproduces that by accident - its default is UTF-8 - so these tests
build the failing stream on purpose: a real text stream whose encoding is
cp1252, which is exactly what the job had.

That makes the Windows-only failure a Linux test. It cost one CI round trip
to find; it should not cost a second.
"""
from __future__ import annotations

import contextlib
import errno
import io
import os
import sqlite3
import sys
import unittest

from atlas import console
from tests import together
from tests.helpers import temp_workspace

URDU = "اردو"          # ارد و, built from code points
URDU_DIGIT = "۳"                      # Extended Arabic-Indic three


def cp1252_stdout() -> io.TextIOWrapper:
    """A text stream encoding exactly as the failing Windows job's did."""
    return io.TextIOWrapper(io.BytesIO(), encoding="cp1252", newline="")


class TestTheFailureIsRealWithoutTheFix(unittest.TestCase):
    """If this ever stops raising, these tests have stopped proving anything."""

    def test_cp1252_cannot_carry_urdu(self):
        stream = cp1252_stdout()
        with self.assertRaises(UnicodeEncodeError):
            stream.write(URDU)
            stream.flush()

    def test_nor_the_box_drawing_rule_that_broke_first(self):
        stream = cp1252_stdout()
        with self.assertRaises(UnicodeEncodeError):
            stream.write("─" * 72)
            stream.flush()


class TestUseUtf8Stdout(unittest.TestCase):
    def test_it_reconfigures_a_cp1252_stream(self):
        stream = cp1252_stdout()
        self.assertEqual(stream.encoding, "cp1252")
        self.assertTrue(console.use_utf8_stdout(stream))
        self.assertEqual(stream.encoding, "utf-8")

    def test_urdu_then_goes_through_unharmed(self):
        stream = cp1252_stdout()
        console.use_utf8_stdout(stream)
        stream.write(URDU + URDU_DIGIT)
        stream.flush()
        written = stream.buffer.getvalue().decode("utf-8")
        self.assertEqual(written, URDU + URDU_DIGIT)

    def test_it_does_not_replace_the_characters(self):
        """'?????' would hold every check and demonstrate nothing."""
        stream = cp1252_stdout()
        console.use_utf8_stdout(stream)
        stream.write(URDU)
        stream.flush()
        self.assertNotIn(b"?", stream.buffer.getvalue())

    def test_a_stream_with_no_reconfigure_is_not_an_error(self):
        """redirect_stdout gives a StringIO, which needs no encoding."""
        self.assertTrue(console.use_utf8_stdout(io.StringIO()))

    def test_it_never_raises_on_a_stream_it_cannot_fix(self):
        class Stubborn:
            encoding = "cp1252"

            def reconfigure(self, **kwargs):
                raise OSError("not seekable")

        self.assertFalse(console.use_utf8_stdout(Stubborn()))

    def test_the_rule_is_ascii(self):
        self.assertTrue(console.RULE.isascii())
        self.assertEqual(len(console.RULE), 72)


class TestTheSystemsSurviveACp1252Stdout(unittest.TestCase):
    """The actual regression: each run, with the job's stdout.

    Not a unit test of the helper - the whole run, through every print it
    makes, on a stream that would have raised. The Windows job failed at
    scene 1 of 8; nothing short of running all of them proves the rest are
    clean too.
    """

    def run_with_cp1252_stdout(self, main):
        stream = cp1252_stdout()
        saved = sys.stdout
        sys.stdout = stream
        try:
            with temp_workspace() as workspace:
                code = main(["--workspace", str(workspace)])
            stream.flush()
        finally:
            sys.stdout = saved
        return code, stream.buffer.getvalue()

    def test_urdu_language_algorithms_really_does_print_urdu(self):
        """The one run whose output needs the encoding, not just the rule."""
        from atlas.systems import urdu_language_algorithms as system

        code, written = self.run_with_cp1252_stdout(system.main)
        self.assertEqual(code, 0)
        text = written.decode("utf-8")
        urdu = [c for c in text if 0x0600 <= ord(c) <= 0x06FF]
        self.assertGreater(len(urdu), 20, "this run should emit Urdu script")
        with self.assertRaises(UnicodeEncodeError):
            text.encode("cp1252")      # it could never have been written as cp1252

    def test_urdu_learning_prints_no_urdu_at_all(self):
        """Recorded because it is surprising, and it changes what broke.

        Its Windows failure was the box-drawing rule alone: the four rules it
        enforces are about self-healing, load balancing, lifecycle and
        credentials, none of which are Urdu-specific, so its output is pure
        ASCII. Asserting that keeps the claim honest in both directions - if
        Urdu ever does appear here, this test says so rather than letting the
        encoding question go unnoticed a second time.
        """
        from atlas.systems import urdu_learning as system

        code, written = self.run_with_cp1252_stdout(system.main)
        self.assertEqual(code, 0)
        self.assertTrue(written.decode("utf-8").isascii())

    def test_every_runnable_system_prints_only_what_it_can_encode(self):
        """Including the two that are pure ASCII, so a third cannot slip in."""
        from atlas import systems

        ended = together.said()
        self.assertEqual(len(ended), len(systems.runnable()))
        for slug, (code, text, _) in ended.items():
            with self.subTest(slug):
                self.assertEqual(code, 0)
                self.assertGreater(len(text), 500)


class TestTheCliEntryPointIsGuardedToo(unittest.TestCase):
    """`atlas secrets` prints file paths, which are not always ASCII."""

    def cli_with_cp1252_stdout(self, *argv):
        from atlas.cli import main

        stream = cp1252_stdout()
        saved = sys.stdout
        sys.stdout = stream
        try:
            code = main(list(argv))
            stream.flush()
        finally:
            sys.stdout = saved
        return code, stream.buffer.getvalue().decode("utf-8")

    def test_a_finding_in_a_non_ascii_path_can_be_reported(self):
        with temp_workspace() as workspace:
            # The directory name is Urdu; cp1252 cannot encode it, and the
            # finding prints the path.
            tree = workspace / ("\u0645\u0636\u0645\u0648\u0646")
            tree.mkdir()
            key = "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2"
            (tree / "app.py").write_text(f'c = OpenAI(api_key="{key}")\n',
                                         encoding="utf-8")
            code, output = self.cli_with_cp1252_stdout("secrets", str(tree))
        self.assertEqual(code, 1)
        self.assertIn("\u0645\u0636\u0645\u0648\u0646", output)
        self.assertNotIn(key, output)

    def test_a_system_run_through_the_cli_survives_it(self):
        with temp_workspace() as workspace:
            code, output = self.cli_with_cp1252_stdout(
                "systems", "urdu-language-algorithms-multi-agent-platform",
                "--run", "--workspace", str(workspace))
        self.assertEqual(code, 0)
        self.assertIn(URDU, output)


class TestAReaderThatLeavesEarly(unittest.TestCase):
    """`atlas catalog --next | head` is how the ranking gets read.

    Stage 21 piped it into ``head`` and got a BrokenPipeError traceback,
    because ``head`` closes the pipe before the listing is flushed. The
    reader's end here is a real OS pipe, closed before anything is written,
    so the write fails the way it does under ``head`` on every platform.
    """

    def test_a_closed_pipe_ends_the_command_quietly(self):
        import os
        from atlas import cli

        read_end, write_end = os.pipe()
        os.close(read_end)
        stream = io.TextIOWrapper(io.FileIO(write_end, "w", closefd=True),
                                  encoding="utf-8", write_through=True)
        saved = sys.stdout
        sys.stdout = stream
        try:
            code = cli.main(["catalog", "--next"])
        finally:
            sys.stdout = saved
            try:
                stream.close()
            except OSError:
                pass
        self.assertEqual(code, 141)


class TestAWindowsReaderThatLeavesEarly(unittest.TestCase):
    """Windows reports a closed pipe as EINVAL, not as BrokenPipeError.

    CI on windows-latest showed it: the test above failed there with
    ``OSError: [Errno 22] Invalid argument``. EINVAL has other causes, so
    it ends the command quietly only when stdout itself is the broken one.
    """

    class _Gone(io.StringIO):
        def write(self, text):
            raise OSError(errno.EINVAL, "Invalid argument")

    def test_einval_from_a_dead_stdout_ends_quietly(self):
        from atlas import cli

        saved = sys.stdout
        sys.stdout = self._Gone()
        try:
            code = cli.main(["catalog", "--next"])
        finally:
            sys.stdout = saved
        self.assertEqual(code, 141)

    def test_einval_from_anywhere_else_still_raises(self):
        from unittest import mock
        from atlas import cli

        fault = OSError(errno.EINVAL, "Invalid argument")
        with mock.patch.object(cli, "cmd_catalog", side_effect=fault):
            with contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(OSError) as caught:
                    cli.main(["catalog", "--next"])
        self.assertIs(caught.exception, fault)


class TestEveryToolWhoseReaderLeaves(unittest.TestCase):
    """The five tools of the website are piped into ``head`` as well.

    A process of its own, because what little a tool prints is written only
    when the interpreter ends, and the fault would come from there.
    """

    def test_it_ends_without_a_word(self):
        import subprocess
        import tempfile
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        for words in (["agentgate", "status"],
                      ["sqlguard", "setup", "shop.db"],
                      ["sqlguard", "query", "shop.db", "SELECT 1"],
                      ["critpath", "sample", "plans"],
                      ["wellcheck", "sample"],
                      ["recollect", "sample"],
                      ["recollect", "--folder", "memory", "status"]):
            for buffered in ("", "1"):
                with tempfile.TemporaryDirectory() as folder:
                    sqlite3.connect(Path(folder) / "shop.db").close()
                    with self.subTest(words, unbuffered=buffered):
                        read_end, write_end = os.pipe()
                        os.close(read_end)
                        try:
                            ended = subprocess.run(
                                [sys.executable, "-m",
                                 f"atlas.systems.{words[0]}", *words[1:]],
                                stdout=write_end, stderr=subprocess.PIPE,
                                stdin=subprocess.DEVNULL, cwd=folder,
                                timeout=120, env={
                                    **os.environ, "PYTHONPATH": str(root),
                                    "HOME": folder, "USERPROFILE": folder,
                                    "PYTHONUNBUFFERED": buffered})
                        finally:
                            os.close(write_end)
                        self.assertEqual((ended.returncode, ended.stderr),
                                         (141, b""))


if __name__ == "__main__":
    unittest.main()
