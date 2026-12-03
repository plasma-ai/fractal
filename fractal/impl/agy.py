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
# an entry dies with the Popen, so a stream abandoned before finish_stream
# leaks nothing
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

    def feed(self: AgyParser, line: str) -> list[StreamEvent]:
        """Parse one agy NDJSON event line into normalized events."""
        # tolerate blank, malformed, and non-object lines (wire noise)
        line = line.strip()
        if not line:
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
            step_type = payload.get('step_type')
            # assistant text streams as deltas: ACTIVE fragments, then the
            # DONE fragment, which together make the reply
            if step_type == 'agent_response':
                text = payload.get('text_delta')
                if isinstance(text, str) and text:
                    events.append(StreamEvent(kind='text', text=text))
            # a tool step names its call; a failed call is the agent's to
            # handle, so it fails nothing
            elif step_type == 'tool':
                index = payload.get('step_index')
                if isinstance(index, int):
                    if index in self._tools:
                        return events
                    self._tools.add(index)
                info = payload.get('tool_info')
                tool = payload.get('tool_name')
                if not isinstance(tool, str) or not tool:
                    tool = info.get('name') if isinstance(info, dict) else None
                if not isinstance(tool, str) or not tool:
                    tool = '?'
                events.append(StreamEvent(kind='tool', tool=tool))
        # the result event alone ends the run, and anything but SUCCESS fails
        # the step naming the reason; no event carries a USD figure
        elif event_type == 'result':
            # one result closes the run; a duplicate is wire noise
            if self.final:
                return events
            self.final = True
            events += self._capture(payload.get('conversation_id'))
            wall = time.monotonic() - self._started
            status = payload.get('status')
            if status == 'SUCCESS':
                events.append(
                    StreamEvent(kind='result', cost=None, final=True, duration=wall)
                )
            else:
                detail = (
                    payload.get('error')
                    or payload.get('finished_reason')
                    or status
                    or 'agy run failed'
                )
                self.errors.append(str(detail))
                events.append(StreamEvent(kind='error', message=str(detail)))
                events.append(
                    StreamEvent(
                        kind='result',
                        cost=None,
                        final=True,
                        duration=wall,
                        failed=True,
                    )
                )
        return events

    def _capture(self: AgyParser, session: Any) -> list[StreamEvent]:
        """Capture the run's conversation as its session, once."""
        if self.session is not None or not isinstance(session, str) or not session:
            return []
        self.session = session
        return [StreamEvent(kind='session', session=session, model=self.model)]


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
        # --dangerously-skip-permissions is the unattended posture of every
        # backend (an approval prompt would hang a headless loop); accept-edits
        # pins the mode that keeps commands out of agy's own sandbox, which its
        # default auto mode applies on some accounts only, leaving the
        # worktree as the isolation boundary (see README)
        argv += ['--dangerously-skip-permissions', '--mode', 'accept-edits']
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
        """Record the conversation a resume asks for, then spawn agy.

        agy runs a resume whose conversation it cannot find in a new one,
        so the finish checks the stream's conversation against this record.
        A host override of ``_spawn`` must delegate here, or the check is
        skipped.
        """
        process = super()._spawn(invocation, **kwargs)
        if invocation.mode == 'resume' and invocation.session is not None:
            _RESUMED[process] = invocation.session
        return process

    def _finish_stream(
        self: AgyAgent,
        parser: StreamParser,
        process: Optional[subprocess.Popen],
    ) -> list[StreamEvent]:
        """Fail a resume that agy ran in a different conversation.

        An id agy cannot find starts a new conversation with only a stderr
        warning, so the step would otherwise run without its context.
        """
        events = parser.finish()
        resumed = _RESUMED.pop(process, None) if process is not None else None
        if resumed is None or parser.session in (None, resumed):
            return events
        detail = f'agy did not resume conversation {resumed} (it ran {parser.session})'
        parser.errors.append(detail)
        return [*events, StreamEvent(kind='error', message=detail)]

    def _transcript(self: AgyAgent, session: str) -> Optional[pathlib.Path]:
        """Return ``None``: agy persists conversations in SQLite, not files.

        Each conversation is a database under
        ``~/.gemini/antigravity-cli/conversations``, so there is no growing
        file to poll -- ``transcript()`` degrades to ``exists: False``.
        """
        return None
