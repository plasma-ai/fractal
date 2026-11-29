"""Test the ``fractal.impl.codex`` module.

The codex dialect end to end: the ``exec --json`` protocol parsed into
normalized events, the ``exec`` argv builder, per-invocation pricing
over the OpenAI cached-subset usage shape, the ``config.toml`` model
default, the dated-rollout transcript layout, the account model
preflight, and the auth write-through and instructions-carry seeding.
Stream-level cases drive the base ``Agent.stream`` driver against a real
node ledger.

The rollout-pricing harness is a real offline process standing in for
codex: a python one-liner that appends captured rollout records under
the node's codex home and prints captured ``--json`` frames, so the
fresh and resumed runs travel the public ``Agent.stream`` path -- spawn
through the seam, drain, ``finish_stream`` -- against a real node
ledger. The rollouts are trimmed copies of real codex 0.154 sessions (a
fresh run resumed once; a run that spawned a sub-agent thread, with the
child's own rollout) with their message bodies cut and every record kind
and usage key kept.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import logging
import os
import pathlib
import re
import signal
import subprocess
import sys
import tomllib
import uuid
from collections.abc import Callable, Iterator
from typing import Any, NoReturn, Optional

import pytest

import fractal.util.process
import fractal.util.time
from fractal.cli.utils import StreamRenderer
from fractal.core import pricing
from fractal.core.agent import Invocation, StreamEvent, StreamResult
from fractal.core.node import Node
from fractal.exceptions import AgentStreamError
from fractal.impl import codex
from fractal.impl.codex import CodexAgent, CodexParser
from tests._helpers import _alive, _kill_tagged
from tests.rollouts import resumed_thread, spawned_thread, spawning_thread

__all__ = [
    'test_capability_flags_report_provider_facts_codex',
    'test_parser_maps_the_stream_protocol_codex',
    'test_parser_captures_the_thread_from_thread_started_only',
    'test_parser_never_prices_unbound_wire_totals',
    'test_parser_unpriced_model_records_no_cost_codex',
    'test_parser_surfaces_error_frames_codex',
    'test_parser_tolerates_garbage_codex',
    'test_parser_tolerates_present_null_payloads_codex',
    'test_events_render_through_the_production_renderer_codex',
    'test_renderer_closes_a_truncated_stream_with_the_placeholder_summary',
    'test_compute_cost_prices_the_cached_subset',
    'test_compute_cost_floors_uncached_at_zero',
    'test_compute_cost_tolerates_explicit_null_buckets_codex',
    'test_compute_cost_unpriced_model_returns_none_codex',
    'test_stream_without_process_records_session_but_not_wire_cost',
    'test_stream_detached_keeps_session_unpersisted_codex',
    'test_stream_fails_on_error_frames_codex',
    'test_stream_prices_each_invocation_from_its_own_rollout_records',
    'test_filtered_rollout_kinds_are_never_decoded',
    'test_unbound_or_incomplete_evidence_leaves_the_step_unpriced',
    'test_sub_agent_spawn_prices_the_parent_and_child_rollouts',
    'test_unbound_or_incomplete_child_evidence_leaves_the_step_unpriced',
    'test_spawned_threads_price_at_their_own_model_beside_sibling_roots',
    'test_a_driven_fork_is_read_from_its_captured_length',
    'test_an_unopenable_child_rollout_leaves_the_step_unpriced',
    'test_nonzero_exit_closes_unpriced_and_silent',
    'test_failed_launch_books_its_rollout_counter_growth',
    'test_unbound_failed_rollout_leaves_the_attempt_unpriced',
    'test_stream_recovers_error_frames_inside_a_completed_turn',
    'test_recovered_error_frames_without_rollout_evidence_stay_unpriced',
    'test_unrecovered_error_frames_fail_the_step',
    'test_bare_stream_keeps_error_frames_fatal',
    'test_host_spawn_override_delegating_to_super_is_priced',
    'test_invocation_modes_build_the_pinned_argv_codex',
    'test_invocation_overlay_beats_a_colliding_ambient_var',
    'test_routed_invocation_splices_the_provider_table',
    'test_routed_preflight_demands_the_key_and_names_openrouter_causes',
    'test_rates_falls_back_through_the_openrouter_chain_codex',
    'test_unavailable_names_the_provider_outage_shapes_codex',
    'test_invocation_refuses_fork',
    'test_config_model_reads_the_toml_top_level',
    'test_seed_config_disables_fast_mode_codex',
    'test_seed_config_enables_sub_agents_codex',
    'test_seed_links_auth_write_through_codex',
    'test_seed_carries_the_parent_instructions_file_codex',
    'test_seed_skips_uncarriable_instructions_codex',
    'test_transcript_globs_the_dated_rollouts',
    'test_preflight_probes_model_acceptance',
    'test_preflight_names_what_a_passed_probe_spent',
    'test_preflight_timeout_reaps_a_term_ignoring_probe',
    'test_preflight_timeout_never_kills_a_group_term_ended',
    'test_preflight_timeout_reaps_the_probes_tool_groups',
    'test_preflight_timeout_kills_the_probe_group_when_the_reap_breaks',
]

# a stand-in router: run a backend's spawns as a real `sh` body, logging each
# launch as its invocation and the live process
_Router = Callable[[CodexAgent, str], list[tuple[Invocation, subprocess.Popen]]]

# a stand-in tool command: argv is <role> <dir> <token>; it leaves the
# probe's group the way codex runs a tool (a group of its own, or a session
# of its own), records its pid as <dir>/<role>.pid, then sleeps; the token
# in its argv tags it for the teardown
_TOOL = """
import os, sys, time
role, directory = sys.argv[1:3]
if role == 'group':
    os.setpgid(0, 0)
else:
    os.setsid()
with open(f'{directory}/{role}.pid', 'w') as handle:
    handle.write(f'{os.getpid()}')
time.sleep(600)
"""

# pricing with a distinct (cheaper) cache rate so an unfloored cached>input
# would go negative -- used by the cost-guard regression tests
_PRICING = {
    'o3': {
        'input_cost_per_token': 1e-6,
        'output_cost_per_token': 8e-6,
        'cache_read_input_token_cost': 1e-7,
    },
    'gpt-6-astra': {
        'input_cost_per_token': 1e-5,
        'output_cost_per_token': 5e-5,
        'cache_read_input_token_cost': 1e-6,
    },
}

# usage snapshots within one invocation (OpenAI convention: cached_input_tokens
# is a subset of input_tokens; reasoning is folded into output_tokens)
# and their hand-computed costs
_USAGE_FIRST = {
    'input_tokens': 100,
    'output_tokens': 10,
}
_USAGE_FIRST_COST = 100 * 1e-6 + 10 * 8e-6
_USAGE_SECOND = {
    'input_tokens': 300,
    'output_tokens': 30,
}
_USAGE_SECOND_COST = 300 * 1e-6 + 30 * 8e-6

# the captured session's thread and served model, with a distinct (cheaper)
# cache-read rate so the resumed run's cached reads price visibly
_SESSION = '01a0a77b-851d-72c3-af39-9cea6836708c'
_MODEL = 'gpt-6-astra'
_INPUT_RATE = 1e-5
_CACHED_RATE = 1e-6
_OUTPUT_RATE = 5e-5
_RATES = {
    'input_cost_per_token': _INPUT_RATE,
    'cache_read_input_token_cost': _CACHED_RATE,
    'output_cost_per_token': _OUTPUT_RATE,
}
# the captured --json stdout of the fresh run and of the resumed run: a
# resumed run's turn.completed total is the whole thread's, not its own
_FRESH_USAGE = {
    'input_tokens': 16_201,
    'cached_input_tokens': 0,
    'cache_write_input_tokens': 0,
    'output_tokens': 5,
    'reasoning_output_tokens': 0,
}
_CUMULATIVE_USAGE = {
    'input_tokens': 33_790,
    'cached_input_tokens': 16_000,
    'cache_write_input_tokens': 0,
    'output_tokens': 11,
    'reasoning_output_tokens': 0,
}
_FRESH_WIRE = [
    {'type': 'thread.started', 'thread_id': _SESSION},
    {'type': 'turn.started'},
    {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'ok'}},
    {'type': 'turn.completed', 'usage': _FRESH_USAGE},
]
_RESUMED_WIRE = [
    {'type': 'thread.started', 'thread_id': _SESSION},
    {'type': 'turn.started'},
    {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'ok again'}},
    {'type': 'turn.completed', 'usage': _CUMULATIVE_USAGE},
]
# the fresh run's frames by role, the error frame codex writes when it retries
# a stream error inside the turn, and the frame that fails the turn
_OPEN, _TURN, _TEXT, _DONE = _FRESH_WIRE
_RECONNECT = {'type': 'error', 'message': 'Reconnecting... 1/5'}
_TURN_FAILED = {'type': 'turn.failed', 'error': {'message': 'boom'}}
# the usage of the one record the resumed run appends to the rollout
_RESUMED_USAGE = {
    'input_tokens': 17_589,
    'cached_input_tokens': 16_000,
    'output_tokens': 6,
}
# the prices of the fresh run, of the resumed run's own record and of the
# cumulative total its stdout reports, at the fixture rates
_FRESH_COST = (
    (_FRESH_USAGE['input_tokens'] - _FRESH_USAGE['cached_input_tokens']) * _INPUT_RATE
    + _FRESH_USAGE['cached_input_tokens'] * _CACHED_RATE
    + _FRESH_USAGE['output_tokens'] * _OUTPUT_RATE
)
_RESUMED_COST = (
    (_RESUMED_USAGE['input_tokens'] - _RESUMED_USAGE['cached_input_tokens'])
    * _INPUT_RATE
    + _RESUMED_USAGE['cached_input_tokens'] * _CACHED_RATE
    + _RESUMED_USAGE['output_tokens'] * _OUTPUT_RATE
)
_CUMULATIVE_COST = (
    (_CUMULATIVE_USAGE['input_tokens'] - _CUMULATIVE_USAGE['cached_input_tokens'])
    * _INPUT_RATE
    + _CUMULATIVE_USAGE['cached_input_tokens'] * _CACHED_RATE
    + _CUMULATIVE_USAGE['output_tokens'] * _OUTPUT_RATE
)

# the captured session that spawned a sub-agent thread: its thread, its served
# model, the --json stdout of its one run, and the child's thread and the usage
# of the one row the child's rollout carries
_SPAWN_SESSION = '01a0ad03-a64b-7d23-884c-dd31547ddbea'
_SPAWN_MODEL = 'gpt-5.6-luna'
_SPAWN_USAGE = [
    record['payload']
    for record in spawning_thread
    if record['type'] == 'token_usage_record'
]
_SPAWN_CHILD = spawned_thread[0]['payload']['id']
# the line a fork's own records begin on: its session metadata plus the six
# copied history lines
_FORK_START = 7
_CHILD_USAGE = next(
    record['payload']['usage']
    for record in spawned_thread
    if record['type'] == 'token_usage_record'
)
_SPAWN_WIRE = [
    {'type': 'thread.started', 'thread_id': _SPAWN_SESSION},
    {'type': 'turn.started'},
    {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'DONE'}},
    {'type': 'turn.completed', 'usage': _SPAWN_USAGE[-1]['thread_token_usage']},
]
# codex's refusal of a request while the served model is at capacity: the
# error frame its stdout prints, and the error record its rollout keeps
_AT_CAPACITY = 'Selected model is at capacity. Please try a different model.'
_CAPACITY_FRAME = {'type': 'error', 'message': _AT_CAPACITY}
_CAPACITY_RECORD = {
    'type': 'event_msg',
    'payload': {'type': 'error', 'message': _AT_CAPACITY},
}

# the offline stand-in for codex: appends the given rollout records under the
# node's codex home (or damages the file first), opens or grows the child
# rollouts beside it (a row given as text lands as that line; a child may be
# emptied first, left empty, left without its final newline, or twinned under
# another date and timestamp), prints the given stdout lines and exits as told
_WRITER = """\
import json, pathlib, sys
data = json.loads(sys.argv[1])
path = pathlib.Path(data['path'])
lines = [json.dumps(record) for record in data['records']]
if data.get('pad'):
    lines.insert(1, '{"type": "response_item", "payload": ' + 'x' * data['pad'] + '}')
if data.get('malformed'):
    lines.append('{"type": "token_usage_record", "payload": ')
raw = ''.join(line + '\\n' for line in lines)
if not data.get('missing'):
    path.parent.mkdir(parents=True, exist_ok=True)
    if data.get('rotate') and path.exists():
        path.rename(path.with_suffix('.old'))
        path.write_bytes(path.with_suffix('.old').read_bytes())
    if data.get('rewrite') and path.exists():
        path.write_bytes(path.read_bytes().replace(b'task_started', b'TASK_STARTED'))
    if data.get('truncate') and path.exists():
        path.write_bytes(b'')
    with path.open('a') as file:
        file.write(raw)
    if data.get('duplicate'):
        twin = path.parents[3] / '2026/09/16' / path.name
        twin.parent.mkdir(parents=True, exist_ok=True)
        twin.write_text(raw)
    for child in data.get('children', []):
        rows = [row if isinstance(row, str) else json.dumps(row) for row in child['records']]
        child_path = pathlib.Path(child['path'])
        if child.get('truncate') and child_path.exists():
            child_path.write_bytes(b'')
        text = '' if child.get('empty') else ''.join(row + '\\n' for row in rows)
        if child.get('torn'):
            text = text[:-1]
        with child_path.open('a') as file:
            file.write(text)
        if child.get('twin'):
            name = child_path.name.replace('17-51-29', '17-52-00')
            twin = child_path.parents[3] / '2026/09/16' / name
            twin.parent.mkdir(parents=True, exist_ok=True)
            twin.write_text(text)
for frame in data['wire']:
    print(frame if isinstance(frame, str) else json.dumps(frame), flush=True)
sys.exit(data.get('exit_code', 0))
"""


@pytest.fixture
def router(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Router]:
    """Yield a router running a backend's spawns as a real ``sh``; reap them after.

    The stand-in keeps the production spawn shape (its own session, merged
    stderr, a text pipe) so the probe's wait and group tail run against a
    real process, and the returned log lets a test check the argv the
    backend would have launched.
    """
    spawned: list[subprocess.Popen] = []

    def route(
        backend: CodexAgent,
        script: str,
    ) -> list[tuple[Invocation, subprocess.Popen]]:
        probes: list[tuple[Invocation, subprocess.Popen]] = []

        def fake_spawn(invocation: Invocation, **kwargs: Any) -> subprocess.Popen:
            process = subprocess.Popen(
                ['sh', '-c', script],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                text=True,
                errors='replace',
                **kwargs,
            )
            probes.append((invocation, process))
            spawned.append(process)
            return process

        monkeypatch.setattr(backend, '_spawn', fake_spawn)
        return probes

    yield route
    # the stand-in led its own group: sweep whatever a probe left behind
    for process in spawned:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=5)
        process.stdout.close()


@pytest.fixture
def backend(node_with_db: Node, monkeypatch: pytest.MonkeyPatch) -> CodexAgent:
    """Return a codex backend on a real ledger over a frozen price table."""
    monkeypatch.setattr(pricing, '_load', lambda: {_MODEL: _RATES})
    return CodexAgent(node_with_db, 'codex')


def test_capability_flags_report_provider_facts_codex(
    node_with_db: Node,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The provider facts consumers branch on, plus cost trackability."""
    backend = CodexAgent(node_with_db, 'codex')
    assert backend.name == 'codex'
    assert backend.config_file == 'config.toml'
    assert backend.can_fork is False
    assert backend.mints_session is True
    assert backend.needs_pricing is True
    assert backend.cost_scope == 'call'
    assert backend.enforces_budget is False
    # a token-priced agent tracks spend only with a priced model
    monkeypatch.setattr(pricing, '_load', lambda: _PRICING)
    assert backend.tracks_cost('o3')
    assert not backend.tracks_cost('mystery')
    assert not backend.tracks_cost()


def test_parser_maps_the_stream_protocol_codex() -> None:
    """One protocol implementation: thread, tools, messages, wall close."""
    parser = CodexParser()
    frames = [
        {'type': 'thread.started', 'thread_id': 'thr-1'},
        {
            'type': 'item.started',
            'item': {'type': 'command_execution', 'command': 'ls -la'},
        },
        {
            'type': 'item.completed',
            'item': {'type': 'agent_message', 'text': 'All done'},
        },
        {'type': 'turn.completed', 'usage': {}},
    ]
    events = [event for line in _lines(frames) for event in parser.feed(line)]
    events.extend(parser.finish())
    assert [event.kind for event in events] == ['session', 'tool', 'text', 'result']
    session, tool, text, result = events
    assert session.session == 'thr-1'
    assert tool.tool == 'ls -la'
    # codex sends whole messages, not deltas
    assert text.text == 'All done\n'
    # no per-turn cost rides the stream -- the result closes on wall time
    assert result.cost is None
    assert result.duration is not None
    assert result.duration >= 0.0
    assert parser.session == 'thr-1'


def test_parser_captures_the_thread_from_thread_started_only() -> None:
    """Only ``thread.started`` carries the resumable id; codex mints it."""
    parser = CodexParser()
    other = {
        'type': 'item.completed',
        'item': {'type': 'agent_message', 'text': 'hi'},
        'thread_id': 'thr-9',
    }
    events = parser.feed(json.dumps(other))
    assert [event.kind for event in events] == ['text']
    assert parser.session is None
    (event,) = parser.feed(json.dumps({'type': 'thread.started', 'thread_id': 'thr-1'}))
    assert event.kind == 'session'
    assert event.session == 'thr-1'
    assert parser.session == 'thr-1'


def test_parser_never_prices_unbound_wire_totals() -> None:
    """Exec totals stay diagnostic until a process-bound finalizer validates usage.

    The finalizer's close is the invocation's final frame either way.
    """
    parser = CodexParser(model='o3')
    usages = [{}, _USAGE_SECOND, {}, _USAGE_FIRST]
    events = [
        event
        for usage in usages
        for event in parser.feed(json.dumps({'type': 'turn.completed', 'usage': usage}))
    ]
    assert not events
    (result,) = parser.finish()
    assert result.kind == 'result'
    assert result.final is True
    assert result.cost is None
    assert parser.cost is None


def test_parser_unpriced_model_records_no_cost_codex(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unknown/unpriced model emits no cost facts rather than crashing."""
    monkeypatch.setattr(pricing, '_load', lambda: {})
    parser = CodexParser(model='mystery')
    frames = [{'type': 'turn.completed', 'usage': _USAGE_FIRST}]
    events = [event for line in _lines(frames) for event in parser.feed(line)]
    events.extend(parser.finish())
    assert [event.kind for event in events] == ['result']
    assert parser.cost is None


@pytest.mark.parametrize(
    argnames=('frame', 'detail'),
    argvalues=[
        pytest.param(
            {'type': 'error', 'message': 'model not supported'},
            'model not supported',
            id='error-message',
        ),
        pytest.param(
            {'type': 'turn.failed', 'error': {'message': 'rate limited'}},
            'rate limited',
            id='failed-error-object',
        ),
        pytest.param(
            {'type': 'error', 'error': 'quota exhausted'},
            'quota exhausted',
            id='error-bare-string',
        ),
        pytest.param({'type': 'turn.failed'}, 'unknown error', id='failed-bare'),
    ],
)
def test_parser_surfaces_error_frames_codex(frame: dict[str, Any], detail: str) -> None:
    """Errors ride the JSON stream, not stderr, and collect to fail the step."""
    parser = CodexParser()
    (event,) = parser.feed(json.dumps(frame))
    assert event.kind == 'error'
    assert event.message == detail
    assert parser.errors == [detail]


def test_parser_tolerates_garbage_codex() -> None:
    """Malformed, non-object, and unknown lines yield nothing, never raise."""
    parser = CodexParser()
    junk = ['', '   ', 'not json', '[1, 2]', '"text"', '{}', '{"type": "mystery"}']
    assert [event for line in junk for event in parser.feed(line)] == []
    assert parser.session is None
    assert parser.cost is None
    # junk ahead of a complete turn leaves it whole for the finalizer to price
    frames = [
        {'type': 'thread.started', 'thread_id': 'thr-1'},
        {'type': 'turn.started'},
        {'type': 'turn.completed', 'usage': _USAGE_FIRST},
    ]
    for line in _lines(frames):
        parser.feed(line)
    assert parser.turn_usage() == _USAGE_FIRST


def test_parser_tolerates_present_null_payloads_codex() -> None:
    """A present-null nested field yields nothing, never raises (wire noise).

    ``event.get('item', {})`` returns ``None`` for ``{"item": null}`` -- a
    default only fills an absent key -- so the parser coerces with ``or {}``,
    keeping a malformed frame from crashing the live agent.
    """
    parser = CodexParser(model='o3')
    # item frames with a null payload resolve to nothing, never raise
    assert parser.feed('{"type": "item.started", "item": null}') == []
    assert parser.feed('{"type": "item.completed", "item": null}') == []
    # a null usage frame prices without dereferencing None
    parser.feed('{"type": "turn.completed", "usage": null}')
    # a null error payload still surfaces the fallback message
    (error,) = parser.feed('{"type": "error", "error": null}')
    assert error.kind == 'error'
    assert error.message == 'unknown error'


def test_events_render_through_the_production_renderer_codex(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Parsed events drive the CLI renderer: messages, errors, cost close."""
    parser = CodexParser()
    render = StreamRenderer()
    frames = [
        {'type': 'thread.started', 'thread_id': 'thr-1'},
        {
            'type': 'item.completed',
            'item': {'type': 'agent_message', 'text': 'Done.'},
        },
        {'type': 'error', 'message': 'rate limited'},
        {'type': 'turn.completed', 'usage': {}},
    ]
    for line in _lines(frames):
        for event in parser.feed(line):
            render(event)
    for event in parser.finish():
        render(event)
    captured = capsys.readouterr()
    assert 'Done.' in captured.out
    # the settled result is final: the close carries the wall time and the
    # cost fact -- '$?' when there is none, never $0
    assert re.search(r'— \d+\.\ds, \$\?', captured.out)
    assert 'agent error: rate limited' in captured.err


def test_renderer_closes_a_truncated_stream_with_the_placeholder_summary(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A stream killed before ``turn.completed`` still closes on ``— $?``.

    A truncated stream carries no result frame, so nothing prints the
    closing summary; ``close()`` -- called by the driving command after the
    drain -- settles the placeholder so the turn never ends unaccounted.
    """
    parser = CodexParser()
    render = StreamRenderer()
    frames = [
        {'type': 'thread.started', 'thread_id': 'thr-1'},
        {
            'type': 'item.completed',
            'item': {'type': 'agent_message', 'text': 'partial reply'},
        },
    ]
    for line in _lines(frames):
        for event in parser.feed(line):
            render(event)
    render.close()
    out = capsys.readouterr().out
    assert '— $?' in out


def test_compute_cost_prices_the_cached_subset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cached input is a subset of input; reasoning is already in output."""
    monkeypatch.setattr(pricing, '_load', lambda: _PRICING)
    usage = {
        'input_tokens': 1000,
        'cached_input_tokens': 200,
        'output_tokens': 50,
        'reasoning_output_tokens': 30,
    }
    cost = codex._compute_cost(usage, 'o3')
    # (1000-200)*1e-6 + 200*1e-7 + 50*8e-6 (output already includes reasoning)
    assert cost == pytest.approx(0.00122)


def test_compute_cost_floors_uncached_at_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Malformed usage with cached > input must not yield a negative cost."""
    monkeypatch.setattr(pricing, '_load', lambda: _PRICING)
    cost = codex._compute_cost(
        usage={'input_tokens': 100, 'cached_input_tokens': 150, 'output_tokens': 0},
        model='o3',
    )
    assert cost is not None
    assert cost >= 0


def test_compute_cost_tolerates_explicit_null_buckets_codex(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A gateway may send a usage bucket as explicit null, not just absent.

    ``usage.get(key, 0.0)`` skips its default on a present-null key, so the
    coercion reads ``or 0.0`` -- else ``None * rate`` raises and kills the
    stream reader (the loop then SIGKILLs the agent group).
    """
    monkeypatch.setattr(pricing, '_load', lambda: _PRICING)
    usage = {
        'input_tokens': 1000,
        'cached_input_tokens': None,
        'output_tokens': None,
    }
    cost = codex._compute_cost(usage, 'o3')
    # the null buckets coerce to 0, so only the uncached input is priced
    assert cost == pytest.approx(1000 * 1e-6)


def test_compute_cost_unpriced_model_returns_none_codex(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unknown or rate-less model prices to ``None``, never $0."""
    monkeypatch.setattr(pricing, '_load', lambda: {'bare': {}})
    assert codex._compute_cost(_USAGE_FIRST, 'mystery') is None
    assert codex._compute_cost(_USAGE_FIRST, 'bare') is None
    assert codex._compute_cost(_USAGE_FIRST, None) is None


def test_stream_without_process_records_session_but_not_wire_cost(
    node_with_db: Node,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The driver stamps the thread while unbound usage remains unknown."""
    monkeypatch.setattr(pricing, '_load', lambda: _PRICING)
    node = node_with_db
    backend = CodexAgent(node, 'codex')
    (step_id,) = _steps(node, 1)
    frames = [
        {'type': 'thread.started', 'thread_id': 'thr_abc'},
        {
            'type': 'item.completed',
            'item': {'type': 'agent_message', 'text': 'Done.'},
        },
        {'type': 'turn.completed', 'usage': _USAGE_SECOND},
    ]
    result = backend.stream(_lines(frames), step_id=step_id, model='o3')
    row = node.db.read('steps', where={'step_id': step_id})[0]
    assert row['agent'] == 'codex'
    assert row['session'] == 'thr_abc'
    assert row['model'] == 'o3'
    assert row['cost'] is None
    # the thread persists for the next continuous step, and rides the result
    assert node.sessions.get('codex') == 'thr_abc'
    assert result.session == 'thr_abc'
    assert result.cost is None
    assert result.final is False


def test_stream_detached_keeps_session_unpersisted_codex(node_with_db: Node) -> None:
    """A detached turn stamps the step row but never persists ``.session``."""
    node = node_with_db
    backend = CodexAgent(node, 'codex')
    (step_id,) = _steps(node, 1)
    frames = [{'type': 'thread.started', 'thread_id': 'thr_x'}]
    backend.stream(_lines(frames), step_id=step_id, detached=True)
    row = node.db.read('steps', where={'step_id': step_id})[0]
    assert row['session'] == 'thr_x'
    assert node.sessions.get('codex') is None


def test_stream_fails_on_error_frames_codex(node_with_db: Node) -> None:
    """A stream-borne error fails the step even after a fully drained stdout."""
    backend = CodexAgent(node_with_db, 'codex')
    frames = [{'type': 'error', 'message': 'model not supported'}]
    with pytest.raises(
        RuntimeError,
        match='codex reported an error: model not supported',
    ):
        backend.stream(_lines(frames))


@pytest.mark.parametrize(
    argnames='configured',
    argvalues=[None, 'gpt-5-codex', _MODEL],
    ids=['unconfigured', 'other-pin', 'served-pin'],
)
def test_stream_prices_each_invocation_from_its_own_rollout_records(
    backend: CodexAgent,
    caplog: pytest.LogCaptureFixture,
    configured: Optional[str],
) -> None:
    """A step records its own tokens and the served model, never the stdout total."""
    fresh, resumed = _split(resumed_thread)
    # the fresh run prices the one turn its rollout records, through wire noise
    first = _named_step(backend, 'FIRST')
    wire = ['not json', '{"type": "item.started", "item": null}', *_FRESH_WIRE]
    command = _command(backend, fresh, wire)
    result, events = _drive(backend, command, step_id=first, model=configured)
    assert result.session == _SESSION
    assert result.model == _MODEL
    assert result.cost == pytest.approx(_FRESH_COST)
    assert result.final is True
    # the resumed run prices only the record it appended (_RESUMED_USAGE)
    second = _named_step(backend, 'SECOND')
    command = _command(backend, resumed, _RESUMED_WIRE, resume=True)
    result, events = _drive(backend, command, step_id=second, model=configured)
    assert result.model == _MODEL
    assert result.cost == pytest.approx(_RESUMED_COST)
    assert result.cost != pytest.approx(_CUMULATIVE_COST)
    # the figure rides the post-drain result frame once, onto the step row
    assert [event.cost for event in events if event.cost is not None] == [
        pytest.approx(_RESUMED_COST)
    ]
    # the served model rides a session stamp once -- thread.started's when the
    # launch configured it, the finish frame's otherwise -- onto the step row
    stamps = [event.model for event in events if event.kind == 'session']
    assert stamps[-1] == _MODEL
    assert stamps.count(_MODEL) == 1
    rows = [
        backend.node.db.read('steps', where={'step_id': step})[0]
        for step in (first, second)
    ]
    assert [row['cost'] for row in rows] == pytest.approx([_FRESH_COST, _RESUMED_COST])
    assert [row['model'] for row in rows] == [_MODEL, _MODEL]
    assert not [event for event in events if event.kind == 'error']
    assert 'unpriced' not in caplog.text


def test_filtered_rollout_kinds_are_never_decoded(backend: CodexAgent) -> None:
    """A window prices past an undecodable line of a kind it does not read."""
    fresh, resumed = _split(resumed_thread)
    # the padding is a multi-megabyte response_item line whose body is not JSON
    pad = 2 << 20
    first = _named_step(backend, 'FIRST')
    command = _command(backend, fresh, _FRESH_WIRE, pad=pad)
    result, _ = _drive(backend, command, step_id=first)
    assert result.cost == pytest.approx(_FRESH_COST)
    second = _named_step(backend, 'SECOND')
    command = _command(backend, resumed, _RESUMED_WIRE, resume=True, pad=pad)
    result, _ = _drive(backend, command, step_id=second)
    assert result.cost == pytest.approx(_RESUMED_COST)


@pytest.mark.parametrize(
    argnames=('fault', 'diagnostic'),
    argvalues=[
        # the rollout cannot be found or bound to the process
        ('missing', 'No rollout names the thread'),
        ('preexisting', 'Rollout predates the spawn'),
        ('ambiguous', 'Several rollouts name the thread'),
        ('rotated', 'Resumed rollout was replaced'),
        ('truncated', 'Resumed rollout was truncated'),
        ('changed_prefix', 'Resumed rollout prefix changed'),
        # the window does not describe one complete, fully counted turn
        ('two_turns', 'exactly one completed turn'),
        ('turn_aborted', 'interrupted turn'),
        ('error', 'interrupted turn'),
        ('foreign_session', 'belongs to another thread'),
        ('thread_counter', 'disagrees with the thread counter'),
        ('no_records', 'codex 0.153 or newer required'),
        ('no_context', 'exactly one served model'),
        ('two_models', 'exactly one served model'),
        # a record of a counted kind does not decode
        ('malformed_record', 'Expecting value'),
        # the served model has no rates
        ('no_rates', 'has no pricing entry'),
    ],
    ids=[
        'missing',
        'preexisting',
        'ambiguous',
        'rotated',
        'truncated',
        'changed-prefix',
        'two-turns',
        'turn-aborted',
        'error',
        'foreign-session',
        'thread-counter',
        'no-records',
        'no-context',
        'two-models',
        'malformed-record',
        'no-rates',
    ],
)
def test_unbound_or_incomplete_evidence_leaves_the_step_unpriced(
    backend: CodexAgent,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fault: str,
    diagnostic: str,
) -> None:
    """Evidence that cannot be bound to the process records NULL and logs why."""
    fresh, resumed = _split(resumed_thread)
    records, wire, options = copy.deepcopy(fresh), _FRESH_WIRE, {}
    # a resume fault needs the fresh run's rollout in place first
    resume = fault in ('rotated', 'truncated', 'changed_prefix')
    if resume:
        _drive(backend, _command(backend, fresh, _FRESH_WIRE))
        records, wire = copy.deepcopy(resumed), _RESUMED_WIRE
    # each fault damages the evidence in one place: the file, the window, or the rates
    if fault == 'missing':
        options['missing'] = True
    elif fault == 'preexisting':
        _drive(backend, _command(backend, fresh, _FRESH_WIRE))
    elif fault == 'ambiguous':
        options['duplicate'] = True
    elif fault == 'rotated':
        options['rotate'] = True
    elif fault == 'truncated':
        options['truncate'] = True
    elif fault == 'changed_prefix':
        options['rewrite'] = True
    elif fault == 'two_turns':
        records.append(
            copy.deepcopy(records[_find(records, 'event_msg', subtype='task_started')])
        )
    elif fault in ('turn_aborted', 'error'):
        records.append({'type': 'event_msg', 'payload': {'type': fault}})
    elif fault == 'foreign_session':
        usage = records[_find(records, 'token_usage_record')]['payload']
        usage['session_id'] = 'elsewhere'
    elif fault == 'thread_counter':
        usage = records[_find(records, 'token_usage_record')]['payload']
        usage['thread_token_usage']['input_tokens'] += 1
    elif fault == 'no_records':
        records.pop(_find(records, 'token_usage_record'))
    elif fault == 'no_context':
        records.pop(_find(records, 'turn_context'))
    elif fault == 'two_models':
        context = copy.deepcopy(records[_find(records, 'turn_context')])
        context['payload']['model'] = 'other-model'
        records.insert(_find(records, 'turn_context') + 1, context)
    elif fault == 'malformed_record':
        options['malformed'] = True
    elif fault == 'no_rates':
        monkeypatch.setattr(pricing, '_load', lambda: {})
    # the faulted run streams onto a fresh step row and leaves it unpriced
    step = _named_step(backend, 'UNPRICED')
    command = _command(backend, records, wire, resume=resume, **options)
    result, events = _drive(backend, command, step_id=step)
    assert result.cost is None
    assert backend.node.db.read('steps', where={'step_id': step})[0]['cost'] is None
    # the step completes: the reason is a warning on the agent's logger, never
    # an error frame
    assert not [event for event in events if event.kind == 'error']
    warnings = [
        record.message for record in caplog.records if record.levelno == logging.WARNING
    ]
    assert len(warnings) == 1
    assert warnings[0].startswith('codex usage unpriced: ')
    assert diagnostic in warnings[0]


def test_sub_agent_spawn_prices_the_parent_and_child_rollouts(
    backend: CodexAgent,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A spawn prices parent plus child; an untouched child adds nothing; a driven one adds its rows.

    The spawning turn sums the child rollout it opens beside its own. The
    thread's next turn resumes beside that rollout, which predates it
    untouched, and prices its own turn alone; a turn that drives the child
    again grows its rollout past the captured length, and the rows riding
    the driving turn join that step.
    """
    monkeypatch.setattr(pricing, '_load', lambda: {_SPAWN_MODEL: _RATES})
    parent_cost = _price(_SPAWN_USAGE[-1]['thread_token_usage'])
    child_cost = _price(_CHILD_USAGE)
    # the run's own rollout is complete, and the child's opens beside it
    first = _named_step(backend, 'SPAWNING')
    command = _command(
        backend=backend,
        records=spawning_thread,
        wire=_SPAWN_WIRE,
        thread=_SPAWN_SESSION,
        children=[spawned_thread],
    )
    result, events = _drive(backend, command, step_id=first, model=_SPAWN_MODEL)
    assert result.cost == pytest.approx(parent_cost + child_cost)
    assert result.model == _SPAWN_MODEL
    assert not [event for event in events if event.kind == 'error']
    # the thread's next run resumes beside the child's rollout, which predates
    # it untouched, and prices its own turn alone
    second = _named_step(backend, 'RESUMED')
    turn = _second_turn(spawning_thread)
    command = _command(backend, turn, _SPAWN_WIRE, thread=_SPAWN_SESSION, resume=True)
    result, _ = _drive(backend, command, step_id=second, model=_SPAWN_MODEL)
    assert result.cost == pytest.approx(parent_cost)
    # a later turn drives the child again: the rows the child appends ride the
    # driving turn's id, and the step sums them past the captured length
    third = _named_step(backend, 'DRIVING')
    driving_turn = str(uuid.uuid4())
    driving = _on_turn(_second_turn(spawning_thread, after=turn), driving_turn)
    grown = _on_turn(_second_turn(spawned_thread), str(uuid.uuid4()), root=driving_turn)
    command = _command(
        backend=backend,
        records=driving,
        wire=_SPAWN_WIRE,
        thread=_SPAWN_SESSION,
        children=[grown],
        resume=True,
    )
    result, _ = _drive(backend, command, step_id=third, model=_SPAWN_MODEL)
    assert result.cost == pytest.approx(parent_cost + child_cost)
    rows = [
        backend.node.db.read('steps', where={'step_id': step})[0]
        for step in (first, second, third)
    ]
    assert [row['cost'] for row in rows] == pytest.approx(
        [parent_cost + child_cost, parent_cost, parent_cost + child_cost]
    )
    assert [row['model'] for row in rows] == [_SPAWN_MODEL] * 3
    assert 'unpriced' not in caplog.text


@pytest.mark.parametrize(
    argnames=('fault', 'diagnostic'),
    argvalues=[
        # the child's rows do not belong to this step's thread and turn
        ('foreign_session', 'belongs to another thread'),
        ('foreign_thread', 'belongs to another thread'),
        ('foreign_turn', 'rides another turn'),
        ('list_turn', 'rides another turn'),
        # the rollout is not a thread this step spawned, or not the one file
        # the thread writes
        ('foreign_root', 'cannot explain'),
        ('child_of_child', 'cannot explain'),
        ('sourceless_root', 'cannot explain'),
        ('custom_root', 'cannot explain'),
        ('root_without_session', 'cannot explain'),
        ('pattern_root', 'cannot explain'),
        ('unreadable_root', 'cannot explain'),
        ('foreign_kind', 'cannot explain'),
        ('plain_source_own_thread', 'cannot explain'),
        ('own_thread_spawn', 'cannot explain'),
        ('unexplained', 'cannot explain'),
        ('torn_meta', 'cannot explain'),
        ('blank_first_line', 'cannot explain'),
        ('twin_child', 'Several rollouts name spawned thread'),
        # a driven child's file is not the one captured, or grew by no turn
        ('shrunk', 'shorter than its captured length'),
        ('torn_prefix', 'does not end on a line'),
        ('emptied', 'cannot explain'),
        ('grown_passive', 'does not end on a completed turn'),
        # the child's segment is not one complete, fully counted stretch
        ('open_turn', 'does not end on a completed turn'),
        ('turn_aborted', 'interrupted turn'),
        ('error', 'interrupted turn'),
        ('no_events', 'does not end on a completed turn'),
        ('no_rows', 'no per-response usage records'),
        ('thread_counter', 'disagrees with the thread counter'),
        # a record of a counted kind does not decode
        ('malformed_record', 'Expecting value'),
        # the child's served model has no rates
        ('no_rates', 'has no pricing entry'),
        # the fork's history start is read exactly: one line short lands on
        # the copied interrupted turn, one past the child's own turn context
        # loses its served model, and a negative one reads from the first line
        ('fork_start_short', 'interrupted turn'),
        ('fork_start_long', 'exactly one served model'),
        ('negative_ordinal', 'interrupted turn'),
        # the child's segment names one served model
        ('no_context', 'exactly one served model'),
        ('two_models', 'exactly one served model'),
    ],
    ids=[
        'foreign-session',
        'foreign-thread',
        'foreign-turn',
        'list-turn',
        'foreign-root',
        'child-of-child',
        'sourceless-root',
        'custom-root',
        'root-without-session',
        'pattern-root',
        'unreadable-root',
        'foreign-kind',
        'plain-source-own-thread',
        'own-thread-spawn',
        'unexplained',
        'torn-meta',
        'blank-first-line',
        'twin-child',
        'shrunk',
        'torn-prefix',
        'emptied',
        'grown-passive',
        'open-turn',
        'turn-aborted',
        'error',
        'no-events',
        'no-rows',
        'thread-counter',
        'malformed-record',
        'no-rates',
        'fork-start-short',
        'fork-start-long',
        'negative-ordinal',
        'no-context',
        'two-models',
    ],
)
def test_unbound_or_incomplete_child_evidence_leaves_the_step_unpriced(
    backend: CodexAgent,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fault: str,
    diagnostic: str,
) -> None:
    """A child rollout the window cannot bind records NULL and names the log."""
    monkeypatch.setattr(pricing, '_load', lambda: {_SPAWN_MODEL: _RATES})
    child: Any = copy.deepcopy(spawned_thread)
    usage = child[_find(child, 'token_usage_record')]['payload']
    records: list[Any] = spawning_thread
    children: Optional[list[Any]] = None
    resume = False
    # each fault damages the child's evidence in one place
    if fault == 'foreign_session':
        usage['session_id'] = 'elsewhere'
    elif fault == 'foreign_thread':
        usage['thread_id'] = _SPAWN_SESSION
    elif fault == 'foreign_turn':
        usage['root_turn_id'] = 'elsewhere'
    elif fault == 'list_turn':
        usage['root_turn_id'] = []
    elif fault == 'foreign_root':
        child[0]['payload']['session_id'] = 'elsewhere'
    # the child names another spawned thread, not a root, as its session
    elif fault == 'child_of_child':
        sibling = _as_thread(spawned_thread, str(uuid.uuid4()), root=_SPAWN_SESSION)
        child[0]['payload']['session_id'] = sibling[0]['payload']['id']
        children = [child, sibling]
    # the child names a root the home holds without a plain source, or with
    # an object one
    elif fault in ('sourceless_root', 'custom_root'):
        root = str(uuid.uuid4())
        sibling = _as_thread(spawning_thread, root)
        if fault == 'sourceless_root':
            del sibling[0]['payload']['source']
        else:
            sibling[0]['payload']['source'] = {'custom': 'probe'}
        wire = [{**_SPAWN_WIRE[0], 'thread_id': root}, *_SPAWN_WIRE[1:]]
        command = _command(backend, sibling, wire, thread=root)
        _drive(backend, command, model=_SPAWN_MODEL)
        child[0]['payload']['session_id'] = root
    # the child names a root whose own metadata names no session
    elif fault == 'root_without_session':
        root = str(uuid.uuid4())
        sibling = _as_thread(spawning_thread, root)
        del sibling[0]['payload']['id']
        path = (
            backend.config_dir
            / 'sessions/2026/09/15'
            / f'rollout-2026-09-15T17-51-29-{root}.jsonl'
        )
        path.parent.mkdir(parents=True)
        path.write_text(''.join(json.dumps(record) + '\n' for record in sibling))
        child[0]['payload']['session_id'] = root
    # the child names a session a root's name only matches as a glob pattern
    elif fault == 'pattern_root':
        child[0]['payload']['session_id'] = _SPAWN_SESSION[:-1] + '?'
    # the child names a root whose path cannot be read
    elif fault == 'unreadable_root':
        root = str(uuid.uuid4())
        directory = (
            backend.config_dir
            / 'sessions/2026/09/15'
            / f'rollout-2026-09-15T17-51-29-{root}.jsonl'
        )
        directory.mkdir(parents=True)
        child[0]['payload']['session_id'] = root
    # a sub-agent of another kind on this thread is not a spawn the window prices
    elif fault == 'foreign_kind':
        child[0]['payload']['source'] = {'subagent': 'review'}
    # a root naming this thread as its session is no sibling root
    elif fault == 'plain_source_own_thread':
        child[0]['payload']['source'] = 'exec'
    # a copy of the step's own log behind a spawn first line is no spawned thread
    elif fault == 'own_thread_spawn':
        forged = copy.deepcopy(spawning_thread)
        forged[0]['payload']['source'] = child[0]['payload']['source']
        child = {'records': forged, 'name': _SPAWN_CHILD}
    elif fault == 'twin_child':
        child = {'records': child, 'twin': True}
    # a spawning step opens the child (torn: its last line unterminated), and
    # the resume that drives the thread finds the child shrunk below its
    # captured length or emptied, grows it across that unterminated line, or
    # grows it by one record of no counted kind and no turn
    elif fault in ('shrunk', 'torn_prefix', 'emptied', 'grown_passive'):
        setup = {'records': spawned_thread, 'torn': fault == 'torn_prefix'}
        command = _command(
            backend=backend,
            records=spawning_thread,
            wire=_SPAWN_WIRE,
            thread=_SPAWN_SESSION,
            children=[setup],
        )
        _drive(backend, command, model=_SPAWN_MODEL)
        turn = str(uuid.uuid4())
        records = _on_turn(_second_turn(spawning_thread), turn)
        resume = True
        if fault == 'shrunk':
            child = {'records': [spawned_thread[0]], 'truncate': True}
        elif fault == 'emptied':
            child = {'records': [spawned_thread[0]], 'truncate': True, 'empty': True}
        elif fault == 'grown_passive':
            message = spawned_thread[_find(spawned_thread, 'response_item')]
            child = {'records': [message], 'name': _SPAWN_CHILD}
        else:
            child = _on_turn(_second_turn(spawned_thread), str(uuid.uuid4()), root=turn)
    elif fault == 'unexplained':
        child[0]['type'] = 'response_item'
    elif fault == 'torn_meta':
        child[0] = '{"type": "session_meta", "payload": '
    elif fault == 'blank_first_line':
        child.insert(0, ' ')
    elif fault == 'open_turn':
        child.append(
            copy.deepcopy(child[_find(child, 'event_msg', subtype='task_started')])
        )
    elif fault in ('turn_aborted', 'error'):
        child.append({'type': 'event_msg', 'payload': {'type': fault}})
    elif fault == 'no_events':
        child = child[:1]
    elif fault == 'no_rows':
        child.pop(_find(child, 'token_usage_record'))
    elif fault == 'thread_counter':
        usage['thread_token_usage']['input_tokens'] += 1
    elif fault == 'malformed_record':
        child.append('{"type": "token_usage_record", "payload": ')
    elif fault == 'no_rates':
        child[_find(child, 'turn_context')]['payload']['model'] = 'other-model'
    elif fault == 'fork_start_short':
        child = _forked(spawned_thread, start=_FORK_START - 1)
    elif fault == 'fork_start_long':
        own = _FORK_START + 1 + _find(spawned_thread[1:], 'turn_context')
        child = _forked(spawned_thread, start=own + 1)
    elif fault == 'negative_ordinal':
        child = _forked(spawned_thread, start=-1)
    elif fault == 'no_context':
        child.pop(_find(child, 'turn_context'))
    elif fault == 'two_models':
        context = copy.deepcopy(child[_find(child, 'turn_context')])
        context['payload']['model'] = 'other-model'
        child.insert(_find(child, 'turn_context') + 1, context)
    children = children or [child]
    # the spawning run's own turn is complete, and the faulted child leaves the
    # step unpriced
    step = _named_step(backend, 'UNPRICED')
    command = _command(
        backend=backend,
        records=records,
        wire=_SPAWN_WIRE,
        thread=_SPAWN_SESSION,
        children=children,
        resume=resume,
    )
    result, events = _drive(backend, command, step_id=step, model=_SPAWN_MODEL)
    assert result.cost is None
    assert backend.node.db.read('steps', where={'step_id': step})[0]['cost'] is None
    assert not [event for event in events if event.kind == 'error']
    warnings = [
        record.message for record in caplog.records if record.levelno == logging.WARNING
    ]
    assert len(warnings) == 1
    assert warnings[0].startswith('codex usage unpriced: ')
    assert diagnostic in warnings[0]
    assert f'-{_SPAWN_CHILD}.jsonl' in warnings[0]


@pytest.mark.parametrize(
    argnames='case',
    argvalues=[
        'other-model',
        'nested',
        'two-children',
        'forked',
        'preempted',
        'sibling-new',
        'sibling-grown',
        'sibling-empty',
        'sibling-child',
        'sibling-review',
    ],
)
def test_spawned_threads_price_at_their_own_model_beside_sibling_roots(
    backend: CodexAgent,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    case: str,
) -> None:
    """Every descendant sums at its own served model; a sibling root's rollout never joins."""
    table = {_SPAWN_MODEL: _RATES, 'o3': _PRICING['o3']}
    monkeypatch.setattr(pricing, '_load', lambda: table)
    parent_cost = _price(_SPAWN_USAGE[-1]['thread_token_usage'])
    child_cost = _price(_CHILD_USAGE)
    children = [spawned_thread]
    expected = parent_cost + child_cost
    # a child on another model prices at that model's rates
    if case == 'other-model':
        child = copy.deepcopy(spawned_thread)
        child[_find(child, 'turn_context')]['payload']['model'] = 'o3'
        children = [child]
        rates = _PRICING['o3']
        uncached = _CHILD_USAGE['input_tokens'] - _CHILD_USAGE['cached_input_tokens']
        expected = parent_cost + (
            uncached * rates['input_cost_per_token']
            + _CHILD_USAGE['cached_input_tokens'] * rates['cache_read_input_token_cost']
            + _CHILD_USAGE['output_tokens'] * rates['output_cost_per_token']
        )
    # a child of the child names the root as its session, and sums like one
    elif case == 'nested':
        grandchild = _as_thread(
            records=spawned_thread,
            thread=str(uuid.uuid4()),
            root=_SPAWN_SESSION,
            parent=_SPAWN_CHILD,
            depth=2,
        )
        children = [spawned_thread, grandchild]
        expected += child_cost
    elif case == 'two-children':
        sibling = _as_thread(spawned_thread, str(uuid.uuid4()), root=_SPAWN_SESSION)
        children = [spawned_thread, sibling]
        expected += child_cost
    # a forked child prices from the history start its metadata names; the
    # fork shape is synthesized from the captured spawn, as the rollouts
    # package holds no captured fork
    elif case == 'forked':
        children = [_forked(spawned_thread)]
    # codex pre-empts a child's turn normally: a first start pre-empted by a
    # second, on a turn of its own, which then completes is no fault
    elif case == 'preempted':
        child = copy.deepcopy(spawned_thread)
        started = copy.deepcopy(
            child[_find(child, 'event_msg', subtype='task_started')]
        )
        context = copy.deepcopy(child[_find(child, 'turn_context')])
        root = context['payload']['root_turn_id']
        child[1:] = _on_turn(child[1:], str(uuid.uuid4()), root=root)
        child[1:1] = [started, context]
        children = [child]
    # another root's rollout, opened or grown beside the run, is not its spend
    elif case == 'sibling-new':
        children = [spawned_thread, _as_thread(spawning_thread, str(uuid.uuid4()))]
    elif case == 'sibling-grown':
        root = str(uuid.uuid4())
        sibling = _as_thread(spawning_thread, root)
        wire = [{**_SPAWN_WIRE[0], 'thread_id': root}, *_SPAWN_WIRE[1:]]
        command = _command(backend, sibling, wire, thread=root)
        _drive(backend, command, model=_SPAWN_MODEL)
        children = [spawned_thread, _second_turn(sibling)]
    # a file codex opened beside the run but has not written is no record
    elif case == 'sibling-empty':
        opened = _as_thread(spawning_thread, str(uuid.uuid4()))[0]
        children = [spawned_thread, {'records': [opened], 'empty': True}]
    # a thread another root in the home spawned is that root's spend
    elif case == 'sibling-child':
        root = str(uuid.uuid4())
        sibling = _as_thread(spawning_thread, root)
        wire = [{**_SPAWN_WIRE[0], 'thread_id': root}, *_SPAWN_WIRE[1:]]
        command = _command(backend, sibling, wire, thread=root)
        _drive(backend, command, model=_SPAWN_MODEL)
        cousin = _as_thread(spawned_thread, str(uuid.uuid4()), root=root, parent=root)
        children = [spawned_thread, cousin]
    # a sibling root's sub-agent of another kind is that root's spend too
    elif case == 'sibling-review':
        root = str(uuid.uuid4())
        sibling = _as_thread(spawning_thread, root)
        wire = [{**_SPAWN_WIRE[0], 'thread_id': root}, *_SPAWN_WIRE[1:]]
        command = _command(backend, sibling, wire, thread=root)
        _drive(backend, command, model=_SPAWN_MODEL)
        review = _as_thread(spawned_thread, str(uuid.uuid4()), root=root)
        review[0]['payload']['source'] = {'subagent': 'review'}
        children = [spawned_thread, review]
    step = _named_step(backend, 'SPAWNING')
    command = _command(
        backend=backend,
        records=spawning_thread,
        wire=_SPAWN_WIRE,
        thread=_SPAWN_SESSION,
        children=children,
    )
    result, events = _drive(backend, command, step_id=step, model=_SPAWN_MODEL)
    assert result.cost == pytest.approx(expected)
    assert backend.node.db.read('steps', where={'step_id': step})[0]['cost'] == (
        pytest.approx(expected)
    )
    # the step row and the served-model record name the thread's model alone
    assert result.model == _SPAWN_MODEL
    assert result.models == (_SPAWN_MODEL,)
    assert not [event for event in events if event.kind == 'error']
    assert 'unpriced' not in caplog.text


@pytest.mark.parametrize(
    argnames='case',
    argvalues=['spawned', 'predating'],
)
def test_a_driven_fork_is_read_from_its_captured_length(
    backend: CodexAgent,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    case: str,
) -> None:
    """A turn driving a forked child sums the rows it appends past the captured length.

    The copied history and its ordinal lie in the fork's prefix; the driven
    segment is read from the captured length, never from the ordinal -- for
    a fork the thread's first turn opened, and for one the home held before
    that turn, stamped with an ordinal past every line it will hold.
    """
    monkeypatch.setattr(pricing, '_load', lambda: {_SPAWN_MODEL: _RATES})
    parent_cost = _price(_SPAWN_USAGE[-1]['thread_token_usage'])
    child_cost = _price(_CHILD_USAGE)
    children = [_forked(spawned_thread)]
    expected = parent_cost + child_cost
    # the fork predates the first turn's capture, and that turn leaves it alone
    if case == 'predating':
        fork = _forked(spawned_thread, start=_FORK_START + 2 * len(spawned_thread))
        path = (
            backend.config_dir
            / 'sessions/2026/09/15'
            / f'rollout-2026-09-15T17-51-29-{_SPAWN_CHILD}.jsonl'
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(''.join(json.dumps(record) + '\n' for record in fork))
        children = []
        expected = parent_cost
    # the first turn opens the fork, read from its history start, or runs beside it
    first = _named_step(backend, 'SPAWNING')
    command = _command(
        backend=backend,
        records=spawning_thread,
        wire=_SPAWN_WIRE,
        thread=_SPAWN_SESSION,
        children=children,
    )
    result, _ = _drive(backend, command, step_id=first, model=_SPAWN_MODEL)
    assert result.cost == pytest.approx(expected)
    # the next turn drives the fork: the rows it appends ride the driving turn
    second = _named_step(backend, 'DRIVING')
    turn = str(uuid.uuid4())
    driving = _on_turn(_second_turn(spawning_thread), turn)
    grown = _on_turn(_second_turn(spawned_thread), str(uuid.uuid4()), root=turn)
    command = _command(
        backend=backend,
        records=driving,
        wire=_SPAWN_WIRE,
        thread=_SPAWN_SESSION,
        children=[grown],
        resume=True,
    )
    result, _ = _drive(backend, command, step_id=second, model=_SPAWN_MODEL)
    assert result.cost == pytest.approx(parent_cost + child_cost)
    assert 'unpriced' not in caplog.text


def test_an_unopenable_child_rollout_leaves_the_step_unpriced(
    backend: CodexAgent,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A mapped child rollout the window cannot open records NULL and names the log.

    The window maps the spawned rollouts before it opens each one; a child
    whose path becomes unreadable between the two refuses like any other.
    """
    monkeypatch.setattr(pricing, '_load', lambda: {_SPAWN_MODEL: _RATES})
    real = codex._spawned_rollouts

    def unopenable(
        home: pathlib.Path,
        session: str,
        *,
        known: dict[pathlib.Path, int],
        own: pathlib.Path,
    ) -> dict[pathlib.Path, tuple[str, int, int]]:
        """Map the spawned rollouts, then turn each child's file into a directory."""
        spawned = real(home, session, known=known, own=own)
        for child in spawned:
            child.unlink()
            child.mkdir()
        return spawned

    # the shim pins the window between mapping the spawned rollouts and
    # opening each one: the child's file becomes a directory there
    monkeypatch.setattr(codex, '_spawned_rollouts', unopenable)
    step = _named_step(backend, 'UNPRICED')
    command = _command(
        backend=backend,
        records=spawning_thread,
        wire=_SPAWN_WIRE,
        thread=_SPAWN_SESSION,
        children=[spawned_thread],
    )
    result, events = _drive(backend, command, step_id=step, model=_SPAWN_MODEL)
    assert result.cost is None
    assert backend.node.db.read('steps', where={'step_id': step})[0]['cost'] is None
    assert not [event for event in events if event.kind == 'error']
    warnings = [
        record.message for record in caplog.records if record.levelno == logging.WARNING
    ]
    assert len(warnings) == 1
    assert warnings[0].startswith('codex usage unpriced: Child rollout ')
    assert f'-{_SPAWN_CHILD}.jsonl' in warnings[0]


def test_nonzero_exit_closes_unpriced_and_silent(
    backend: CodexAgent,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A process that exits non-zero closes unsettled, unpriced, and silent."""
    fresh, _ = _split(resumed_thread)
    step = _named_step(backend, 'FAILED')
    command = _command(backend, fresh, _FRESH_WIRE, exit_code=3)
    result, events = _drive(backend, command, step_id=step)
    assert result.session == _SESSION
    assert result.cost is None
    assert result.final is False
    assert backend.node.db.read('steps', where={'step_id': step})[0]['cost'] is None
    # the loop attributes the exit; the stream just closes on wall time
    assert [event.kind for event in events] == ['session', 'text', 'result']
    assert 'unpriced' not in caplog.text


@pytest.mark.parametrize(
    argnames='case',
    argvalues=[
        'capacity',
        'sub-agents',
        'resumed',
        'in-flight',
        'child-in-flight',
        'refused-at-once',
        'killed-at-once',
        'clean',
    ],
)
def test_failed_launch_books_its_rollout_counter_growth(
    backend: CodexAgent,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    case: str,
) -> None:
    """A launch codex ends non-zero books what its rollouts' counters grew by.

    Its stream closes unpriced, but each rollout's cumulative counter grew
    by the attempt's spend: the settle books the thread's growth past the
    spawn, and each sub-agent's, at their served models' rates. A request
    refused at capacity is not billed, so the attempt reads whole; one in
    flight when codex died is in no counter, so the attempt books what was
    recorded and reads cut off, or books nothing when nothing was. A clean
    exit is priced by its stream, and the settle adds nothing past it.
    """
    monkeypatch.setattr(pricing, '_load', lambda: {_SPAWN_MODEL: _RATES})
    parent_cost = _price(_SPAWN_USAGE[1]['thread_token_usage'])
    # the run through its second response and the tool result codex sends on
    # its third request, and the turn opened before its first response
    paid = _through_result(spawning_thread, 2)
    opened = copy.deepcopy(
        spawning_thread[: _find(spawning_thread, 'turn_context') + 1]
    )
    # by default codex refuses the third request at capacity and exits 1
    records: list[dict] = [*paid, _CAPACITY_RECORD]
    wire: list[Any] = [*_SPAWN_WIRE[:2], _CAPACITY_FRAME]
    children: list[Any] = []
    exit_code, resume = 1, False
    expected: Optional[float] = parent_cost
    cut_off = False
    if case == 'sub-agents':
        children = [spawned_thread]
        expected = parent_cost + _price(_CHILD_USAGE)
    # the retry resumes the thread past its completed turn and books only the
    # counter's growth since its own spawn
    elif case == 'resumed':
        command = _command(backend, spawning_thread, _SPAWN_WIRE, thread=_SPAWN_SESSION)
        _drive(backend, command, model=_SPAWN_MODEL)
        records = [*_through_result(_second_turn(spawning_thread), 2), _CAPACITY_RECORD]
        resume = True
    # codex dies with the third request in flight, or with its sub-agent's
    # first request in flight
    elif case == 'in-flight':
        records, wire, cut_off = paid, _SPAWN_WIRE[:2], True
    elif case == 'child-in-flight':
        children = [spawned_thread[: _find(spawned_thread, 'token_usage_record')]]
        cut_off = True
    # codex refuses the turn's first request, or dies sending it
    elif case == 'refused-at-once':
        records, expected = [*opened, _CAPACITY_RECORD], 0.0
    elif case == 'killed-at-once':
        records, wire, expected, cut_off = opened, _SPAWN_WIRE[:2], None, True
    elif case == 'clean':
        records, wire, exit_code = spawning_thread, _SPAWN_WIRE, 0
        expected = _price(_SPAWN_USAGE[-1]['thread_token_usage'])
    refused = _CAPACITY_FRAME in wire
    step = _named_step(backend, 'ATTEMPT')
    command = _command(
        backend=backend,
        records=records,
        wire=wire,
        thread=_SPAWN_SESSION,
        children=children,
        resume=resume,
        exit_code=exit_code,
    )
    started = fractal.util.time.utc_now()
    if refused:
        with pytest.raises(AgentStreamError, match='at capacity'):
            _drive(backend, command, step_id=step, model=_SPAWN_MODEL)
    else:
        _drive(backend, command, step_id=step, model=_SPAWN_MODEL)
    ended = fractal.util.time.utc_now()
    # a clean exit's result figure arrived as the stream closed
    after = ended if case == 'clean' else None
    settled = backend.settle_cost(step, started=started, ended=ended, after=after)
    cost = backend.node.db.read('steps', where={'step_id': step})[0]['cost']
    if expected is None:
        assert cost is None
    else:
        assert cost == pytest.approx(expected)
    assert settled is cut_off
    assert 'unpriced' not in caplog.text


@pytest.mark.parametrize(
    argnames=('fault', 'diagnostic'),
    argvalues=[
        # the attempt's own rollout is not there
        ('missing', 'No rollout names the thread'),
        # a grown rollout the window cannot place, or a child's row riding
        # another turn
        ('unexplained', 'cannot explain'),
        ('foreign_turn', 'rides another turn'),
        # a token count past the usage records: codex older than 0.153 keeps
        # no per-response records
        ('no_records', 'runs past the usage records'),
        # the served model has no rates
        ('no_rates', 'has no pricing entry'),
    ],
    ids=['missing', 'unexplained', 'foreign-turn', 'no-records', 'no-rates'],
)
def test_unbound_failed_rollout_leaves_the_attempt_unpriced(
    backend: CodexAgent,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fault: str,
    diagnostic: str,
) -> None:
    """An attempt whose rollouts cannot be bound or priced records NULL and logs why.

    The settle is lenient about the turn alone: the rollout must still be
    the attempt's own, every new or grown rollout one the window can place,
    each counter whole, and each served model priced.
    """
    monkeypatch.setattr(pricing, '_load', lambda: {_SPAWN_MODEL: _RATES})
    records = [*_through_result(spawning_thread, 2), _CAPACITY_RECORD]
    child = copy.deepcopy(spawned_thread)
    options: dict[str, Any] = {}
    # each fault damages the evidence in one place
    if fault == 'missing':
        options['missing'] = True
    elif fault == 'unexplained':
        child[0]['type'] = 'response_item'
    elif fault == 'foreign_turn':
        usage = child[_find(child, 'token_usage_record')]['payload']
        usage['root_turn_id'] = 'elsewhere'
    elif fault == 'no_records':
        records = [
            record for record in records if record['type'] != 'token_usage_record'
        ]
    elif fault == 'no_rates':
        monkeypatch.setattr(pricing, '_load', lambda: {})
    step = _named_step(backend, 'ATTEMPT')
    command = _command(
        backend=backend,
        records=records,
        wire=[*_SPAWN_WIRE[:2], _CAPACITY_FRAME],
        thread=_SPAWN_SESSION,
        children=[child],
        exit_code=1,
        **options,
    )
    with pytest.raises(AgentStreamError, match='at capacity'):
        _drive(backend, command, step_id=step, model=_SPAWN_MODEL)
    now = fractal.util.time.utc_now()
    assert not backend.settle_cost(step, started=now, ended=now)
    assert backend.node.db.read('steps', where={'step_id': step})[0]['cost'] is None
    # the failed stream's own events log at warning beside the reason
    warnings = [
        record.message
        for record in caplog.records
        if record.levelno == logging.WARNING
        and record.message.startswith('codex usage unpriced: ')
    ]
    assert len(warnings) == 1
    assert diagnostic in warnings[0]


def test_stream_recovers_error_frames_inside_a_completed_turn(
    backend: CodexAgent,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Retried errors behind a completed turn and exit 0 leave the step priced."""
    fresh, _ = _split(resumed_thread)
    wire = [
        _OPEN,
        _TURN,
        _RECONNECT,
        {'type': 'error', 'message': 'quota exhausted'},
        _TEXT,
        _DONE,
    ]
    step = _named_step(backend, 'RECOVERED')
    command = _command(backend, fresh, wire)
    result, events = _drive(backend, command, step_id=step)
    assert result.cost == pytest.approx(_FRESH_COST)
    row = backend.node.db.read('steps', where={'step_id': step})[0]
    assert row['cost'] == pytest.approx(_FRESH_COST)
    # each error frame rendered as it arrived; the terminal frame closes priced
    assert [event.kind for event in events] == [
        'session',
        'error',
        'error',
        'text',
        'result',
    ]
    assert [event.message for event in events if event.kind == 'error'] == [
        'Reconnecting... 1/5',
        'quota exhausted',
    ]
    assert 'unpriced' not in caplog.text


def test_recovered_error_frames_without_rollout_evidence_stay_unpriced(
    backend: CodexAgent,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Recovery settles the outcome only; the cost still needs the rollout."""
    fresh, _ = _split(resumed_thread)
    wire = [_OPEN, _TURN, _RECONNECT, _TEXT, _DONE]
    step = _named_step(backend, 'RECOVERED_UNPRICED')
    command = _command(backend, fresh, wire, missing=True)
    result, events = _drive(backend, command, step_id=step)
    assert result.cost is None
    assert backend.node.db.read('steps', where={'step_id': step})[0]['cost'] is None
    assert [event.kind for event in events] == ['session', 'error', 'text', 'result']
    assert 'codex usage unpriced: No rollout names the thread' in caplog.text


@pytest.mark.parametrize(
    argnames=('wire', 'exit_code', 'detail'),
    argvalues=[
        # a failed turn, even behind a completion and a clean exit
        ([_OPEN, _TURN, _TURN_FAILED, _TEXT, _DONE], 0, 'boom'),
        # a retried error mixed with a failed turn keeps every recorded error
        (
            [_OPEN, _TURN, _RECONNECT, _TURN_FAILED, _TEXT, _DONE],
            0,
            'Reconnecting... 1/5; boom',
        ),
        # an error before the turn opens or after it completes
        ([_OPEN, _RECONNECT, _TURN, _TEXT, _DONE], 0, 'Reconnecting... 1/5'),
        ([_OPEN, _TURN, _TEXT, _DONE, _RECONNECT], 0, 'Reconnecting... 1/5'),
        # a turn that never completes
        ([_OPEN, _TURN, _RECONNECT, _TEXT], 0, 'Reconnecting... 1/5'),
        # a retried error on a process that exits non-zero
        ([_OPEN, _TURN, _RECONNECT, _TEXT, _DONE], 3, 'Reconnecting... 1/5'),
    ],
    ids=[
        'turn-failed',
        'mixed-fatal',
        'before-turn',
        'after-turn',
        'incomplete-turn',
        'nonzero-exit',
    ],
)
def test_unrecovered_error_frames_fail_the_step(
    backend: CodexAgent,
    wire: list[dict[str, Any]],
    exit_code: int,
    detail: str,
) -> None:
    """Recovery needs the error inside the turn, the turn completed, and exit 0."""
    fresh, _ = _split(resumed_thread)
    step = _named_step(backend, 'FATAL')
    command = _command(backend, fresh, wire, exit_code=exit_code)
    with pytest.raises(AgentStreamError, match=re.escape(detail)):
        _drive(backend, command, step_id=step)
    assert backend.node.db.read('steps', where={'step_id': step})[0]['cost'] is None


def test_bare_stream_keeps_error_frames_fatal(backend: CodexAgent) -> None:
    """Without a process there is no exit status to observe, so nothing recovers."""
    wire = [_OPEN, _TURN, _RECONNECT, _TEXT, _DONE]
    with pytest.raises(AgentStreamError, match='Reconnecting'):
        backend.stream(_lines(wire))


def test_host_spawn_override_delegating_to_super_is_priced(
    backend: CodexAgent,
) -> None:
    """A host that redirects execution through super keeps the rollout pricing."""

    class _WrappingCodexAgent(CodexAgent):
        """A host backend launching codex behind a wrapper binary."""

        def _spawn(
            self: _WrappingCodexAgent,
            invocation: Invocation,
            **kwargs: Any,
        ) -> subprocess.Popen:
            """Prefix the argv with a wrapper, then delegate."""
            wrapped = dataclasses.replace(invocation, argv=('env', *invocation.argv))
            return super()._spawn(wrapped, **kwargs)

    fresh, _ = _split(resumed_thread)
    custom = _WrappingCodexAgent(backend.node, 'codex')
    result, events = _drive(custom, _command(custom, fresh, _FRESH_WIRE))
    assert result.cost == pytest.approx(_FRESH_COST)
    assert result.model == _MODEL
    assert not [event for event in events if event.kind == 'error']


def test_invocation_modes_build_the_pinned_argv_codex(node_with_db: Node) -> None:
    """Fresh/resume/model land their exact argv, under the node CODEX_HOME."""
    node = node_with_db
    backend = CodexAgent(node, 'codex')
    worktree = str(node.worktree)
    # fresh threads anchor the worktree with -C; codex mints the id itself
    fresh = backend.invocation('hi')
    assert fresh.argv == ('codex', 'exec', '-C', worktree, '--json', '-')
    assert fresh.stdin == 'hi'
    assert fresh.session is None
    # exec resume takes no -C -- the shell cwd carries the worktree
    resume = backend.invocation('hi', session='thr-7')
    assert resume.argv == ('codex', 'exec', 'resume', 'thr-7', '--json', '-')
    assert resume.session == 'thr-7'
    # the model rides -m, and the stdin prompt '-' stays the final positional
    priced = backend.invocation('hi', model='gpt-5-codex')
    assert priced.argv == (
        'codex',
        'exec',
        '-C',
        worktree,
        '--json',
        '-m',
        'gpt-5-codex',
        '-',
    )
    # a dash-leading message rides stdin, never parsed as a flag
    dashed = backend.invocation('-1 on that idea')
    assert dashed.argv[-1] == '-'
    assert dashed.stdin == '-1 on that idea'
    # codex runs in the worktree over the FULL environment plus CODEX_HOME
    assert fresh.cwd == node.worktree
    assert fresh.env['CODEX_HOME'] == str(node.node_dir / '.codex')
    assert fresh.env['PATH'] == os.environ['PATH']


def test_invocation_overlay_beats_a_colliding_ambient_var(
    node_with_db: Node,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A caller overlay wins over a colliding process-environment value.

    The reserved env carries only ``CODEX_HOME``, so ``invocation`` layers the
    overlay over ``os.environ`` without the ambient snapshot re-clobbering it:
    the loop's per-node ``PLANS_DIR`` must reach the agent, not the operator's
    shell-exported one.
    """
    backend = CodexAgent(node_with_db, 'codex')
    monkeypatch.setenv('PLANS_DIR', '/ambient/plans')
    overlaid = backend.invocation('hi', env={'PLANS_DIR': '/node/plans'})
    assert overlaid.env['PLANS_DIR'] == '/node/plans'
    assert overlaid.env['CODEX_HOME'] == str(node_with_db.node_dir / '.codex')


def test_routed_invocation_splices_the_provider_table(node_with_db: Node) -> None:
    """The openrouter route rides four -c overrides between --json and -m."""
    node = node_with_db
    backend = CodexAgent(node, 'codex', 'openrouter')
    table = (
        '-c',
        'model_provider="openrouter"',
        '-c',
        'model_providers.openrouter.name="OpenRouter"',
        '-c',
        'model_providers.openrouter.base_url="https://openrouter.ai/api/v1"',
        '-c',
        'model_providers.openrouter.env_key="OPENROUTER_API_KEY"',
    )
    # fresh threads splice the table right after --json, before the model
    fresh = backend.invocation('hi', model='openai/gpt-5.3-codex')
    marker = fresh.argv.index('--json')
    assert fresh.argv[marker + 1 : marker + 9] == table
    assert fresh.argv[marker + 9 : marker + 11] == ('-m', 'openai/gpt-5.3-codex')
    # resume keeps the route (the same -c set rides every launch)
    resume = backend.invocation('hi', session='thr-7')
    assert resume.argv[:4] == ('codex', 'exec', 'resume', 'thr-7')
    marker = resume.argv.index('--json')
    assert resume.argv[marker + 1 : marker + 9] == table
    # the native argv carries no provider table
    native = CodexAgent(node, 'codex').invocation('hi')
    assert '-c' not in native.argv


def test_routed_preflight_demands_the_key_and_names_openrouter_causes(
    node_with_db: Node,
    router: _Router,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The routed preflight fails fast keyless and swaps the cause list."""
    node = node_with_db
    # `sh` stands in for the codex binary so the PATH check passes
    backend = CodexAgent(node, 'sh', 'openrouter')
    # without the key the probe never spawns
    monkeypatch.delenv('OPENROUTER_API_KEY', raising=False)
    with pytest.raises(RuntimeError, match='OPENROUTER_API_KEY is not set'):
        backend.preflight('openai/gpt-5.3-codex')
    # with the key, a rejecting probe relays openrouter causes, not codex login
    monkeypatch.setenv('OPENROUTER_API_KEY', 'sk-or-sentinel')
    router(backend, _script(lines=['401 unauthorized'], exit_code=1))
    with pytest.raises(RuntimeError, match='OpenRouter dashboard'):
        backend.preflight('openai/gpt-5.3-codex')


def test_rates_falls_back_through_the_openrouter_chain_codex(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The alias chain: exact, openrouter/ prefix, then the bare model name."""
    monkeypatch.setattr(
        pricing,
        '_load',
        lambda: {
            'o3': _PRICING['o3'],
            'openrouter/openai/gpt-5.2-codex': {'input_cost_per_token': 2e-6},
            'gpt-5.3-codex': {'input_cost_per_token': 3e-6},
        },
    )
    # an exact hit never consults the fallbacks
    assert codex._rates('o3') == _PRICING['o3']
    # an openrouter slug resolves via the LiteLLM openrouter/ prefix
    assert codex._rates('openai/gpt-5.2-codex') == {'input_cost_per_token': 2e-6}
    # a prefix miss falls back to the author-stripped bare name
    assert codex._rates('openai/gpt-5.3-codex') == {'input_cost_per_token': 3e-6}
    # every miss returns None (unpriced), never a guessed entry
    assert codex._rates('mystery/model') is None


@pytest.mark.parametrize(
    argnames=('detail', 'unavailable'),
    argvalues=[
        # captured from a live outage: codex exited mid-reconnect, turn unfinished
        pytest.param(
            'codex reported an error: Reconnecting... 2/5 (unexpected status 503'
            ' Service Unavailable: An error occurred while processing your request.'
            ' You can retry your request, or contact us through our help center',
            True,
            id='captured-503-mid-reconnect',
        ),
        pytest.param(
            'Reconnecting... 5/5 (stream disconnected before completion: error'
            ' sending request for url (https://chatgpt.com/backend-api/codex/responses))',
            True,
            id='reconnect-give-up',
        ),
        pytest.param(
            'stream disconnected before completion: Transport error: error decoding'
            ' response body',
            True,
            id='stream-disconnected',
        ),
        pytest.param(
            'exceeded retry limit, last status: 503 Service Unavailable',
            True,
            id='service-unavailable',
        ),
        pytest.param(
            'unexpected status 500 Internal Server Error: {"error":{"message":"An'
            ' error occurred while processing your request."}}',
            True,
            id='server-error',
        ),
        pytest.param(
            'exceeded retry limit, last status: 429 Too Many Requests',
            True,
            id='rate-limit',
        ),
        pytest.param(
            "We're currently experiencing high demand, which may cause temporary"
            ' errors.',
            True,
            id='high-demand',
        ),
        # the capacity refusal alone, with no status code beside it
        pytest.param(
            'Selected model is at capacity. Please try a different model.',
            True,
            id='model-at-capacity',
        ),
        # a reconnect codex still had attempts left for, beside a fatal error
        pytest.param(
            'Reconnecting... 2/5 (stream disconnected before completion: idle'
            ' timeout waiting for SSE); boom',
            False,
            id='mid-reconnect',
        ),
        # the same outage's stderr noise, which alone names no outage
        pytest.param(
            'ERROR codex_core::session: failed to record rollout items: thread'
            ' 019a2c4e not found\n'
            'ERROR codex_core::tools::router: error=write_stdin failed: Unknown'
            ' process id 1042',
            False,
            id='captured-codex-core-errors',
        ),
        pytest.param('model not supported', False, id='model'),
        pytest.param(
            'unexpected status 400 Bad Request: {"detail":"The model is not'
            ' supported when using Codex with a ChatGPT account."}',
            False,
            id='bad-request',
        ),
        pytest.param(
            "You've hit your usage limit. Try again in 3 days.",
            False,
            id='usage-limit',
        ),
        pytest.param('exec command failed: exit status 1', False, id='tool-error'),
    ],
)
def test_unavailable_names_the_provider_outage_shapes_codex(
    node_with_db: Node,
    detail: str,
    unavailable: bool,
) -> None:
    """Only the reconnect give-up and an overloaded or erroring API read as an outage."""
    backend = CodexAgent(node_with_db, 'codex')
    assert backend.unavailable(detail) is unavailable


def test_invocation_refuses_fork(node_with_db: Node) -> None:
    """Fork raises the single upstream-cited refusal."""
    backend = CodexAgent(node_with_db, 'codex')
    with pytest.raises(NotImplementedError, match='codex cannot fork a session'):
        backend.invocation('hi', session='thr-7', fork=True)


def test_config_model_reads_the_toml_top_level(node_with_db: Node) -> None:
    """Only a real top-level model key names the default."""
    node = node_with_db
    backend = CodexAgent(node, 'codex')
    config = node.node_dir / '.codex' / 'config.toml'
    # no config file names no model
    assert backend.config_model() is None
    config.parent.mkdir()
    # a model key nested in a table is not the top-level default (the TOML
    # parse reads structure, so a line-anchored lookalike cannot leak out)
    config.write_text('[profiles.fast]\nmodel = "nested"\n', encoding='utf-8')
    assert backend.config_model() is None
    # a malformed config names no model
    config.write_text('model = not toml\n', encoding='utf-8')
    assert backend.config_model() is None
    # the top-level key wins
    config.write_text(
        'model = "gpt-5-codex"\n[profiles.fast]\nmodel = "nested"\n',
        encoding='utf-8',
    )
    assert backend.config_model() == 'gpt-5-codex'


def test_seed_config_disables_fast_mode_codex(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The packaged codex seed keeps fast mode off (aligned across agents)."""
    monkeypatch.setenv('CODEX_HOME', str(tmp_path / 'global-home'))
    node_dir = tmp_path / 'node'
    (node_dir / 'skills').mkdir(parents=True)
    CodexAgent.seed(node_dir)
    config = tomllib.loads(
        (node_dir / '.codex' / 'config.toml').read_text(encoding='utf-8')
    )
    assert config['features']['fast_mode'] is False


def test_seed_config_enables_sub_agents_codex(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The packaged codex seed keeps both sub-agent features on."""
    monkeypatch.setenv('CODEX_HOME', str(tmp_path / 'global-home'))
    node_dir = tmp_path / 'node'
    (node_dir / 'skills').mkdir(parents=True)
    CodexAgent.seed(node_dir)
    config = tomllib.loads(
        (node_dir / '.codex' / 'config.toml').read_text(encoding='utf-8')
    )
    assert config['features']['multi_agent'] is True
    assert config['features']['multi_agent_v2'] is True


def test_seed_links_auth_write_through_codex(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Auth stays global: the node links through to the canonical file.

    A parent node's ``CODEX_HOME`` carries an ``auth.json`` that is itself
    a symlink; the seed canonicalizes through the chain so the node's link
    never dangles when the intermediate node is reset or deleted, and a
    token refresh through the link updates the global file (the secret is
    never copied into the node).
    """
    # the real global home holds the credential; a parent node links to it
    real_home = tmp_path / 'real-home'
    real_home.mkdir()
    (real_home / 'auth.json').write_text('{"secret": 1}\n', encoding='utf-8')
    parent_home = tmp_path / 'parent-home'
    parent_home.mkdir()
    (parent_home / 'auth.json').symlink_to(real_home / 'auth.json')
    monkeypatch.setenv('CODEX_HOME', str(parent_home))
    node_dir = tmp_path / 'node'
    (node_dir / 'skills').mkdir(parents=True)
    CodexAgent.seed(node_dir)
    link = node_dir / '.codex' / 'auth.json'
    assert link.is_symlink()
    # the chain is canonicalized: the link targets the real file directly
    assert link.readlink() == (real_home / 'auth.json').resolve()
    # a token refresh writes through the link into the global file
    link.write_text('{"refreshed": true}\n', encoding='utf-8')
    assert (real_home / 'auth.json').read_text(encoding='utf-8') == (
        '{"refreshed": true}\n'
    )
    # a repeat seed never re-links or clobbers
    CodexAgent.seed(node_dir)
    assert link.readlink() == (real_home / 'auth.json').resolve()
    # a pre-auth seed (no credential written yet) still canonicalizes through
    # the chain, so the link never dangles once the user logs in and the
    # intermediate node is reset or deleted
    (real_home / 'auth.json').unlink()
    fresh_dir = tmp_path / 'fresh-node'
    (fresh_dir / 'skills').mkdir(parents=True)
    CodexAgent.seed(fresh_dir)
    target = (real_home / 'auth.json').resolve()
    assert (fresh_dir / '.codex' / 'auth.json').readlink() == target


def test_seed_carries_the_parent_instructions_file_codex(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A relative instructions file travels with the inherited config.

    Codex resolves a relative ``model_instructions_file`` against
    ``CODEX_HOME`` and fails the run when the file is missing, so the
    child's seed copies the file the parent's config names -- nested
    directories included -- and a repeat seed never clobbers the
    child's copy.
    """
    monkeypatch.setenv('CODEX_HOME', str(tmp_path / 'global-home'))
    parent_dir = tmp_path / 'parent'
    (parent_dir / '.codex' / 'prompts').mkdir(parents=True)
    (parent_dir / '.codex' / 'config.toml').write_text(
        'model_instructions_file = "prompts/math.md"\n',
        encoding='utf-8',
    )
    (parent_dir / '.codex' / 'prompts' / 'math.md').write_text(
        'Solve carefully.\n',
        encoding='utf-8',
    )
    node_dir = tmp_path / 'node'
    (node_dir / 'skills').mkdir(parents=True)
    CodexAgent.seed(node_dir, parent_dir=parent_dir)
    copied = node_dir / '.codex' / 'prompts' / 'math.md'
    assert copied.read_text(encoding='utf-8') == 'Solve carefully.\n'
    # an existing file is never overwritten
    (parent_dir / '.codex' / 'prompts' / 'math.md').write_text(
        'Updated upstream.\n',
        encoding='utf-8',
    )
    CodexAgent.seed(node_dir, parent_dir=parent_dir)
    assert copied.read_text(encoding='utf-8') == 'Solve carefully.\n'


@pytest.mark.parametrize('case', ['absolute-path', 'missing-source', 'no-key'])
def test_seed_skips_uncarriable_instructions_codex(
    case: str,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only a relative, present instructions file travels to the child.

    An absolute path resolves the same from every node, so nothing is
    copied; a relative path whose source is missing at the parent seeds
    nothing (the parent's own codex fails the same way); a config naming
    no instructions file seeds nothing new.
    """
    monkeypatch.setenv('CODEX_HOME', str(tmp_path / 'global-home'))
    parent_dir = tmp_path / 'parent'
    (parent_dir / '.codex').mkdir(parents=True)
    # build the parent config for the case
    if case == 'absolute-path':
        shared = tmp_path / 'shared-instructions.md'
        shared.write_text('Shared instructions.\n', encoding='utf-8')
        config = f'model_instructions_file = "{shared}"\n'
    elif case == 'missing-source':
        config = 'model_instructions_file = "math_prompt.md"\n'
    else:
        config = 'model = "gpt-5-codex"\n'
    (parent_dir / '.codex' / 'config.toml').write_text(config, encoding='utf-8')
    node_dir = tmp_path / 'node'
    (node_dir / 'skills').mkdir(parents=True)
    CodexAgent.seed(node_dir, parent_dir=parent_dir)
    # the child's codex dir carries only the config, skills link, and auth
    seeded = {path.name for path in (node_dir / '.codex').iterdir()}
    assert seeded == {'config.toml', 'skills', 'auth.json'}


def test_transcript_globs_the_dated_rollouts(node_with_db: Node) -> None:
    """Rollouts date-nest under the node codex home; the newest match wins."""
    node = node_with_db
    backend = CodexAgent(node, 'codex')
    session = str(uuid.uuid4())
    sessions_dir = node.node_dir / '.codex' / 'sessions'
    old = (
        sessions_dir
        / '2026'
        / '07'
        / '10'
        / f'rollout-2026-07-10T09-00-00-{session}.jsonl'
    )
    old.parent.mkdir(parents=True)
    old.write_text('{"kind": "old"}\n', encoding='utf-8')
    new = (
        sessions_dir
        / '2026'
        / '07'
        / '11'
        / f'rollout-2026-07-11T10-00-00-{session}.jsonl'
    )
    new.parent.mkdir(parents=True)
    new.write_text('{"kind": "rollout"}\n', encoding='utf-8')
    found = backend.transcript(session)
    assert found == {
        'agent': 'codex',
        'session': session,
        'path': str(new),
        'exists': True,
        'content': '{"kind": "rollout"}\n',
    }
    # an absent thread resolves to no expected path (rollouts are discovered)
    absent = backend.transcript(str(uuid.uuid4()))
    assert absent['path'] is None
    assert absent['exists'] is False


def test_preflight_probes_model_acceptance(
    node_with_db: Node,
    router: _Router,
) -> None:
    """The bounded probe relays codex's own cause, and skips without a model."""
    # `sh` stands in for the codex binary so the PATH check passes
    backend = CodexAgent(node_with_db, 'sh')
    probes = router(backend, _script())
    # no explicit model: nothing can be rejected, so nothing spawns
    backend.preflight()
    assert probes == []
    # an accepted model probes once, through the standard invocation shape,
    # and the probe is reaped
    backend.preflight('gpt-5-codex')
    ((invocation, probe),) = probes
    assert 'exec' in invocation.argv
    assert invocation.argv[invocation.argv.index('-m') + 1] == 'gpt-5-codex'
    assert invocation.argv[-1] == '-'
    assert invocation.stdin == 'reply with: ok'
    assert probe.returncode == 0, invocation.argv
    # a rejection relays codex's own message, leading with the short reason
    # the loop persists, then the neutral cause list
    script = _script(
        lines=['{"type": "error", "message": "model not supported"}'],
        exit_code=1,
    )
    router(backend, script)
    with pytest.raises(RuntimeError) as rejected:
        backend.preflight('o3')
    detail = str(rejected.value)
    reason, *_ = detail.split('\n')
    assert reason == "codex preflight failed for model 'o3'"
    assert 'model not supported' in detail
    assert 'expired/invalid auth' in detail


def test_preflight_names_what_a_passed_probe_spent(
    node_with_db: Node,
    router: _Router,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A passed probe reports its usage priced at the model's rates.

    The probe is a paid turn that lands on no step row, so its summary
    is the one place the spend is named: the turn's usage as the stream
    reports it, the figure the rates put on it, and that the ledger
    leaves it out. A model the rates cannot price reads unpriced and a
    stream that does not describe one complete turn reads unreported,
    never a guessed figure; with no model nothing is probed or named.
    """
    backend = CodexAgent(node_with_db, 'sh')
    monkeypatch.setattr(pricing, '_load', lambda: {_MODEL: _RATES})
    probe = _script(lines=[json.dumps(frame) for frame in _FRESH_WIRE])
    # the priced summary: the fresh thread's turn total, at the rates
    router(backend, probe)
    tokens = _FRESH_USAGE['input_tokens'] + _FRESH_USAGE['output_tokens']
    cost = (
        _FRESH_USAGE['input_tokens'] * _INPUT_RATE
        + _FRESH_USAGE['output_tokens'] * _OUTPUT_RATE
    )
    assert backend.preflight(_MODEL) == (
        f'codex probe passed for model {_MODEL!r}:'
        f' {tokens} tokens, ${cost:.4f}, outside the ledger'
    )
    # a model outside the price table is named unpriced
    router(backend, probe)
    assert backend.preflight('gpt-5-codex') == (
        f"codex probe passed for model 'gpt-5-codex': {tokens} tokens,"
        ' unpriced, outside the ledger'
    )
    # a stream without one complete turn reports no usage
    router(backend, _script())
    assert backend.preflight(_MODEL) == (
        f'codex probe passed for model {_MODEL!r} (usage unreported)'
    )
    # no model: nothing probed, nothing to name
    assert backend.preflight() is None


def test_preflight_timeout_reaps_a_term_ignoring_probe(
    node_with_db: Node,
    router: _Router,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A probe that ignores TERM draws the KILL after the grace, group and all."""
    backend = CodexAgent(node_with_db, 'sh')
    # the -SIGKILL assertion below needs `trap '' TERM` installed before
    # TERM lands -- milliseconds after spawn when idle, so 1s is a wide
    # margin for scheduler lag under the parallel suite
    monkeypatch.setattr(codex, '_PREFLIGHT_TIMEOUT', 1)
    # the grace only has to run out: TERM is ignored, so the group never
    # goes away and the KILL follows regardless of its length
    monkeypatch.setattr(codex, '_PREFLIGHT_GRACE', 0.2)
    probes = router(backend, _script(hang=True, ignore_term=True))
    # a hung probe times out distinctly from a rejection
    with pytest.raises(RuntimeError, match='timed out'):
        backend.preflight('gpt-5-codex')
    # TERM was ignored, so the KILL after the grace ended the whole group
    ((_, probe),) = probes
    assert probe.returncode == -signal.SIGKILL, probe.pid
    with pytest.raises(ProcessLookupError):
        os.killpg(probe.pid, 0)


def test_preflight_timeout_never_kills_a_group_term_ended(
    node_with_db: Node,
    router: _Router,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A probe whose group TERM ends within the grace draws no KILL at all.

    The grace loop proves the group gone before the KILL, and a gone group's
    id may already lead an unrelated process, so nothing is signaled again.
    """
    backend = CodexAgent(node_with_db, 'sh')
    monkeypatch.setattr(codex, '_PREFLIGHT_TIMEOUT', 0.2)
    # the no-KILL assertion below needs TERM to end `sleep` inside the
    # grace -- milliseconds when idle, so 5s is a wide margin for
    # scheduler lag under the parallel suite
    monkeypatch.setattr(codex, '_PREFLIGHT_GRACE', 5)
    sent: list[int] = []
    killpg = os.killpg

    def record(pgid: int, sig: int) -> None:
        sent.append(sig)
        killpg(pgid, sig)

    monkeypatch.setattr(os, 'killpg', record)
    probes = router(backend, _script(hang=True))
    with pytest.raises(RuntimeError, match='timed out'):
        backend.preflight('gpt-5-codex')
    # TERM ended the group, so the grace loop broke off before any KILL
    ((_, probe),) = probes
    assert probe.returncode == -signal.SIGTERM, probe.pid
    assert signal.SIGTERM in sent
    assert signal.SIGKILL not in sent


def test_preflight_timeout_reaps_the_probes_tool_groups(
    node_with_db: Node,
    router: _Router,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """A timed-out probe's tool commands die with it.

    codex runs each tool command in a group (or session) of its own, so
    signaling the probe's group alone leaves them running. The probe here
    starts one sleeper in a group of its own and one ``setsid``'d, then
    hangs: the timeout must leave neither alive.
    """
    backend = CodexAgent(node_with_db, 'sh')
    # the timeout must outlast the sleepers' startup, which the probe waits
    # on before it hangs
    monkeypatch.setattr(codex, '_PREFLIGHT_TIMEOUT', 5)
    monkeypatch.setattr(codex, '_PREFLIGHT_GRACE', 1)
    token = f'fractal-reap-test-{uuid.uuid4().hex}'
    tool = tmp_path / 'tool.py'
    tool.write_text(_TOOL, encoding='utf-8')
    roles = ['group', 'session']
    pid_files = [tmp_path / f'{role}.pid' for role in roles]
    # start the sleepers off the probe's stdout, wait for both, then hang
    launches = ' '.join(
        f'{_quote(sys.executable)} {_quote(f"{tool}")} {role}'
        f' {_quote(f"{tmp_path}")} {token} >/dev/null 2>&1 &'
        for role in roles
    )
    pending = ' || '.join(f'[ ! -s {_quote(f"{path}")} ]' for path in pid_files)
    router(backend, f'{launches} while {pending}; do sleep 0.05; done; exec sleep 60')
    try:
        with pytest.raises(RuntimeError, match='timed out'):
            backend.preflight('gpt-5-codex')
        started = all(path.exists() for path in pid_files)
        pids = [
            int(path.read_text(encoding='utf-8')) for path in pid_files if path.exists()
        ]
        alive = _alive(pids)
    finally:
        _kill_tagged(token)

    # under full-suite load the probe's timeout can lapse before both tools
    # start; a tool that never recorded says nothing about the reap -- skip
    if not started:
        pytest.skip('load starvation: the probe timed out before its tools started')
    assert alive == [], (alive, pids)


def test_preflight_timeout_kills_the_probe_group_when_the_reap_breaks(
    node_with_db: Node,
    router: _Router,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A broken process-tree reap still ends a timed-out probe's group.

    The timeout falls back to KILLing the probe's group alone and names
    the failure as a warning on the agent's logger, and the hung probe
    still reads as timed out.
    """

    def broken(*args: Any, **kwargs: Any) -> NoReturn:
        raise RuntimeError('ps is gone')

    monkeypatch.setattr(fractal.util.process, 'reap', broken)
    monkeypatch.setattr(codex, '_PREFLIGHT_TIMEOUT', 0.2)
    backend = CodexAgent(node_with_db, 'sh')
    probes = router(backend, _script(hang=True))
    with pytest.raises(RuntimeError, match='timed out'):
        backend.preflight('gpt-5-codex')
    ((_, probe),) = probes
    assert probe.returncode == -signal.SIGKILL, probe.pid
    warnings = [
        record.message for record in caplog.records if record.levelno == logging.WARNING
    ]
    assert any('process-tree reap failed (ps is gone)' in line for line in warnings)


# ------ helpers


def _script(
    *,
    lines: Optional[list[str]] = None,
    exit_code: int = 0,
    hang: bool = False,
    ignore_term: bool = False,
) -> str:
    """Build the shell body a stand-in probe runs.

    ``lines`` print one per line; ``hang`` then sleeps as the group leader
    instead of exiting (``ignore_term`` makes it ignore TERM so only KILL
    ends it).
    """
    parts = [f"printf '%s\\n' {_quote(line)}" for line in lines or []]
    if hang:
        if ignore_term:
            parts.append("trap '' TERM")
        parts.append('exec sleep 60')
    parts.append(f'exit {exit_code}')
    return '; '.join(parts)


def _quote(text: str) -> str:
    """Single-quote ``text`` for ``sh``."""
    return "'" + text.replace("'", "'\\''") + "'"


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


def _named_step(backend: CodexAgent, name: str) -> int:
    """Open a run/iteration chain carrying one step row named ``name``."""
    node = backend.node
    run = node.record.run_start()
    iteration = node.record.iter_start(run_id=run, iter=1)
    return node.record.step_start(run_id=run, iter_id=iteration, step=1, step_name=name)


def _through_result(records: list[dict], response: int) -> list[dict]:
    """Copy a turn's records through the tool result answering response ``response``.

    The result is the input codex sends on the next request, so the copy
    ends as that request opens.
    """
    counters = [
        index
        for index, record in enumerate(records)
        if record['type'] == 'token_usage_record'
    ]
    start = counters[response - 1]
    end = start + _find(
        records[start:], 'response_item', subtype='function_call_output'
    )
    return copy.deepcopy(records[: end + 1])


def _split(records: list[dict]) -> tuple[list[dict], list[dict]]:
    """Split the captured rollout into the fresh run's records and the resume's."""
    cut = _find(records, 'event_msg', subtype='task_complete') + 1
    return records[:cut], records[cut:]


def _second_turn(
    records: list[dict],
    *,
    after: Optional[list[dict]] = None,
) -> list[dict]:
    """Replay a captured thread's one turn as its next, its counter carried on.

    The counter carries on from the last one in ``after`` -- a turn replayed
    before this one, the captured records themselves by default.
    """
    source = records if after is None else after
    counters = [
        record['payload']['thread_token_usage']
        for record in source
        if record['type'] == 'token_usage_record'
    ]
    baseline = counters[-1]
    turn = copy.deepcopy(records[1:])
    for record in turn:
        if record['type'] != 'token_usage_record':
            continue
        thread = record['payload']['thread_token_usage']
        record['payload']['thread_token_usage'] = {
            key: count + baseline[key] for key, count in thread.items()
        }
    return turn


def _on_turn(
    records: list[dict],
    turn: str,
    *,
    root: Optional[str] = None,
) -> list[dict]:
    """Copy ``records`` onto turn ``turn``, its usage rows riding root turn ``root``.

    The root turn is ``turn`` itself by default -- a root thread's rows ride
    their own turn, a spawned thread's the root's turn that drove it.
    """
    copied = copy.deepcopy(records)
    for record in copied:
        payload = record['payload']
        if 'turn_id' in payload:
            payload['turn_id'] = turn
        if 'root_turn_id' in payload:
            payload['root_turn_id'] = root or turn
    return copied


def _as_thread(
    records: list[dict],
    thread: str,
    *,
    root: Optional[str] = None,
    parent: Optional[str] = None,
    depth: int = 1,
) -> list[dict]:
    """Copy a captured rollout onto thread ``thread``.

    Its metadata, rows and events are renamed; ``root`` is the session its
    rows name (``thread`` itself for a root thread), and ``parent`` the
    thread that spawned it at ``depth`` (the captured spawn by default).
    """
    copied = copy.deepcopy(records)
    for record in copied:
        payload = record['payload']
        if record['type'] == 'session_meta':
            payload['id'] = thread
            if parent is not None:
                payload['parent_thread_id'] = parent
                spawn = payload['source']['subagent']['thread_spawn']
                spawn.update(parent_thread_id=parent, depth=depth)
        if 'thread_id' in payload:
            payload['thread_id'] = thread
        if 'session_id' in payload:
            payload['session_id'] = root or thread
    return copied


def _forked(records: list[dict], *, start: Optional[int] = None) -> list[dict]:
    """Copy a spawned thread's rollout as a fork of the run's thread.

    Its source's history -- another model's turn context, four messages and
    an interrupted turn -- is copied ahead of its own records, which begin
    at the history start its metadata names; ``start`` overrides that
    ordinal.
    """
    copied = copy.deepcopy(records)
    messages = [
        record for record in spawning_thread if record['type'] == 'response_item'
    ]
    history = [
        copy.deepcopy(spawning_thread[_find(spawning_thread, 'turn_context')]),
        *copy.deepcopy(messages[:4]),
        {'type': 'event_msg', 'payload': {'type': 'turn_aborted'}},
    ]
    history[0]['payload']['model'] = 'o3'
    ordinal = _FORK_START if start is None else start
    copied[0]['payload'].update(
        forked_from_id=_SPAWN_SESSION,
        subagent_history_start_ordinal=ordinal,
    )
    settings = {'type': 'event_msg', 'payload': {'type': 'thread_settings_applied'}}
    return copied[:1] + history + [settings] + copied[1:]


def _price(usage: dict[str, int]) -> float:
    """Price one usage counter at the fixture rates."""
    return (
        (usage['input_tokens'] - usage['cached_input_tokens']) * _INPUT_RATE
        + usage['cached_input_tokens'] * _CACHED_RATE
        + usage['output_tokens'] * _OUTPUT_RATE
    )


def _find(records: list[dict], kind: str, *, subtype: Optional[str] = None) -> int:
    """Return the index of the first record of ``kind`` (and payload ``subtype``)."""
    for index, record in enumerate(records):
        if not isinstance(record, dict) or record['type'] != kind:
            continue
        if (subtype is None) or (record['payload'].get('type') == subtype):
            return index
    raise LookupError(f'no {kind} record')


def _command(
    backend: CodexAgent,
    records: list[dict],
    wire: list[Any],
    *,
    thread: str = _SESSION,
    children: Optional[list[Any]] = None,
    resume: bool = False,
    **options: Any,
) -> Invocation:
    """Build the stand-in invocation appending ``records`` and printing ``wire``.

    Each of ``children`` is a rollout the run opens or grows beside its own:
    a spawned thread's, or a sibling root's -- its records, or a dict of them
    under ``records`` with the writer's per-child flags and, when the records
    name no thread of their own, the thread whose file they land in under
    ``name``.
    """
    path = (
        backend.config_dir
        / 'sessions/2026/09/15'
        / f'rollout-2026-09-15T17-51-25-{thread}.jsonl'
    )
    data = {'path': str(path), 'records': records, 'wire': wire, **options}
    # a child rollout lands beside the run's, named by the thread its entry
    # gives, else by its own id -- its opening metadata on the spawn, its
    # counter rows on a later turn -- and one the home already holds grows
    data['children'] = []
    for child in children or []:
        entry = dict(child) if isinstance(child, dict) else {'records': child}
        rows = entry['records']
        if 'name' in entry:
            name = entry.pop('name')
        elif isinstance(rows[0], dict) and rows[0]['type'] == 'session_meta':
            name = rows[0]['payload']['id']
        else:
            counter = rows[_find(rows, 'token_usage_record')]
            name = counter['payload']['thread_id']
        present = list(
            backend.config_dir.glob(f'sessions/*/*/*/rollout-*-{name}.jsonl')
        )
        if present:
            (child_path,) = present
        else:
            child_path = path.with_name(f'rollout-2026-09-15T17-51-29-{name}.jsonl')
        data['children'].append({**entry, 'path': str(child_path)})
    session = thread if resume else None
    command = backend.invocation('offline fixture', session=session)
    argv = (sys.executable, '-c', _WRITER, json.dumps(data))
    return dataclasses.replace(command, argv=argv)


def _drive(
    backend: CodexAgent,
    command: Invocation,
    *,
    step_id: Optional[int] = None,
    model: Optional[str] = _MODEL,
) -> tuple[StreamResult, list[StreamEvent]]:
    """Spawn the stand-in through the seam and stream it to completion."""
    process = backend.spawn(command, stderr=subprocess.PIPE)
    events: list[StreamEvent] = []
    try:
        result = backend.stream(
            process.stdout,
            process=process,
            step_id=step_id,
            model=model,
            render=events.append,
        )
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        process.stdout.close()
        process.stderr.close()
    return result, events
