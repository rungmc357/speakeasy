#!/usr/bin/env python3
"""Offline card-quality eval over stored real results (SPK-646).

Reads the Speakeasy store read-only (``~/.hermes/speakeasy/state.sqlite3``, ``runs.result_json``) and scores
the cards finished answers came with. Nothing leaves the machine: the report prints numbers only, and
the optional side-model picks are cached under ``~/.hermes/cache/speakeasy-card-eval/`` (0700).

Scores (higher is better unless noted):
  answer   cards that carry the answer: at least half the key numbers, dates and names of the answer's
           first line appear on the card
  links    answers with an action link (approve, cart, tickets, track...) whose card carries every one
  fit      cards whose family matches what the answer is (times + venue -> event, a flight number ->
           flight, a markdown table -> table...), and no card for advice or a single fact
  labels   key points / card rows that are a bare label ("Ship to", "Oct 5") -- lower is better
  choices  question cards whose options carry what's needed to pick (detail, facts or 3+ words)

  baseline  the cards as stored (what the apps showed)
  after     this checkout's pipeline over the same answers: required fields + kept links on the stored
            cards, and with --pick N the card picked after the answer by the user's own side model for the
            N most recent answers that carry data (cached; --refresh re-asks)

Usage: card_eval.py [--db PATH] [--pick N] [--refresh] [--json OUT] [--min-answer F --min-links F]
Exit 1 only when --min-* thresholds are given and the after score falls below them.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "plugin"))

from speakeasy import cardpick  # noqa: E402
from speakeasy.text import summary_points  # noqa: E402

CACHE = Path.home() / ".hermes" / "cache" / "speakeasy-card-eval"
_STOP = set("""A An The And Or But If So Then It Its This That These Those I You We They He She Your My Our Their
Here There What When Where Why How Which Who Yes No Not Done Okay OK Sure All Both Each Every One Two Three Today
Tomorrow Tonight""".split())
_NUM = re.compile(r"\$?\d[\d,]*(?:\.\d+)?%?|\d{1,2}:\d{2}")
_NAME = re.compile(r"(?<![.!?]\s)(?<!^)\b([A-Z][a-zA-Z0-9]+(?:\s[A-Z][a-zA-Z0-9]+)*)")
_FLIGHT = re.compile(r"\b(?:[A-Z]{2}|[A-Z]\d|\d[A-Z])\s?\d{2,4}\b")
_AIR = re.compile(r"(?i)\b(?:depart|arriv|land|gate|terminal|boarding|flight)")
_PACKAGE = re.compile(r"(?i)\b(?:tracking|out for delivery|delivered|in transit|shipped|carrier|ups|fedex|usps|dhl)\b")
_EVENT = re.compile(r"(?i)\b(?:tickets?|reservation|reserved|booked|booking|seats?|table for)\b")
_VENUE = re.compile(r"(?i)\b(?:theat(?:re|er)|venue|restaurant|hall|stadium|arena|club|at \d+ [A-Z])")
_TABLE = re.compile(r"(?m)^\s*\|.*\|\s*$\n^\s*\|?\s*:?-{3,}")
_TIMED = re.compile(r"(?im)^\s*(?:[-*•]|\d+[.)])?\s*\**(?:mon|tue|wed|thu|fri|sat|sun|today|tomorrow|\d{1,2}(?::\d{2})?\s?(?:am|pm)|"
                    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? \d{1,2})\b")


def card_text(cards: list[dict]) -> str:
    out: list[str] = []

    def walk(v):
        if isinstance(v, dict):
            for k, x in v.items():
                if k not in ("kind", "_family"):
                    walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
        elif isinstance(v, (str, int, float)) and not isinstance(v, bool):
            out.append(str(v))
    walk(cards)
    return " ".join(out)


def _norm(s: str) -> str:
    return " " + re.sub(r"[^a-z0-9$%:.]+", " ", s.lower()).strip() + " "


def key_tokens(result: dict) -> list[str]:
    lead = result.get("headline") or ""
    full = result.get("full") or ""
    first = re.split(r"(?<=[.!?])\s+|\n", full.strip(), maxsplit=1)[0] if full else ""
    text = f"{lead} {first}".strip()
    nums = [n.rstrip(".,").replace(",", "") for n in _NUM.findall(text)]
    names = [n for n in _NAME.findall(text) if n.split()[0] not in _STOP and len(n) > 2]
    seen, out = set(), []
    for t in nums + names:
        k = t.lower()
        if k not in seen:
            seen.add(k)
            out.append(t)
    return out[:8]


def carries_answer(result: dict, cards: list[dict]) -> bool | None:
    tokens = key_tokens(result)
    if not tokens:
        return None
    text = _norm(card_text(cards).replace(",", ""))
    hits = sum(1 for t in tokens if _norm(t).strip() and _norm(t) in text or t.lower().replace(",", "") in text)
    return hits * 2 >= len(tokens)


def expected_family(full: str) -> str | None:
    """What the answer is, by plain rules over its lead (the first 300 characters: what the answer is
    about, not every word it mentions); None when no rule speaks."""
    lead = re.sub(r"(?m)^(?:STATUS|DETAIL):.*$", "", full).strip()[:300]
    m = _FLIGHT.search(lead)
    if m and _AIR.search(lead[max(0, m.start() - 80):m.end() + 80]):
        return "flight"
    if re.search(r"(?i)\b(?:tracking|out for delivery|in transit)\b", lead):
        return "flight"
    if _EVENT.search(lead) and cardpick._WHEN.search(lead) and _VENUE.search(lead):
        return "event"
    if _TABLE.search(full):
        return "table"
    if len(_TIMED.findall(full)) >= 3:
        return "schedule"
    if len(full) < 300 and not re.search(r"\d", full) and "https://" not in full:
        return "none"
    return None


FIT_ALIASES = {"event": {"event", "schedule", "action"}, "flight": {"flight"}, "table": {"table", "number"},
               "schedule": {"schedule", "event"}}


def fits(expected: str | None, cards: list[dict], pick_family: str | None = None) -> bool | None:
    content = [c for c in cards if c.get("kind") not in cardpick.AUTHORITATIVE]
    if expected is None:
        return None
    if expected == "none":
        return not content
    if not content:
        return False
    if any(c.get("kind") not in cardpick.KIND_FAMILY for c in content):
        return True   # a live-data widget from the task's own tools (weather, a game, devices) is its own fit
    fams = {pick_family} if pick_family else set()
    fams |= {cardpick.family(c) for c in content}
    return bool(fams & FIT_ALIASES.get(expected, {expected}))


def label_points(result: dict, cards: list[dict], points: list[str] | None) -> tuple[int, int]:
    bad = total = 0
    for p in points or []:
        total += 1
        bad += len(str(p).split()) <= 3 and not re.search(r"\d{2,}|[$%]", str(p))
    for c in cards:
        if c.get("kind") == "list":
            for i in c.get("items") or []:
                total += 1
                bad += cardpick._label_only(i.get("text") or "", i.get("detail") or "")
        if c.get("kind") == "stats":
            for i in c.get("items") or []:
                total += 1
                bad += not re.search(r"\d", str(i.get("value") or ""))
    return bad, total


def informative_choices(cards: list[dict]) -> bool | None:
    q = next((c for c in cards if c.get("kind") == "question"), None)
    if not q:
        return None
    opts = q.get("options") or []
    if not opts:
        return None
    good = [o for o in opts if isinstance(o, dict) and (o.get("detail") or o.get("facts"))
            or len(str(o.get("text") if isinstance(o, dict) else o).split()) >= 3]
    return len(good) * 2 >= len(opts)


def score(rows: list[tuple[dict, list[dict], list[str] | None, str | None]]) -> dict:
    s = {"answers": len(rows), "with_card": 0, "answer": [0, 0], "links": [0, 0], "fit": [0, 0],
         "labels": [0, 0], "choices": [0, 0], "fragmented": 0}
    for result, cards, points, fam in rows:
        content = [c for c in cards if c.get("kind") not in cardpick.AUTHORITATIVE]
        if content:
            s["with_card"] += 1
            c = carries_answer(result, content)
            if c is not None:
                s["answer"][1] += 1
                s["answer"][0] += c
        links = cardpick.action_links(result.get("full") or "")
        if links and content:
            s["links"][1] += 1
            on = cardpick.urls_on(content)
            s["links"][0] += all(lk["url"] in on for lk in links)
        f = fits(expected_family(result.get("full") or ""), cards, fam)
        if f is not None:
            s["fit"][1] += 1
            s["fit"][0] += f
        b, t = label_points(result, content, points)
        s["labels"][0] += b
        s["labels"][1] += t
        ch = informative_choices(cards)
        if ch is not None:
            s["choices"][1] += 1
            s["choices"][0] += ch
        kinds = [c.get("kind") for c in content]
        s["fragmented"] += any(kinds.count(k) > 1 for k in set(kinds))
    for k in ("answer", "links", "fit", "labels", "choices"):
        n, d = s[k]
        s[k] = {"n": n, "of": d, "pct": round(100 * n / d, 1) if d else None}
    return s


def load(db: Path) -> list[dict]:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        rows = con.execute("SELECT idem_key, result_json, title FROM runs WHERE status='completed' AND result_json IS NOT NULL "
                           "ORDER BY COALESCE(settled_at, updated) DESC").fetchall()
    finally:
        con.close()
    out = []
    for key, raw, title in rows:
        try:
            r = json.loads(raw)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get("full"):
            r["_key"], r["_title"] = key, title or ""
            out.append(r)
    return out


def carries_data(r: dict) -> bool:
    full = r.get("full") or ""
    return len(full) >= 120 and (len(re.findall(r"\d", full)) >= 4 or "https://" in full or bool(r.get("views")))


def pick_for(r: dict, refresh: bool) -> dict | None:
    """The side model's card for one stored answer (the production shaper), cached on disk."""
    CACHE.mkdir(mode=0o700, parents=True, exist_ok=True)
    from speakeasy import router
    digest = hashlib.sha256((router._SHAPE_PROMPT + "\n" + (r.get("full") or "")).encode()).hexdigest()[:24]
    path = CACHE / f"{digest}.json"
    if path.exists() and not refresh:
        data = json.loads(path.read_text())
    else:
        shape = _shape_direct(r) if os.environ.get("CARD_EVAL_DIRECT") != "0" else None
        if shape is None:
            shape = router.result_shape(r.get("_title") or "", r.get("full") or "", timeout=60.0)
        data = {"card": (shape or {}).get("_card"), "refused": (shape or {}).get("_card_refused"), "ok": shape is not None}
        if shape is None:
            return data   # never cache a side model that didn't answer
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh)
    return data


def _shape_direct(r: dict) -> dict | None:
    """The production shaper prompt sent straight to the user's configured title model when it is an
    OpenAI-compatible endpoint (auxiliary.title_generation base_url + key_env in their config.yaml), so
    the eval runs outside the gateway. None to fall back to Hermes' own auxiliary client."""
    import urllib.request
    from speakeasy import router
    try:
        import yaml
        cfg = yaml.safe_load((Path.home() / ".hermes" / "config.yaml").read_text()) or {}
        aux = ((cfg.get("auxiliary") or {}).get("title_generation") or {})
        base, model = aux.get("base_url"), aux.get("model")
        key = aux.get("api_key") or os.environ.get(aux.get("key_env") or "", "")
        if not (base and model and key):
            return None
        body = {"model": model, "max_tokens": 2400, "messages": [
            {"role": "system", "content": router._SHAPE_PROMPT},
            {"role": "user", "content": f"Request: {(r.get('_title') or '')[:400]}\n\nReport:\n{(r.get('full') or '')[:9000]}"}]}
        req = urllib.request.Request(base.rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                     headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                              "User-Agent": "SpeakeasyCardEval/1"})
        with urllib.request.urlopen(req, timeout=90) as resp:
            raw = json.loads(resp.read())["choices"][0]["message"]["content"] or ""
    except Exception as exc:
        print(f"(direct side model call failed: {type(exc).__name__})", file=sys.stderr)
        return None
    return router.clean_shape(raw) or {}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(Path.home() / ".hermes" / "speakeasy" / "state.sqlite3"))
    ap.add_argument("--pick", type=int, default=0)
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--json")
    ap.add_argument("--min-answer", type=float)
    ap.add_argument("--min-links", type=float)
    a = ap.parse_args()
    results = load(Path(a.db).expanduser())
    if a.pick:
        _bootstrap_hermes()
    base, after, picked_base, picked_after = [], [], [], []
    picks = {r["_key"] for r in [r for r in results if carries_data(r) and not r.get("question")][:a.pick]}
    if picks:
        # Ask the side model for the sample a few at a time (cached; the loop below reads the cache).
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda r: pick_for(r, a.refresh), [r for r in results if r["_key"] in picks]))
        a.refresh = False
    stats = {"picked": 0, "pick_failed": 0, "pick_none": 0}
    for r in results:
        stored = [v for v in r.get("views") or [] if isinstance(v, dict)]
        base_row = (r, stored, r.get("summary_points"), None)
        base.append(base_row)
        vetted = cardpick.vet(stored, r.get("full") or "")
        fam = None
        if r["_key"] in picks:
            data = pick_for(r, a.refresh)
            card = (data or {}).get("card")
            if not (data or {}).get("ok"):
                stats["pick_failed"] += 1
            elif card:
                stats["picked"] += 1
                fam = card.get("_family") or cardpick.family(card)
                vetted = cardpick.vet(stored, r.get("full") or "", card)
            else:
                stats["pick_none"] += 1
                vetted = cardpick.vet(stored, r.get("full") or "")
        after_row = (r, vetted, summary_points(r.get("full")) if r.get("summary_points") else None, fam)
        after.append(after_row)
        if r["_key"] in picks:
            picked_base.append(base_row)
            picked_after.append(after_row)
    report = {"baseline": score(base), "after": score(after)}
    if a.pick:
        report["sample"] = {"size": len(picks), **stats, "baseline": score(picked_base), "after": score(picked_after)}
    print(render(report))
    af = report["after"]
    print("card-eval: " + " ".join(f"{k} {af[k]['pct']}%" for k in ("answer", "links", "fit", "labels")))
    if a.json:
        Path(a.json).write_text(json.dumps(report, indent=1))
    fail = False
    if a.min_answer is not None and (report["after"]["answer"]["pct"] or 0) < a.min_answer:
        fail = True
    if a.min_links is not None and (report["after"]["links"]["pct"] or 0) < a.min_links:
        fail = True
    return 1 if fail else 0


def render(report: dict) -> str:
    lines = []

    def block(name: str, s: dict) -> None:
        lines.append(f"{name}: {s['answers']} answers, {s['with_card']} with a card, {s['fragmented']} split into same-kind cards")
        for k, label in (("answer", "card carries the answer"), ("links", "action links kept"),
                         ("fit", "kind fits"), ("labels", "label-only points (lower is better)"),
                         ("choices", "choices carry what's needed")):
            v = s[k]
            lines.append(f"  {label:38s} {v['pct'] if v['pct'] is not None else '-':>6}%  ({v['n']}/{v['of']})")
    block("baseline (as stored)", report["baseline"])
    block("after (this checkout; the sample also gets its after-answer pick)", report["after"])
    if "sample" in report:
        sm = report["sample"]
        lines.append(f"picked after the answer: {sm['size']} recent answers with data; {sm['picked']} got a card, "
                     f"{sm['pick_none']} plain text, {sm['pick_failed']} side model unavailable")
        block("  sample baseline", sm["baseline"])
        block("  sample after", sm["after"])
    return "\n".join(lines)


def _bootstrap_hermes() -> None:
    """The user's own side model, the way the gateway reaches it (credentials from their Hermes)."""
    agent = Path.home() / ".hermes" / "hermes-agent"
    sys.path.insert(0, str(agent))
    try:
        from hermes_cli.config import load_env
        for k, v in (load_env() or {}).items():
            os.environ.setdefault(k, v)
    except Exception as exc:  # the eval still scores stored cards without a side model
        print(f"(side model unavailable: {type(exc).__name__})", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
