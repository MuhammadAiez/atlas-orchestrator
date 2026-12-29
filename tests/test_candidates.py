"""The ranking that answers "which system should I add next?".

For fifteen stages that question had an answer and the answer lived in my
reasoning. I re-derived it by hand each time, and three times the naive
version of it - rank by mean rules enforced per page - put a near-empty
page first, because a system stating one rule and enforcing it scores a
perfect average. A contributor had no way to reach any of it.

``catalog.candidates()`` is that ranking as code, and this module holds it
to the properties that make it worth trusting: it covers exactly the
systems that do not run, it discriminates rather than returning a flat
list, and it does not reward emptiness.
"""
from __future__ import annotations

import io
import sys
import unittest

from atlas import catalog
from atlas.systems import slugs as running_slugs


class TestTheCandidateSet(unittest.TestCase):
    def setUp(self):
        self.candidates = catalog.candidates()
        self.running = set(running_slugs())

    def test_it_covers_exactly_what_does_not_run(self):
        listed = [c.slug for c in self.candidates]
        self.assertEqual(len(listed), len(set(listed)),
                         "a system is listed twice")
        catalogued = {s.slug for s in catalog.systems()}
        self.assertEqual(set(listed), catalogued - self.running)

    def test_no_running_system_is_offered_for_adoption(self):
        for candidate in self.candidates:
            self.assertNotIn(candidate.slug, self.running)

    def test_the_rule_counts_are_the_catalogues_own(self):
        for candidate in self.candidates:
            self.assertEqual(candidate.rules,
                             len(catalog.get(candidate.slug).governance))


class TestTheOrdering(unittest.TestCase):
    def setUp(self):
        self.candidates = catalog.candidates()

    def test_it_is_sorted_by_descending_weight(self):
        weights = [c.weight for c in self.candidates]
        self.assertEqual(weights, sorted(weights, reverse=True))

    def test_ties_break_on_slug_so_the_order_is_stable(self):
        """Two runs must not disagree, and many candidates tie at zero."""
        self.assertEqual([c.slug for c in catalog.candidates()],
                         [c.slug for c in catalog.candidates()])
        groups: dict[float, list[str]] = {}
        for candidate in self.candidates:
            groups.setdefault(candidate.weight, []).append(candidate.slug)
        tied = [slugs for slugs in groups.values() if len(slugs) > 1]
        self.assertTrue(tied, "no two candidates tie, so this property is "
                              "untested against the real catalogue")
        for slugs in tied:
            self.assertEqual(slugs, sorted(slugs))

    def test_the_ranking_discriminates(self):
        """A flat list would pass every ordering check above."""
        weights = {c.weight for c in self.candidates}
        self.assertGreater(len(weights), 5,
                           f"only {len(weights)} distinct weights across "
                           f"{len(self.candidates)} candidates; the metric "
                           f"is not separating them")

    def test_stating_no_rules_weighs_nothing(self):
        for candidate in self.candidates:
            if not candidate.rules:
                self.assertEqual(candidate.weight, 0.0)
        ruleless = [c for c in self.candidates if not c.rules]
        self.assertTrue(ruleless, "the catalogue no longer has a system "
                                  "stating no rules, so this is untested")
        self.assertEqual([c.slug for c in self.candidates[-len(ruleless):]],
                         [c.slug for c in ruleless],
                         "systems stating no governance rules are not last")

    def test_it_does_not_reward_emptiness(self):
        """The defect in the metric this replaced.

        Ranking by mean rules per page crowned a page with one rule. Here a
        page stating no rules weighs nothing and ranks below every page that
        states one.
        """
        empty = [c for c in self.candidates if not c.rules]
        bearing = [c for c in self.candidates if c.rules]
        self.assertTrue(empty and bearing)
        self.assertEqual({c.weight for c in empty}, {0.0})
        self.assertLess(max(self.candidates.index(c) for c in bearing),
                        min(self.candidates.index(c) for c in empty))

    def test_more_rules_never_rank_lower_with_all_else_equal(self):
        """What the weight does promise about rules.

        This replaced an assertion that the first pick carries more rules
        than the median candidate. The formula never promised that: it
        discounts a page for naming no tools, for partial maturity and for
        medium confidence. It held while fully specified eight-rule pages
        remained, and stopped holding at Stage 21, when the first pick
        became a five-rule page against a median of six.
        """
        groups: dict[tuple, list] = {}
        for candidate in self.candidates:
            system = candidate.system
            groups.setdefault((candidate.tools_shared, bool(
                candidate.tools_named), system.maturity, system.confidence),
                []).append(candidate)
        compared = 0
        for members in groups.values():
            for higher, lower in zip(members, members[1:]):
                compared += 1
                self.assertGreaterEqual(higher.rules, lower.rules,
                                        f"{higher.slug} outranks "
                                        f"{lower.slug} with fewer rules")
        # by how many are left: ten were enough while thirty were
        self.assertGreater(compared, len(self.candidates) / 2,
                           "too few like-for-like pairs to say anything")

    def test_naming_no_tools_is_a_discount_not_a_disqualification(self):
        toolless = [c for c in self.candidates
                    if c.rules and not c.tools_named]
        self.assertTrue(toolless, "no rule-bearing system lacks tools, so "
                                  "this property is untested")
        for candidate in toolless:
            self.assertGreater(candidate.weight, 0.0,
                               f"{candidate.slug} carries {candidate.rules} "
                               f"real rules and was zeroed out for naming "
                               f"no tools")

    def test_a_tool_discount_actually_costs_something(self):
        """Otherwise the term is decoration.

        Compared within one maturity and confidence band so only the tool
        term differs; the comparison is skipped rather than faked if the
        catalogue has no such pair.
        """
        pairs = [(c.weight / c.rules, bool(c.tools_named))
                 for c in catalog.candidates()
                 if c.rules and c.system.maturity == "specified"
                 and c.system.confidence == "medium"]
        named = [w for w, has in pairs if has]
        bare = [w for w, has in pairs if not has]
        if not (named and bare):
            self.skipTest("no comparable pair in the catalogue")
        self.assertGreater(min(named), max(bare),
                           "naming tools does not raise the per-rule weight")


class TestTheToolSaysIt(unittest.TestCase):
    """The point of the exercise: a contributor can reach the ranking."""

    def cli(self, *argv) -> tuple[int, str]:
        from atlas.cli import main

        stream = io.StringIO()
        saved = sys.stdout
        sys.stdout = stream
        try:
            code = main(list(argv))
        except SystemExit:
            self.printed = stream.getvalue()
            raise
        finally:
            sys.stdout = saved
        self.printed = stream.getvalue()
        return code, stream.getvalue()

    def test_atlas_catalog_next_lists_every_candidate(self):
        code, out = self.cli("catalog", "--next")
        self.assertEqual(code, 0)
        for candidate in catalog.candidates():
            self.assertIn(candidate.slug, out,
                          f"{candidate.slug} is a candidate and "
                          f"atlas catalog --next does not mention it")

    def test_it_names_the_systems_that_adjudicate_nothing(self):
        _, out = self.cli("catalog", "--next")
        ruleless = [c.slug for c in catalog.candidates() if not c.rules]
        self.assertIn("state no governance rules at all", out)
        for slug in ruleless:
            self.assertIn(f"- {slug}", out)

    def test_it_points_at_the_next_command_to_run(self):
        """A ranking with no next step leaves the newcomer where they were."""
        _, out = self.cli("catalog", "--next")
        self.assertIn("--scaffold", out)
        self.assertIn("--registration", out)

    def test_it_does_not_quietly_disagree_with_the_library(self):
        _, out = self.cli("catalog", "--next")
        candidates = catalog.candidates()
        self.assertIn(f"{len(candidates)} systems", out)
        self.assertIn(f"{sum(c.rules for c in candidates)} governance rules",
                      out)

    def test_the_flag_is_documented_in_help(self):
        """argparse exits rather than returning, so --help is caught."""
        with self.assertRaises(SystemExit) as raised:
            self.cli("catalog", "--help")
        self.assertEqual(raised.exception.code, 0)
        self.assertIn("--next", self.printed,
                      "the flag exists and atlas catalog --help does not "
                      "mention it")


if __name__ == "__main__":
    unittest.main()
