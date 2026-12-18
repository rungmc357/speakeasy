#!/usr/bin/env python3
"""Tests for release_notes.py: the build release-note gate.

Runs with the standard library only: python3 scripts/test_release_notes.py
"""
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import release_notes as rn  # noqa: E402

GOOD = """# What's new in Speakeasy

## Build 12 · a calmer Home
iPhone build 12 with plugin 0.9.2.

### You'll notice
- **Home is calmer.** Finished work folds away by itself.

### Fixed
- The weather card shows the right day.

### Under the hood
- Faster history reads.

### Removed
- Nothing.

## Plugin 0.9.1 — older entry
- Something older.
"""


def run_cli(*args, text=None):
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "CHANGELOG.md")
        if text is not None:
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        p = subprocess.run([sys.executable, os.path.join(HERE, "release_notes.py"), *args, "--changelog", path],
                           capture_output=True, text=True)
        return p.returncode, p.stdout, p.stderr


class Gate(unittest.TestCase):
    def test_good_entry_passes(self):
        self.assertEqual(rn.problems(GOOD, 12), [])

    def test_missing_entry_fails(self):
        bad = rn.problems(GOOD, 13)
        self.assertEqual(len(bad), 1)
        self.assertIn("no '## Build 13' entry", bad[0])

    def test_missing_section_fails(self):
        text = GOOD.replace("### Removed\n- Nothing.\n", "")
        self.assertTrue(any("missing its '### Removed'" in p for p in rn.problems(text, 12)))

    def test_empty_section_fails(self):
        text = GOOD.replace("- The weather card shows the right day.\n", "-\n")
        self.assertTrue(any("'### Fixed' section is empty" in p for p in rn.problems(text, 12)))

    def test_nothing_counts_as_content(self):
        self.assertFalse(any("Removed" in p for p in rn.problems(GOOD, 12)))

    def test_curly_apostrophe_heading_accepted(self):
        self.assertEqual(rn.problems(GOOD.replace("You'll", "You\u2019ll"), 12), [])

    def test_out_of_order_fails(self):
        text = GOOD.replace("### Fixed\n- The weather card shows the right day.\n\n", "")
        text = text.replace("### Removed\n- Nothing.\n", "### Removed\n- Nothing.\n\n### Fixed\n- A fix.\n")
        self.assertTrue(any("out of order" in p for p in rn.problems(text, 12)))

    def test_extra_section_fails(self):
        text = GOOD.replace("### Removed", "### Misc\n- Stuff.\n\n### Removed")
        self.assertTrue(any("extra section" in p for p in rn.problems(text, 12)))

    def test_jargon_fails(self):
        for line, what in [("- Fixed in a1b2c3d4e5.", "commit hash"),
                           ("- Changed HomeView.swift.", "source-file name"),
                           ("- Calls `refresh()` less.", "code span"),
                           ("- TODO write this.", "placeholder")]:
            text = GOOD.replace("- Faster history reads.", line)
            self.assertTrue(any(what in p for p in rn.problems(text, 12)), line)

    def test_plain_numbers_and_versions_are_fine(self):
        text = GOOD.replace("- Faster history reads.", "- Home loads in 50 ms instead of 600 ms on plugin 0.9.2, build 1234.")
        self.assertEqual(rn.problems(text, 12), [])

    def test_entry_stops_at_next_entry(self):
        entry = rn.find_entry(GOOD, 12)
        self.assertEqual(entry[0], "## Build 12 · a calmer Home")
        self.assertFalse(any("older entry" in l for l in entry))

    def test_build_number_is_exact(self):
        self.assertIsNone(rn.find_entry(GOOD.replace("Build 12", "Build 120"), 12))

    def test_latest(self):
        self.assertEqual(rn.latest_build(GOOD + "\n## Build 9 · old\n"), 12)


class Cli(unittest.TestCase):
    def test_point_build_is_exact(self):
        for heading, requested, expected in [('114.1', '114.1', 0), ('114.1', '114', 1),
                                             ('114', '114.1', 1), ('114.10', '114.1', 1)]:
            with self.subTest(heading=heading, requested=requested):
                text = GOOD.replace('Build 12', 'Build ' + heading)
                self.assertEqual(run_cli('check', requested, text=text)[0], expected)

    def test_latest_point_build(self):
        text = '## Build 114.10\n## Build 114.2\n## Build 114\n'
        self.assertEqual(rn.latest_build(text), '114.10')
        self.assertEqual(run_cli('latest', text=text)[:2], (0, '114.10\n'))
        self.assertEqual(rn.latest_build(text + '## Build 115'), 115)

    def test_check_without_entry_fails(self):
        code, _, err = run_cli("check", "13", text=GOOD)
        self.assertEqual(code, 1)
        self.assertIn("can't be cut", err)

    def test_check_with_entry_passes(self):
        code, out, _ = run_cli("check", "12", text=GOOD)
        self.assertEqual(code, 0)
        self.assertIn("ready", out)

    def test_show_prints_entry(self):
        code, out, _ = run_cli("show", "12", text=GOOD)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("## Build 12"))
        self.assertIn("### Removed", out)

    def test_missing_changelog_fails(self):
        code, _, err = run_cli("check", "12")
        self.assertEqual(code, 1)
        self.assertIn("can't read", err)

    def test_repo_changelog_has_backfilled_builds(self):
        with open(os.path.join(HERE, os.pardir, "CHANGELOG.md"), encoding="utf-8") as f:
            text = f.read()
        for build in range(97, 102):
            self.assertEqual(rn.problems(text, build), [], build)


if __name__ == "__main__":
    unittest.main(verbosity=1)
