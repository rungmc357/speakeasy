import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock
import pytest
from speakeasy import confirms as C, confirm_voice as V, confirm_actions as A
from test_confirms import checkout, store
from test_confirm_actions import playback_worker
from test_confirmation_boundary import replace, saved


@pytest.mark.parametrize('mode', ['interrupt', 'focus', 'reconnect', 'other_turn', 'wrong_reply', 'standby', 'failed'])
def test_only_adjacent_verified_turn_can_spend(mode):
    worker, decisions = playback_worker()
    if mode == 'failed':
        worker.play_confirmation_to_completion = AsyncMock(side_effect=TimeoutError())
    if mode == 'standby':
        worker.interaction.standby = True
    asyncio.run(V.present(worker, 'reply', 'task', 0, C.clean(checkout())))
    assert bool(worker.confirmation_offers) == (mode not in ('failed', 'standby'))
    worker.interaction.standby = False
    if mode == 'focus':
        worker.focus = lambda: ('task', 'another field')
    worker.interaction.confirmation_playback = V.Playback(
        2 if mode == 'reconnect' else 1, 1 if mode == 'interrupt' else 0,
        2 if mode == 'other_turn' else 1, ('answer', 2, 'no' if mode == 'wrong_reply' else 'yes'))
    asyncio.run(V.answer(worker, 'answer', 2, 'yes'))
    assert not decisions


def test_receipt_tracks_reordered_card(tmp_path):
    card = C.clean(checkout())
    assert card
    s = store(tmp_path, card)
    assert C.claim(s, 'run_card', 0, card['sha256'], 'approve', source='tap')[2]
    replace(s, [{'kind':'list'}, saved(s)[0]])
    A._update(NS(store=s, publish_all=lambda key: None), 'run_card', 0, card['sha256'],
              {'state':'done', 'receipt': {'summary':'Complete'}})
    assert saved(s)[1]['state'] == 'done' and C.recover(s) == 0


def test_actual_provider_writes_are_filtered():
    from speakeasy.openai_live import OpenAISidebandWorker
    from speakeasy.grok_live import GrokRelayWorker
    from speakeasy.codex_transport import CodexSidebandWorker
    ws = NS(send=AsyncMock())
    transport = NS(request=Mock(), closed=False, thread_id='test')
    worker = NS(ws=ws, transport=transport, response_active=False, speaking=False, _send_json=AsyncMock(return_value=True))
    for cls in (OpenAISidebandWorker, GrokRelayWorker, CodexSidebandWorker):
        asyncio.run(cls._send(worker, 'session.commentary.append', None, 'The PIN is 1234.'))
    for sent in (ws.send, worker._send_json, transport.request):
        sent.assert_called_once()
        assert '1234' not in str(sent.call_args) and 'review the details' in str(sent.call_args)
