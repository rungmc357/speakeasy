"""SPK-646: the card is picked after the answer, needs its required fields, and keeps the answer's links."""
import json

from speakeasy import cardpick, router
from speakeasy.text import split_result

TICKETS = ("Booked: Buena Vista Social Club, Sun Nov 29 at 3 PM at the Schoenfeld Theatre, Mezz A 104-105, "
           "$502 for 2. [View tickets](https://tickets.example.com/order/77) in your account.")
CHECKOUT = ("The camera is in the cart at $62. Approve it in Link before 6:17 PM: "
            "[Approve in Link](https://link.example.com/approve/abc). Sources: [review](https://reviews.example.com/x).")


def _pick(card):
    return router.clean_shape(json.dumps({"type": "answer", "headline": "h", "checks": [], "shipped": [],
                                          "open": [], "sections": [], "undo": False, "card": card}))


# -- required fields per family ------------------------------------------------------------------

def test_an_event_needs_when_and_where_and_draws_as_one_card():
    shape = _pick({"family": "event", "what": "Buena Vista Social Club", "when": "Sun Nov 29, 3 PM",
                   "where": "Schoenfeld Theatre", "facts": [{"label": "Seats", "value": "Mezz A 104-105"},
                                                            {"label": "Price", "value": "$502 for 2"}],
                   "url": "https://tickets.example.com/order/77"})
    card = shape["_card"]
    assert card["kind"] == "entity" and card["_family"] == "event"
    assert card["subtitle"] == "Sun Nov 29, 3 PM · Schoenfeld Theatre"
    assert {"label": "Seats", "value": "Mezz A 104-105"} in card["facts"]
    no_place = _pick({"family": "event", "what": "Buena Vista Social Club", "when": "Sun Nov 29, 3 PM"})
    assert "_card" not in no_place          # no venue: plain text instead of a card without the place


def test_a_verdict_needs_its_answer_and_a_reason():
    good = _pick({"family": "verdict", "answer": "Chili and Hyper can't run locally",
                  "reasons": [{"label": "Chili weights", "value": "Not released"},
                              {"label": "Base model", "value": "Runs on the studio"}]})
    assert good["_card"]["title"] == "Chili and Hyper can't run locally" and len(good["_card"]["facts"]) == 2
    assert "_card" not in _pick({"family": "verdict", "answer": "No"})


def test_numbers_must_be_about_the_answer_and_more_than_one_fact():
    assert "_card" not in _pick({"family": "number", "title": "Checked",
                                 "items": [{"label": "PRs checked", "value": "23"}, {"label": "Repos", "value": "4"}]})
    assert "_card" not in _pick({"family": "number", "title": "Version", "items": [{"label": "Plugin", "value": "0.3.64"}]})
    ok = _pick({"family": "number", "title": "Tickets", "items": [{"label": "Total", "value": "$502"},
                                                                  {"label": "Each", "value": "$251"}]})
    assert ok["_card"]["kind"] == "stats"


def test_a_list_of_bare_labels_is_not_a_card():
    assert "_card" not in _pick({"family": "list", "title": "Order", "items": [{"text": "Ship to"}, {"text": "Paid with"}]})
    ok = _pick({"family": "list", "title": "Picks", "items": [{"text": "Nopa", "detail": "7 PM, outdoor seating"},
                                                              {"text": "Zuni", "detail": "8 PM, $$$"}]})
    assert ok["_card"]["kind"] == "list"


def test_an_action_needs_its_link():
    assert "_card" not in _pick({"family": "action", "what": "Approve $62 in Link by 6:17 PM"})
    ok = _pick({"family": "action", "what": "Approve $62 in Link by 6:17 PM",
                "links": [{"label": "Approve", "url": "https://link.example.com/approve/abc"}]})
    assert ok["_card"]["links"][0]["url"] == "https://link.example.com/approve/abc"


def test_flight_schedule_table_and_place_families_map_to_drawn_kinds():
    assert _pick({"family": "flight", "number": "AA 168", "origin": "HND", "destination": "JFK",
                  "arrives": "4:15 PM", "status": "On time"})["_card"]["kind"] == "flight"
    assert _pick({"family": "flight", "carrier": "UPS", "item": "Camera", "status": "Out for delivery",
                  "eta": "Today"})["_card"]["kind"] == "package"
    sched = _pick({"family": "schedule", "title": "Week", "items": [
        {"day": "Mon", "when": "9 AM", "what": "Dentist"}, {"day": "Tue", "when": "7 PM", "what": "Dinner"}]})
    assert sched["_card"]["kind"] == "timeline" and len(sched["_card"]["days"]) == 2
    table = _pick({"family": "table", "title": "Laptops", "columns": ["A", "B"],
                   "rows": [{"label": "Price", "values": ["$999", "$1,299"]}, {"label": "Weight", "values": ["3 lb", "4 lb"]}]})
    assert table["_card"]["kind"] == "comparison"
    assert "_card" not in _pick({"family": "table", "columns": ["A"], "rows": [{"label": "x", "values": ["1"]}]})
    place = _pick({"family": "place", "items": [{"name": "Nopa", "address": "560 Divisadero St"}]})
    assert place["_card"]["kind"] == "place"


def test_no_card_means_plain_text():
    assert _pick(None).get("_card") is None
    assert _pick({"family": "poem"}).get("_card") is None


# -- links are kept ------------------------------------------------------------------------------

def test_action_links_are_found_and_sources_are_not():
    links = cardpick.action_links(CHECKOUT)
    assert [lk["url"] for lk in links] == ["https://link.example.com/approve/abc"]
    assert links[0]["label"] == "Approve in Link"


def test_every_action_link_rides_on_the_card():
    card = {"kind": "stats", "title": "Cart", "items": [{"label": "Price", "value": "$62"},
                                                        {"label": "Deadline", "value": "6:17 PM"}]}
    kept = cardpick.vet([card], CHECKOUT)
    assert kept[0]["links"] == [{"label": "Approve in Link", "url": "https://link.example.com/approve/abc"}]


def test_a_card_that_already_opens_the_link_gets_no_second_button():
    card = {"kind": "package", "carrier": "UPS", "status": "Out for delivery",
            "url": "https://track.example.com/1Z9"}
    kept = cardpick.vet([card], "Out for delivery today. [Track it](https://track.example.com/1Z9)")
    assert "links" not in kept[0]


def test_split_result_keeps_the_link_on_the_agents_card():
    views = [{"kind": "stats", "title": "Cart", "items": [{"label": "Price", "value": "$62"},
                                                          {"label": "Approve by", "value": "6:17 PM"}]}]
    output = CHECKOUT + "\n```speakeasy-views\n" + json.dumps(views) + "\n```\nSPOKEN: It's in the cart."
    result = split_result(output, ())
    assert result["views"][0]["links"][0]["url"] == "https://link.example.com/approve/abc"


# -- fallback and replacement --------------------------------------------------------------------

def test_an_incomplete_generic_agent_card_falls_back_to_plain_text():
    bare = {"kind": "stats", "title": "Checked", "items": [{"label": "Calendars checked", "value": "1"}]}
    assert cardpick.vet([bare], "You're free all afternoon.") == []
    question = {"kind": "question", "question": "Which one?", "options": ["A", "B"]}
    assert cardpick.vet([question, bare], "Pick one.") == [question]


def test_the_pick_replaces_a_generic_card_but_not_a_specific_one():
    pick = _pick({"family": "event", "what": "Buena Vista Social Club", "when": "Sun Nov 29, 3 PM",
                  "where": "Schoenfeld Theatre", "url": "https://tickets.example.com/order/77"})["_card"]
    stats = {"kind": "stats", "title": "Tickets", "items": [{"label": "Total", "value": "$502"},
                                                            {"label": "Each", "value": "$251"}]}
    assert [v["kind"] for v in cardpick.vet([stats], TICKETS, pick)] == ["entity"]
    flight = {"kind": "flight", "number": "AA 168", "arrives": "4:15 PM", "status": "On time"}
    assert [v["kind"] for v in cardpick.vet([flight], TICKETS, pick)] == ["flight"]


def test_one_room_one_card():
    lamps = [{"kind": "home", "title": "Bedroom", "devices": [{"name": n, "on": False}]} for n in ("Lamp", "Strip", "Ceiling")]
    kept = cardpick.vet(lamps, "Bedroom lights are off.")
    assert len(kept) == 1 and [d["name"] for d in kept[0]["devices"]] == ["Lamp", "Strip", "Ceiling"]


def test_key_points_keep_what_a_label_says():
    from speakeasy.text import summary_points
    text = ("Order placed.\n- **Ship to:** Meltem, 50 Bond St, Sun Nov 29\n- **Paid with:** one-time Link card\n"
            "- **Arrives:** Tue Dec 1")
    assert summary_points(text) == ["Ship to: Meltem, 50 Bond St, Sun Nov 29", "Paid with: one-time Link card",
                                    "Arrives: Tue Dec 1"]


def test_the_prompt_states_the_goal_and_the_families():
    assert "WITHOUT opening it" in router._SHAPE_PROMPT
    for fam in cardpick.FAMILIES:
        assert f'\\"family\\": \\"{fam}\\"' in router._SHAPE_PROMPT.replace('"', '\\"') or fam in router._SHAPE_PROMPT


# -- end to end: a finished task gets its card after the answer ------------------------------------

def test_a_finished_answer_gets_the_card_picked_after_it(server, service, hermes):
    from fakes import SDP, http, wait_for
    service.rt.shape_call = lambda request, report: _pick({
        "family": "event", "what": "Buena Vista Social Club", "when": "Sun Nov 29, 3 PM", "where": "Schoenfeld Theatre",
        "facts": [{"label": "Seats", "value": "Mezz A 104-105"}], "url": "https://tickets.example.com/order/77"})
    hermes.responder = lambda prompt, sid: (TICKETS + "\n```speakeasy-views\n" + json.dumps([
        {"kind": "stats", "title": "Checked", "items": [{"label": "Sites checked", "value": "3"}]}])
        + "\n```\nDONE: Tickets booked\nSPOKEN: Booked for Sunday at 3.")
    status, _ = http(server.base_url, "POST", "/voice/sessions", {"sdp": SDP}, server.token, {"Idempotency-Key": "req_pick"})
    assert status == 201
    service.workers[-1].delegate("call_pick", "book the matinee tickets")

    def picked():
        rows = http(server.base_url, "GET", "/voice/work/latest", token=server.token)[1]["tasks"]
        return [t for t in rows if (t.get("result") or {}).get("card_pick")]
    task = wait_for(picked)[0]
    views = task["result"]["views"]
    assert [v["kind"] for v in views] == ["entity"]                    # the work-count card is gone
    assert views[0]["subtitle"] == "Sun Nov 29, 3 PM · Schoenfeld Theatre"
    assert "_family" not in views[0]
    assert task["result"]["card_pick"] == {"family": "event", "source": "picker"}
