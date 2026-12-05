"""The credential scanner: it must fire, and it must stay quiet.

Five catalogued systems state the no-embedded-credentials rule, which makes
this the most repeated governance rule in the catalogue and the only one
worth running against somebody else's repository. That is also why the
false-positive half of this file is longer than the true-positive half. A
scanner that flags prose is a scanner nobody runs twice, and a scanner
nobody runs enforces nothing.

No credential-shaped literal is stored in this file. Every sample is built
by concatenation at runtime, so the repository never contains one.
"""
from __future__ import annotations

import unittest
from pathlib import Path

from atlas import secrets
from tests.helpers import temp_workspace

# Assembled here, never written down whole.
OPENAI = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2"
ANTHROPIC = "sk-ant-" + "api03-" + "Qq7Ww8Ee9Rr0Tt1Yy2Uu3Ii4"
GROQ = "gsk_" + "Zy9Xw8Vu7Ts6Rq5Po4Nm3Lk"
SENDGRID = "SG." + "aBcDeFgHiJkLmNoP" + "." + "qRsTuVwXyZ012345"
AWS = "AKIA" + "IOSFODNN7EXAMPLE"
GITHUB = "ghp_" + "mN4oP5qR6sT7uV8wX9yZ0aB1cD2eF3gH4iJ5"
OPAQUE = "9f8e7d6c5b4a39281706f5e4d3c2b1a0"


class TestItCatchesAnEmbeddedCredential(unittest.TestCase):
    def test_a_key_in_a_call(self):
        found = secrets.scan_text(f'c = OpenAI(api_key="{OPENAI}")')
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].kind, "provider")

    def test_a_key_anywhere_in_a_literal(self):
        """A pasted Authorization header puts the key after 'Bearer '."""
        found = secrets.scan_text(f'H = {{"Authorization": "Bearer {GROQ}"}}')
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].name, "gsk_")

    def test_each_known_provider_prefix(self):
        for label, value in (("openai", OPENAI), ("anthropic", ANTHROPIC),
                             ("groq", GROQ), ("sendgrid", SENDGRID),
                             ("aws", AWS), ("github", GITHUB)):
            with self.subTest(label):
                found = secrets.scan_text(f'V = ["{value}"]')
                self.assertEqual(len(found), 1, f"{label} was not caught")
                self.assertEqual(found[0].kind, "provider")

    def test_a_dotted_key_survives_the_dotted_path_exclusion(self):
        """SendGrid keys contain dots; module paths are excluded. Both hold."""
        self.assertTrue(secrets.scan_text(f'K = "{SENDGRID}"'))
        self.assertFalse(
            secrets.scan_text('secret_backend = "atlas.secrets.env.backend"'))

    def test_an_unprefixed_key_under_a_sensitive_name(self):
        for source in (f'API_KEY = "{OPAQUE}"',
                       f'self.secret_token = "{OPAQUE}"',
                       f'api_key: str = "{OPAQUE}"',
                       f'connect(password="{OPAQUE}")'):
            with self.subTest(source):
                found = secrets.scan_text(source)
                self.assertEqual(len(found), 1)
                self.assertEqual(found[0].kind, "assignment")

    def test_a_key_across_several_lines_of_a_call(self):
        found = secrets.scan_text(
            f'c = OpenAI(\n    base_url="https://x",\n    api_key="{OPAQUE}",\n)')
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].line, 3)

    def test_one_credential_is_one_finding(self):
        """A key that is both prefixed and sensitively named is reported once.

        Reporting it twice would make assert_clean announce two credentials
        where a reader can plainly see one, and a wrong count is the thing
        that stops people trusting the tool.
        """
        found = secrets.scan_text(f'api_key = "{OPENAI}"')
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].kind, "provider")


class TestItStaysQuietOnEverythingElse(unittest.TestCase):
    QUIET = {
        "the name of an environment variable":
            'api_key_env = "OPENAI_API_KEY"',
        "an env var name as a plain value":
            'KEY_NAME = "OPENAI_API_KEY"',
        "a key read from the environment":
            'api_key = os.environ["OPENAI_API_KEY"]',
        "an interpolated header":
            'headers["Authorization"] = f"Bearer {key}"',
        "the proxy placeholder this project uses":
            'api_key = "proxy-injected"',
        "a short value":
            'token = "abc123"',
        "a named placeholder":
            'password = "your-api-key"',
        "a repeated character":
            'api_key = "xxxxxxxxxxxxxxxxxxxxxxxx"',
        "a URL":
            'secret_url = "https://example.com/a/very/long/path/indeed"',
        "a sentence":
            'key_description = "the key is read from the environment"',
        "a header name":
            'auth_header_name = "X-Api-Key"',
        "a prefix mentioned in prose":
            'note = "keys beginning sk- belong to OpenAI"',
        "a word that contains a prefix":
            'tag = "risk-management-framework-version-two"',
        "a dotted module path":
            'secret_backend = "atlas.secrets.environment.backend"',
        "a dotted settings class":
            'api_key_source = "pydantic.settings.BaseSettings"',
        "a filesystem path":
            'credential_path = "/etc/atlas/credentials.json"',
        "a prefix inside a longer word":
            'label = "MSG.aBcDeFgHiJkLmNoP.qRsTuVwXyZ012345"',
    }

    def test_none_of_these_is_a_credential(self):
        for label, source in self.QUIET.items():
            with self.subTest(label):
                self.assertEqual(
                    secrets.scan_text(source, label), [],
                    f"false positive on {label}")

    def test_the_boundary_lookbehind_is_load_bearing(self):
        """'risk-' contains 'sk-'. Without the lookbehind, prose is flagged.

        This is not hypothetical: dropping the lookbehind produces a finding
        inside this project's own source.
        """
        self.assertEqual(
            secrets.scan_text('tag = "risk-management-framework-version-two"'), [])


class TestTheShippedPackageIsClean(unittest.TestCase):
    def test_no_credential_is_embedded_in_atlas(self):
        findings = secrets.scan_package()
        self.assertEqual(findings, [], "\n".join(str(f) for f in findings))

    def test_assert_clean_passes_for_the_package(self):
        secrets.assert_clean()        # must not raise


class TestTheReportIsSafeToShow(unittest.TestCase):
    def test_a_finding_never_quotes_the_credential(self):
        found = secrets.scan_text(f'API_KEY = "{OPAQUE}"', "x.py")
        self.assertNotIn(OPAQUE, str(found[0]))
        self.assertNotIn(OPAQUE, found[0].detail)
        self.assertIn("32-character", found[0].detail)

    def test_assert_clean_raises_with_the_location_but_not_the_value(self):
        with temp_workspace() as workspace:
            planted = Path(workspace) / "planted.py"
            planted.write_text(f'api_key = "{OPENAI}"\n')
            with self.assertRaises(AssertionError) as caught:
                secrets.assert_clean(planted)
            message = str(caught.exception)
            self.assertIn("planted.py", message)
            self.assertNotIn(OPENAI, message)

    def test_ignore_skips_a_named_file(self):
        with temp_workspace() as workspace:
            planted = Path(workspace) / "planted.py"
            planted.write_text(f'api_key = "{OPENAI}"\n')
            secrets.assert_clean(planted, ignore=[str(planted)])


class TestItReadsFilesAndTrees(unittest.TestCase):
    def test_a_directory_is_walked(self):
        with temp_workspace() as workspace:
            root = Path(workspace)
            (root / "pkg").mkdir()
            (root / "pkg" / "clean.py").write_text("X = 1\n")
            (root / "pkg" / "dirty.py").write_text(f'K = "{AWS}"\n')
            found = secrets.scan_path(root)
            self.assertEqual(len(found), 1)
            self.assertTrue(found[0].origin.endswith("dirty.py"))

    def test_pycache_is_skipped(self):
        with temp_workspace() as workspace:
            root = Path(workspace)
            (root / "__pycache__").mkdir()
            (root / "__pycache__" / "x.py").write_text(f'K = "{AWS}"\n')
            self.assertEqual(secrets.scan_path(root), [])

    def test_unparseable_python_is_reported_not_skipped(self):
        """Silence on a file it could not read would be a false clean bill."""
        found = secrets.scan_text("def (:\n", "broken.py")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].kind, "unparsed")


class TestTheCommandLine(unittest.TestCase):
    """`atlas secrets` is the one mechanism here worth running on other code.

    So its exit code has to be right: a scanner that finds a key and exits 0
    passes CI, and nobody looks at the output of a job that passed.
    """

    def cli(self, *argv):
        import contextlib
        import io

        from atlas.cli import main

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = main(list(argv))
            except SystemExit as exit_code:
                code = int(exit_code.code or 0)
        return code, out.getvalue() + err.getvalue()

    def test_a_clean_tree_exits_zero(self):
        with temp_workspace() as workspace:
            (workspace / "ok.py").write_text(
                'KEY_NAME = "OPENAI_API_KEY"\n')
            code, output = self.cli("secrets", str(workspace))
        self.assertEqual(code, 0)
        self.assertIn("no embedded credentials", output)

    def test_a_planted_key_exits_nonzero_and_names_the_line(self):
        with temp_workspace() as workspace:
            planted = Path(workspace) / "app.py"
            planted.write_text(f'\n\nclient = OpenAI(api_key="{OPENAI}")\n')
            code, output = self.cli("secrets", str(workspace))
        self.assertEqual(code, 1)
        self.assertIn("app.py:3", output)
        self.assertIn("provider", output)

    def test_the_value_is_never_printed(self):
        """A scanner that echoes the key copies it into CI logs.

        This holds structurally rather than by filtering: Finding carries the
        origin, line, kind, name and detail, and never the value, so there is
        nothing for the printer to leak even if it printed the whole object.
        """
        with temp_workspace() as workspace:
            (workspace / "app.py").write_text(f'K = "{GITHUB}"\n')
            code, output = self.cli("secrets", str(workspace))
        self.assertEqual(code, 1)
        self.assertNotIn(GITHUB, output)
        self.assertNotIn(GITHUB[4:], output)

    def test_with_no_path_it_scans_the_installed_package_and_is_clean(self):
        code, output = self.cli("secrets")
        self.assertEqual(code, 0)
        self.assertIn("atlas package", output)


if __name__ == "__main__":
    unittest.main()
