"""Test the ``fractal.impl.agy`` module.

The Antigravity CLI (``agy``) dialect end to end: the ``--output-format
stream-json`` protocol parsed into normalized events -- the conversation on
the opening ``init`` event, text on ``agent_response`` step deltas, tool
names on ``tool`` steps, and the authoritative ``result`` close, never a USD
figure -- the stream-json argv builder with the prompt as a stdin user
frame, the check that a resume stayed in its conversation, and the
database-only conversation storage degrading ``transcript()``. Stream-level
cases drive the base ``Agent.stream`` driver against a real node ledger.

The frames follow Google's documented headless format (Antigravity CLI
1.5.22); they are not yet verified against a live CLI.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
from typing import Any, Optional

import pytest

from fractal.cli.utils import StreamRenderer
from fractal.core.node import Node
from fractal.impl.agy import AgyAgent, AgyParser

__all__ = [
    'test_capability_flags_report_provider_facts_agy',
    'test_parser_maps_the_stream_protocol_agy',
    'test_parser_captures_the_session_once',
    'test_stream_reports_no_served_model_agy',
    'test_parser_closes_on_the_result_status',
    'test_parser_ignores_a_duplicate_result',
    'test_parser_tolerates_garbage_agy',
    'test_events_render_through_the_production_renderer_agy',
    'test_stream_records_session_and_model_without_cost_agy',
    'test_stream_detached_keeps_session_unpersisted_agy',
    'test_stream_fails_on_a_failed_result_agy',
    'test_invocation_modes_build_the_pinned_argv_agy',
    'test_invocation_feeds_the_prompt_as_a_stdin_frame',
    'test_invocation_fork_refuses_agy',
    'test_stream_fails_a_resume_run_in_another_conversation',
    'test_transcript_reports_no_conversation_file',
]

# agy mints uuid conversation ids
_SESSION = '055a398f-db14-4c5f-abbb-1bf03f8120a7'
_MODEL = 'gemini-4-neon-high'
# a conversation agy starts in place of a resume it cannot find
_REPLACEMENT = 'c3b66b04-872b-4fbe-a3a4-058a026ef20a'


def _init(
    *,
    session: Optional[str] = _SESSION,
    model: Optional[str] = None,
) -> dict[str, Any]:
    """The opening init event (``model`` only when ``--model`` was passed)."""
    init: dict[str, Any] = {
        'cwd': '/work',
        'tools': ['run_command', 'write_to_file'],
        'permission_mode': 'always-proceed',
    }
    if model is not None:
        init['model'] = model
    return {'event': 'init', 'conversation_id': session, 'init': init}


def _step(step_type: str, **fields: Any) -> dict[str, Any]:
    """A step_update event for one step transition."""
    update = {
        'conversation_id': _SESSION,
        'step_index': 0,
        'state': 'DONE',
        'step_type': step_type,
        **fields,
    }
    return {'event': 'step_update', 'step_update': update}


def _result(
    status: Optional[str] = 'SUCCESS',
    *,
    session: str = _SESSION,
    **fields: Any,
) -> dict[str, Any]:
    """The closing result event (the json output's envelope)."""
    result: dict[str, Any] = {
        'conversation_id': session,
        'response': 'ok\n',
        'duration_seconds': 6.88,
        'num_turns': 1,
        'usage': {
            'input_tokens': 10418,
            'output_tokens': 589,
            'thinking_tokens': 551,
            'cache_read_tokens': 8113,
            'total_tokens': 11007,
        },
        **fields,
    }
    if status is not None:
        result['status'] = status
    return {'event': 'result', 'result': result}


def test_capability_flags_report_provider_facts_agy(node_with_db: Node) -> None:
    """The provider facts consumers branch on, plus cost untrackability."""
    backend = AgyAgent(node_with_db, 'agy')
    assert backend.name == 'agy'
    assert backend.config_file == ''
    assert backend.can_fork is False
    assert backend.mints_session is True
    assert backend.needs_pricing is False
    assert backend.wants_pricing is False
    assert backend.records_cost is False
    assert backend.cost_scope == 'call'
    assert backend.enforces_budget is False
    # agy reports tokens, never a dollar figure, so no spend is recordable
    # with or without a model
    assert not backend.tracks_cost()
    assert not backend.tracks_cost(_MODEL)


def test_parser_maps_the_stream_protocol_agy() -> None:
    """One protocol implementation: session, text, tool, and the close."""
    parser = AgyParser()
    frames = [
        _init(),
        _step('user_input'),
        _step('agent_response', step_index=2, state='ACTIVE', text_delta='probe-'),
        _step('tool', step_index=3, state='ACTIVE', tool_name='run_command'),
        _step(
            'tool',
            step_index=3,
            tool_name='run_command',
            tool_info={
                'name': 'run_command',
                'parameters': {'CommandLine': 'false'},
                'output': '',
                'error': {'type': 'exit', 'message': 'exit status 1'},
            },
        ),
        # an unnamed tool step falls back to its tool_info name
        _step('tool', step_index=4, tool_info={'name': 'write_to_file'}),
        _step('agent_response', step_index=5, text_delta='ok'),
        _step('checkpoint', step_index=6, usage={'input_tokens': 116}),
        _result(),
    ]
    events = [event for line in _lines(frames) for event in parser.feed(line)]
    # a tool step names its call once across ACTIVE and DONE, and a failed
    # call fails nothing
    assert [event.kind for event in events] == [
        'session',
        'text',
        'tool',
        'tool',
        'text',
        'result',
    ]
    session, text_a, tool_a, tool_b, text_b, result = events
    assert session.session == _SESSION
    assert session.model is None
    assert (text_a.text, text_b.text) == ('probe-', 'ok')
    assert (tool_a.tool, tool_b.tool) == ('run_command', 'write_to_file')
    # the result close is authoritative and carries no USD figure
    assert result.final is True
    assert result.failed is False
    assert result.cost is None
    assert result.duration is not None
    assert parser.errors == []
    assert parser.cost is None


@pytest.mark.parametrize(
    argnames=('frames', 'kinds'),
    argvalues=[
        pytest.param(
            [_init(), _result(session=_REPLACEMENT)],
            ['session', 'result'],
            id='init-names-it',
        ),
        # a run whose init names no conversation takes the result's
        pytest.param(
            [_init(session=''), _result()],
            ['session', 'result'],
            id='result-fallback',
        ),
    ],
)
def test_parser_captures_the_session_once(
    frames: list[dict[str, Any]],
    kinds: list[str],
) -> None:
    """The first named conversation is the session; later ones change nothing."""
    parser = AgyParser()
    events = [event for line in _lines(frames) for event in parser.feed(line)]
    assert [event.kind for event in events] == kinds
    assert parser.session == _SESSION


def test_stream_reports_no_served_model_agy(node_with_db: Node) -> None:
    """The init model names the step row, but is never a served-model fact.

    agy's init event echoes ``--model`` and nothing on the stream names
    the model that served, so the loop's drop check reads the step row,
    whose model is the pin itself.
    """
    node = node_with_db
    (step_id,) = _steps(node, 1)
    frames = [_init(model=_MODEL), _result()]
    result = AgyAgent(node, 'agy').stream(_lines(frames), step_id=step_id)
    assert result.models == ()
    assert result.model == _MODEL
    row = node.db.read('steps', where={'step_id': step_id})[0]
    assert row['model'] == _MODEL


@pytest.mark.parametrize(
    argnames=('frame', 'error'),
    argvalues=[
        pytest.param(_result(), None, id='success'),
        pytest.param(
            _result('ERROR', error='model unavailable', finished_reason='error'),
            'model unavailable',
            id='error-with-detail',
        ),
        pytest.param(
            _result('INTERRUPTED', finished_reason='interrupted'),
            'interrupted',
            id='finished-reason-only',
        ),
        pytest.param(_result('CANCELED'), 'CANCELED', id='bare-status'),
        pytest.param(_result(None), 'agy run failed', id='status-missing'),
    ],
)
def test_parser_closes_on_the_result_status(
    frame: dict[str, Any],
    error: Optional[str],
) -> None:
    """Only a SUCCESS result succeeds; any other fails naming its reason."""
    parser = AgyParser()
    events = parser.feed(json.dumps(frame))
    close = events[-1]
    assert close.kind == 'result'
    assert close.final is True
    assert close.cost is None
    assert close.failed is (error is not None)
    assert parser.errors == ([] if error is None else [error])


def test_parser_ignores_a_duplicate_result() -> None:
    """One result closes the run; a second emits nothing."""
    parser = AgyParser()
    first = parser.feed(json.dumps(_result()))
    second = parser.feed(json.dumps(_result('ERROR', error='late failure')))
    assert first[-1].kind == 'result'
    assert second == []
    assert parser.errors == []


def test_parser_tolerates_garbage_agy() -> None:
    """Malformed, non-object, and unknown lines yield nothing, never raise."""
    parser = AgyParser()
    junk = [
        '',
        '   ',
        'not json',
        '[1, 2]',
        '"text"',
        '{}',
        '{"event": "mystery", "mystery": {}}',
        # an event without its payload object carries nothing
        '{"event": "step_update"}',
        # a non-string event name must not crash the payload lookup
        '{"event": 5}',
        # a non-string conversation id is never a session
        '{"event": "init", "conversation_id": 7, "init": {}}',
        # a non-string tool name and an unhashable index name an unknown tool
        '{"event": "step_update", "step_update": {"step_type": "tool",'
        ' "step_index": [1], "tool_name": 123}}',
    ]
    events = [event for line in junk for event in parser.feed(line)]
    assert [(event.kind, event.tool) for event in events] == [('tool', '?')]
    assert parser.session is None
    assert parser.cost is None


def test_events_render_through_the_production_renderer_agy(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Parsed events drive the CLI renderer: text, errors, an unpriced close."""
    parser = AgyParser()
    render = StreamRenderer()
    frames = [
        _step('agent_response', text_delta='Done.'),
        _result('ERROR', error='model unavailable'),
    ]
    for line in _lines(frames):
        for event in parser.feed(line):
            render(event)
    captured = capsys.readouterr()
    assert 'Done.' in captured.out
    # agy reports no dollar figure, so the close reads '$?', never $0
    assert re.search(r'— \d+\.\ds, \$\?', captured.out)
    assert 'agent error: model unavailable' in captured.err


def test_stream_records_session_and_model_without_cost_agy(node_with_db: Node) -> None:
    """The stream driver lands session and model on the ledger, cost NULL."""
    node = node_with_db
    backend = AgyAgent(node, 'agy')
    (step_id,) = _steps(node, 1)
    frames = [
        _init(),
        _step('agent_response', text_delta='ok'),
        _result(),
    ]
    result = backend.stream(_lines(frames), step_id=step_id, model=_MODEL)
    row = node.db.read('steps', where={'step_id': step_id})[0]
    assert row['agent'] == 'agy'
    assert row['session'] == _SESSION
    assert row['model'] == _MODEL
    assert row['cost'] is None
    assert node.sessions.get('agy') == _SESSION
    assert result.session == _SESSION
    assert result.cost is None


def test_stream_detached_keeps_session_unpersisted_agy(node_with_db: Node) -> None:
    """A detached turn stamps the step row but never persists ``.session``."""
    node = node_with_db
    backend = AgyAgent(node, 'agy')
    (step_id,) = _steps(node, 1)
    backend.stream(_lines([_init(), _result()]), step_id=step_id, detached=True)
    row = node.db.read('steps', where={'step_id': step_id})[0]
    assert row['session'] == _SESSION
    assert node.sessions.get('agy') is None


def test_stream_fails_on_a_failed_result_agy(node_with_db: Node) -> None:
    """A failed result fails the step even after a fully drained stdout."""
    backend = AgyAgent(node_with_db, 'agy')
    frames = [_init(), _result('ERROR', error='authentication required')]
    with pytest.raises(
        RuntimeError, match='agy reported an error: authentication required'
    ):
        backend.stream(_lines(frames))


def test_invocation_modes_build_the_pinned_argv_agy(node_with_db: Node) -> None:
    """Fresh/resume/model/effort land their exact argv."""
    node = node_with_db
    backend = AgyAgent(node, 'agy')
    head = (
        'agy',
        '--input-format',
        'stream-json',
        '--output-format',
        'stream-json',
        '--dangerously-skip-permissions',
        '--mode',
        'accept-edits',
    )
    # fresh: agy mints the conversation, so no session flag and no id yet
    fresh = backend.invocation('hi')
    assert fresh.argv == head
    assert fresh.session is None
    assert fresh.mode == 'fresh'
    # resume names the conversation agy minted
    resume = backend.invocation('hi', session=_SESSION)
    assert resume.argv == (*head, '--conversation', _SESSION)
    assert resume.session == _SESSION
    assert resume.mode == 'resume'
    # the model rides --model, effort rides --effort
    tuned = backend.invocation('hi', model=_MODEL, effort='xhigh')
    assert tuned.argv == (*head, '--model', _MODEL, '--effort', 'xhigh')
    assert fresh.cwd == node.worktree


@pytest.mark.parametrize(
    argnames='prompt',
    argvalues=[
        pytest.param('Summarize the PROMPT-MARKER notes.', id='plain'),
        pytest.param('--continue with the PROMPT-MARKER notes', id='dash-leading'),
        pytest.param('/model PROMPT-MARKER', id='slash-leading'),
        pytest.param('naïve café PROMPT-MARKER\n"quoted"\n', id='non-ascii'),
        pytest.param('PROMPT-MARKER \udcff', id='lone-surrogate'),
    ],
)
def test_invocation_feeds_the_prompt_as_a_stdin_frame(
    node_with_db: Node,
    monkeypatch: pytest.MonkeyPatch,
    prompt: str,
) -> None:
    """The prompt rides stdin as one user frame, never an argv word.

    A process's argv is readable by anything that lists processes, and
    Linux caps one argv word at 128 KiB, so the prompt reaches agy as
    the stream-json input frame it reads on stdin. The launch sets no
    environment of its own: agy has no variable that relocates its home.
    """
    monkeypatch.setenv('XDG_CONFIG_HOME', '/home/user/.config')
    invocation = AgyAgent(node_with_db, 'agy').invocation(prompt)
    assert not [word for word in invocation.argv if 'PROMPT-MARKER' in word]
    # one ASCII line, so no prompt byte can break the frame on the wire
    assert invocation.stdin.isascii()
    assert invocation.stdin.count('\n') == 1
    frame = json.loads(invocation.stdin)
    assert frame == {'event': 'user', 'message': {'content': prompt}}
    # no env means the launch inherits the ambient environment untouched
    env = os.environ if invocation.env is None else invocation.env
    assert env['XDG_CONFIG_HOME'] == '/home/user/.config'


def test_invocation_fork_refuses_agy(node_with_db: Node) -> None:
    """Agy has no headless fork; the ask raises naming the resume path."""
    backend = AgyAgent(node_with_db, 'agy')
    with pytest.raises(NotImplementedError, match='cannot fork'):
        backend.invocation('hi', session=_SESSION, fork=True)


@pytest.mark.parametrize(
    argnames=('session', 'ran', 'replaced'),
    argvalues=[
        pytest.param(_SESSION, _SESSION, False, id='resumed'),
        pytest.param(_SESSION, _REPLACEMENT, True, id='replaced'),
        pytest.param(None, _REPLACEMENT, False, id='fresh'),
    ],
)
def test_stream_fails_a_resume_run_in_another_conversation(
    node_with_db: Node,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    session: Optional[str],
    ran: str,
    replaced: bool,
) -> None:
    """A resume agy ran in a different conversation fails, naming both.

    agy starts a new conversation when it cannot find the one a resume
    names, warning only on stderr, so the step would run without its
    earlier context. A stand-in ``agy`` on ``PATH`` drains its stdin and
    streams a run in the conversation ``ran``.
    """
    stream = tmp_path / 'stream.jsonl'
    stream.write_text(''.join(_lines([_init(session=ran), _result(session=ran)])))
    bindir = tmp_path / 'bin'
    bindir.mkdir()
    stand_in = bindir / 'agy'
    stand_in.write_text(
        f'#!/usr/bin/env bash\ncat > /dev/null\ncat "{stream}"\n',
        encoding='utf-8',
    )
    stand_in.chmod(0o755)
    monkeypatch.setenv('PATH', f'{bindir}{os.pathsep}{os.environ["PATH"]}')
    backend = AgyAgent(node_with_db, 'agy')
    process = backend.spawn(backend.invocation('hi', session=session))
    try:
        if replaced:
            message = f'did not resume conversation {_SESSION} \\(it ran {ran}\\)'
            with pytest.raises(RuntimeError, match=message):
                backend.stream(process.stdout, process=process)
        else:
            result = backend.stream(process.stdout, process=process)
            assert result.session == ran
    finally:
        process.stdout.close()
        process.wait()
    assert process.returncode == 0


def test_transcript_reports_no_conversation_file(node_with_db: Node) -> None:
    """Conversations live in agy's own databases; the lookup misses cleanly."""
    backend = AgyAgent(node_with_db, 'agy')
    transcript = backend.transcript(_SESSION)
    assert transcript == {
        'agent': 'agy',
        'session': _SESSION,
        'path': None,
        'exists': False,
        'content': '',
    }


# ------ helpers


def _lines(frames: list[dict[str, Any]]) -> list[str]:
    """Encode provider frames as agent stdout lines."""
    return [json.dumps(frame) + '\n' for frame in frames]


def _steps(node: Node, count: int) -> list[int]:
    """Create a run/iteration chain carrying ``count`` step rows."""
    run_id = node.record.run_start()
    iter_id = node.record.iter_start(run_id=run_id, iter=1)
    return [
        node.record.step_start(
            iter_id=iter_id,
            run_id=run_id,
            step=step,
            step_name='EXECUTE',
        )
        for step in range(1, count + 1)
    ]
