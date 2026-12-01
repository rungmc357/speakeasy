"""The offline card-quality eval scores stored results without any model (SPK-646). Invented data only."""
import importlib.util
import json
import sqlite3
from pathlib import Path

SPEC = importlib.util.spec_from_file_location("card_eval", Path(__file__).resolve().parents[2] / "scripts" / "card_eval.py")
card_eval = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(card_eval)


def _db(tmp_path, results):
    db = tmp_path / "state.sqlite3"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE runs (idem_key TEXT, status TEXT, result_json TEXT, title TEXT, settled_at REAL, updated REAL)")
    for i, r in enumerate(results):
        con.execute("INSERT INTO runs VALUES (?,?,?,?,?,?)", (f"k{i}", "completed", json.dumps(r), "t", i, i))
    con.commit()
    con.close()
    return db


CHECKOUT = {"full": "The lamp is in the cart at $62. [Approve in Link](https://link.example.com/approve/1) before 6 PM.",
            "views": [{"kind": "stats", "title": "Cart", "items": [{"label": "Price", "value": "$62"},
                                                                   {"label": "Deadline", "value": "6 PM"}]}]}
BARE = {"full": "Order placed for Sunday delivery, total $41.20.",
        "views": [{"kind": "list", "title": "Order", "items": [{"text": "Ship to"}, {"text": "Paid with"}]}]}


def test_baseline_vs_after_on_invented_results(tmp_path):
    rows = card_eval.load(_db(tmp_path, [CHECKOUT, BARE]))
    base = card_eval.score([(r, r["views"], None, None) for r in rows])
    after = card_eval.score([(r, card_eval.cardpick.vet(r["views"], r["full"]), None, None) for r in rows])
    assert base["links"] == {"n": 0, "of": 1, "pct": 0.0}
    assert after["links"] == {"n": 1, "of": 1, "pct": 100.0}
    assert base["labels"]["n"] == 2 and after["labels"]["n"] == 0     # the bare-label order card fell back to text


def test_the_answer_must_be_on_the_card():
    r = {"full": "Flight AA 168 lands at 4:15 PM, on time.", "headline": "AA 168 lands at 4:15 PM"}
    assert card_eval.carries_answer(r, [{"kind": "flight", "number": "AA 168", "arrives": "4:15 PM"}])
    assert not card_eval.carries_answer(r, [{"kind": "stats", "items": [{"label": "Sources", "value": "3"}]}])


def test_cli_runs_without_a_side_model(tmp_path, capsys):
    import sys
    db = _db(tmp_path, [CHECKOUT, BARE])
    argv = sys.argv
    sys.argv = ["card_eval.py", "--db", str(db), "--min-links", "90"]
    try:
        assert card_eval.main() == 0
    finally:
        sys.argv = argv
    assert "action links kept" in capsys.readouterr().out
