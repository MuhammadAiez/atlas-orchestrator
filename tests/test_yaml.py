"""YAML that every reader reads the same way, and a refusal for the rest.

Every value here was checked against PyYAML (YAML 1.1) and ruamel.yaml (1.2),
which gave the same one. CI has neither, so the answers are written down, and
the comparison is made again wherever PyYAML is installed.
"""

from __future__ import annotations

import importlib.util
import math
import random
import unittest

from atlas import yaml
from atlas.yaml import YamlError, dump, load

READ = (
    ("", None),
    ("# only a comment\n", None),
    ("a: 1\nb: -2.5\nc: +3\nd: 0x1F\ne: 1.0e+3\nf: .5\ng: 5.\n",
     {"a": 1, "b": -2.5, "c": 3, "d": 31, "e": 1000.0, "f": 0.5, "g": 5.0}),
    ("a: true\nb: False\nc: null\nd: ~\ne:\nf: y\ng: nulls\n",
     {"a": True, "b": False, "c": None, "d": None, "e": None, "f": "y",
      "g": "nulls"}),
    ("- a\n- b c\n-\n- - 1\n  - 2\n- k: v\n  j: w\n",
     ["a", "b c", None, [1, 2], {"k": "v", "j": "w"}]),
    ("list:\n- 1\n- 2\nafter: x\n", {"list": [1, 2], "after": "x"}),
    ("list:\n    - 1\n    -\n      k: 2\n", {"list": [1, {"k": 2}]}),
    ("a: {x: 1, 'y': [2, {z: }], }\nb: []\nc: {}\n",
     {"a": {"x": 1, "y": [2, {"z": None}]}, "b": [], "c": {}}),
    ("a: [1, # one\n  2,\n\n  3]\nb: 4\n", {"a": [1, 2, 3], "b": 4}),
    ("url: http://h/p?q=1#frag\nhash: a #b\nplain: a#b\n",
     {"url": "http://h/p?q=1#frag", "hash": "a", "plain": "a#b"}),
    ("a: 'it''s'\nb: \"tab\\t\\u00e9 \\x41\\\\\"\n'c: d': e\n1: f\n",
     {"a": "it's", "b": "tab\té A\\", "c: d": "e", 1: "f"}),
    ("a: |\n  one\n   two\n\n  three\nb: x\n",
     {"a": "one\n two\n\nthree\n", "b": "x"}),
    ("a: |-\n  one\n\nb: |+\n  two\n\nc: x\n",
     {"a": "one", "b": "two\n\n", "c": "x"}),
    ("a: >\n  one\n  two\n\n  three\n    four\n  five\n",
     {"a": "one two\nthree\n  four\nfive\n"}),
    ("a: |2\n    x\n  y\n", {"a": "  x\ny\n"}),
    ("a: |\n  x", {"a": "x"}),
    ("a: >-\n\n  x\n", {"a": "\nx"}),
    ("---\na: 1\n...\n", {"a": 1}),
    ("\ufeffa: 1\r\nb: 2\r\n", {"a": 1, "b": 2}),
    ("a: -x\nb: a:b\nc: $T {o}\nd: 1.2.3\n",
     {"a": "-x", "b": "a:b", "c": "$T {o}", "d": "1.2.3"}),
    ("  just text  \n", "just text"),
)
#: What is refused, the line it is on, and what the error has to say.
REFUSED = (
    # read as one thing by YAML 1.1 and as another by 1.2
    ("enabled: off\n", 1, "write true or false"),
    ("a: 1\nenabled: No\n", 2, "write true or false"),
    ("on: push\n", 1, "write true or false"),
    ("a: 010\n", 1, "decimal"), ("a: 1_000\n", 1, "version"),
    ("a: 0o17\n", 1, "decimal"), ("a: 0b1\n", 1, "decimal"),
    ("at: 12:30\n", 1, "quote it"), ("a: 1e3\n", 1, "version"),
    ("day: 2026-08-10\n", 1, "date"), ("a: -.5\n", 1, "version"),
    ("a: =\n", 1, "version"), ("<<: x\n", 1, "version"),
    # not supported, and said so by name
    ("a: &x 1\n", 1, "anchor"), ("a: *x\n", 1, "alias"),
    ("a: !!str 1\n", 1, "tag"), ("%YAML 1.2\n---\na: 1\n", 1, "directive"),
    ("a: 1\n---\nb: 2\n", 2, "second document"), ("? a\n", 1, "'? '"),
    ("a: one\n  two\n", 2, "continues"), ("a: \"one\n  two\"\n", 1, "closed"),
    # mistakes
    ("a: 1\nb: 2\na: 3\n", 3, "'a' is given twice"),
    ("a: {b: 1, b: 2}\n", 1, "'b' is given twice"),
    ("a:\n\tb: 1\n", 2, "tab"), ("a: b\tc\n", 1, "tab"),
    ("a: b: c\n", 1, "second ': '"), ("a: 1\n  b: 2\n", 2, "continues"),
    ("a:\n    b: 1\n  c: 2\n", 3, "further than"),
    ("a: [1, 2\nb: 3\n", 2, "two lines"), ("a: [1, 2", 1, "never closed"),
    ("a: [1 2, ]]\n", 1, "unexpected"), ("a: {b}\n", 1, "no value"),
    ("a: [b: 1]\n", 1, "its own { }"), ("a: [,]\n", 1, "comma"),
    ("a: \"\\q\"\n", 1, "not an escape"), ("a: \"\\ud800\"\n", 1,
                                            "not a character"),
    ("a: - b\n", 1, "after its key"), ("- a\nb: 1\n", 2, "does not belong"),
    ("a: @x\n", 1, "reserved"), ("a: 1\n- b\n", 2, "list item"),
    ("a: |x\n  y\n", 1, "text block"), ("true: 1\n", 1, "cannot be a key"),
    ("a: \x07\n", 1, "not allowed"),
    ("- " * 200 + "a\n", 1, "deep"), ("[" * 200, 1, "deep"),
)
VALUES = (
    None, True, 0, -7, 10 ** 20, 0.1, 1e16, 1e-9, 5e300, math.inf, -math.inf,
    "", " ", "a", "a b", "off", "Yes", "null", "~", "true", "1", "1.5",
    "010", "12:30", "2026-08-10", "1e3", "- a", "a: b", "a #b", "#a", "a:",
    "|", "it's", '"q"', "back\\slash", "two\nlines\n", "\ttab", "\r", "\x00",
    "\x7f", "\x85", "\u2028", "é ☃ 😀", "\ufeff", "$To", "@x", "[a]", "<<",
    "--- a", "...", [], {}, [[]], {"a": {}}, [[1, [2]], {"b": [None]}],
    {"off": 1, "": 2, 3: "x", "a: b": "c", "multi\nline": ["d"]},
)


class TestReading(unittest.TestCase):
    def test_what_every_reader_agrees_on(self):
        for text, wanted in READ:
            with self.subTest(text):
                found = load(text)
                self.assertEqual(found, wanted)
                self.assertEqual(repr(found), repr(wanted), "and its type")

    def test_not_a_number(self):
        self.assertTrue(math.isnan(load("a: .nan")["a"]))

    def test_what_is_refused_says_where_and_why(self):
        for text, line, words in REFUSED:
            with self.subTest(text[:30]):
                with self.assertRaises(YamlError) as caught:
                    load(text)
                self.assertIn(words, str(caught.exception))
                self.assertEqual(caught.exception.line, line)

    def test_a_disputed_word_is_text_when_quoted(self):
        for text, *_ in REFUSED[:12]:
            key, _, word = text.splitlines()[-1].partition(": ")
            with self.subTest(word):
                self.assertEqual(load(f'"{key}": "{word}"'), {key: word})


class TestWriting(unittest.TestCase):
    def test_everything_reads_back_as_itself(self):
        for value in VALUES:
            for wrapped in (value, [value], {"k": value}, {"k": [value, 1]}):
                with self.subTest(repr(wrapped)):
                    self.assertEqual(repr(load(dump(wrapped))),
                                     repr(wrapped))

    def test_it_is_written_as_a_person_would(self):
        self.assertEqual(dump({
            "agents": {"curator": {"enabled": True, "tools": ["a", "b c"]}},
            "steps": [{"cell": "x", "with": {"uid": 1}}], "off": "off"}),
            "agents:\n  curator:\n    enabled: true\n    tools:\n"
            "      - a\n      - b c\nsteps:\n  - cell: x\n    with:\n"
            "      uid: 1\n\"off\": \"off\"\n")

    def test_what_cannot_be_written_is_refused(self):
        endless: list = []
        endless.append(endless)
        for value, error in (({None: 1}, TypeError), ({True: 1}, TypeError),
                             (object(), TypeError), ("\ud800", ValueError),
                             (endless, ValueError)):
            with self.subTest(repr(value)), self.assertRaises(error):
                dump(value)


@unittest.skipUnless(importlib.util.find_spec("yaml"), "needs PyYAML")
class TestAgainstPyYAML(unittest.TestCase):
    WORDS = ("a", "b c", "off", "12", "010", "1.5", '"q: #"', "'it''s'",
             "x #c", "- a", "k: v", "[1, 2]", "{a: 1}", "|", ">", "~", "",
             "12:30", "&a x", "[a, [b], {c: d}]", "a:b", ">-", "|+")

    def test_it_agrees_or_refuses(self):
        import yaml as theirs
        rng, agreed = random.Random(7), 0
        for _ in range(4000):
            depth, lines = 0, []
            for _ in range(rng.randint(1, 5)):
                lines.append(" " * depth + rng.choice(
                    ("", "- ", "k: ", "j: ", "m:", "- p: "))
                    + rng.choice(self.WORDS))
                depth = max(0, depth + rng.choice((-2, 0, 0, 1, 2)))
            text = "\n".join(lines) + rng.choice(("", "\n", "\n\n"))
            try:
                mine = load(text)
            except YamlError:
                continue
            with self.subTest(text):
                self.assertEqual(repr(mine), repr(theirs.safe_load(text)))
            agreed += 1
        self.assertGreater(agreed, 400)

    def test_it_reads_what_is_written_here(self):
        import yaml as theirs
        for value in VALUES:
            with self.subTest(repr(value)):
                self.assertEqual(repr(theirs.safe_load(dump([value]))),
                                 repr([value]))
        for text, wanted in READ:
            with self.subTest(text):
                self.assertEqual(theirs.safe_load(text), wanted)


class TestTheNames(unittest.TestCase):
    def test_what_the_module_offers(self):
        self.assertEqual(yaml.__all__, ["YamlError", "dump", "load"])


if __name__ == "__main__":
    unittest.main()
