"""Exact preview, verified playout and the immediately following user turn only."""
import asyncio
from dataclasses import dataclass
import time
from . import router
from .confirms import Conflict, digest
from .text import unsafe_speech

SPOKEN_PREVIEW_MAX = 1800
TAP = "Review the full card and tap its button in the app."


@dataclass(frozen=True)
class Playback:
    # Trusted adapter state, never a model event or client-supplied argument. Generation
    # changes on reconnect; epoch advances on interruption, focus change or other speech.
    generation: int
    epoch: int
    user_turn: int
    reply: tuple | None = None  # exact (delegation_id, revision, words) of this user turn


@dataclass(frozen=True)
class Offer:
    call: object
    task: str
    run: str
    sha: str
    focus: tuple
    playback: Playback
    at: float


def clock(call):
    if any(getattr(call, flag, False) for flag in ('paused', 'standby', 'wake_held', 'call_closed', 'abandoned', 'successor')):
        return None
    return getattr(call, 'confirmation_playback', None)


def related(call, offer, reply):
    before = offer.playback
    return (offer.call is call and 0 <= time.monotonic() - offer.at <= 120 and
            clock(call) == Playback(before.generation, before.epoch, before.user_turn + 1, reply))


async def answer(worker, delegation_id, revision, request, marked=None):
    callback = getattr(getattr(worker, 'rt', None), 'confirm_card', None)
    if callback is None or getattr(worker, 'VOICELESS', False):
        return False
    call = worker.interaction
    with call.lock:
        # Spend even on an unrelated, ambiguous or negative answer. Invalidate an
        # in-flight presentation before yielding to _drop or any other coroutine.
        worker.presentation = None
        previous = getattr(worker, 'confirmation_offers', {}).pop('latest', None)
        rows = [(task, run.run_id) for task, run in call.runs.items() if run.run_id]
    choice = router.approval_answer(request)
    if choice is None:
        return False
    pending = []
    for task, run_id in rows:
        found = worker.store.run_result(run_id)
        if found:
            for index, view in enumerate(found[1].get('views', [])):
                if view.get('kind') == 'confirm' and view.get('state') == 'pending':
                    pending.append((task, run_id, index, view))
    if not pending:
        return False
    focus = worker.focus()
    addressed = marked or focus[0]
    target = [p for p in pending if p[0] == addressed] if addressed else pending
    tools = worker.pending_approvals()
    if addressed and not target and any(t == addressed for t, _ in tools):
        return False
    await worker._drop(delegation_id, revision, 'Answered the confirmation', None)
    if (len(target) != 1 or (tools and not addressed) or any(t == addressed for t, _ in tools)
            or choice not in {'yes', 'once', 'deny'}):
        await worker.append('session.commentary.append', delegation_id, TAP)
        return True
    task, run_id, index, view = target[0]
    reply = (delegation_id, revision, request)
    if not (isinstance(previous, Offer) and previous.task == task and previous.run == run_id
            and previous.sha == view['sha256'] == digest(view) and previous.focus == focus == worker.focus()
            and worker.interaction is call and related(call, previous, reply)):
        await present(worker, delegation_id, task, index, view, changed=bool(previous))
        return True
    try:
        response = await asyncio.to_thread(callback, run_id, index, view['sha256'],
                                           'cancel' if choice == 'deny' else 'approve', call, previous, reply)
        said = response.get('message') or 'The decision was recorded.'
    except Conflict as exc:
        said = str(exc)
    await worker.append('session.commentary.append', delegation_id, said)
    return True


def spoken_preview(view) -> str:
    """Never redact or clip an essential term and then ask for consent."""
    if not view.get('actions') or view.get('sha256') != digest(view):
        return ''
    operations = {'sign_up': 'sign up', 'open_garage': 'open garage'}
    parts = [view['actions'][0]['label'] + ': ' + view['title']]
    for key, value in view['details'].items():
        if key in {'photo_url', 'checkout_url', 'total_source'}:
            continue
        spoken = operations.get(value, value) if key == 'operation' else value
        parts.append(key.replace('_', ' ') + ': ' + spoken)
    for item in view.get('items', []):
        parts.append('Item: ' + ', '.join(key.replace('_', ' ') + ': ' + str(value)
                     for key, value in item.items() if key != 'photo_url'))
    for field in view.get('fields', []):
        parts.append(field['label'] + ': ' + field['value'] + (' (agent guessed)' if field['guessed'] else ''))
    preview = '. '.join(parts)
    return '' if len(preview) > SPOKEN_PREVIEW_MAX or unsafe_speech(preview, exact_preview=True) else preview


async def present(worker, delegation_id, task, index, view, *, changed=False):
    call = worker.interaction
    token = object()
    focus = worker.focus()
    with call.lock:
        worker.confirmation_offers = {}
        worker.presentation = token
        before = clock(call)
        run = getattr(call.runs.get(task), 'run_id', None)
    preview = spoken_preview(view)
    prefix = 'The preview changed. ' if changed else 'Before I do that: '
    # No current transport reports exact end-of-playout. A socket write, synthesis
    # completion, transcript or queued Standby line is not a receipt.
    play = getattr(worker, 'play_confirmation_to_completion', None)
    if preview and run and isinstance(before, Playback) and callable(play):
        words = prefix + preview + '. Approve this preview?'
        try:
            completed = await play(delegation_id, words, token)
        except (OSError, TimeoutError, RuntimeError):
            completed = None
        same_focus = focus == worker.focus()
        with call.lock:
            if (completed is token and worker.presentation is token and worker.interaction is call
                    and clock(call) == before and same_focus and getattr(call.runs.get(task), 'run_id', None) == run):
                worker.confirmation_offers['latest'] = Offer(call, task, run, view['sha256'], focus, before, time.monotonic())
                return
    await worker.append('session.commentary.append', delegation_id, (prefix + preview + '. ' if preview else '') + TAP)
