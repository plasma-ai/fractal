"""Antigravity CLI (``agy``) agent implementation."""

from __future__ import annotations

import json
import pathlib
import subprocess
import time
import weakref
from typing import Any, Optional

from fractal.core.agent import Agent, Invocation, StreamEvent, StreamParser

__all__ = [
    'AgyParser',
    'AgyAgent',
]

# agy forks only interactively (/fork); headless runs resume in place
_NO_FORK = (
    'agy cannot fork a session (no headless fork):'
    ' use --session with --resume to continue one in place,'
    ' or omit --session/--current for a fresh session.'
)

# the conversation each resume launch asked for, keyed by its live process --
# an entry dies with the Popen even if no parser ever binds to it
_RESUMED: weakref.WeakKeyDictionary[subprocess.Popen, str] = weakref.WeakKeyDictionary()


class AgyParser(StreamParser):
    """Parser for ``agy --output-format stream-json`` output.

    The stream opens with one ``init`` event naming the conversation (the
    session), carries a ``step_update`` per step transition -- assistant
    text on ``agent_response`` steps, the call on ``tool`` steps -- and
    closes with one ``result`` event naming the run's status.
    """

    def __init__(self: AgyParser, *, model: Optional[str] = None) -> None:
        """Initialize ``AgyParser``.

        Bind the configured-model fallback and start the wall clock.
        """
        super().__init__(model=model)
        # the result's duration can count a resumed conversation's earlier
        # turns, so the close falls back to wall time (one turn per launch)
        self._started = time.monotonic()
        # a tool step reports ACTIVE then DONE under one index; name it once
        self._tools: set[int] = set()
        self._resumed: Optional[str] = None

    def bind(self: AgyParser, process: subprocess.Popen) -> None:
        """Bind the requested conversation before recording the first id."""
        self._resumed = _RESUMED.get(process)

    def feed(self: AgyParser, line: str) -> list[StreamEvent]:
        """Parse one agy NDJSON event line into normalized events."""
        # tolerate blank, malformed, and non-object lines (wire noise)
        line = line.strip()
        if self.final or not line:
            return []
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return []
        if not isinstance(event, dict):
            return []
        # each event nests its payload under its own name
        event_type = event.get('event')
        payload = event.get(event_type) if isinstance(event_type, str) else None
        if not isinstance(payload, dict):
            return []
        events: list[StreamEvent] = []
        # the opening event names the conversation agy minted (or resumed);
        # its model is only the --model echo, never the served one, so it
        # names the step row's model but is no served-model fact -- the drop
        # check falls back to the pin
        if event_type == 'init':
            model = payload.get('model')
            if isinstance(model, str) and model:
                self.model = model
            events += self._capture(event.get('conversation_id'))
        elif event_type == 'step_update':
            events += self._capture(payload.get('conversation_id'))
            if self.errors:
                return events
            step_type = payload.get('step_type')
            # assistant text streams as deltas: ACTIVE fragments, then the
            # DONE fragment, which together make the reply
            if step_type == 'agent_response':
                text = payload.get('text_delta')
                if isinstance(text, str) and text:
                    events.append(StreamEvent(kind='text', text=text))
            # name the call once across ACTIVE and its closing update
            elif step_type == 'tool':
                info = payload.get('tool_info')
                if not isinstance(info, dict):
                    info = {}
                index = payload.get('step_index')
                if not isinstance(index, int) or index not in self._tools:
                    if isinstance(index, int):
                        self._tools.add(index)
                    tool = payload.get('tool_name')
                    if not isinstance(tool, str) or not tool:
                        tool = info.get('name')
                    if not isinstance(tool, str) or not tool:
                        tool = '?'
                    events.append(StreamEvent(kind='tool', tool=tool))
                # a denial can be visible only on the closing update. The
                # agent can recover, so the turn's result still decides it
                error = info.get('error')
                if isinstance(error, dict):
                    detail = error.get('message') or error.get('type')
                    if isinstance(detail, str) and detail:
                        events.append(
                            StreamEvent(kind='tool_result', failed=True, message=detail)
                        )
        # the result event alone ends the run, and anything but SUCCESS fails
        # the step naming the reason; no event carries a USD figure
        elif event_type == 'result':
            self.final = True
            status = payload.get('status')
            if status == 'SUCCESS':
                events += self._capture(payload.get('conversation_id'))
                if self.session is None and not self.errors:
                    events += self._error('agy reported no conversation id')
            else:
                # a missing conversation echoes the rejected id on its
                # error result, without ever opening that session
                detail = (
                    payload.get('error')
                    or payload.get('finished_reason')
                    or status
                    or 'agy run failed'
                )
                events += self._error(str(detail))
            events.append(
                StreamEvent(
                    kind='result',
                    cost=None,
                    final=True,
                    duration=time.monotonic() - self._started,
                    failed=bool(self.errors),
                )
            )
        return events

    def _capture(self: AgyParser, session: Any) -> list[StreamEvent]:
        """Publish one conversation, only if it agrees with the launch."""
        if self.errors or not isinstance(session, str) or not session.strip():
            return []
        # the first session event immediately steers retries and chat
        if self._resumed is not None and session != self._resumed:
            return self._error(
                f'agy did not resume conversation {self._resumed} (it ran {session})'
            )
        if self.session is not None:
            if self.session != session:
                return self._error(
                    f'agy changed conversation from {self.session} to {session}'
                )
            return []
        self.session = session
        return [StreamEvent(kind='session', session=session, model=self.model)]

    def _error(self: AgyParser, detail: str) -> list[StreamEvent]:
        """Record the failure for the driver and report it to live readers."""
        self.errors.append(detail)
        return [StreamEvent(kind='error', message=detail)]


class AgyAgent(Agent):
    """Antigravity CLI backend (no USD reporting, agent-minted sessions).

    agy's stream carries token counts but no USD figure (most sign-ins
    draw on a plan quota; an API key's spend is real but unreported), so
    steps record no cost and ``records_cost`` is ``False`` -- every
    cost-cap path refuses an agy node instead of arming a ceiling that
    could never trip.
    """

    name = 'agy'
    # agy keeps its settings and conversations under ~/.gemini and its login
    # in the OS keyring, and node pins travel as flags, so there is no
    # per-node config file
    config_file = ''
    can_fork = False
    mints_session = True
    needs_pricing = False
    wants_pricing = False
    records_cost = False
    cost_scope = 'call'
    enforces_budget = False
    providers = ()

    __parser__ = AgyParser

    def _invocation(
        self: AgyAgent,
        prompt: str,
        *,
        mode: str,
        session: Optional[str],
        model: Optional[str],
        effort: Optional[str],
        budget: Optional[float],
    ) -> Invocation:
        """Build the ``agy`` stream-json invocation."""
        # agy forks only interactively; a later run resumes in place
        if mode == 'fork':
            raise NotImplementedError(_NO_FORK)
        # stream-json input reads the prompt as a user frame on stdin, runs
        # its one turn, and exits once stdin closes
        argv = [*self.parts, '--input-format', 'stream-json']
        argv += ['--output-format', 'stream-json']
        # send slash-leading prompts literally, without command or skill
        # expansion; leave permissions and sandbox policy to agy
        argv += ['--disable-slash-commands']
        if model:
            argv += ['--model', model]
        if effort:
            argv += ['--effort', effort]
        # agy mints the conversation id; a resume names it
        if mode == 'resume':
            argv += ['--conversation', session]
        # the frame is ASCII-escaped JSON, so any prompt text survives the
        # wire; run in the worktree with no reserved env keys: no agy variable
        # relocates ~/.gemini per node
        frame = {'event': 'user', 'message': {'content': prompt}}
        return Invocation(
            agent=self.name,
            argv=tuple(argv),
            cwd=self.node.worktree,
            session=session,
            stdin=json.dumps(frame) + '\n',
        )

    def _spawn(
        self: AgyAgent,
        invocation: Invocation,
        **kwargs: Any,
    ) -> subprocess.Popen:
        """Keep the requested conversation with its process for the parser."""
        process = super()._spawn(invocation, **kwargs)
        if invocation.mode == 'resume' and invocation.session is not None:
            _RESUMED[process] = invocation.session
        return process

    def _finish_stream(
        self: AgyAgent,
        parser: StreamParser,
        process: Optional[subprocess.Popen],
    ) -> list[StreamEvent]:
        """Require a terminal result on a clean exit."""
        events = parser.finish()
        # a nonzero exit carries its own diagnostic and includes cancellation
        if parser.final or (process is not None and process.returncode != 0):
            return events
        detail = 'agy stream ended with no result'
        parser.errors.append(detail)
        return [*events, StreamEvent(kind='error', message=detail)]

    def _transcript(self: AgyAgent, session: str) -> Optional[pathlib.Path]:
        """Defer the shared conversation directory to the ownership check."""
        return None

    def _transcript_fallback(
        self: AgyAgent,
        session: str,
    ) -> Optional[pathlib.Path]:
        """Return the transcript agy writes beside the conversation's artifacts."""
        brain = pathlib.Path.home() / '.gemini' / 'antigravity-cli' / 'brain'
        return brain / session / '.system_generated' / 'logs' / 'transcript.jsonl'
