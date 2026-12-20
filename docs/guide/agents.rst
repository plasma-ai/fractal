Agent Backends
==============

Every node runs a coding-agent CLI — its *agent* — headlessly inside the
iteration loop: fractal assembles the prompt, spawns the agent as a
subprocess in the node's worktree, parses its output stream, and records
the session, model, and cost on the step's database row. Which agent runs,
over which provider route, with which model and reasoning effort, is node
configuration — and each of the four axes can be overridden per step.

These backends ship built in:

.. list-table::
   :header-rows: 1
   :widths: 12 22 18 14 12 16

   * - Agent
     - CLI
     - Per-node config file
     - Provider routes
     - Forks sessions
     - Enforces step budget
   * - ``claude``
     - Claude Code
     - ``settings.json``
     - ``openrouter``
     - yes
     - yes
   * - ``codex``
     - Codex CLI
     - ``config.toml``
     - ``openrouter``
     - no
     - no
   * - ``agy``
     - Antigravity CLI
     - —
     - —
     - no
     - no
   * - ``grok``
     - Grok Build CLI
     - ``config.toml``
     - —
     - yes
     - no
   * - ``muse``
     - Muse
     - —
     - —
     - no
     - no
   * - ``opencode``
     - opencode
     - ``opencode.json``
     - —
     - yes
     - no
   * - ``omp``
     - Oh My Pi
     - ``config.yml``
     - —
     - yes
     - no

Each backend keeps a per-node config directory at ``<node_dir>/.<name>/``
(``.claude``, ``.codex``, ...) holding the config file above, seeded at
``fractal node init`` — a child inherits its parent's live copy, falling
back to the package seed. Editing that file steers the agent's own
settings (permissions, default model) for this node only. The agent's
stderr from the latest launch streams to ``<node_dir>/<name>.err``, with
durable per-failure snapshots under ``<node_dir>/tmp/err/``.

Selecting agent, provider, model, and effort
--------------------------------------------

Four node config keys drive the selection (see :doc:`/configuration` for
the full key reference):

``agent``
   The full agent command. The first word names a registered backend and
   must be an executable on ``PATH``; any extra words are spliced into
   every invocation (e.g. ``claude --some-flag``). Commands split on
   whitespace only — quotes and backslashes are rejected. Default:
   inherited from the nearest ancestor node.

``provider``
   Provider route for the agent (``openrouter``). Unset means the
   vendor-native endpoint. Inherited from the nearest ancestor when
   unset; backends with no route axis (``agy``, ``grok``, ``muse``,
   ``opencode``, ``omp``) ignore the key entirely, so a routed ancestor never
   mis-routes them.

``model``
   Model id, passed to the agent CLI's model flag. Default: none — the
   agent then runs on its own config-file default (fractal records that
   model on the step row but does not pass it on the command line). A
   routed ``claude`` is the exception: see the openrouter route below.

   A pin is honored or the step fails loudly. The stream driver records
   every model the agent's stream names; when a completed launch's record
   does not carry the pin (a gateway slug such as ``anthropic/<id>``, a
   bare-word alias such as ``opus``, and a dated snapshot all match the
   id they resolve to — a truncation, variant suffix, or version bump
   does not), the loop prints ``WARNING: model drop on <step> — pinned
   <model> but <served> served the step``, records a ``model_drop`` event
   with the step's lineage, marks the attempt's step row ``model drop
   (served <served>)``, and re-dispatches the step once. If the
   re-dispatch also serves off-pin, or cannot run (the deadline is spent,
   or a stop or spend ceiling intervenes), the iteration fails with
   ``model drop (served <served>, pinned <model>)`` — never a clean
   completion over wrong-model output. The node is not killed: the loop
   moves on and repeats a warning at the next iteration's start while the
   drop stands unresolved. The iteration row records the model that
   actually served when every step's recorded model agrees (otherwise it
   keeps the pin), and ``fractal node list`` composes ``model drop`` into
   the node's ``detail`` column while the newest iteration carries an
   unresolved drop (see :doc:`/cli/node`). A step with no pin — no
   ``model`` key and no ``model:`` frontmatter — is never flagged.

``effort``
   Reasoning-effort level, passed through unvalidated to the backend's
   effort flag — an unknown level surfaces as the agent's own error.
   Default: none.

A pin reaches the agent only through its flag or the agent's own config
file, never through the ambient environment: fractal unsets
``CLAUDE_EFFORT``, ``CLAUDE_CODE_EFFORT_LEVEL``, and
``CLAUDE_CODE_SUBAGENT_MODEL`` from the environment of every agent launch
(loop steps and ``fractal node chat`` alike), so an effort or sub-agent
model setting exported in the shell that runs ``fractal node start`` never
overrides a node's or step's pin. The seeded node ``settings.json`` sets
none of them either.

Set them at init or retune them between runs:

.. code-block:: console

   $ fractal node init parser --agent codex --provider openrouter \
         --model openai/gpt-5.3-codex --effort high
   $ fractal node config set model=openai/gpt-5.3 effort=medium

The loop binds all four when it boots, so a config edit lands on the next
``fractal node start``. Mid-run, the steering surface is step frontmatter:
step files are re-read every iteration, and the ``agent:``, ``provider:``,
``model:``, and ``effort:`` keys override the node config for that step
alone (see :doc:`/guide/loop` for the frontmatter contract). A per-step
agent or provider override is validated at that step's launch — registered
backend, binary on ``PATH``, supported route — and a failed validation
fails the step, never the run.

Each backend spells the effort flag its own way; fractal translates:

.. list-table::
   :header-rows: 1
   :widths: 20 40

   * - Agent
     - Effort flag
   * - ``claude``
     - ``--effort``
   * - ``codex``
     - ``-c model_reasoning_effort="<level>"``
   * - ``agy``
     - ``--effort``
   * - ``grok``
     - ``--reasoning-effort``
   * - ``muse``
     - ``--reasoning-effort``
   * - ``opencode``
     - ``--variant``
   * - ``omp``
     - ``--thinking``

Backend requirements
--------------------

claude
~~~~~~

Requires the ``claude`` binary (Claude Code CLI) installed and
authenticated. Each launch runs ``claude -p`` with the prompt on standard
input, so a process listing on the host shows the launch flags, the session
id, and the ``--settings`` JSON, never the prompt. ``claude`` runs on the
user's own config home
(``~/.claude``, or ``$CLAUDE_CONFIG_DIR``) — fractal never touches its
auth or session storage. The node's ``settings.json`` rides the
``--settings`` flag and outranks worktree and user settings, so per-node
permissions, model, and environment live there. Each launch passes the
file composed with a ``claudeMdExcludes`` list and leaves the file itself as
written: Claude Code loads the instruction files (``CLAUDE.md``,
``CLAUDE.local.md``, ``.claude/CLAUDE.md``, ``.claude/rules/``, and
``AGENTS.md``) of every directory above its working directory and the
user's own ``CLAUDE.md`` and rules in its config home, and the list excludes
each of them. A node's session reads only its worktree's own instruction
files, never the main checkout's, a parent directory's, or the user's; a
node with no ``settings.json`` of its own passes the excludes alone. Claude
Code cannot exclude an organization's managed ``CLAUDE.md``, which still
loads.

By default each launch also passes ``--setting-sources project,local`` and
``--strict-mcp-config``, so a node's session loads the worktree's project
and local settings and the node's own, and no MCP server. The user's own
settings (``~/.claude/settings.json``: permissions, hooks, plugins, model
and effort defaults), user skills, MCP servers, claude.ai connectors, and a
project's ``.mcp.json`` servers stay out, and a node runs the same on any
host. The model and effort defaults fractal records for a step read the
same sources. A host whose nodes need the user's configuration (an
``apiKeyHelper`` or a provider ``env`` in the user's settings, say) sets
the ``user_settings`` config key, which drops both flags (see
:doc:`/configuration`), or moves what nodes need into the template's
``agents/claude/settings.json``.

``claude`` reports its own USD spend; on a resumed session the figure
counts on from the total Claude Code saved for the session, which fractal
takes off, so each step books its own spend. It is the only backend that
enforces the per-step budget cap in-flight (the loop passes
``--max-budget-usd``; a budget stop is a clean stop, not a failure).
Supports the ``openrouter`` route.

codex
~~~~~

Requires the ``codex`` binary (Codex CLI) installed and logged in. Each
launch passes ``-`` as the prompt argument and feeds the prompt on standard
input, so a process listing on the host shows the launch flags and the
worktree path or thread id, never the prompt. Each
node's ``.codex`` directory serves as its ``CODEX_HOME``, with
``auth.json`` symlinked to the global home (``~/.codex``, or
``$CODEX_HOME`` when set in the launching environment) — credentials
are shared, never copied, and token refreshes update the global file.
Cost is token-priced from the pricing cache: spend is priced at the served
model the session log names, and a cost cap requires a configured model with
a pricing entry. Token counts come from the session log under the node's
``.codex`` home, read once the process exits, so a resumed thread's step
records its own tokens, and a sub-agent thread the turn spawns or drives is
summed from its own log at its own served model, so the step's cost includes
its children's spend while the step's model stays the parent's; a log that
cannot be bound to the step's process, a child log the window cannot bind to
the turn, or a log from ``codex`` older than 0.153, which carries no
per-response usage, records no cost and logs the reason. A step ``codex``
ends non-zero — a request refused because the model is at capacity, a
crash, or a kill — is priced from the same logs by their cumulative token
counters: the thread counter's growth since the launch, plus each sub-agent
log's, at their own served models, so a failed attempt counts toward the
node's spend and its cost caps. A refused request is not billed; a request
still in flight when ``codex`` died is in no counter, so the step books what
was recorded, marked partly unpriced, or no cost when nothing was.
``codex`` sessions (threads) cannot be forked — resume them in place
instead. When an explicit model is configured, ``fractal node start`` runs a
bounded probe invocation before the run, because some accounts reject models
the pricing table can price — a rejection relays ``codex``'s own diagnostic.
Supports the ``openrouter`` route.

agy
~~~

Requires the ``agy`` binary (Antigravity CLI) installed and signed in: run
``agy`` interactively once, or use a ``GEMINI_API_KEY`` with
``modelProvider`` set to ``gemini``, or Application Default Credentials. agy
runs on the user's own settings and conversations under ``~/.gemini`` and
its login in the OS keyring, shared with interactive agy sessions. It has no
variable that relocates them per node, so fractal sets no environment for
it, and there is no per-node config file; node pins travel as flags. agy
still reads the user's own ``settings.json``, so a deny rule or sandbox set
there applies to nodes too. Each launch runs
``agy --input-format stream-json --output-format stream-json`` and writes
the prompt to standard input as one user frame, so a process listing shows
the launch flags and the conversation id, never the prompt.
``--dangerously-skip-permissions`` approves every tool call, and
``--mode accept-edits`` keeps commands out of agy's own terminal sandbox,
which its default ``auto`` mode applies on some accounts only: the same
unattended posture as every other backend, with the worktree (not a
sandbox) as the isolation boundary, so only launch agy nodes whose task you
would trust unsupervised. agy mints the conversation id, ``--conversation``
resumes it in place, and conversations cannot be forked. agy starts a new
conversation when it cannot find the one a resume names, so a resumed step
whose stream names another conversation fails, naming both. agy's stream
carries token counts but no dollar figure, so steps record no cost, and
every cost cap on an agy node is refused, as for muse (see `Costs`_). The
stream never names the model that served, so a pinned agy step is never
flagged for a model drop.

grok
~~~~

Requires the ``grok`` binary (Grok Build CLI). Each node's ``.grok``
directory serves as its ``GROK_HOME``, with ``auth.json`` symlinked to the
global home (``~/.grok``, or ``$GROK_HOME`` when set in the launching
environment); an ``XAI_API_KEY`` in the environment is picked up as well.
``grok`` reports its spend on the stream's final frame — trusted as-is,
since subscription/pool models have no pricing-table entry — with token
pricing only as a fallback, so a run with a ``grok`` step refreshes a price
table older than a day at run start. ``grok`` reports no tool activity on its
stream and suppresses reasoning output, so a quiet pane during a ``grok``
step is normal.

muse
~~~~

Requires the ``muse`` binary (Muse) installed and logged in. muse runs
on the user's own config, login, and session store (its XDG config and
data homes, ``~/.config/muse`` and ``~/.local/share/muse`` by default),
shared with interactive muse sessions as claude nodes share
``~/.claude``. Fractal sets no environment for it: muse reads only the
generic XDG homes, which git, gh, and uv read too, so relocating them
per node would hide those tools' user config from every muse step.
There is no per-node config file; node pins travel as flags. Runs
headlessly as
``muse exec --json --yolo``: ``--yolo`` disables approval and muse's
own sandbox and trusts the worktree, so every tool call is
auto-approved — the same unattended posture as every other backend,
with the worktree (not a sandbox) as the isolation boundary, so only
launch muse nodes whose task you would trust unsupervised, preferably
on a sandboxed or disposable host. Fractal mints the session id and
stamps it on the step row; ``muse exec --session-id`` adopts it, and a
later exec with the same id resumes the session in place. ``muse``
sessions cannot be forked — resume them in place instead. muse's
stream carries per-model token totals but no dollar figure (the totals
ride the session transcript; the ledger has no token column and persists
none of them), so steps record no cost. That matches a subscription
login; a pay-as-you-go login (an API key) spends real money per token,
which fractal neither records nor caps. Every cost cap on a muse node is
refused
instead of arming a ceiling that could never trip (see `Costs`_) — bound
muse nodes with iteration and time caps.

opencode
~~~~~~~~

Requires the ``opencode`` binary. The node's ``opencode.json`` is passed
via ``OPENCODE_CONFIG``; provider API keys (``OPENROUTER_API_KEY``,
``ANTHROPIC_API_KEY``, ...) are auto-detected from the environment.
Runs headlessly with ``--auto``, so every permission is auto-approved.
Cost is self-reported per internal step and accumulated. Sessions persist
in opencode's own central database, so there is no per-session transcript
file to inspect.

omp
~~~

Requires the ``omp`` binary (Oh My Pi). The node's ``.omp`` directory
serves as its ``PI_CODING_AGENT_DIR`` — config (``config.yml``),
credentials, and session files all live there. Runs headlessly with
``--yolo``, so every tool call is auto-approved; provider keys ride the
environment. Cost is self-reported per turn and accumulated.

The openrouter route
--------------------

``claude`` and ``codex`` can be routed through OpenRouter instead of their
vendor-native endpoints: set ``provider`` to ``openrouter`` (or
``provider: openrouter`` on a single step). The route authenticates on
``OPENROUTER_API_KEY`` alone — export it in the shell that runs
``fractal node start``, which forwards it into the node's tmux session; a
missing key fails preflight and any later launch. Model ids on the route
are OpenRouter slugs, author-prefixed: ``openai/gpt-5.3-codex``,
``anthropic/claude-sonnet-4.6``.

A routed ``claude`` with no ``model`` set does not fall back to the model
in its ``settings.json``: fractal pins ``anthropic/claude-sonnet-4.6``
through ``ANTHROPIC_MODEL`` for that invocation (the process environment
outranks the settings file), so set ``model`` explicitly to run anything
else on the route. Every routed ``claude`` launch also points the
opus/sonnet/haiku/fable default slots at OpenRouter's
``~anthropic/claude-*-latest`` aliases, so ``best`` and subagent
references keep resolving.

Routed ``claude`` prices spend from the stream's token usage through the
pricing cache instead of recording the CLI's own figure — a slug the cache
cannot price records no cost at all, never a wrong figure.

Preflight
---------

Before its first iteration, a run fails fast when the node cannot
possibly work:

- under a cost cap, every token-priced step's effective model must be in
  the price table (the first gap names its step), and no step may run an
  agent that records no dollar cost (``agy``, ``muse``);
- the agent binary must be on ``PATH``;
- an ``openrouter``-routed node must have ``OPENROUTER_API_KEY`` set;
- ``codex`` with an explicit model runs its acceptance probe, and a probe
  that passes is logged with its token usage and the figure the model's
  rates put on it (``=== Preflight: codex probe passed ... ===``) and booked
  as a ``preflight`` event carrying the same line, so ``node activity``
  keeps it — paid inference that lands on no step row and, events carrying
  no cost, counts toward no cap;
- a run whose agent prices from tokens needs the pricing cache — a stale
  cache warns and is used, a missing cache that cannot be fetched aborts;
- a run with a native ``claude`` step refreshes a pricing cache older than
  a day, since a launch that ends without its own cost figure is priced
  from it — a failed fetch only warns, and the run goes on.

A failed preflight on a fresh or continued start records the run as
``exited`` with the reason. On ``fractal node resume`` the paused run is
preserved instead: the node stays ``paused``, the reason lands on a
``pause`` event (``resume preflight failed: <reason>``), and a later
resume in a fixed environment re-adopts the run. Steps that override the
agent or provider re-validate at their own launch.

A kill or retire that lands during the probe stands the boot down as that
terminal — the run row names it (``killed before boot``) rather than the
probe, and a resume boot records no ``pause`` event over it.

The ``codex`` probe leads its own process group, recorded in the node's
``.step_pgid`` for the probe's lifetime so ``kill`` reaps it by the same
handle as a step; a probe that does not answer within the preflight
timeout is cancelled — TERM, a short grace, then KILL on the probe's whole
process tree. The probe is a paid invocation — one short turn at the
configured model — and its spend stays off the ledger: it lands in no step
row, so the run's recorded spend and every cost cap leave it out.

Costs
-----

Every step row carries the spend the backend reported. Cost-reporting
backends flush each figure as it arrives — a killed or timed-out step
keeps the last figure recorded — while ``codex`` prices the whole
invocation once its process exits: a clean exit from the per-response usage
in its session log, and a failed or killed step from the growth of the log's
token counters. A ``claude`` step that ends without its result frame
is priced again from Claude Code's own session transcript and the
transcripts it keeps for the session's sub-agents, a workflow's included:
each reply written during the launch counts at its final token usage and
its own model, and the sum replaces the streamed figure when it is higher.
A reply the loop ends at the output cap counts at the usage the stream
recorded for it, since the kill can beat Claude Code's own write. A
``claude`` step whose result frame did name its cost is checked the same
way for spend after it: the replies Claude Code's background sub-agents
complete after the result are added to the result's figure. The figure is
priced from recorded usage rather than Claude's own bill, with one-hour
cache writes at their own rate; with no readable transcript the step
keeps the streamed figure (or none) and the agent logs why. A ``claude``
launch that resumes a session (a continuous step, a steer, a SYNC) gets a
result figure that counts on from the session's earlier spend: Claude Code
saves the session's running total to its transcript as each launch exits
and restores it on resume. Before the launch spawns, fractal reads the
latest saved total and books the result less it. When the session's
transcript cannot be found, the total cannot be read, or it is above the
figure, the figure is refused and the step is priced from its transcript
as a killed step is. Read spend with the cost commands (full surfaces in
:doc:`/cli/node`):

.. code-block:: console

   $ fractal node cost spent parser
   $ fractal node cost remaining parser
   $ fractal node cost breakdown parser

From the user's point of view:

- **Cost is recorded, never estimated.** A step whose backend reported no
  figure stores no cost, and readers treat that as *unknown* — never $0.
  A step that ended abnormally (any status other than ``completed``) with
  a session on its row but no figure flushed is marked ``unpriced`` in
  its row metadata; a figure that flushes later strips the marker. A step
  that completed with no reported figure stores no cost and carries no
  marker, unless its record is known to leave spend out (its result figure
  refused, say), which marks it ``unpriced`` too. ``cost spent`` and
  ``cost breakdown`` disclose on stderr how many ended steps carry no
  recorded cost, marked or not.
- **A step missing part of a reply's spend is partly unpriced.** When a
  ``claude`` launch dies with a reply in flight, or a sub-agent's last
  line was written before its reply completed, the record leaves part of
  a reply's spend out: the step books what was recorded, with no
  estimate for the missing part, its row's metadata gains
  ``; partly unpriced``, and the loop prints a ``Warning:`` line. A
  resumed ``claude`` step whose result figure was refused is marked the
  same way, since its transcript's figure stands in for the result's. So
  is a ``claude`` step whose stream showed a sub-agent still running
  after the result when none of that later spend could be priced (its
  transcript missing or unreadable, or its model unpriced). So is a
  ``claude`` step whose record holds a reply on a model with no price:
  that reply drops out of the figure, and the other replies still count.
  So is a ``claude`` step with a reply that searched the web: the step
  books the reply's tokens, but not the per-search fee. So is a
  ``claude`` step with a reply billed above its model's listed rates,
  since the step books it at the listed rates: a reply served in the ``us``
  inference geography, one served in fast mode, or one whose prompt is
  above a long-prompt threshold the price table names for its model.
  ``cost spent`` and ``cost breakdown`` disclose how many such steps
  their sums count at recorded spend. A launch killed while a tool runs,
  or a workflow sub-agent ending on its structured output, is whole;
  past a result frame only what follows the result counts. A ``codex``
  step that ends non-zero is marked the same way when its session log, or
  a sub-agent's, ends on a request in flight; a request refused at
  capacity is not billed and leaves the step whole.
- **The figure's source varies by backend.** ``claude`` (native),
  ``grok``, ``opencode``, and ``omp`` report their own spend on the
  stream; ``codex`` — and ``claude`` behind ``openrouter`` — are priced
  from token counts against the pricing cache
  (``~/.fractal/pricing.json``, LiteLLM's public price table, fetched at
  run start and refreshed daily during long runs); ``agy`` and ``muse``
  report no dollar figure at all, so their steps record no cost.
- **Only claude enforces the per-step cap in-flight.** The loop enforces
  ``max_cost`` and ``max_iter_cost`` between launches for every backend,
  but ``max_step_cost`` is a hard limit only for ``claude``
  (``--max-budget-usd``) and warn-only everywhere else. Budget semantics
  are covered in :doc:`/guide/loop`.
- **A cost cap requires trackable spend.** On a token-priced or routed
  agent the model must be set and present in the pricing table, or the
  run aborts at preflight naming the step; a step file edited mid-run to
  such a model fails at launch with a specific error. On ``agy`` and
  ``muse``, which record no dollar figure at all, every cost cap is refused:
  ``node init``, ``node update`` and ``node config set`` refuse the cap, a
  capped node cannot spawn an agy or muse child (its children must each set
  ``--max-cost``), ``node start`` refuses a cap written into the config by
  hand, the run aborts at preflight on such a step, and a cap armed mid-run
  fails the next such step at launch.

Sessions and transcripts
------------------------

Every step row records the agent, model, and session id that ran it; in a
continuous node the steps of one iteration resume a single session per
agent, and the iteration row carries it too. These are real provider
session ids — they can be resumed or forked outside the loop.

``fractal node chat`` is the user surface: send one prompt to a node's
agent and stream the reply.

.. code-block:: console

   $ fractal node chat parser "what is blocking the tests?"

By default the chat runs a fresh session. Options:

``--session <id>``
   Fork a recorded session (a ``session`` value off a step or iteration
   row) instead of starting fresh.

``--current``
   Fork the node's current loop session (excludes ``--session`` and
   ``--resume``).

``--resume``
   Continue ``--session`` in place instead of forking it.

``--model <name>``
   Model override (default: the node's configured model).

``--path <dir>``
   Worktree directory (default: ``.``).

The resulting session id is echoed to stderr as ``session: <id>``, so the
thread can be continued with ``--session <id> --resume``. A chat records
nothing in the database — it never disturbs the node's rows or budgets.
The reply's closing line shows the turn's own cost: a resumed or forked
``claude`` session's result figure counts on from the total Claude Code
saved for the session, which the chat takes off as the loop does (``$?``
when that total cannot be read).
Because ``codex``, ``agy``, and ``muse`` cannot fork, ``--current`` and the
forking ``--session`` form fail on their nodes; continue such a thread with
``--session <id> --resume``.

For direct inspection, each backend persists transcripts in its own
layout:

.. list-table::
   :header-rows: 1
   :widths: 14 60

   * - Agent
     - Transcript location
   * - ``claude``
     - ``~/.claude/projects/<dashed-worktree-path>/<session>.jsonl``
       (under ``$CLAUDE_CONFIG_DIR`` when set)
   * - ``codex``
     - ``<node_dir>/.codex/sessions/<y>/<m>/<d>/rollout-*-<session>.jsonl``
   * - ``agy``
     - none — conversations are databases under
       ``~/.gemini/antigravity-cli/conversations``
   * - ``grok``
     - ``<node_dir>/.grok/sessions/<encoded-worktree-path>/<session>/events.jsonl``
   * - ``omp``
     - ``<node_dir>/.omp/sessions/*/*_<session>.jsonl``
   * - ``muse``
     - ``~/.local/share/muse/sessions/<y>/<m>/<d>/<session>/session.jsonl``
       (under ``$XDG_DATA_HOME/muse`` when set)
   * - ``opencode``
     - none — sessions live in opencode's central database

There is no transcript CLI command: programmatic access goes through the
library surface (`fractal.core.agent.Agent.transcript`, fronted by
`fractal.core.session.Sessions`) in :doc:`/api`.

Adding a backend
----------------

A backend is one implementation module — invocation argv, stream parser,
transcript layout, capability attributes — registered by name in the
`fractal.core.agent` registry, alongside the built-in
``fractal/impl/{claude,codex,agy,grok,muse,opencode,omp}.py`` modules. An embedding
application registers in process with `fractal.core.agent.register`; a
tree can also carry an ``agents.py`` hook file in its root node's data
directory, whose exported `fractal.core.agent.Agent` subclasses register
by their ``name`` in every fractal process that touches the tree. A hook
file that fails to load fails every agent lookup in the tree, naming the
file: ``node start`` and ``resume`` refuse before they change anything,
and a loop that meets it at boot aborts on record, as for a bad
``config.json`` value. The base-class contract is documented in the API
reference under :doc:`/api`.
