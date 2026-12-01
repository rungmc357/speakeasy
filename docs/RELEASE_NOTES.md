# Release notes

Every Speakeasy build ships with one plain-English note in [CHANGELOG.md](../CHANGELOG.md), so anyone can tell what a build changed without reading commits.

## The shape

```
## Build 102 · a short headline
One line on what ships (iPhone build, plugin version, Mac app version).

### You'll notice
- What looks or works differently, in everyday words.

### Fixed
- What used to go wrong and now doesn't.

### Under the hood
- Changes you can't see: tests, speed, cleanup.

### Removed
- What's gone. "Nothing." is fine.
```

- All four parts, in that order, none empty.
- Written for the people who use and test the app: say what they'll see or what stopped going wrong.
- No commit hashes, file names, code or placeholder words.
- The newest build goes at the top. Plugin-only releases between builds can keep their own "Plugin 0.x.y" entries.

## The check

```
python3 scripts/release_notes.py check 102    # exit 1 with the reasons when it isn't ready
python3 scripts/release_notes.py show 102     # print the entry
```

The release step runs this check before it archives or uploads an iPhone build, against the shared checkout that build compiles with, and stops if the entry is missing or incomplete. Its own tests: `python3 scripts/test_release_notes.py`.

## While building

When a piece of work is finished, write one line for it in the same shape (which part it belongs in, plus the sentence). The release step gathers those lines into the build's entry.
