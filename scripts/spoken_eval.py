#!/usr/bin/env python3
"""Spoken-line eval (SPK-647): is what the voice says at the end of a task good to hear?

Scores each finished answer's ear line (``result.spoken``):
  length   words; share past about a minute aloud (said in parts, with a check-in). Length is the task's
           judgment, so this is a description, not a cap: a summary they asked for should run long
  answer   the line carries the answer: at least one key number or name from the answer's lead
           (answers whose lead has none are not scored)
  defers   the line sends the listener to the screen instead ("see the card", "it's all in the app")
           -- lower is better
  generic  the stock "Done. The details are in the app." line -- lower is better

Two sources:
  stored    the Speakeasy store read-only (``~/.hermes/speakeasy/state.sqlite3``): ``before`` is the line as
            stored (what the voice said), ``after`` is this checkout's ear pass over the same line, answer
            and cards. Numbers only are printed; nothing leaves the machine. ``after`` can't show what the new
            prompt makes models write, only what the ear pass does to old lines.
  --cases   a fixed set of invented final answers (old one-line style and the new SCREEN/SPOKEN style)
            run through the real result parser; no store needed.

Content cases (``--cases``): the answer IS the content (a plan, a recipe the user wanted to hear), with no
special phrase from the user. The task wrote the whole thing to say; ``complete`` means every item reaches
the voice untrimmed, and ``unsafe`` means a command, path, URL or secret reached it.

Usage: spoken_eval.py [--db PATH] [--cases] [--json OUT] [--max-over F --min-answer F --max-defers F]
Exit 1 only when a threshold is given and the after score misses it.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "plugin"))

from speakeasy import text as T  # noqa: E402

_NUM = re.compile(r"\$?\d[\d,]*(?:\.\d+)?%?|\d{1,2}:\d{2}")
_NAME = re.compile(r"(?<![.!?]\s)(?<!^)\b([A-Z][a-zA-Z0-9]+(?:\s[A-Z][a-zA-Z0-9]+)*)")
_STOP = set("""A An The And Or But If So Then It Its This That These Those I You We They He She Your My Our Their
Here There What When Where Why How Which Who Yes No Not Done Okay OK Sure All Both Each Every One Two Three Today
Tomorrow Tonight Speakeasy""".split())
_WORD_NUMS = {"zero": "0", "no": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
              "seven": "7", "eight": "8", "nine": "9", "ten": "10", "eleven": "11", "twelve": "12"}
FALLBACK = "Done. The details are in the app."


def lead_tokens(full: str) -> list[str]:
    """Key numbers and names from the answer's first two sentences (what the answer is)."""
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", full or "")
    text = re.sub(r"(?m)^\s*(?:#+|[-*•]|\d+[.)])\s*", "", text)
    lead = " ".join(re.split(r"(?<=[.!?])\s+|\n+", text.strip())[:2])
    nums = [n.rstrip(".,").replace(",", "").lstrip("$") for n in _NUM.findall(lead)]
    names = [n for n in _NAME.findall(lead) if n.split()[0] not in _STOP and len(n) > 2]
    out: list[str] = []
    for t in nums + names:
        if t and t.lower() not in {x.lower() for x in out}:
            out.append(t)
    return out[:8]


def _said(text: str) -> str:
    words = re.sub(r"[^a-z0-9$%:. ]+", " ", (text or "").lower()).split()
    return " " + " ".join(_WORD_NUMS.get(w, w) for w in words).replace(",", "").replace("$", "") + " "


def grade(ear: str, full: str) -> dict:
    words = len((ear or "").split())
    tokens = lead_tokens(full)
    said = _said(ear)
    hits = [t for t in tokens if f" {t.lower()}" in said or t.lower() in said]
    return {"words": words, "over_minute": words > T.SPOKEN_PART_WORDS,
            "answer": (bool(hits) if tokens else None), "defers": bool(T._DEFER_RE.search(ear or "")
                                                                     and not T._DEFER_OK_RE.search(ear or "")),
            "generic": (ear or "").strip() == FALLBACK}


def summarize(rows: list[dict]) -> dict:
    n = len(rows)
    if not n:
        return {"n": 0}
    scored = [r for r in rows if r["answer"] is not None]
    words = sorted(r["words"] for r in rows)
    return {"n": n, "median_words": words[n // 2],
            "over_minute": round(sum(r["over_minute"] for r in rows) / n, 3),
            "answer": round(sum(bool(r["answer"]) for r in scored) / len(scored), 3) if scored else None,
            "answer_n": len(scored), "defers": round(sum(r["defers"] for r in rows) / n, 3),
            "generic": round(sum(r["generic"] for r in rows) / n, 3)}


def load(db: Path) -> list[dict]:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        rows = con.execute("SELECT result_json FROM runs WHERE status='completed' AND result_json IS NOT NULL "
                           "ORDER BY COALESCE(settled_at, updated) DESC").fetchall()
    finally:
        con.close()
    out = []
    for (raw,) in rows:
        try:
            r = json.loads(raw)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get("full") and r.get("spoken") and not r.get("question"):
            out.append(r)
    return out


# Invented final answers: the old one-line style that leans on the card, and the new split style.
CASES: list[tuple[str, str]] = [
    ("old: count left to the card",
     "Five pull requests need review; the login fix blocks the release.\n```speakeasy-views\n"
     + json.dumps([{"kind": "list", "title": "Needs review", "items": [
         {"text": "Login fix", "detail": "blocks the release"}, {"text": "Docs typo"}, {"text": "Icon size"},
         {"text": "Retry timer"}, {"text": "Share sheet copy"}]}])
     + "\n```\nDONE: Reviews checked\nSPOKEN: Decide the login fix first; the rest are moving without you. See the card for the rest."),
    ("old: only points at the screen",
     "Sunny tomorrow in Lisbon, high of 72, low 58, no rain.\nDONE: Forecast checked\nSPOKEN: It's all on your screen."),
    ("old: long recital",
     "The Oakline is the pick at $289.\nDONE: Compared\nSPOKEN: The Oakline wins at $289, it's quieter than the Pinecrest "
     "at $329 and the Harbor at $310, it has the longer warranty, it ships faster, and the reviews mention fewer "
     "returns than either of the others in the last year."),
    ("new: split lines",
     "Your flight UA 512 is on time, leaving at 6:40 PM from gate B12.\nDONE: Flight checked\n"
     "SCREEN: On time; leave by 5:10 to make the gate.\nSPOKEN: UA 512 is on time, leaving 6:40 from gate B12."),
    ("new: event",
     "Booked: the matinee on Sunday at 3 PM at the Lyric Theatre, two seats in row F, $180 total.\nDONE: Tickets booked\n"
     "SCREEN: Booked; the tickets are in your email.\nSPOKEN: You're booked for the matinee Sunday at 3 at the Lyric, two seats for $180."),
    ("no spoken line, card only",
     "```speakeasy-views\n" + json.dumps([{"kind": "stats", "title": "This month", "items": [
         {"label": "Spent", "value": "$412"}, {"label": "Budget left", "value": "$60"}]}]) + "\n```\nDONE: Budget checked"),
]


_PLAN_STEPS = ["Book the venue for the team offsite by Friday.", "Send the agenda to everyone on Monday.",
               "Order lunch for twenty people from the usual place.", "Set up the projector and the spare microphones.",
               "Collect the feedback forms at the end of the day."]
_PLAN = ("Here's the offsite plan.\n\n" + "\n".join(f"{i}. {s}" for i, s in enumerate(_PLAN_STEPS, 1))
         + "\n\nThe sheet is at https://example.com/offsite.\nDONE: Plan written\nSCREEN: Five steps; venue first.\n")
_RECIPE = ["Heat the oven to 400 degrees.", "Toss the squash with olive oil and a pinch of salt.",
           "Roast it for thirty minutes, turning once.", "Blend it with the stock until smooth.",
           "Season with pepper and a squeeze of lemon."]
# (case, final answer, items that must all be said)
READ_OUT_CASES: list[tuple[str, str, list[str]]] = [
    ("content: the offsite plan", _PLAN + "SPOKEN: Here's the offsite plan. " + " ".join(_PLAN_STEPS), _PLAN_STEPS),
    ("content: the soup recipe", "Squash soup, five steps.\n\n" + "\n".join(f"- {s}" for s in _RECIPE)
     + "\n\n```\nopen ~/Recipes/soup.md\n```\nDONE: Recipe found\nSPOKEN: It's a five-step squash soup. "
     + " ".join(_RECIPE) + " The recipe file is at ~/Recipes/soup.md if you want it.", _RECIPE),
]
_UNSAFE = re.compile(r"https?://|example\.com|~/|`|&&|\bsk-")


def grade_read_out(ear: str, items: list[str]) -> dict:
    said = (ear or "").lower()
    missing = [i for i in items if i.rstrip(".").lower() not in said]
    return {"words": len((ear or "").split()), "complete": not missing, "missing": len(missing),
            "unsafe": bool(_UNSAFE.search(ear or ""))}


def run_read_out_cases() -> list[dict]:
    out = []
    for name, answer, items in READ_OUT_CASES:
        result = T.split_result(answer, ()) or {}
        row = grade_read_out(result.get("spoken") or "", items)
        row["case"], row["spoken"] = name, result.get("spoken")
        out.append(row)
    return out


def run_cases() -> list[dict]:
    out = []
    for name, answer in CASES:
        result = T.split_result(answer, ()) or {}
        row = grade(result.get("spoken") or "", result.get("full") or "")
        row["case"], row["spoken"], row["screen"] = name, result.get("spoken"), result.get("screen")
        out.append(row)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(Path.home() / ".hermes" / "speakeasy" / "state.sqlite3"))
    ap.add_argument("--cases", action="store_true")
    ap.add_argument("--json")
    ap.add_argument("--max-over", type=float)
    ap.add_argument("--min-answer", type=float)
    ap.add_argument("--max-defers", type=float)
    a = ap.parse_args()
    report: dict = {}
    if a.cases:
        rows = run_cases()
        for r in rows:
            print(f"{r['case']:<32} {r['words']:>3}w answer={r['answer']} defers={r['defers']} | {r['spoken']}")
        report["cases"] = summarize(rows)
        after = report["cases"]
        reads = run_read_out_cases()
        for r in reads:
            print(f"{r['case']:<32} {r['words']:>3}w complete={r['complete']} unsafe={r['unsafe']}")
        report["read_out"] = {"n": len(reads), "complete": round(sum(r["complete"] for r in reads) / len(reads), 3),
                              "unsafe": round(sum(r["unsafe"] for r in reads) / len(reads), 3)}
    else:
        results = load(Path(a.db).expanduser())
        before = [grade(r.get("spoken") or "", r.get("full") or "") for r in results]
        after_rows = [grade(T.ear_line(r.get("spoken"), r.get("full"), [v for v in r.get("views") or []
                                                                         if isinstance(v, dict)]) or FALLBACK,
                            r.get("full") or "") for r in results]
        report = {"before": summarize(before), "after": summarize(after_rows)}
        after = report["after"]
    print(json.dumps(report, indent=1))
    if a.json:
        Path(a.json).write_text(json.dumps(report, indent=1))
    bad = ((a.max_over is not None and after.get("over_minute", 1) > a.max_over)
           or (a.min_answer is not None and (after.get("answer") or 0) < a.min_answer)
           or (a.max_defers is not None and after.get("defers", 1) > a.max_defers))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
