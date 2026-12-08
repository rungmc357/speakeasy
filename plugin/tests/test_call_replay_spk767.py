"""SPK-767 call replay, invented wording: three market questions in one breath ("How are stocks doing today?
How's the price of gold moving? Any general market news?"). The routing model split them into three parts,
correctly. One part never reached the agent: its "how's ... moving?" lead looked like a work-status question,
the view fast path searched Linear for its words, Linear's search matched an unrelated ticket that only
mentioned the word in its description, and that ticket's state settled the part in about two seconds as the
answer the voice read out. A question about the world never takes the Linear status path, and a status lookup
never answers with an issue whose title doesn't name what was asked about."""
from __future__ import annotations

import pytest

from fakes import wait_for
from speakeasy import view_fast as V
from test_call_replay_spk172 import asked, finished, model_says, say, start
from test_view_fast import CardBoards, FakeLinear, StatusLinear, _issue

STOCKS = "How are stocks doing today?"
GOLD = "How's the price of gold moving?"
NEWS = "Any general market news?"

# Linear's search matches descriptions too: the "gold" hit is an old canceled QA lane about something else.
UNRELATED = [_issue(370, "QA lane C: widgets with real tasks, call mode", "Canceled", "canceled", ("qa",))]


class StatusModel:
    """The coordinator's fast model, faked: it always calls the status tool with the words it was given."""

    def __init__(self):
        self.turns: list[str] = []

    def __call__(self, messages, tools):
        words = messages[-1]["content"]
        self.turns.append(words)
        return {"tool": V.STATUS_TOOL, "args": {"words": V.status_words(words) or words}}, {"model": "fast"}


@pytest.mark.parametrize("words", [
    STOCKS, GOLD, "How is the coin moving?", "how's the market today", "where is gold trading",
    "any updates on the market", "what's the latest on oil prices", "how are rates looking this week",
])
def test_questions_about_the_world_are_not_work_status(words):
    assert not V.status_wanted(words) and not V.wanted(words)


@pytest.mark.parametrize("words", [
    "how's SPK-391 going", "hey todd, how's build 75 coming along?", "where is the login fix",
    "any update on the duo two pane work", "how's the swipe reply fix going", "what's the latest on the checkout bug",
    "how are the release tests doing", "status of the market widget",
])
def test_questions_about_work_still_take_the_status_path(words):
    assert V.status_wanted(words)


def test_a_search_hit_whose_title_names_none_of_the_words_is_no_answer():
    """Even an explicit status question: a hit that only mentions the words somewhere in its text goes to
    the agent instead of being read out as the answer."""
    linear = StatusLinear(label_issues=UNRELATED)
    with pytest.raises(LookupError):
        V.Sources(linear, CardBoards({})).run(V.STATUS_TOOL, {"words": "gold"})
    assert V.serve("status of gold", lambda m, t: {"tool": V.STATUS_TOOL, "args": {"words": "gold"}},
                   V.Sources(linear, CardBoards({}))) is None


def test_a_hit_that_names_the_work_still_answers():
    snappy = [_issue(391, "Snappy: Working card the moment a task is accepted"), _issue(380, "Snappier voice handoff")]
    view, _ = V.Sources(StatusLinear(label_issues=snappy + UNRELATED), CardBoards({})).run(V.STATUS_TOOL, {"words": "snappy"})
    assert [i["ref"] for i in view["items"]] == ["SPK-391", "SPK-380"]
    assert V.names_it("SPK-370", UNRELATED[0]) and V.names_it("build 73", UNRELATED[0])


def test_the_call_replay_runs_every_part_of_a_three_part_market_ask(home, hermes):
    """The replay: one breath, three parts. Every part runs as a task on the agent; none settles at once
    with a Linear row, and nothing from that unrelated ticket is ever the answer."""
    said = f"{STOCKS} {GOLD} {NEWS}"

    def route(messages):
        return model_says(parts=[STOCKS, GOLD, NEWS]) if asked(messages).startswith(STOCKS) \
            else model_says(parts=[asked(messages)])

    svc, worker = start(home, route)
    model = StatusModel()
    svc.rt.view_call = worker.rt.view_call = model
    svc.rt.view_sources = worker.rt.view_sources = V.Sources(StatusLinear(label_issues=UNRELATED), CardBoards({}))
    try:
        # As on the call: an earlier task is open, so the routing model is asked about the market ask.
        say(worker, "call_dinner", "Find a dinner spot halfway between us for tonight")
        wait_for(lambda: finished(worker, "call_dinner"), timeout=10)
        say(worker, "call_markets", said)
        wait_for(lambda: len(hermes.calls) >= 4, timeout=10)   # the dinner task + all three parts
        with worker.interaction.lock:
            runs = {d: (r.status, r.idem_key, r.run_id) for d, r in worker.interaction.runs.items()}
        parts = {d: v for d, v in runs.items() if d.startswith("call_markets-p")}
        assert len(parts) == 3, runs
        for _, (status, key, run_id) in parts.items():
            result = (svc.store.work(idem_key=key) or {}).get("result") or {}
            assert not (run_id or "").startswith("lr_"), (status, result)
            assert "SPK-370" not in str(result) and "Canceled" not in str(result)
        assert model.turns == []          # no part was even offered to the Linear lookup
    finally:
        svc.close()
