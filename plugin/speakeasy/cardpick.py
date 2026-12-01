"""Cards picked after the answer (SPK-646).

A finished answer gets at most one picture, chosen once the research is done from a short list of
content families, so the user can decide (or have what they asked for) without opening the card.
Each family has required fields: the answer itself, its key date/place/price, and any link the user
has to tap. A card missing them is not drawn; the answer stays plain text. No card for advice or a
single fact. Every action link in the answer rides on the card.

The side model (``router.result_shape``) proposes a ``card``; ``from_pick`` turns it into a catalog
view the apps already draw, and ``vet`` checks every card (the agent's too) against the answer.
"""
from __future__ import annotations

import re
from typing import Any

# family -> what it is for (the side model's menu, kept short on purpose).
FAMILIES: dict[str, str] = {
    "verdict": "a yes/no or why answer: the answer in one line plus 1-4 reasons",
    "number": "the answer is figures: 2-6 numbers, each about the answer (never about the work done)",
    "event": "something at a time and place (tickets, a booking, a reservation, an appointment)",
    "flight": "a flight (number, route, times, status) or a package (item, status, ETA)",
    "schedule": "what happens when: 2 or more dated or timed items",
    "table": "2-4 things compared on the same attributes",
    "list": "2 or more things to act on, pick from or tick off, each with what it is",
    "place": "one or more locations with their area or address",
    "action": "the user has to tap something to finish (approve, pay, open the cart, sign): what and the link",
    "document": "one thing to open (a report, page, file, album) with its one-line summary",
}

# Catalog kinds -> family, for cards the agent drew. Kinds not listed are live-data widgets the
# agent fills from its tools (weather, a game, home devices...): kept when valid, never re-picked.
KIND_FAMILY: dict[str, str] = {
    "entity": "verdict", "fact": "number", "stats": "number", "metric": "number", "chart": "number",
    "progress": "number", "flight": "flight", "package": "flight", "calendar_day": "schedule",
    "agenda": "schedule", "timeline": "schedule", "comparison": "table", "compare": "table",
    "list": "list", "rows": "list", "steps": "list", "place": "place", "places": "place", "route": "place",
    "question": "action", "confirm": "action", "draft": "action", "message_draft": "action",
    "preview": "document", "media": "document", "site": "document",
}
# Kinds the busy agent reaches for when nothing else fits: these give way to a better-fitting pick.
GENERIC = {"stats", "list", "steps", "fact", "entity", "comparison", "flow", "before_after", "devices",
           "lanes", "progress", "chart"}
# Never touched here: the user must answer or approve these exactly as the task sent them.
AUTHORITATIVE = {"question", "confirm", "draft", "message_draft"}

_DIGIT = re.compile(r"\d")
_URL = re.compile(r"https://[^\s<>()\[\]\"']+")
_MD_LINK = re.compile(r"\[([^\]\n]{1,120})\]\((https://[^\s)]{4,500})\)")
# A link the user is meant to tap to get the thing done (not a source cited for a fact).
_ACTION_WORDS = re.compile(
    r"(?i)\b(?:approve|pay|checkout|check out|cart|buy|order|book|reserve|rsvp|sign(?: in| up)?|confirm|accept|"
    r"join|track|download|install|open|view|reply|respond|register|apply|claim|renew|cancel|manage|"
    r"tickets?|boarding pass|receipt|invoice|merge|deploy|preview|watch|listen|play|start|continue|finish|"
    r"complete|submit|upload|log ?in)\b")
_PROCESS_LABEL = re.compile(r"(?i)\b(?:checked|scanned|searched|looked at|queried|calls? made|tool calls?|steps? taken|"
                            r"files? read|repos?|sources?|pages? read|minutes? spent)\b")
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_WEEKDAY = r"(?:mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)[a-z]*\.?"
_WHEN = re.compile(rf"(?i)\b(?:\d{{1,2}}(?::\d{{2}})?\s?(?:am|pm)\b|\d{{1,2}}:\d{{2}}|{_MONTH}\s+\d{{1,2}}|\d{{1,2}}\s+{_MONTH}|"
                   rf"{_WEEKDAY}\b|today|tonight|tomorrow|\d{{4}}-\d{{2}}-\d{{2}})")
MAX_CARD_LINKS = 2   # the apps draw two link buttons under a card


def _s(value: Any) -> str:
    return " ".join(str(value or "").split()).strip() if isinstance(value, (str, int, float)) else ""


def family(view: dict[str, Any]) -> str | None:
    if view.get("_family") in FAMILIES:
        return view["_family"]
    return KIND_FAMILY.get(str(view.get("kind") or ""))


# -- links ---------------------------------------------------------------------------------------

def action_links(answer: str) -> list[dict[str, str]]:
    """Links in the answer the user has to tap to finish (markdown labels or the sentence around a bare
    link say so: Approve, Open cart, Track, Tickets...). Sources cited for a fact are not actions."""
    out: list[dict[str, str]] = []
    text = str(answer or "")
    seen: set[str] = set()
    for m in _MD_LINK.finditer(text):
        label, url = m.group(1).strip(), m.group(2).rstrip(".,;:!?")
        line_start = text.rfind("\n", 0, m.start()) + 1
        # The words leading to this link in its own sentence ("Approve it here:"), never an earlier link's.
        before = re.split(r"[.!?]\s+|\)", text[line_start:m.start()])[-1][-80:]
        if url not in seen and (_ACTION_WORDS.search(label) or _ACTION_WORDS.search(before)):
            seen.add(url)
            out.append({"label": _button(label, before), "url": url})
    bare = _MD_LINK.sub(" ", text)
    for m in _URL.finditer(bare):
        url = m.group(0).rstrip(".,;:!?")
        line_start = bare.rfind("\n", 0, m.start()) + 1
        line_end = bare.find("\n", m.end())
        line = bare[line_start:line_end if line_end >= 0 else len(bare)]
        if url not in seen and _ACTION_WORDS.search(line.replace(url, " ")):
            seen.add(url)
            out.append({"label": _button("", line.replace(url, " ")), "url": url})
    return out


def _button(label: str, context: str) -> str:
    """A short button label: the link's own words when they're short, else the action word nearby."""
    label = re.sub(r"[*_`]+", "", label).strip()
    if label and len(label.split()) <= 4 and not label.startswith("http"):
        return label[:40]
    m = _ACTION_WORDS.search(label) or _ACTION_WORDS.search(context)
    return (m.group(0).capitalize() if m else "Open")[:40]


def urls_on(view: Any) -> set[str]:
    if isinstance(view, dict):
        return set().union(*(urls_on(v) for v in view.values())) if view else set()
    if isinstance(view, list):
        return set().union(*(urls_on(v) for v in view)) if view else set()
    return {view.rstrip(".,;:!?")} if isinstance(view, str) and view.startswith("https://") else set()


def keep_links(view: dict[str, Any], links: list[dict[str, str]]) -> dict[str, Any]:
    """Every action link the answer gives, on the card: the card's own page counts; the rest become its
    link buttons, actions first, before any link the agent offered."""
    if not links or view.get("kind") in AUTHORITATIVE:
        return view
    own = urls_on({k: v for k, v in view.items() if k != "links"})
    missing = [lk for lk in links if lk["url"] not in own]
    if not missing:
        return view
    offered = [lk for lk in view.get("links") or [] if lk.get("url") not in {m["url"] for m in missing}]
    merged = (missing + offered)[:max(MAX_CARD_LINKS, len(missing))]
    return {**view, "links": merged}


# -- required fields ------------------------------------------------------------------------------

def _label_only(text: str, detail: str = "") -> bool:
    """"Ship to", "Paid with", "Oct 5": a label with nothing said about it."""
    t = _s(text).rstrip(":")
    if _s(detail):
        return False
    words = t.split()
    return len(words) <= 3 and not re.search(r"[$%€£]|\d{2,}|\d+\s?(?:am|pm)", t, re.I) and not t.endswith((".", "!"))


def _items(view: dict[str, Any], key: str = "items") -> list[dict[str, Any]]:
    return [i for i in view.get(key) or [] if isinstance(i, dict)]


def missing(view: dict[str, Any], answer: str = "", strict: bool = True) -> list[str]:
    """What a card lacks before it may be drawn (empty = complete). Required: the answer itself, the
    key date/place/price, every item it claims, and (``strict``, the after-answer pick) a reason to
    exist beyond a single fact. A card the agent drew from its own tools is held to the required
    fields only: a one-row inbox or a one-step release can be the whole answer."""
    many = 2 if strict else 1
    kind, fam = view.get("kind"), family(view)
    lack: list[str] = []
    if kind in AUTHORITATIVE or kind not in KIND_FAMILY:
        return lack   # decisions and live-data widgets are validated where they're made
    if kind == "entity":
        facts = [f for f in _items(view, "facts") if _s(f.get("value"))]
        if not _s(view.get("title")):
            lack.append("answer")
        if fam == "event":
            joined = " ".join([_s(view.get("subtitle"))] + [_s(f.get("label")) + " " + _s(f.get("value")) for f in facts])
            if not _WHEN.search(joined):
                lack.append("when")
            if not any(re.match(r"(?i)where|venue|place|address|theat|location", _s(f.get("label"))) for f in facts) \
                    and " · " not in _s(view.get("subtitle")):
                lack.append("where")
        elif fam == "action":
            if not (view.get("links") or view.get("url")):
                lack.append("link")
        elif fam == "document":
            if not (view.get("url") or _s(view.get("summary"))):
                lack.append("summary")
        elif not facts and not _s(view.get("summary")):
            lack.append("reasons")
    elif kind in ("stats", "fact", "metric", "progress"):
        items = _items(view) if kind == "stats" else [{"label": view.get("label") or view.get("title"),
                                                      "value": view.get("value")}]
        real = [i for i in items if (_DIGIT.search(_s(i.get("value"))) or not strict and _s(i.get("value")))
                and _s(i.get("label")) and not _PROCESS_LABEL.search(_s(i.get("label")))]
        if not real:
            lack.append("number")
        elif strict and kind == "stats" and len(real) < 2 and not real[0].get("delta"):
            lack.append("single fact")
        elif strict and kind == "fact":
            lack.append("single fact")
        if kind == "stats" and len(real) < len(items) / 2:
            lack.append("numbers about the work, not the answer")
    elif kind == "chart":
        if not any(len(s.get("values") or []) >= 2 for s in _items(view, "series")):
            lack.append("series")
    elif kind == "flight":
        if not (_s(view.get("number")) or _s(view.get("airline"))):
            lack.append("flight")
        if not (_s(view.get("departs")) or _s(view.get("arrives")) or _s(view.get("status"))):
            lack.append("when")
    elif kind == "package":
        if not (_s(view.get("status")) or _s(view.get("eta"))):
            lack.append("status")
    elif kind == "timeline":
        items = [i for d in _items(view, "days") for i in _items(d)]
        if len([i for i in items if _s(i.get("what"))]) < many:
            lack.append("items")
    elif kind in ("comparison",):
        rows = _items(view, "rows")
        if len(view.get("columns") or []) < 2 or len(rows) < 2 or any(not any(_s(v) for v in r.get("values") or []) for r in rows):
            lack.append("table")
    elif kind in ("list", "rows"):
        items = _items(view)
        named = [i for i in items if _s(i.get("text") or i.get("name"))]
        if len(named) < many:
            lack.append("items")
        bare = [i for i in named if _label_only(i.get("text") or i.get("name") or "", i.get("detail") or i.get("note")
                                                or i.get("state") or i.get("amount") or i.get("url") or "")]
        if kind == "list" and named and len(bare) * 2 > len(named):
            lack.append("label-only items")
    elif kind == "steps":
        if len(view.get("items") or []) < many:
            lack.append("items")
    elif kind == "place":
        if not _s(view.get("name")) or not (_s(view.get("address")) or view.get("lat") is not None):
            lack.append("where")
    elif kind == "places":
        if len([i for i in _items(view) if _s(i.get("name"))]) < 1:
            lack.append("items")
    return lack


# -- the side model's pick -> a catalog view ---------------------------------------------------------

def _facts(raw: Any, cap: int = 6) -> list[dict[str, str]]:
    out = []
    for f in raw if isinstance(raw, list) else []:
        if isinstance(f, dict) and _s(f.get("label")) and _s(f.get("value")):
            out.append({"label": _s(f["label"])[:40], "value": _s(f["value"])[:120]})
        elif isinstance(f, str) and ":" in f:
            label, value = f.split(":", 1)
            if _s(label) and _s(value):
                out.append({"label": _s(label)[:40], "value": _s(value)[:120]})
    return out[:cap]


def from_pick(raw: Any) -> dict[str, Any] | None:
    """The side model's ``card`` ({"family": ..., fields}) as a view the apps already draw, validated
    like any card; None for no card, an unknown family or a card missing its required fields."""
    from . import views
    if not isinstance(raw, dict) or raw.get("family") not in FAMILIES:
        return None
    fam = raw["family"]
    links = [lk for lk in (raw.get("links") or []) if isinstance(lk, dict)]
    if fam == "verdict":
        reasons = _facts(raw.get("reasons"), 4)
        body = {"kind": "entity", "title": raw.get("answer"), "summary": raw.get("detail"), "facts": reasons}
    elif fam == "event":
        facts = [{"label": k.capitalize(), "value": raw.get(k)} for k in ("when", "where") if _s(raw.get(k))]
        facts += _facts(raw.get("facts"), 4)
        body = {"kind": "entity", "title": raw.get("what") or raw.get("title"),
                "subtitle": " · ".join(_s(raw.get(k)) for k in ("when", "where") if _s(raw.get(k))),
                "facts": facts, "url": raw.get("url")}
    elif fam == "action":
        body = {"kind": "entity", "title": raw.get("what") or raw.get("title"), "summary": raw.get("detail"),
                "facts": _facts(raw.get("facts"), 4), "url": raw.get("url")}
    elif fam == "document":
        body = {"kind": "preview", "entity": "document", "title": raw.get("title"), "summary": raw.get("summary"),
                "url": raw.get("url"), "sub": raw.get("sub")}
    elif fam == "number":
        if raw.get("series"):
            body = {"kind": "chart", **{k: raw.get(k) for k in ("title", "style", "unit", "labels", "series", "metric", "sort")}}
        else:
            body = {"kind": "stats", "title": raw.get("title"), "items": raw.get("items")}
    elif fam == "flight":
        body = {"kind": "package" if raw.get("item") or raw.get("carrier") and not raw.get("number") else "flight",
                **{k: v for k, v in raw.items() if k not in ("family", "links")}}
    elif fam == "schedule":
        items = [i for i in raw.get("items") or [] if isinstance(i, dict)]
        days: list[dict[str, Any]] = []
        for i in items:
            label = _s(i.get("day")) or (days[-1]["label"] if days else _s(raw.get("title")) or "When")
            if not days or days[-1]["label"] != label:
                days.append({"label": label, "items": []})
            days[-1]["items"].append({k: i.get(k) for k in ("when", "what", "where", "url")})
        body = {"kind": "timeline", "title": raw.get("title"), "days": days}
    elif fam == "table":
        body = {"kind": "comparison", **{k: raw.get(k) for k in ("title", "columns", "rows", "winner")}}
    elif fam == "list":
        body = {"kind": "list", "title": raw.get("title"), "items": raw.get("items")}
    elif fam == "place":
        items = [i for i in raw.get("items") or [] if isinstance(i, dict)]
        if len(items) == 1 or not items:
            one = items[0] if items else raw
            body = {"kind": "place", **{k: one.get(k) for k in ("name", "category", "address", "rating", "price",
                                                                "url", "lat", "lon", "hours_today")}}
        else:
            body = {"kind": "places", "title": raw.get("title"), "items": items}
    else:
        return None
    body = {k: v for k, v in body.items() if v not in (None, "", [], {})}
    if links:
        body["links"] = links
    view = views.clean(body)
    if not view:
        return None
    if fam in ("verdict", "event", "action"):
        view["_family"] = fam   # all three draw as an entity card; the family decides what's required
    return None if missing(view) else view


# -- vetting a result's cards ------------------------------------------------------------------------

def _merge_home(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One room, one card: several home cards (one per lamp) become one with every device."""
    homes = [c for c in cards if c.get("kind") == "home"]
    if len(homes) < 2:
        return cards
    devices = [d for h in homes for d in h.get("devices") or []][:16]
    titles = {h.get("title") for h in homes if h.get("title")}
    merged = {"kind": "home", "devices": devices, **({"title": titles.pop()} if len(titles) == 1 else {})}
    out, placed = [], False
    for c in cards:
        if c.get("kind") != "home":
            out.append(c)
        elif not placed:
            out.append(merged)
            placed = True
    return out


def vet(cards: list[dict[str, Any]], answer: str, pick: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """The cards a finished answer keeps. Decisions and live-data widgets stay as sent. A generic card
    (stats, list, a fact...) that misses its required fields goes (the answer stays plain text), and
    gives way to the after-answer ``pick`` when one fits. Every action link rides on the card."""
    cards = _merge_home([c for c in cards if isinstance(c, dict)])
    links = action_links(answer)
    kept: list[dict[str, Any]] = []
    for card in cards:
        kind = card.get("kind")
        if kind in AUTHORITATIVE or kind not in KIND_FAMILY:
            kept.append(card)
        elif not missing(card, answer, strict=False):
            kept.append(card)
    content = [c for c in kept if c.get("kind") not in AUTHORITATIVE]
    if pick:
        # The pick replaces the agent's generic cards; an agent card of a specific kind (a flight, a
        # timeline, a place) that is complete stays: it came from the task's own tools.
        specific = [c for c in content if c.get("kind") not in GENERIC]
        if not specific:
            kept = [c for c in kept if c.get("kind") in AUTHORITATIVE or c.get("kind") not in KIND_FAMILY] + [pick]
    if links:
        # The card the links belong on: the first content card (never a question the user answers).
        for i, card in enumerate(kept):
            if card.get("kind") not in AUTHORITATIVE and card.get("kind") in KIND_FAMILY:
                kept[i] = keep_links(card, links)
                break
    return kept


def public(view: dict[str, Any]) -> dict[str, Any]:
    """The view as stored and sent (the family marker stays server-side, in ``card_pick``)."""
    return {k: v for k, v in view.items() if not k.startswith("_")}


# -- the ear line per card family (SPK-647) ------------------------------------------------------------
# The voice says the answer for someone who may not be looking at the screen, so each family has its
# own spoken shape. The task prompt teaches these (``spoken_guide``); ``ear_from_card`` fills the same
# shape from a card when the task left nothing sayable. Examples are invented.
SPOKEN_TEMPLATES: dict[str, tuple[str, str]] = {
    "verdict": ("the answer, then the main reason", "No rain tomorrow; the front passes north of you."),
    "number": ("the one or two figures that answer it and what they mean",
               "You spent $412 this month, about $60 under budget."),
    "event": ("what, the day and time, and where", "You're booked for the matinee Sunday at 3 at the Lyric."),
    "flight": ("the flight or package, its status and the next time",
               "Your flight's on time, leaving 6:40 from gate B12."),
    "schedule": ("how many, then the first one and when", "Three things tomorrow; the dentist at 9 comes first."),
    "table": ("the winner and why it wins", "The Oakline wins: quieter and $40 cheaper."),
    "list": ("how many, then which one comes first and why",
             "Five need review; start with the login fix, it blocks the release."),
    "place": ("the top pick and its area", "Try Lupa in the West Village; it's open until 11."),
    "action": ("what they have to do, with the amount or deadline", "The cart comes to $86 and is ready to check out."),
    "document": ("what it is and its main point", "The report's ready: sign-ups rose 12% last week."),
}


def spoken_guide() -> str:
    """The per-family spoken shapes, one compact line for the task prompt."""
    return "; ".join(f"{fam}: {what} (e.g. {ex})" for fam, (what, ex) in SPOKEN_TEMPLATES.items())


def _words(*parts: Any) -> str:
    return " ".join(p for p in (_s(x) for x in parts) if p)


def _count(n: int, noun: str) -> str:
    small = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"]
    said = small[n] if 0 <= n < len(small) else str(n)
    return f"{said} {noun}{'' if n == 1 else 's'}"


def ear_from_card(view: dict[str, Any]) -> str:
    """A spoken line in its family's shape, built only from what the card itself says ("" when the card
    holds too little to say). Used when the task's spoken line was missing or only pointed at the card."""
    if not isinstance(view, dict) or view.get("kind") in AUTHORITATIVE:
        return ""
    fam, kind = family(view), view.get("kind")
    title = _s(view.get("title"))
    facts = [f for f in _items(view, "facts") if _s(f.get("value"))]
    line = ""
    if kind == "entity":
        when_where = _s(view.get("subtitle")).replace(" · ", ", ")
        if fam == "event" and title and when_where:
            line = f"{title}, {when_where}"
        elif title:
            line = title + (f"; {_s(facts[0].get('label')).lower()}: {_s(facts[0].get('value'))}" if facts else "")
    elif kind in ("stats", "fact", "metric"):
        items = [i for i in _items(view) if _s(i.get("value"))][:2]
        if items:
            line = ", ".join(_words(i.get("label"), i.get("value")) for i in items)
        elif _s(view.get("value")):
            line = _words(view.get("label") or title, view.get("value"), view.get("unit"))
    elif kind == "flight":
        line = _words(view.get("airline"), view.get("number"), view.get("status"))
        if _s(view.get("departs")):
            line += f", leaving {_s(view.get('departs'))}"
        if _s(view.get("gate")):
            line += f" from gate {_s(view.get('gate'))}"
    elif kind == "package":
        line = _words(view.get("item") or "Your package", "is", view.get("status"))
        if _s(view.get("eta")):
            line += f", arriving {_s(view.get('eta'))}"
    elif kind == "timeline":
        items = [(d.get("label"), i) for d in _items(view, "days") for i in _items(d)]
        if items:
            day, first = items[0]
            line = f"{_count(len(items), 'thing').capitalize()}; first, {_words(first.get('what'))}"
            when = _words(day if _s(day) != title else "", first.get("when"))
            line += f", {when}" if when else ""
    elif kind in ("comparison", "compare"):
        if _s(view.get("winner")):
            line = f"{_s(view.get('winner'))} comes out ahead" + (f" on {title.lower()}" if title else "")
    elif kind in ("list", "rows", "steps"):
        items = [i for i in _items(view) if _s(i.get("text") or i.get("title"))]
        if items:
            first = items[0]
            line = f"{_count(len(items), 'item').capitalize()}; first, {_s(first.get('text') or first.get('title'))}"
            if _s(first.get("detail")):
                line += f", {_s(first.get('detail'))}"
    elif kind in ("place", "places"):
        one = (_items(view) or [view])[0]
        if _s(one.get("name")):
            area = _s(one.get("area") or one.get("address"))
            line = _s(one.get("name")) + (f" in {area}" if area else "")
    elif kind in ("preview", "site", "media"):
        if title:
            line = title + (f": {_s(view.get('summary'))}" if _s(view.get("summary")) else "")
    line = " ".join(line.split()).strip(" ,;:")
    if not line:
        return ""
    return line[0].upper() + line[1:] + ("" if line.endswith((".", "!", "?")) else ".")
