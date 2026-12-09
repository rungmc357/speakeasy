"""The task brief is an ordered list of named sections: every rule still reaches the task, in a fixed
order, and the person's own words stay what the history shows for it."""
import pytest

from speakeasy import history as H
from speakeasy.prompt import builder as P

NAMES = P.Names("Ava", "Sam", "Sam's Mac mini")
REQUEST = "what's the weather this weekend"
CONTEXT = f"[10:02:10] Assistant: Hi Sam.\n[10:02:11] User: {REQUEST}"
HEADINGS = ["How to work", "Cards", "Pictures and recommendations", "Confirm before acting", "Questions",
            "Email drafts", "Your task", "Status lines and final lines"]
RULES = ("LOOKUP_SOURCES_RULE", "VIEW_ONLY_RULE", "PRODUCT_CARDS_RULE", "VIEWS_RULE", "CARD_PICK_RULE",
         "ARTIFACTS_RULE", "CONFIRM_RULE", "VISUAL_RESULTS_RULE", "QUESTION_RULE", "EMAIL_DRAFT_RULE")


def _full(typed: bool = False) -> str:
    return P.build_task_prompt(
        NAMES, 4, CONTEXT, "check the weekend weather", "Telegram", typed=typed,
        shared=P.shared_block(NAMES, [{"kind": "screen", "app": "Safari"}], True),
        room="Dana: are we still on for Saturday?", skill="[skill: weather]\nUse the forecast tool.",
        names_hint=P.task_vocabulary_line(NAMES, ["cobalt"]), others=[P.call_task_line("Dinner plans", "completed")],
        on_screen="the task page for Build 67")


def _headings(prompt: str) -> list[str]:
    return [line[2:] for line in prompt.split("\n") if line.startswith("# ")]


@pytest.mark.parametrize("typed", [False, True])
@pytest.mark.parametrize("rule", RULES)
def test_every_rule_reaches_the_task(rule, typed):
    text = P.render(getattr(P, rule), NAMES).strip()
    for prompt in (P.build_task_prompt(NAMES, 1, CONTEXT, typed=typed), _full(typed)):
        assert text in prompt, rule
        assert P.truthfulness(NAMES) in prompt and P.status_rule(NAMES) in prompt


def test_the_status_tile_rule_reaches_the_task():
    assert ("a status tile's value is the figure your verdict is about (load or CPU %, jobs waiting, minutes down), "
            "never an unrelated one like disk free.") in P.build_task_prompt(NAMES, 1, CONTEXT)


def test_sections_come_in_one_order_with_or_without_the_optional_blocks():
    for prompt in (P.build_task_prompt(NAMES, 1, CONTEXT), _full(), _full(typed=True)):
        assert _headings(prompt) == HEADINGS
        assert prompt.index(P.TASK_RULES_MARK) < prompt.index("# " + HEADINGS[0])
        assert "\n\n\n" not in prompt and "# \n" not in prompt
    full = _full()
    order = ["# Status lines and final lines", "On screen: the task page for Build 67", "Dana: are we still on",
             "[skill: weather]", P.CALL_SO_FAR, "Recent timestamped voice transcript (revision 4):"]
    assert [full.index(mark) for mark in order] == sorted(full.index(mark) for mark in order)
    assert full.endswith(CONTEXT)
    assert _full(typed=True).endswith(f"{P.TYPED_MESSAGES} (revision 4):\n{CONTEXT}")


def test_each_rule_sits_under_its_own_heading():
    sections = dict(P.task_sections(NAMES, 1, CONTEXT, "check the weekend weather"))
    assert P.VIEWS_RULE.strip() in sections["Cards"] and P.ARTIFACTS_RULE.strip() in sections["Cards"]
    assert sections["Confirm before acting"] == P.CONFIRM_RULE.strip()
    assert "speakeasy-question" in sections["Questions"] and "speakeasy-question" not in sections["Cards"]
    assert "email-draft" in sections["Email drafts"]
    assert sections["Your task"].startswith("Your task: check the weekend weather")
    assert sections["Status lines and final lines"] == P.status_rule(NAMES)


def test_the_persons_words_are_still_what_history_shows():
    for prompt in (P.build_task_prompt(NAMES, 1, CONTEXT), _full(), _full(typed=True)):
        assert H.user_words(prompt) == ("user", REQUEST)
    assert H.call_transcript(_full()) == [{"who": "agent", "text": "Hi Sam."}, {"who": "you", "text": REQUEST}]


def test_an_empty_section_leaves_no_heading_behind():
    assert P.join_sections([("", "intro"), ("Cards", ""), ("Questions", "ask once"), ("", "")]) == \
        "intro\n\n# Questions\nask once"


def test_the_prompts_stay_inside_their_size():
    # The realtime model's instructions are capped (MAX_INSTRUCTION_CHARS) and rules are never trimmed,
    # so every character here is taken from the brief, the room or the resumed call. Trim before adding.
    assert len(P.rules_text(P.Names())) <= 13_500
    assert len(P.build_task_prompt(P.Names(), 1, "User: hi")) <= 29_500


def test_the_call_rules_keep_their_topics():
    rules = P.rules_text(NAMES)
    tops = [line for line in rules.split("\n") if line.startswith("# ")]
    assert tops == ["# Personality", "# Backchannel policy", "# Talk first, work when asked",
                    "# Scope before you start work", "# Interruption policy", "# Delegation policy",
                    "# Parallel tasks", "# How you sound", "# Email drafts", "# Screen", "# Updating Speakeasy",
                    "# Images"]
    assert "{" not in rules
    parallel = rules.split("# Parallel tasks", 1)[1].split("\n# ", 1)[0]
    for sub in ("## Follow-ups", "## Results and notes", "## Waiting on Sam"):
        assert sub in parallel
    notes = parallel.split("## Results and notes", 1)[1].split("\n## ", 1)[0]
    assert "get handed off (calendar and confirmations), never answered from notes" in notes
    assert "answer from them yourself right away" in notes
    room = rules.split("## Not for you", 1)[1].split("\n# ", 1)[0]
    assert "never a task" in room and "grab me a coffee, Sam" in room
