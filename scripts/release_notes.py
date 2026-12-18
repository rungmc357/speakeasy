#!/usr/bin/env python3
"""Release-note gate: no build is cut without a plain-English `## Build NN` entry in CHANGELOG.md.

Every build gets one entry at the top of CHANGELOG.md, written for the people who use and test the
app (not for the engineers who built it):

    ## Build 102 · a short headline
    One optional line on what ships (iPhone build, plugin version, Mac app version).

    ### You'll notice
    - What looks or works differently, in everyday words.

    ### Fixed
    - What used to go wrong and now doesn't.

    ### Under the hood
    - Changes you can't see: tests, speed, cleanup.

    ### Removed
    - What's gone. "Nothing." is fine when nothing was removed.

All four sections are required and none may be empty ("Nothing." counts as content). The check also
refuses the things that make a note unreadable to a non-engineer: commit hashes, source-file names,
code spans and placeholder words.

Usage (standard library only):
    python3 scripts/release_notes.py check 102 [--changelog CHANGELOG.md]   # exit 1 if missing/bad
    python3 scripts/release_notes.py show 102 [--changelog CHANGELOG.md]    # print the entry
    python3 scripts/release_notes.py latest [--changelog CHANGELOG.md]      # newest build number
"""
import argparse
import os
import re
import sys

SECTIONS = ("You'll notice", "Fixed", "Under the hood", "Removed")
BUILD_NUMBER = r"[0-9]+(?:\.[0-9]+)?"
BUILD_HEAD = re.compile(rf"^## Build ({BUILD_NUMBER})(?=\s|$)")
ANY_H2 = re.compile(r"^## ")
H3 = re.compile(r"^### (.+?)\s*$")

# Things a plain-English note never contains.
JARGON = [
    (re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b"), "a commit hash"),
    (re.compile(r"\b[\w./-]+\.(?:swift|py|zsh|sh|ya?ml|json|plist|m|h|js|ts)\b"), "a source-file name"),
    (re.compile(r"`"), "a code span (write it in words)"),
    (re.compile(r"\b(?:TODO|TBD|FIXME|XXX)\b"), "a placeholder"),
]


def _norm(title):
    return title.replace("\u2019", "'").strip().rstrip(":").strip().lower()


def find_entry(text, build):
    """The lines of the `## Build NN` entry (heading included), or None."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = BUILD_HEAD.match(line)
        if m and m.group(1) == str(build):
            j = i + 1
            while j < len(lines) and not ANY_H2.match(lines[j]):
                j += 1
            return lines[i:j]
    return None


def latest_build(text):
    nums = (m.group(1) for line in text.splitlines() if (m := BUILD_HEAD.match(line)))
    newest = max(nums, key=lambda n: tuple(map(int, n.split("."))), default=None)
    # Preserve the integer return type for existing whole-build callers.
    return int(newest) if newest and "." not in newest else newest


def problems(text, build):
    """Plain-language reasons the entry for `build` isn't ready; empty when it is."""
    entry = find_entry(text, build)
    if entry is None:
        return [f"CHANGELOG.md has no '## Build {build}' entry. Add one at the top with the sections "
                + ", ".join(SECTIONS) + "."]
    out = []
    sections, current = {}, None
    for line in entry[1:]:
        m = H3.match(line)
        if m:
            current = _norm(m.group(1))
            if current in sections:
                out.append(f"'### {m.group(1)}' appears twice.")
            sections[current] = []
            continue
        if current is not None and line.strip():
            sections[current].append(line)
    wanted = {_norm(s): s for s in SECTIONS}
    for key, name in wanted.items():
        if key not in sections:
            out.append(f"Build {build} is missing its '### {name}' section.")
        elif not any(re.sub(r"^[-*]\s*", "", l).strip() for l in sections[key]):
            out.append(f"Build {build}'s '### {name}' section is empty (write \"Nothing.\" if so).")
    extra = [k for k in sections if k not in wanted]
    for k in extra:
        out.append(f"Build {build} has an extra section '### {k}'; use only: " + ", ".join(SECTIONS) + ".")
    order = [k for k in sections if k in wanted]
    if order != [k for k in wanted if k in order]:
        out.append(f"Build {build}'s sections are out of order; use: " + ", ".join(SECTIONS) + ".")
    for n, line in enumerate(entry, 1):
        for rx, what in JARGON:
            if rx.search(line):
                out.append(f"Build {build}, line {n} has {what}: {line.strip()[:100]}")
                break
    return out


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def main(argv=None):
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description="Check or print a build's plain-English release note.")
    ap.add_argument("cmd", choices=("check", "show", "latest"))
    ap.add_argument("build", nargs="?")
    ap.add_argument("--changelog", default=os.path.join(here, os.pardir, "CHANGELOG.md"))
    a = ap.parse_args(argv)
    try:
        text = _read(a.changelog)
    except OSError as e:
        print(f"Release note check: can't read {a.changelog}: {e.strerror}", file=sys.stderr)
        return 1
    if a.cmd == "latest":
        n = latest_build(text)
        if n is None:
            print("No '## Build NN' entries yet.", file=sys.stderr)
            return 1
        print(n)
        return 0
    if a.build is None:
        ap.error("a build number is required")
    if not re.fullmatch(BUILD_NUMBER, a.build):
        ap.error("expected a build number such as 114 or 114.1")
    bad = problems(text, a.build)
    if bad:
        print(f"Release note for build {a.build} is not ready, so this build can't be cut:", file=sys.stderr)
        for p in bad:
            print(f"  - {p}", file=sys.stderr)
        return 1
    if a.cmd == "show":
        print("\n".join(find_entry(text, a.build)).rstrip())
    else:
        print(f"Release note for build {a.build}: ready.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
