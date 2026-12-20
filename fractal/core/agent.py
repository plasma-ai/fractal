"""Base classes for agents."""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import importlib
import importlib.util
import logging
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import typing
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import IO, Any, Optional, Union

from fractal.exceptions import AbstractMethodError, AgentStreamError

from . import pricing
from .event import Event, FailureEvent, InitialEvent, TerminalEvent

if typing.TYPE_CHECKING:
    from .node import Node

__all__ = [
    'lower_effort',
    'resolve',
    'register',
    'supported',
    'Invocation',
    'StreamEvent',
    'StreamResult',
    'Settlement',
    'StreamParser',
    'Agent',
    'seed_agents',
]

# registry of provider backends: base command -> 'module:Class' or class;
# extended by register() (in-process) or the deployment hook file
_AGENTS: dict[str, Union[str, type[Agent]]] = {
    'claude': 'fractal.impl.claude:ClaudeAgent',
    'codex': 'fractal.impl.codex:CodexAgent',
    'agy': 'fractal.impl.agy:AgyAgent',
    'grok': 'fractal.impl.grok:GrokAgent',
    'muse': 'fractal.impl.muse:MuseAgent',
    'opencode': 'fractal.impl.opencode:OpencodeAgent',
    'omp': 'fractal.impl.omp:OmpAgent',
}

# names claimed by register() -- explicit registrations win over the hook file
_EXPLICIT: set[str] = set()

# tree data dirs whose deployment hook file has been consulted this process,
# mapped to the load failure to re-raise (None = consulted cleanly)
_LOADED: dict[pathlib.Path, Optional[Exception]] = {}

# session ids land in file paths and globs -- validated at the transcript
# boundary (underscore cannot escape a path, so opencode's ses_ ids pass)
_SESSION_CHARS = re.compile(r'[A-Za-z0-9_-]+')

# ambient effort vars the invocation verb unsets on compose: claude reads
# CLAUDE_CODE_EFFORT_LEVEL over its own effort flag (an operator shell
# carrying it would silently override every step's pinned effort), and
# CLAUDE_EFFORT is claude's own export to hook/Bash subprocesses (a stale
# ancestor session's value would masquerade as the child's); effort reaches
# a session only through the step pin's flag (flag-only by design), never env
_EFFORT_KEYS = (
    'CLAUDE_EFFORT',
    'CLAUDE_CODE_EFFORT_LEVEL',
)

# ambient model-forcing vars, unset the same way: CLAUDE_CODE_SUBAGENT_MODEL
# forces every fan-out sub-agent onto one model, explicit per-agent pins
# included -- inherited through a tmux tree it silently rerouted a whole
# fleet's pinned fan-outs once; a model reaches a session only through the
# step pin's flag or the session's own settings, never ambient env
_MODEL_KEYS = ('CLAUDE_CODE_SUBAGENT_MODEL',)

# ambient venv activation, unset the same way: an inherited VIRTUAL_ENV names
# the launching project's environment, never the node worktree's, so every
# `uv run` there warns that it does not match the project environment; the
# installation's CLIs resolve through PATH, which keeps the venv's bin
_VENV_KEYS = ('VIRTUAL_ENV',)


def command_base(command: str) -> str:
    """Return an agent command's base word, refusing shell quoting.

    Commands split on whitespace into argv words (:attr:`Agent.parts`)
    with no shell interpretation, so a quoted argument would silently
    mangle into garbage words (``--flag "two words"`` becomes
    ``['--flag', '"two', 'words"']``) deep inside the loop's tmux pane,
    after start already printed its success -- refuse quoting at the
    accept-time gates instead, where the error still reaches the
    caller's terminal.

    Args:
        command: Full agent command (e.g. ``'claude --some-flag'``).

    Returns:
        The command's first whitespace-separated word.

    Raises:
        ValueError: If the command carries a quote or backslash.

    """
    if any(char in command for char in '\'"\\'):
        raise ValueError(
            f'Unsupported agent command: {command!r} (commands split on'
            ' whitespace only -- quotes and backslashes are not supported).'
        )
    base_word, *_ = command.split()
    return base_word


def lower_effort(effort: str, *, levels: tuple[str, ...], floor: str) -> str:
    """Return the effort one level below ``effort``, never below ``floor``.

    Args:
        effort: The effort to lower.
        levels: The agent's effort levels, lowest first (empty never lowers).
        floor: The lowest level a lowering may reach.

    Returns:
        The next level down, or ``effort`` itself when it is at or below
        ``floor`` or is not one of ``levels``.

    Examples:
        >>> levels = ('low', 'medium', 'high', 'xhigh', 'max')
        >>> lower_effort('max', levels=levels, floor='high')
        'xhigh'
        >>> lower_effort('high', levels=levels, floor='high')
        'high'
        >>> lower_effort('extreme', levels=levels, floor='high')
        'extreme'

    """
    if effort not in levels or floor not in levels:
        return effort
    index = levels.index(effort)
    if index <= levels.index(floor):
        return effort
    return levels[index - 1]


def resolve(name: str, *, root: Optional[pathlib.Path] = None) -> type[Agent]:
    """Return the ``Agent`` class registered for a base command.

    Consults the deployment hook file under ``root`` once per process
    (its subclasses register by ``name``), then the registry, importing
    backend modules at call time (the sanctioned lazy upward handle).

    Args:
        name: Agent base command (e.g. ``claude``).
        root: Tree data dir whose deployment hook file to consult.

    Returns:
        The registered ``Agent`` subclass.

    Raises:
        ValueError: If no backend is registered under ``name``, or the
            registered backend module cannot be imported.
        RuntimeError: If the tree's deployment hook file fails to load
            (sticky -- re-raised on every later resolve for that tree).

    """
    # consult the deployment hook file first, so injected subclasses resolve
    # across every process boundary (tmux loop relaunches, CLI, TUI)
    if root is not None:
        _load_deployment_agents(root)
    # look up the registered backend
    target = _AGENTS.get(name)
    if target is None:
        supported_names = ', '.join(supported())
        raise ValueError(f'Unsupported agent: {name!r} (supported: {supported_names})')
    # import string targets at call time -- core reaches impl only through the
    # registry, so the import stays off every path that never spawns an agent;
    # the registry also owns the missing-module guard for its lazy imports
    if isinstance(target, str):
        module_name, _, class_name = target.partition(':')
        try:
            module = importlib.import_module(module_name)
        except ModuleNotFoundError as e:
            raise ValueError(
                f'Cannot import agent backend {name!r}'
                f' (module {module_name!r} not found).'
            ) from e
        target = getattr(module, class_name)
    return target


def register(name: str, target: Union[str, type[Agent]]) -> None:
    """Register (or override) an agent backend under a base command.

    The in-process injection point: an embedding application registers a
    custom subclass at import time. Explicit registrations win over the
    deployment hook file.

    Args:
        name: Agent base command to register under.
        target: ``Agent`` subclass, or a ``'module:Class'`` string
            imported at resolve time.

    """
    # record the backend and claim the name against hook-file registrations
    _AGENTS[name] = target
    _EXPLICIT.add(name)


def supported() -> tuple[str, ...]:
    """Return the registered base commands, registration order."""
    return tuple(_AGENTS)


@dataclasses.dataclass(frozen=True)
class Invocation:
    """A spawnable agent invocation.

    An ``_invocation`` hook sets ``env`` to only its reserved provider
    keys (or ``None``); the public ``invocation`` verb composes the full
    Popen environment (``os.environ``, then the caller overlay, then
    those reserved keys), so a composed invocation's env passes straight
    to ``Popen`` and ``None`` inherits the parent's. A reserved key
    valued ``None`` means unset: the verb pops it from the merged
    environment, so a hook can scrub keys the ambient environment
    inherited from an ancestor's route. ``session`` carries
    the caller-minted id for providers that do not mint their own; the
    launcher must pre-stamp it on the step row before spawning, so a
    boot-window abort still leaves a resumable session. ``mode`` says how
    the launch reaches ``session``: ``'fresh'`` starts it, while
    ``'resume'`` and ``'fork'`` continue its history, and with it any
    spend the provider counts its result figure on from
    (``Agent.cost_baseline``). ``stdin`` is the text the launch feeds the
    process on standard input (a backend that reads its prompt there keeps
    it off the process command line), and ``None`` detaches stdin. Pure
    serializable data: a host can ship it to any executor.
    """

    # base command name (DB/session-map key)
    agent: str
    argv: tuple[str, ...]
    # the worktree (codex resume relies on it)
    cwd: pathlib.Path
    # values of None mean 'pop this key from the composed spawn env'
    env: Optional[Mapping[str, Optional[str]]] = None
    session: Optional[str] = None
    # text fed on standard input (None = detached)
    stdin: Optional[str] = None
    # 'fresh' | 'resume' | 'fork'
    mode: str = 'fresh'


@dataclasses.dataclass(frozen=True)
class StreamEvent:
    """One semantic frame parsed from an agent's output stream.

    ``kind`` is one of: ``'session' | 'text' | 'tool' | 'tool_result' |
    'cost' | 'result' | 'error' | 'thinking_cap' | 'acting' | 'waiting'``.
    Fields are populated per kind; absent facts stay ``None`` (a result
    with no cost fact reads ``$?``). Consumers (renderer, TUI bubbles,
    record verbs) branch on ``kind`` only -- never on the provider.

    A ``'thinking_cap'`` (carrying ``session``) reports a top-level reply
    that hit the output-token cap while still thinking -- no text and no
    tool call -- once per reply: an agent that continues past it loses the
    cut-off thought, so it restarts the thought and caps again. Sub-agent
    replies never report one. When the stream recorded the capped reply's
    final usage, it rides ``reply`` in the backend's own reply shape, for
    the settle to book a reply the kill may keep from the provider's record.

    A ``'result'`` names the launch's own spend. When the provider counts a
    resumed session's figure on from the session's earlier spend, the
    parser takes that spend (its ``baseline``) off. A figure the baseline
    cannot settle (the baseline is unreadable, or above the figure) is
    refused: the result names no cost and sets ``refused``, and the launch
    is priced from its provider's record instead.

    ``'acting'`` and ``'waiting'`` mark the agent's own control, for an
    agent that ``reports_progress``: acting when it takes control (its
    launch's first reply, a result answering its last pending tool call,
    visible text, a thinking block's end, a wake-up after a turn ends),
    waiting when it hands control off (a tool call, a turn's end) or opens
    a thinking block, whose progress the stream does not show. A
    ``'waiting'`` carrying a ``duration`` (seconds) is a pause of that
    length, such as an API retry's backoff, not a hand-off. Thinking
    deltas and sub-agent frames carry neither.
    """

    # NOTE: fields cluster by the event kind that populates them rather than
    #   by constructor grouping, so a parser branch and its fields read together
    kind: str
    text: Optional[str] = None
    # tool name (kind='tool')
    tool: Optional[str] = None
    session: Optional[str] = None
    model: Optional[str] = None
    cost: Optional[float] = None
    # cost: authoritative vs estimate
    final: bool = False
    # seconds; claude duration_ms coalesced, codex wall-time close, a pause's length
    duration: Optional[float] = None
    turns: Optional[int] = None
    # claude error_max_budget_usd subtype
    budget_stopped: bool = False
    # result: is_error / non-success subtype
    failed: bool = False
    # result: the figure the baseline could not settle (cost left None)
    refused: bool = False
    # error detail / tool-result body
    message: Optional[str] = None
    # the capped reply as the stream recorded it (kind='thinking_cap')
    reply: Optional[dict[str, Any]] = None


def _sanitize(value: Optional[str]) -> Optional[str]:
    r"""Neutralize lone surrogates so a utf-8 sink never raises on the string.

    ``json.loads`` accepts lone-surrogate escapes (``\udc80``) inside valid
    JSON, and every downstream sink (the renderer's stdout, a SQLite text
    bind, a trace append) assumes clean utf-8 and crashes on one; round-
    tripping through utf-8 with replacement drops them, leaving all real
    unicode untouched.
    """
    if value is None:
        return None
    return value.encode('utf-8', 'replace').decode('utf-8')


def _sanitize_event(event: StreamEvent) -> StreamEvent:
    """Return the event with lone surrogates neutralized in its string fields.

    The single point every parsed event crosses before its hooks, the render
    callback, and the record verbs -- so no sink downstream can meet an
    unencodable surrogate (see :func:`_sanitize`).
    """
    return dataclasses.replace(
        event,
        text=_sanitize(event.text),
        tool=_sanitize(event.tool),
        session=_sanitize(event.session),
        model=_sanitize(event.model),
        message=_sanitize(event.message),
    )


@dataclasses.dataclass(frozen=True)
class StreamResult:
    """Outcome of one streamed invocation."""

    # NOTE: field order mirrors StreamEvent's session/model/cost/final/budget_stopped
    #   run, so both sides of the parser boundary read the same top to bottom
    session: Optional[str]
    model: Optional[str]
    cost: Optional[float]
    # cost: authoritative vs estimate
    final: bool = False
    budget_stopped: bool = False
    # NOTE: every distinct model the stream's own rows named, in order -- the
    #   step row keeps only the last, so a mid-stream substitution that
    #   recovers before the stream ends is visible here alone
    models: tuple[str, ...] = ()
    # the stream saw spend past its final figure and left it to the settle
    trailing: bool = False


@dataclasses.dataclass(frozen=True)
class Settlement:
    """A launch's spend as its provider's own usage record prices it."""

    # USD, the launch's own spend (None = the record priced nothing)
    cost: Optional[float]
    # the record leaves part of a reply out, whose spend it never holds
    cut_off: bool = False


class StreamParser:
    """Incremental parser for one agent output stream.

    Pure protocol: subclasses own the full wire format (JSON decode
    included) -- deliberate sibling duplication over premature hoisting.
    Parsers never touch the ledger; recording is the driver's
    (``Agent.stream``). State accumulates across ``feed`` calls so
    callers can attribute a step after draining.
    """

    def __init__(self: StreamParser, *, model: Optional[str] = None) -> None:
        """Initialize ``StreamParser``."""
        self.session: Optional[str] = None
        self.model = model  # stream-reported model overwrites
        self.models: list[str] = []  # every distinct stream-named served model
        self.cost: Optional[float] = None  # running figure (None = no fact yet)
        self.final: bool = False  # a result frame settled the cost
        self.trailing: bool = False  # spend past the final figure, left to the settle
        # a resumed session's spend before the launch, which the provider's
        # result figure can count on from (None = unreadable)
        self.baseline: Optional[float] = 0.0
        self.budget_stopped: bool = False
        self.errors: list[str] = []  # stream-borne errors, settled by finalization

    def bind(self: StreamParser, process: subprocess.Popen) -> None:
        """Bind launch facts before the first frame can stamp a session.

        Parsers may be created before or after spawn. The driver binds
        the process once before feeding lines from a live launch.
        """

    def feed(self: StreamParser, line: str) -> list[StreamEvent]:
        """Parse one stdout line into normalized events. Hook for backends."""
        raise AbstractMethodError(self)

    def finish(self: StreamParser) -> list[StreamEvent]:
        """Close the drained stream. Hook for deferred terminal events."""
        return []


class Agent:
    """Base class for agent CLI backends.

    An agent owns its own conversation loop inside a provider subprocess:
    the contract is capabilities -- invocation building, spawning, stream
    parsing, session policy, cost mode -- never a message list. Sync-only
    by design: agents are subprocesses driven line-by-line (the TUI
    streams on a worker thread); an async variant arrives with its first
    consumer, never speculatively.

    Backends override only ``_``-hooks and capability attributes; public
    verbs own validation, events, and the settle invariants. Override the
    ``on_verb`` hooks (calling super and returning the event) to ship
    observability to a host application -- the package emits to named
    loggers and never configures handlers, so the host owns logging
    config.
    """

    # base command word: executable, DB agent column, .session map key,
    # config-dir stem (.claude)
    name: str = ''
    # the single config file in the node's agent dir
    config_file: str = ''
    # session forking supported
    can_fork: bool = False
    # the agent mints its own session id (codex); False = the caller mints
    # and pre-stamps (claude)
    mints_session: bool = False
    # token-priced: cost only via the LiteLLM cache; pricing fetch is fatal
    # at run start
    needs_pricing: bool = False
    # cost-reporting, but prices a launch its own figure misses (a kill, a
    # refused figure) via the LiteLLM cache; the run start refreshes a cache
    # past the loop's refresh age, and a failed fetch only warns
    wants_pricing: bool = False
    # False when no launch can record spend (the stream carries no dollar
    # figure and no pricing applies): a cost cap on it could never trip, so
    # every cap path refuses the backend by name
    records_cost: bool = True
    # 'call' (per-invocation figures) or 'thread' (cumulative totals settled
    # against prior sibling steps)
    cost_scope: str = 'call'
    # accepts a hard per-step budget flag
    enforces_budget: bool = False
    # the stream's acting/waiting events mark when the agent holds control
    # and when it hands it off, so the loop can time the agent's idle spans
    reports_progress: bool = False
    # emits a result frame per step (opencode's step_finish), not one per turn
    # -- so a non-final result is mid-turn and only a final one closes a chat
    # turn; every other backend emits one terminal result
    results_per_step: bool = False
    # empty/None means the vendor-native endpoint; a listed route is
    # validated at the spawn verbs
    providers: tuple[str, ...] = ()
    # the effort levels a thinking-capped step's steer lowers through, lowest
    # first (empty never lowers), and the lowest level a lowering reaches;
    # the project's committed settings override both per agent
    effort_levels: tuple[str, ...] = ()
    effort_floor: str = ''

    __parser__: type[StreamParser] = StreamParser

    def __init__(
        self: Agent,
        node: Node,
        command: Optional[str] = None,
        provider: Optional[str] = None,
    ) -> None:
        """Initialize ``Agent``.

        Args:
            node: The node this agent runs for (config dirs, worktree,
                ledger).
            command: Full agent command (e.g. ``'claude --some-flag'``);
                defaults to the node's configured agent. Extra words are
                spliced into every invocation.
            provider: Provider-route override; ``None`` means native
                (``Node.agent`` threads the node's effective configured
                route).

        """
        # bind the node handle
        self.node = node
        # bind the command string, defaulting to the node's configured agent
        self.command = command or node.config.get('agent') or self.name
        # bind the route override; the provider property resolves the rest
        self._provider = provider

    @property
    def parts(self: Agent) -> list[str]:
        """Return the configured command split into argv words."""
        return self.command.split()

    @property
    def config_dir(self: Agent) -> pathlib.Path:
        """Return the node's per-agent config dir (``<node_dir>/.<name>``)."""
        return self.node.node_dir / f'.{self.name}'

    @property
    def err_path(self: Agent) -> pathlib.Path:
        """Return the stderr log path (``<node_dir>/<name>.err``)."""
        return self.node.node_dir / f'{self.name}.err'

    @functools.cached_property
    def provider(self: Agent) -> Optional[str]:
        """Return the bound provider route the caller threaded, or ``None``.

        ``None`` means the vendor's own endpoint. ``Node.agent`` threads
        the node's effective configured route (per-step frontmatter rides
        the same channel), so accessor-built backends carry it here; a
        directly-constructed backend is native unless its caller passes
        one -- the binder never reads node state, so a throwaway node
        (chat doubles, hosts) constructs and parses freely. A backend
        with no routes (``providers == ()``) has no route axis, so an
        openrouter-defaulting ancestor never pins a route-less
        descendant. The spawn verbs validate membership.
        """
        # route-less backends have no route to take -- the key never applies
        if not self.providers:
            return None
        return self._provider

    @functools.cached_property
    def logger(self: Agent) -> logging.Logger:
        """Return the stdlib logger named for the concrete class."""
        name = f'{type(self).__module__}.{type(self).__name__}'
        return logging.getLogger(name)

    def log(self: Agent, message: str, level: int = logging.INFO) -> None:
        """Log a message to this agent's logger."""
        self.logger.log(level, message)

    def _not_implemented(self: Agent, method: str) -> NotImplementedError:
        """Return a ``NotImplementedError`` for an absent capability.

        Args:
            method: Unprotected method name (e.g. ``'transcript'``, not
                ``'_transcript'``).

        Returns:
            A ``NotImplementedError`` with a descriptive message.

        """
        return NotImplementedError(
            f'{method!r} is not implemented in {self.__class__.__name__}.'
        )

    def invocation(
        self: Agent,
        prompt: str,
        *,
        session: Optional[str] = None,
        fork: bool = False,
        model: Optional[str] = None,
        effort: Optional[str] = None,
        budget: Optional[float] = None,
        env: Optional[dict[str, str]] = None,
    ) -> Invocation:
        """Build one spawnable invocation. Delegates to ``_invocation``.

        A pure builder pair -- the observable moment is ``spawn``.
        ``session=None`` starts fresh; a session resumes in place, or
        forks with ``fork=True`` (the backend's ``NotImplementedError``
        surfaces for non-forking agents -- one raise site with its
        citations). Mints the fresh session id centrally when the caller
        owns minting (uuid4; already lowercase).

        Args:
            prompt: The prompt text, the subprocess's only input (the
                backend passes it as the invocation's ``stdin`` text or
                in argv).
            session: Session to resume or fork; ``None`` starts fresh.
            fork: Fork ``session`` instead of resuming it in place.
            model: Model override for this invocation.
            effort: Reasoning-effort override, passed through to the
                provider's effort flag unvalidated (the agent's own
                error surfaces for an unknown level).
            budget: Hard budget in USD (enforcing agents only).
            env: Caller env overlay, merged here in the public verb --
                base ``os.environ``, then the overlay, then
                ``_invocation``'s provider-specific keys, with any key
                whose merged value is ``None`` popped and the ambient
                effort, model-forcing, and venv vars (``_EFFORT_KEYS``,
                ``_MODEL_KEYS``, ``_VENV_KEYS``) always unset; ``spawn``
                kwargs stay supervision-only.

        Returns:
            The spawnable invocation.

        Raises:
            ValueError: For an unsupported provider route, a budget on a
                non-enforcing agent, or fork without a session.

        """
        # validate capability asks before building
        if self.provider is not None and self.provider not in self.providers:
            supported_providers = ', '.join(self.providers) or 'none'
            raise ValueError(
                f'Unsupported provider: {self.provider!r}'
                f' (supported: {supported_providers})'
            )
        if budget is not None and not self.enforces_budget:
            raise ValueError(f'Agent {self.name!r} does not enforce a budget.')
        if fork and session is None:
            raise ValueError('Cannot fork without a session.')
        # resolve the session mode
        if fork:
            mode = 'fork'
        elif session is not None:
            mode = 'resume'
        else:
            mode = 'fresh'
        # mint the fresh session id centrally when the caller owns minting
        # (uuid4 is already lowercase); the launcher pre-stamps it on the step
        # row before spawning, so a boot-window abort leaves a resumable
        # session -- detached steps mint too, one code path
        if mode == 'fresh' and not self.mints_session:
            session = str(uuid.uuid4())
            self.on_session(session=session, model=model)
        # build the provider invocation
        result = self._invocation(
            prompt,
            mode=mode,
            session=session,
            model=model,
            effort=effort,
            budget=budget,
        )
        # stamp the id on the returned invocation centrally -- the launcher
        # pre-stamps invocation.session on the step row, so a backend that
        # dropped it would silently break boot-window resumability -- and
        # its mode (a launch with no session is fresh)
        if session is not None:
            result = dataclasses.replace(result, session=session, mode=mode)
        # compose the spawn environment: base os.environ, then the caller
        # overlay, then _invocation's provider-specific keys -- provider keys
        # win on collision (codex's CODEX_HOME must survive). _invocation
        # returns only its reserved keys, so the ambient snapshot never
        # re-clobbers the overlay; the composed dict is the full Popen env
        # an ambient effort, model-forcing, or venv var forces composition, so
        # the scrub lands even for a backend that reserves no env keys of its own
        scrub_keys = (*_EFFORT_KEYS, *_MODEL_KEYS, *_VENV_KEYS)
        ambient_scrub = any(key in os.environ for key in scrub_keys)
        if env is not None or result.env is not None or ambient_scrub:
            # pin the ambient effort, model-forcing, and venv vars to None
            # over every layer -- the pop below unsets them, so the only
            # effort or model signal reaching the session is the step pin's
            # own flag, and no foreign venv reaches the worktree (see
            # _EFFORT_KEYS / _MODEL_KEYS / _VENV_KEYS)
            merged = {
                **os.environ,
                **(env or {}),
                **(result.env or {}),
                **dict.fromkeys(scrub_keys),
            }
            # a merged value of None means unset: pop the key, so a backend
            # can scrub routing keys the ambient environment inherited from
            # an ancestor's provider route
            composed = {
                key: value for key, value in merged.items() if value is not None
            }
            result = dataclasses.replace(result, env=composed)
        return result

    def _invocation(
        self: Agent,
        prompt: str,
        *,
        mode: str,
        session: Optional[str],
        model: Optional[str],
        effort: Optional[str],
        budget: Optional[float],
    ) -> Invocation:
        """Hook for building the provider argv/cwd/env.

        ``mode`` is ``'fresh' | 'resume' | 'fork'``, resolved by the
        public verb; ``session`` is the minted or supplied id (``None``
        only when the agent mints its own).

        Override in a backend to build the provider command, with the
        prompt riding stdin so it stays off the process command line::

            def _invocation(self, prompt, *, mode, session, model, effort, budget):
                argv = (*self.parts, '-p', '--resume', session)
                return Invocation(
                    agent=self.name,
                    argv=argv,
                    cwd=self.node.worktree,
                    stdin=prompt,
                )
        """
        raise AbstractMethodError(self)

    def spawn(
        self: Agent,
        invocation: Invocation,
        **kwargs: Any,
    ) -> subprocess.Popen:
        """Spawn an invocation: fires ``on_spawn``, delegates to ``_spawn``.

        Callers own supervision policy via ``**kwargs`` (the loop passes
        ``start_new_session=True`` and a stderr file; chat inherits
        stderr; the TUI pipes it). All launch surfaces route ``Popen``
        through here, so overriding ``_spawn`` is the single sanctioned
        way for a host to redirect execution (a wrapper binary, a
        container, a remote executor).
        """
        # fire the spawn event, then delegate process creation to the hook
        self.on_spawn(invocation=invocation)
        return self._spawn(invocation, **kwargs)

    def _spawn(
        self: Agent,
        invocation: Invocation,
        **kwargs: Any,
    ) -> subprocess.Popen:
        """Hook for process creation.

        Default: ``subprocess.Popen`` with the invocation's
        argv/cwd/env, its ``stdin`` text on standard input (``DEVNULL``
        when ``None``), and ``stdout=PIPE`` in text mode for ``stream``.

        A backend may bind per-process accounting here (codex captures its
        rollout window around the launch), so a host override rewrites the
        invocation and delegates to ``super()._spawn`` rather than calling
        ``Popen`` itself (an override that does must feed the ``stdin``
        text). Override in a host to redirect execution::

            def _spawn(self, invocation, **kwargs):
                wrapped = dataclasses.replace(
                    invocation,
                    argv=('sandbox-exec', *invocation.argv),
                )
                return super()._spawn(wrapped, **kwargs)
        """
        # feed the stdin text from an unlinked temporary file, never a pipe:
        # claude gives up on a stdin with no data within 3s, and a file holds
        # the whole text at exec, with no writer to schedule or to block on a
        # full pipe while the child writes its stdout first; the parent's
        # handle closes once Popen returns (the child holds its own)
        with contextlib.ExitStack() as stack:
            feed: Union[int, IO[bytes]] = subprocess.DEVNULL
            if invocation.stdin is not None:
                feed = stack.enter_context(tempfile.TemporaryFile())
                # utf-8 with surrogateescape, as an argv word encodes, so the
                # agent reads the bytes a command-line prompt would carry
                feed.write(invocation.stdin.encode('utf-8', 'surrogateescape'))
                feed.flush()
                feed.seek(0)
            return subprocess.Popen(
                invocation.argv,
                cwd=invocation.cwd,
                # a spawned invocation is composed, so its env holds no None
                # values (the pre-compose Mapping type is wider than Popen's)
                env=invocation.env,  # type: ignore[arg-type]
                stdin=feed,
                stdout=subprocess.PIPE,
                text=True,
                # agent output is parsed/logged, not trusted: a non-UTF-8 byte must
                # decode leniently, not crash the stream reader (the parser already
                # tolerates wire noise)
                errors='replace',
                **kwargs,
            )

    def parser(self: Agent, *, model: Optional[str] = None) -> StreamParser:
        """Return a fresh stream parser (constructed from ``__parser__``)."""
        return self.__parser__(model=model)

    def finish_stream(
        self: Agent,
        parser: StreamParser,
        *,
        process: Optional[subprocess.Popen] = None,
    ) -> list[StreamEvent]:
        """Finalize a drained stream: waits on the process, then ``_finish_stream``.

        The driver drains stdout before calling this (waiting first would
        deadlock a full pipe) and keeps ownership of deadline and pipe
        cleanup. ``process`` is ``None`` for a driver that fed lines without
        spawning; the hook then closes the parser with no process-bound
        accounting.
        """
        if process is not None:
            process.wait()
        events = self._finish_stream(parser, process)
        parser.session = _sanitize(parser.session)
        parser.model = _sanitize(parser.model)
        return [_sanitize_event(event) for event in events]

    def _finish_stream(
        self: Agent,
        parser: StreamParser,
        process: Optional[subprocess.Popen],
    ) -> list[StreamEvent]:
        """Hook for post-exit accounting.

        Default: the parser's ``finish()`` events. Override in a backend
        whose price needs the exited process (codex reads its session log),
        returning the deferred terminal events; a step it cannot price
        leaves ``parser.cost`` ``None`` and logs the reason, never raising::

            def _finish_stream(self, parser, process):
                if process is not None and process.returncode == 0:
                    try:
                        parser.cost = self._price(process.pid)
                    except (OSError, ValueError) as e:
                        self.log(f'usage unpriced: {e}', logging.WARNING)
                return parser.finish()

        A backend whose stream reports recoverable errors settles
        ``parser.errors`` here too, once the exit status is known (codex
        clears the in-turn error frames a completed turn recovered from);
        only the errors still recorded afterwards fail the step.
        """
        return parser.finish()

    def stream(
        self: Agent,
        lines: Iterable[str],
        *,
        process: Optional[subprocess.Popen] = None,
        step_id: Optional[int] = None,
        model: Optional[str] = None,
        baseline: Optional[float] = 0.0,
        detached: bool = False,
        render: Optional[Callable[[StreamEvent], None]] = None,
    ) -> StreamResult:
        """Drive a parser over the agent's stdout lines.

        Fires ``on_call`` at entry and ``on_call_success``/
        ``on_call_failure`` at exit; dispatches each parsed event to its
        hook (``on_session`` per session stamp -- once as the stream opens,
        and again from the finish frame when a backend learns the served
        model only after exit; ``on_action`` per tool, ``on_error`` per
        stream-borne error frame, ``on_budget`` on a budget stop), the
        render callback, and -- when ``step_id`` is given -- the record
        verbs (session stamped as the stream opens; each cost figure
        flushed immediately, so a signal-killed reader still recorded
        the last one). Text deltas fire no hook (render only).

        Args:
            lines: The agent's stdout, line by line.
            process: The actual spawned process, for post-exit accounting.
                The driver drains its stdout before waiting on it.
            step_id: Step row to record against; ``None`` records
                nothing (a live chat writes nothing).
            model: Configured-model fallback for the parser (the
                stream-reported model overwrites it).
            baseline: The resumed session's spend before the launch
                (``cost_baseline``), taken off a result figure that counts
                on from it; ``None`` (unreadable) refuses the figure.
            detached: Suppress the ``.session`` map persistence (the
                step-row stamp always lands).
            render: Presentation callback receiving every parsed event
                (CLI ANSI, TUI bubbles, loop pane).

        Returns:
            The stream outcome, read off the drained parser state.

        Raises:
            AgentStreamError: When provider errors remain unresolved after
                stdout drains and provider finalization completes.

        """
        # fresh parser per call; state accumulates for attribution after draining
        parser = self.parser(model=model)
        parser.baseline = baseline
        if process is not None:
            parser.bind(process)

        def frames() -> Iterable[list[StreamEvent]]:
            for line in lines:
                yield parser.feed(line)
            yield self.finish_stream(parser, process=process)

        # open the call pairing
        call_event = self.on_call(session=None, model=model)
        try:
            # drive the parser line by line and through the post-drain finish
            # frame, dispatching each semantic frame
            for events in frames():
                # neutralize lone surrogates at the parse boundary -- in each
                # event AND the parser's own state (session/model are read
                # directly below and for the drained result) -- so no utf-8
                # sink (renderer, SQLite, traces) meets an unencodable byte
                parser.session = _sanitize(parser.session)
                parser.model = _sanitize(parser.model)
                for event in events:
                    event = _sanitize_event(event)
                    # per-kind hooks (text deltas fire no hook -- render only)
                    if event.kind == 'session':
                        self.on_session(session=event.session, model=parser.model)
                        # stamp the step row as the stream opens
                        if step_id is not None:
                            self.record_session(
                                step_id=step_id,
                                session=event.session,
                                model=parser.model,
                                detached=detached,
                            )
                    elif event.kind == 'tool':
                        self.on_action(tool=event.tool)
                    elif event.kind == 'error':
                        self.on_error(error=event.message)
                    # a budget stop is a clean stop, never a failure
                    if event.budget_stopped:
                        self.on_budget()
                    # flush each cost figure immediately -- the reader can die
                    # by signal with the last figure already on the ledger
                    if event.cost is not None and step_id is not None:
                        self.record_cost(step_id, event.cost, final=event.final)
                    # presentation callback
                    if render is not None:
                        render(event)
            # errors still recorded after the finish frame fail the turn for
            # every provider (else the step records completed/exit 0); the
            # parser collects error detail raw, so sanitize the joined message
            # -- the loop folds it into the step-row failure detail (SQLite)
            if parser.errors:
                detail = _sanitize('; '.join(parser.errors))
                raise AgentStreamError(f'{self.name} reported an error: {detail}')
        except Exception as error:
            self.on_call_failure(initial_event=call_event, error=error)
            raise
        self.on_call_success(initial_event=call_event)
        return StreamResult(
            session=parser.session,
            model=parser.model,
            cost=parser.cost,
            final=parser.final,
            budget_stopped=parser.budget_stopped,
            # parser state is raw wire text -- sanitize here like session
            # and model above, or a lone-surrogate model name reaches SQLite
            models=tuple(_sanitize(model) for model in parser.models),
            trailing=parser.trailing,
        )

    def record_session(
        self: Agent,
        step_id: int,
        session: str,
        *,
        model: Optional[str] = None,
        detached: bool = False,
    ) -> None:
        """Record a captured session.

        Fires ``on_record_session`` with exactly the persisted values,
        then delegates persistence to ``_record_session``.

        Args:
            step_id: Step to stamp.
            session: Real, agent-specific session.
            model: The model that ran the step -- stream-reported where
                the agent names it, else the configured one.
            detached: Suppress the ``.session`` map persistence.

        """
        # fire the record event, then delegate persistence to the hook
        self.on_record_session(session=session, model=model)
        return self._record_session(step_id, session, model=model, detached=detached)

    def _record_session(
        self: Agent,
        step_id: int,
        session: str,
        *,
        model: Optional[str],
        detached: bool,
    ) -> None:
        """Hook for persisting a session.

        The default stamps the step row always -- so the session is
        resumable later (chat mode) and groups an agent's cost-delta --
        and, unless ``detached``, persists it to the node's ``.session``
        map so the next step in the same continuous session can resume
        it. Override in a host app to mirror sessions elsewhere (call
        super to keep the ledger)::

            def _record_session(self, step_id, session, *, model, detached):
                host.sessions.mirror(session)
                super()._record_session(
                    step_id=step_id,
                    session=session,
                    model=model,
                    detached=detached,
                )
        """
        # stamp the step row (always -- detached suppresses only the map write)
        self.node.record.step_session(
            self.name,
            step_id=step_id,
            model=model,
            session=session,
        )
        # persist for the next continuous step
        if not detached:
            self.node.sessions.set(self.name, session)

    def record_cost(
        self: Agent,
        step_id: int,
        cost: float,
        *,
        final: bool = False,
    ) -> None:
        """Record a cost figure.

        Applies the scope settle, fires ``on_record_cost`` with the
        settled amount, and delegates persistence to ``_record_cost``.
        ``'call'`` scope writes figures as-is; ``'thread'`` scope settles
        the cumulative total against prior sibling steps sharing the
        session. The settle lives here, in the public verb, so a billing
        override cannot fork provider math; the event and the hook both
        see exactly what lands on the ledger. ``None`` is never
        recorded -- a NULL cost means unknowable, never $0.

        Args:
            step_id: Step to record against.
            cost: Cost in USD -- per-invocation for ``'call'`` scope,
                the cumulative thread total for ``'thread'`` scope.
            final: Whether the figure is authoritative (a result frame)
                rather than a running estimate.

        """
        # settle 'thread' figures: the provider reports cumulative thread
        # totals and continuous steps resume one thread, so subtract prior
        # steps sharing this session (a detached step has its own thread, so
        # the delta is the full cost)
        if self.cost_scope == 'thread':
            rows = self.node.db.read('steps', where={'step_id': step_id}, limit=1)
            session = rows[0].get('session') if rows else None
            if session is not None:
                siblings = self.node.db.read(
                    'steps',
                    where={'session': session, 'node': self.node.branch},
                )
                prior = sum(
                    row['cost']
                    for row in siblings
                    if row['step_id'] != step_id and row['cost'] is not None
                )
                cost = cost - prior
        # a step can't have negative spend: a negative thread delta (a mid-run
        # price change, an un-recorded prior step) or a call-scope provider
        # accounting bug (a negative total_cost_usd, a credit adjustment) would
        # otherwise be stored and poison the next prior-sibling subtraction and
        # every downstream budget derivation
        cost = max(0.0, cost)
        # fire the record event with the settled figure, then persist via the hook
        self.on_record_cost(cost=cost, final=final)
        return self._record_cost(step_id, cost, final=final)

    def _record_cost(
        self: Agent,
        step_id: int,
        cost: float,
        *,
        final: bool,
    ) -> None:
        """Hook for persisting a settled cost figure.

        The default writes the step row (which strips a stale
        ``unpriced`` marker). Override in a host app to debit a billing
        service (call super to keep the ledger)::

            def _record_cost(self, step_id, cost, *, final):
                if final:
                    billing.debit(self.node.branch, cost)
                super()._record_cost(step_id, cost, final=final)
        """
        return self.node.record.step_cost(step_id=step_id, cost=cost)

    def settle_cost(
        self: Agent,
        step_id: int,
        *,
        started: str,
        ended: str,
        after: Optional[str] = None,
        replies: Sequence[dict[str, Any]] = (),
        trailing: bool = False,
    ) -> bool:
        """Price a launch's spend past its recorded figure.

        A launch killed before its closing cost fact (a deadline, a stall,
        a thinking cap, a pause, a dead stream) leaves its step row at the
        stream's running estimate, or NULL when none flushed. A backend
        whose provider keeps its own usage record prices the launch's
        window from it through ``_settle_cost``; the figure lands as an
        estimate (``final=False``), and only above the recorded one --
        each undercounts a killed launch, so the higher is the closer.
        The figure is the launch's own spend, so it lands as-is whatever
        the cost scope, never settled against the session's earlier steps
        as a thread total is.

        A launch whose result frame named its cost can still spend after
        it: the process lives on while background work runs. With
        ``after``, the instant that figure arrived, the hook prices only
        the spend completing after it, which lands added to the recorded
        figure, again as an estimate. A stream that saw such spend leaves
        it to the hook (``trailing``), so a hook that books none leaves it
        out of the figure.

        A launch the loop ends on a reply's own stop (the thinking cap)
        can die before the provider records that reply, so the stream's
        record of it rides ``replies`` for the hook to book.

        Args:
            step_id: The launch's step row, stamped with its session.
            started: The launch's spawn instant (ISO 8601 UTC).
            ended: The launch's exit instant (ISO 8601 UTC).
            after: The instant the launch's result frame named its cost
                (ISO 8601 UTC), or ``None`` when none did.
            replies: The replies the stream recorded whole, in the
                backend's own reply shape.
            trailing: Whether the stream saw spend past its final figure
                (``StreamResult.trailing``), which only the hook can book.

        Returns:
            Whether the step's figure leaves spend out: the record misses
            part of a reply, or the hook booked none of the ``trailing``
            spend. The step books the spend recorded.

        """
        rows = self.node.db.read('steps', where={'step_id': step_id}, limit=1)
        if not rows or rows[0]['session'] is None:
            return False
        settled = self._settle_cost(
            rows[0]['session'],
            started=started,
            ended=ended,
            after=after,
            replies=replies,
        )
        # spend the stream left to the hook is missing when the hook books none
        unbooked = settled.cut_off or trailing
        if settled.cost is None:
            return unbooked
        # a launch can't have negative spend (as in record_cost)
        cost = max(0.0, settled.cost)
        recorded = rows[0]['cost']
        if after is not None:
            # the result's figure plus the spend past it
            if not cost:
                return unbooked
            cost += recorded or 0.0
        elif recorded is not None and recorded >= cost:
            return settled.cut_off
        # book the launch's own figure past record_cost's thread settle,
        # firing the record event with exactly what lands
        self.on_record_cost(cost=cost, final=False)
        self._record_cost(step_id, cost, final=False)
        return settled.cut_off

    def _settle_cost(
        self: Agent,
        session: str,
        *,
        started: str,
        ended: str,
        after: Optional[str] = None,
        replies: Sequence[dict[str, Any]] = (),
    ) -> Settlement:
        """Hook for pricing a launch's window from the provider's own record.

        Default prices nothing (the stream's figure stands). Override in a
        backend whose provider persists per-message usage, returning the
        launch's own spend (per invocation, whatever the backend's
        ``cost_scope`` -- never a thread total), or no cost with the
        reason logged, and whether the record leaves part of a reply out;
        with ``after``, only the spend completing after that instant, and
        the stream's own ``replies`` over the record's::

            def _settle_cost(self, session, *, started, ended, after=None, replies=()):
                since = after or started
                usage = provider.usage(session, since=since, until=ended)
                return Settlement(
                    cost=_compute_cost(usage, self.model),
                    cut_off=usage.interrupted,
                )
        """
        return Settlement(cost=None)

    def cost_baseline(self: Agent, session: str) -> Optional[float]:
        """Return the spend a session carries into a launch that resumes it.

        Read before the launch spawns. A provider that restores a resumed
        session's running total counts its result figure on from it, so the
        stream takes this off that figure (``stream``'s ``baseline``).

        Args:
            session: The session the launch resumes.

        Returns:
            The session's spend before the launch, ``0.0`` when it carries
            none, or ``None`` when it cannot be read (the result figure is
            then refused, never booked whole).

        """
        return self._cost_baseline(session)

    def _cost_baseline(self: Agent, session: str) -> Optional[float]:
        """Hook for reading a resumed session's carried spend. Default ``0.0``.

        Override in a backend whose result figure counts on from the
        session's earlier spend, returning it in the figure's own measure,
        or ``None`` with the reason logged when it cannot be read::

            def _cost_baseline(self, session):
                state = provider.cost_state(session)
                return state.total if state is not None else 0.0
        """
        return 0.0

    def tracks_cost(self: Agent, model: Optional[str] = None) -> bool:
        """Return whether spend will be recorded.

        Never conflates zero with unknowable: cost-reporting agents
        always track; token-priced agents track only a model present in
        the pricing cache; an agent that records no spend never tracks.
        """
        # agents that record no spend have no figure to track
        if not self.records_cost:
            return False
        # cost-reporting agents carry their own figures on the stream
        if not self.needs_pricing:
            return True
        # token-priced agents record only what the pricing lookup can price
        return model is not None and self._rates(model) is not None

    def config_model(self: Agent) -> Optional[str]:
        """Return the model this agent's own per-node config defaults to."""
        return self._config_model()

    def _config_model(self: Agent) -> Optional[str]:
        """Hook for parsing the provider config file. Default returns ``None``.

        Override in a backend to read the configured default::

            def _config_model(self):
                path = self.config_dir / self.config_file
                return json.loads(path.read_text(encoding='utf-8')).get('model')
        """
        return None

    def config_effort(self: Agent) -> Optional[str]:
        """Return the effort this agent's own per-node config defaults to."""
        return self._config_effort()

    def _config_effort(self: Agent) -> Optional[str]:
        """Hook for parsing the provider config file. Default returns ``None``.

        Override in a backend to read the configured default::

            def _config_effort(self):
                path = self.config_dir / self.config_file
                return json.loads(path.read_text(encoding='utf-8')).get('effort')
        """
        return None

    def _rates(self: Agent, model: str) -> Optional[dict[str, Any]]:
        """Hook for resolving a model to its pricing entry. Default: exact lookup.

        Override in a backend whose model ids miss the pricing table's
        keying (a gateway slug, a vendor prefix)::

            def _rates(self, model):
                return pricing.rates(model) or pricing.rates(f'xai/{model}')
        """
        return pricing.rates(model)

    def unavailable(self: Agent, detail: str) -> bool:
        """Return whether a failed launch's detail names a provider outage.

        The provider-neutral verdict the loop paces retries by: an
        overloaded, erroring, or unreachable API is weather to wait out,
        not work that failed. ``detail`` is everything the failed launch
        said (failed result frames, stream errors, the stderr capture).
        """
        return self._unavailable(detail)

    def _unavailable(self: Agent, detail: str) -> bool:
        """Hook for matching a provider's outage shapes. Default returns ``False``.

        Override in a backend whose CLI names its provider's outages::

            def _unavailable(self, detail):
                return 'overloaded' in detail.lower()
        """
        return False

    def transcript(self: Agent, session: str) -> dict[str, Any]:
        """Resolve a session's transcript for this node.

        Providers persist a session as a JSONL file that grows while the
        session runs, so polling this returns the live transcript.
        ``path`` rides along so a caller can tail or range-read the file
        as it grows -- it may be the expected location even while
        absent, so a poller can wait for it to appear.

        Args:
            session: The agent session id (a ``session`` value off a
                step or iteration row).

        Returns:
            ``{agent, session, path, exists, content}`` -- ``content``
            is the raw JSONL text (empty when absent).

        Raises:
            ValueError: If ``session`` is not a bare session id
                (anything but ``[A-Za-z0-9_-]`` could escape the
                transcript directory).

        """
        # validate the id at the boundary: it lands in file paths and globs
        if not _SESSION_CHARS.fullmatch(session):
            raise ValueError(f'Invalid session id: {session!r}')
        # resolve the provider's expected layout first
        path = self._transcript(session)
        if path is None or not path.is_file():
            # fallback discovery is security-gated on the session being
            # recorded for THIS node in the DB -- an ungated glob would serve
            # any session of the OS user, from any project; the query is
            # lazy, paid only on an expected-path miss
            if self._session_owned(session):
                path = self._transcript_fallback(session) or path
        # assemble the shape off the resolved path
        if path is None:
            return {
                'agent': self.name,
                'session': session,
                'path': None,
                'exists': False,
                'content': '',
            }
        if not path.is_file():
            return {
                'agent': self.name,
                'session': session,
                'path': str(path),
                'exists': False,
                'content': '',
            }
        return {
            'agent': self.name,
            'session': session,
            'path': str(path),
            'exists': True,
            # the file grows while the session runs, so a poll racing a write
            # can catch a torn multi-byte tail -- decode leniently rather than
            # fail the fetch on a transient, self-healing condition
            'content': path.read_text(encoding='utf-8', errors='replace'),
        }

    def _transcript(self: Agent, session: str) -> Optional[pathlib.Path]:
        """Hook for the provider's expected transcript layout.

        May return a not-yet-existing expected path (pollers wait).

        Override in a backend to name the provider's layout::

            def _transcript(self, session):
                sessions = pathlib.Path.home() / '.provider' / 'sessions'
                return sessions / f'{session}.jsonl'
        """
        raise self._not_implemented('transcript')

    def _transcript_fallback(self: Agent, session: str) -> Optional[pathlib.Path]:
        """Hook for last-resort transcript discovery.

        Default returns ``None``; only consulted behind the base
        ownership gate.

        Override in a backend to glob for a relocated transcript::

            def _transcript_fallback(self, session):
                sessions = pathlib.Path.home() / '.provider' / 'sessions'
                return next(sessions.rglob(f'*{session}.jsonl'), None)
        """
        return None

    def _session_owned(self: Agent, session: str) -> bool:
        """Return whether the session is recorded for this node's rows."""
        query = (
            'SELECT 1 FROM steps WHERE node = ? AND session = ?'
            ' UNION SELECT 1 FROM iters WHERE node = ? AND session = ?'
            ' LIMIT 1'
        )
        params = (self.node.branch, session, self.node.branch, session)
        rows = self.node.db.read(query=query, params=params)
        return bool(rows)

    def preflight(
        self: Agent,
        model: Optional[str] = None,
        *,
        register: Optional[Callable[[subprocess.Popen], None]] = None,
    ) -> Optional[str]:
        """Fail fast before a run.

        Checks the agent binary is on ``PATH``, fires ``on_preflight``,
        and delegates provider probes to ``_preflight``. Abort semantics
        stay with the caller.

        Args:
            model: The model the run will use, for provider probes.
            register: Handed a spawned probe process before the backend
                waits on it, so the supervising loop can record the
                probe's process group under its own marker; ``None``
                records nothing.

        Returns:
            A one-line summary of a provider probe that ran and passed,
            naming what it spent -- the probe lands on no step row, so
            the caller's log is where the spend is named -- or ``None``
            when no probe ran.

        Raises:
            RuntimeError: For an unsupported provider route, a missing
                binary, or a provider probe relaying the provider's own
                diagnostics.

        """
        # the bound route must be one the backend supports (None = native)
        if self.provider is not None and self.provider not in self.providers:
            supported_providers = ', '.join(self.providers) or 'none'
            raise RuntimeError(
                f'Unsupported provider: {self.provider!r}'
                f' (supported: {supported_providers})'
            )
        # the binary must be on PATH before anything spawns
        if shutil.which(self.parts[0]) is None:
            raise RuntimeError(f'{self.parts[0]} is not installed.')
        # fire the preflight event, then delegate provider probes to the hook
        self.on_preflight()
        return self._preflight(model, register=register)

    def _preflight(
        self: Agent,
        model: Optional[str],
        *,
        register: Optional[Callable[[subprocess.Popen], None]] = None,
    ) -> Optional[str]:
        """Hook for provider-specific probes. Default is a no-op.

        A backend that spawns a probe routes it through ``spawn`` (so a
        host's ``_spawn`` override covers it), calls ``register`` with
        the process before waiting on it, and returns a one-line summary
        of the passed probe naming what it spent. Override in a backend
        to relay provider diagnostics::

            def _preflight(self, model, *, register=None):
                probe = subprocess.run([*self.parts, 'auth'], check=False)
                if probe.returncode != 0:
                    raise RuntimeError('Provider is not authenticated.')
        """

    @classmethod
    def seed(
        cls: type[Agent],
        node_dir: pathlib.Path,
        *,
        parent_dir: Optional[pathlib.Path] = None,
        bundle_dir: Optional[pathlib.Path] = None,
        reset: bool = False,
        overwrite: bool = False,
    ) -> None:
        """Seed the per-node agent config dir.

        Creates the dir (wiping first on ``reset``), deploys every file
        the template bundle carries for this agent, copies the config
        file -- the bundle's copy wins over the parent node's live copy,
        which wins over the package seed, and an existing file is never
        overwritten -- symlinks skills, then delegates provider extras
        to ``_seed``. A backend without a package seed still gets its
        dir and skills link, just no config file. ``overwrite`` (a
        reseed) rewrites bundle-carried files over existing ones and
        nothing else: files the bundle lacks are left alone entirely --
        no parent or package fallback -- and the skills and auth
        symlinks stand.

        Args:
            node_dir: The node data directory to seed under.
            parent_dir: The parent node's data directory, when one
                exists.
            bundle_dir: The template bundle's ``agents/`` directory,
                when the node is seeded from a template.
            reset: Wipe the agent dir before seeding.
            overwrite: Rewrite bundle-carried files over existing ones
                and touch nothing else.

        """
        # recreate the agent dir (wiped first on reset)
        config_dir = node_dir / f'.{cls.name}'
        if reset and config_dir.exists():
            shutil.rmtree(config_dir)
        config_dir.mkdir(parents=True, exist_ok=True)
        # deploy the bundle's per-agent files first: the template beats the
        # parent's live copy, which stays the fallback for files the bundle lacks
        if bundle_dir is not None and (bundle_seed := bundle_dir / cls.name).is_dir():
            for path in sorted(bundle_seed.rglob('*')):
                if not path.is_file():
                    continue
                target = config_dir / path.relative_to(bundle_seed)
                # a live symlink (the auth link) is machinery: a copy
                # would write through it into the linked global store,
                # so it is never replaced
                if target.is_symlink():
                    continue
                # a directory at the target would swallow the copy
                # (shutil.copy copies INTO a directory, nesting the
                # file), so a template that turned a directory into a
                # file refuses loudly with the old record kept
                if target.is_dir():
                    relfile = path.relative_to(bundle_seed).as_posix()
                    raise ValueError(
                        f'Template agents/{cls.name}/{relfile} is a'
                        f' file, but the node holds a directory at'
                        f' .{cls.name}/{relfile}; remove the'
                        ' directory first.'
                    )
                # a symlinked intermediate directory would carry the copy
                # outside the node's agent dir -- refuse when the resolved
                # parent escapes it (the leaf symlink skip above keeps the
                # auth link untouched)
                if not target.parent.resolve().is_relative_to(config_dir.resolve()):
                    relfile = path.relative_to(bundle_seed).as_posix()
                    raise ValueError(
                        f'Template agents/{cls.name}/{relfile} would'
                        f' deploy outside .{cls.name}/ through a'
                        ' symlinked directory; remove the symlink'
                        ' first.'
                    )
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(path, target)
        # an overwrite ends here: files the bundle lacks are left alone
        # entirely -- no parent/package fallback, no relink, no provider extras
        if overwrite:
            return
        # prefer the parent node's config so children inherit its settings; fall
        # back to the package seed for a top-level node (parent has no agent config)
        source = None
        if cls.config_file:
            if parent_dir is not None:
                parent_config = parent_dir / f'.{cls.name}' / cls.config_file
                if parent_config.is_file():
                    source = parent_config
            if source is None:
                package_dir = pathlib.Path(__file__).parent.parent
                package_seed = package_dir / '_node' / 'agents' / cls.name
                if (package_seed / cls.config_file).is_file():
                    source = package_seed / cls.config_file
        # copy the config file (an existing one is never overwritten)
        if source is not None and not (config_dir / cls.config_file).exists():
            shutil.copy(source, config_dir / cls.config_file)
        # symlink skills so the agent can find them
        skills = config_dir / 'skills'
        if not skills.exists():
            skills.symlink_to('../skills')
        # delegate provider extras (auth links, inherited file copies)
        return cls._seed(node_dir, parent_dir=parent_dir)

    @classmethod
    def _seed(
        cls: type[Agent],
        node_dir: pathlib.Path,
        *,
        parent_dir: Optional[pathlib.Path] = None,
    ) -> None:
        """Hook for provider-specific seeding (auth links). Default no-op.

        ``parent_dir`` is the parent node's data directory, so a backend
        can carry files the inherited config references.

        Override in a backend to link shared credentials::

            @classmethod
            def _seed(cls, node_dir, *, parent_dir=None):
                link = node_dir / f'.{cls.name}' / 'auth.json'
                if not link.is_symlink():
                    link.symlink_to(pathlib.Path.home() / '.provider' / 'auth.json')
        """

    def on_call(
        self: Agent,
        message: Optional[str | list[str]] = None,
        *,
        logging_level: int = logging.INFO,
        **kwargs: Any,
    ) -> AgentCallEvent:
        """Handle agent call event.

        Fired when consumption of an invocation's stream begins.
        """
        event = AgentCallEvent(
            source=self,
            message=message,
            **kwargs,
        )
        self.log(event.description, logging_level)
        return event

    def on_call_success(
        self: Agent,
        message: Optional[str | list[str]] = None,
        *,
        logging_level: int = logging.DEBUG,
        **kwargs: Any,
    ) -> AgentCallSuccessEvent:
        """Handle agent call success event.

        Fired after an agent stream drains cleanly.
        """
        event = AgentCallSuccessEvent(
            source=self,
            message=message,
            **kwargs,
        )
        self.log(event.description, logging_level)
        return event

    def on_call_failure(
        self: Agent,
        message: Optional[str | list[str]] = None,
        *,
        logging_level: int = logging.WARNING,
        **kwargs: Any,
    ) -> AgentCallFailureEvent:
        """Handle agent call failure event.

        Fired when an agent stream fails.
        """
        event = AgentCallFailureEvent(
            source=self,
            message=message,
            **kwargs,
        )
        self.log(event.description, logging_level)
        return event

    def on_spawn(
        self: Agent,
        message: Optional[str | list[str]] = None,
        *,
        logging_level: int = logging.INFO,
        **kwargs: Any,
    ) -> AgentSpawnEvent:
        """Handle agent spawn event.

        Fired when an invocation is spawned.
        """
        event = AgentSpawnEvent(
            source=self,
            message=message,
            **kwargs,
        )
        self.log(event.description, logging_level)
        return event

    def on_action(
        self: Agent,
        message: Optional[str | list[str]] = None,
        *,
        logging_level: int = logging.INFO,
        **kwargs: Any,
    ) -> AgentActionEvent:
        """Handle agent action event.

        Fired when the agent invokes a tool.
        """
        event = AgentActionEvent(
            source=self,
            message=message,
            **kwargs,
        )
        self.log(event.description, logging_level)
        return event

    def on_session(
        self: Agent,
        message: Optional[str | list[str]] = None,
        *,
        logging_level: int = logging.INFO,
        **kwargs: Any,
    ) -> AgentSessionEvent:
        """Handle agent session event.

        Fired when a session id is captured or minted.
        """
        event = AgentSessionEvent(
            source=self,
            message=message,
            **kwargs,
        )
        self.log(event.description, logging_level)
        return event

    def on_record_session(
        self: Agent,
        message: Optional[str | list[str]] = None,
        *,
        logging_level: int = logging.INFO,
        **kwargs: Any,
    ) -> AgentSessionEvent:
        """Handle session record event.

        Fired by ``record_session`` with exactly the persisted values.
        """
        event = AgentSessionEvent(
            source=self,
            message=message,
            **kwargs,
        )
        self.log(event.description, logging_level)
        return event

    def on_record_cost(
        self: Agent,
        message: Optional[str | list[str]] = None,
        *,
        logging_level: int = logging.DEBUG,
        **kwargs: Any,
    ) -> AgentCostEvent:
        """Handle cost record event.

        Fired by ``record_cost`` with the settled figure that lands on
        the ledger.
        """
        event = AgentCostEvent(
            source=self,
            message=message,
            **kwargs,
        )
        self.log(event.description, logging_level)
        return event

    def on_budget(
        self: Agent,
        message: Optional[str | list[str]] = None,
        *,
        logging_level: int = logging.WARNING,
        **kwargs: Any,
    ) -> AgentBudgetEvent:
        """Handle agent budget event.

        Fired when the agent stops on its hard budget.
        """
        event = AgentBudgetEvent(
            source=self,
            message=message,
            **kwargs,
        )
        self.log(event.description, logging_level)
        return event

    def on_error(
        self: Agent,
        message: Optional[str | list[str]] = None,
        *,
        logging_level: int = logging.WARNING,
        **kwargs: Any,
    ) -> AgentErrorEvent:
        """Handle agent error event.

        Fired for each stream-borne error frame.
        """
        event = AgentErrorEvent(
            source=self,
            message=message,
            **kwargs,
        )
        self.log(event.description, logging_level)
        return event

    def on_preflight(
        self: Agent,
        message: Optional[str | list[str]] = None,
        *,
        logging_level: int = logging.INFO,
        **kwargs: Any,
    ) -> AgentPreflightEvent:
        """Handle agent preflight event.

        Fired before a preflight probe runs.
        """
        event = AgentPreflightEvent(
            source=self,
            message=message,
            **kwargs,
        )
        self.log(event.description, logging_level)
        return event


def seed_agents(
    node_dir: pathlib.Path,
    *,
    parent_dir: Optional[pathlib.Path] = None,
    bundle_dir: Optional[pathlib.Path] = None,
    reset: bool = False,
    overwrite: bool = False,
) -> None:
    """Seed every registered agent's config dir plus the neutral one.

    Args:
        node_dir: The node data directory to seed under.
        parent_dir: The parent node's data directory, when one exists.
        bundle_dir: The template bundle's ``agents/`` directory, when
            the node is seeded from a template.
        reset: Wipe each agent dir before seeding.
        overwrite: Rewrite bundle-carried files over existing ones and
            touch nothing else (a reseed).

    """
    # set up each agent dir -- seed its config and symlink in skills, recreated
    # each init and gitignored; a node's base agent may be overridden per step
    # (agent: frontmatter), so any node may run either agent
    for name in supported():
        resolve(name).seed(
            node_dir,
            parent_dir=parent_dir,
            bundle_dir=bundle_dir,
            reset=reset,
            overwrite=overwrite,
        )
    # an overwrite carries no neutral files, so the dir and its mount stand
    if overwrite:
        return
    # the neutral agents dir is not a provider: no config file, just the
    # skills mount (recreated with the same reset semantics)
    agents_dir = node_dir / '.agents'
    if reset and agents_dir.exists():
        shutil.rmtree(agents_dir)
    agents_dir.mkdir(parents=True, exist_ok=True)
    skills = agents_dir / 'skills'
    if not skills.exists():
        skills.symlink_to('../skills')


# ------ events


class AgentCallEvent(InitialEvent):
    """Emitted when consumption of an agent invocation's stream begins."""

    session: Optional[str]
    model: Optional[str]


class AgentCallSuccessEvent(TerminalEvent):
    """Emitted after an agent stream drains cleanly."""


class AgentCallFailureEvent(FailureEvent):
    """Emitted when an agent stream fails."""


class AgentSpawnEvent(Event):
    """Emitted when an invocation is spawned."""

    invocation: Invocation


class AgentActionEvent(Event):
    """Emitted when the agent invokes a tool.

    Observation only -- the subprocess executes its own tools, so there
    is no success/failure pairing.
    """

    tool: str


class AgentSessionEvent(Event):
    """Emitted when a session id is captured, minted, or recorded."""

    session: str
    model: Optional[str]


class AgentCostEvent(Event):
    """Emitted when a settled cost figure is flushed to the ledger."""

    cost: float
    final: bool


class AgentBudgetEvent(Event):
    """Emitted when the agent stops on its hard budget."""


class AgentErrorEvent(Event):
    """Emitted when a stream-borne error frame arrives."""

    error: str


class AgentPreflightEvent(Event):
    """Emitted before a preflight probe runs."""


# ------ helper functions


def _load_deployment_agents(root: pathlib.Path) -> None:
    """Load a tree's deployment hook file and register its agents.

    ``agents.py`` in the tree's user-node data dir is the cross-process
    injection channel: ``Agent`` subclasses exported via ``__all__``
    register by their ``name``, overriding the default backends but
    never an explicit ``register`` claim. Each tree is consulted once
    per process.
    """
    # consult each tree once per process; a recorded failure re-raises on
    # every later resolve, so a broken hook file never degrades silently to
    # the default backends after its first error
    if root in _LOADED:
        cached = _LOADED[root]
        if cached is not None:
            raise cached
        return
    _LOADED[root] = None
    hook_path = root / 'agents.py'
    if not hook_path.exists():
        return
    # NOTE: this executes arbitrary code from the tree's agents.py, so it is
    #   safe only for first-party trees -- node dirs are already trusted
    #   executable surfaces (setup.sh, skills)
    spec = importlib.util.spec_from_file_location('_agents', hook_path)
    module = importlib.util.module_from_spec(spec)
    # a tree that declares a subclass this environment cannot load must fail
    # naming the hook file, not with a bare import error
    try:
        spec.loader.exec_module(module)
    except Exception as e:
        error = RuntimeError(f'{hook_path}: {e}')
        _LOADED[root] = error
        raise error from e
    # register the exported Agent subclasses by their base command
    for export in getattr(module, '__all__', ()):
        target = getattr(module, export, None)
        if isinstance(target, type) and issubclass(target, Agent):
            if target.name not in _EXPLICIT:
                _AGENTS[target.name] = target
