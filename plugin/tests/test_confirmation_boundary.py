"""Invented previews only. No provider, agent or external action."""
import asyncio
import json
import pytest
from speakeasy import confirms as C, confirm_voice as V, confirm_actions as A, text, readback
from speakeasy.store import StateStore
from test_confirms import checkout, store
from test_confirm_actions import voice_worker
from fakes import locked_db, store_sql


def saved(s):
    return json.loads(store_sql(s, 'SELECT result_json FROM runs').fetchone()[0])['views']


def replace(s, views):
    with locked_db(s) as db:
        db.execute('UPDATE runs SET result_json=?', (json.dumps({'views': views}),))


def test_picker_after_claim_preserves_decision(tmp_path):
    card = C.clean(checkout())
    s = store(tmp_path, card)
    replace(s, [{'kind': 'list'}, card])
    assert C.claim(s, 'run_card', 1, card['sha256'], 'approve', source='tap')[2]
    StateStore.set_views(s, 'key', [card, {'kind': 'metric'}], {'source': 'picker'})
    current, = [v for v in saved(s) if v['kind'] == 'confirm']
    assert current['state'] == 'approved' and current['actions'] == []


@pytest.mark.parametrize('restart', [True, False])
def test_ledger_survives_slot_change(tmp_path, restart):
    card = C.clean(checkout())
    s = store(tmp_path, card)
    assert C.claim(s, 'run_card', 0, card['sha256'], 'approve', source='tap')[2]
    replace(s, [{'kind':'list'}, card])
    if restart:
        assert C.recover(s) == 1
        assert saved(s)[1]['state'] == 'unverified'
    assert not C.claim(s, 'run_card', 1, card['sha256'], 'approve', source='tap')[2]


def test_progress_file_is_not_a_domain_exception_for_previews_or_links():
    assert text.speech_output('Reading cart.py.') == 'Reading cart.py.'
    assert text.unsafe_speech('Reading cart.py.', exact_preview=True)
    for term in ('cart.py/item', 'https://cart.py', 'example.biz', '/var/log/cart.py'):
        assert text.unsafe_speech('Reading ' + term)


def test_append_is_not_playback():
    worker, decisions = voice_worker()
    worker.append.return_value = None
    asyncio.run(V.present(worker, 'reply', 'task', 0, C.clean(checkout())))
    asyncio.run(V.answer(worker, 'answer', 2, 'yes'))
    assert not decisions
    assert 'tap' in worker.append.call_args.args[2].lower()


@pytest.mark.parametrize('words', ['The PIN is 1234.', 'See https://example.invalid/item.', 'The CVV is 123.',
                                   'Run `pwd` now.', 'Your PIN for the door is 1234.', 'Visit example.biz now.'])
def test_unsafe_terms_are_screen_only(words):
    assert text.speech_output(words) != words
    card = C.clean({'type': 'post', 'title': 'Preview', 'details': {'account':'Sample', 'body':words}})
    assert not V.spoken_preview(card)
    assert card['details']['body'] == words
    assert not text.sayable(words)
    assert not any(x in readback.speakable(words) for x in ('123', 'https:', 'pwd', 'example.biz'))
    worker, decisions = voice_worker()
    asyncio.run(V.present(worker, 'reply', 'task', 0, card))
    assert not decisions and not worker.confirmation_offers
    assert 'tap' in worker.append.call_args.args[2].lower()
