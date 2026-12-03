# Changelog

All notable changes to this project are documented in this file. The format is
based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions
follow a `major.minor.patch` scheme: while the project is young, minor releases
may include breaking changes, each listed under a Breaking heading.

## [Unreleased]

### Breaking

- `Invocation` carries a claude or codex prompt in its new `stdin` field, and
  its argv no longer holds the prompt (see Fixed). A host `_spawn` override that
  delegates to `super()._spawn` keeps working. One that builds `Popen` itself,
  or an executor a host ships the invocation to, launches those agents with no
  prompt: feed the `stdin` text on the process's standard input.

### Added

- An `agy` agent backend (Antigravity CLI): nodes can run `agy` headlessly with
  its stream-json input and output (`fractal init --agent=agy`). The prompt
  rides standard input, never the command line. agy runs on the user's own
  settings, login, and conversations under `~/.gemini`, shared with interactive
  agy sessions. agy mints the conversation id; conversations resume in place and
  cannot be forked, and a resume that agy runs in a different conversation (it
  starts a new one when it cannot find the id) fails the step naming both.
  Launches pass `--dangerously-skip-permissions --mode accept-edits`, so every
  tool call is approved and commands run outside agy's own sandbox, as with
  every other backend. agy's stream carries token counts but no dollar figure,
  so agy steps record no cost and every cost cap on an agy node is refused, as
  for muse. Conversations are databases, not files, so there is no transcript to
  read.
- A `muse` agent backend (Muse Code): nodes can run `muse exec --json --yolo`
  headlessly with fractal-minted session ids (`fractal init --agent=muse`). muse
  runs on the user's own config, login, and session store, shared with
  interactive muse sessions; sessions resume in place and cannot be forked.
  muse's stream carries per-model token totals but no dollar figure, so muse
  steps record no cost (pay-as-you-go spend on an API key is real but neither
  recorded nor capped), and a cost cap on a muse node is refused (at init, on a
  retune, on `node config set`, at launch, at preflight, and at each step)
  instead of arming a ceiling that could never trip; a capped node cannot spawn
  a muse child — bound muse nodes with iteration and time caps.

### Fixed

- A claude or codex node receives its prompt on standard input instead of as a
  command-line argument, so a process listing on the host (`ps`) shows none of
  it: any node that listed processes could read every running node's prompt. The
  listing still shows the launch flags, the session or thread id, the worktree
  path, and claude's `--settings` JSON.
- A run whose spend crosses into its `reserve_budget` during an iteration's last
  step runs one more iteration, entirely in reserve mode and without the `sleep`
  or `interval` wait, before it ends: the run ended at that iteration's boundary
  with no step having run the wind-down instructions. It still ends at once when
  spend has reached `max_cost` or no further iteration can start.
- In the cockpit, `tab` and `shift+tab` step the message composer's field cursor
  — ending an edit, or committing an open picker's highlighted option, on the
  way — and do nothing elsewhere: the keys moved keyboard focus into a compose
  field instead, so the field cursor stayed put and the next keys typed into a
  field the cockpit was not editing.

## [1.4.0] - 2026-10-25

### Breaking

- A child node's `fractal commit --init` baseline carries only the node's own
  seed (its data dir under `.fractal/`) and init's `.gitattributes` edit, and
  refuses any other change by name before staging. A child init commit that
  carries material copied into the child's tree, as the 1.3.0 node skill taught,
  now fails: commit that material with an ordinary `fractal commit` from the
  child's worktree after the init commit, which runs the lint the baseline
  skips. The user node's baseline still commits the project wiki and, when the
  project has one, its `.fractal/.settings.json`.
- A template whose `steps/`, `scripts/`, or `skills/` carries a file the commit
  never stores refuses at `node init` and `node reseed`, naming each such file
  and the record suffixes, and `node diff` refuses it the same way instead of
  reporting the file missing from the node. Only non-hidden text records with
  those suffixes (`.md`, `.sh`, `.py`, `.json`, `.toml`, ...) commit from a
  node's folder, so a suffix-less `scripts/run` or a skill's `helper.js` would
  deploy, never commit, and be missing from every clone. An existing template
  carrying such a file now refuses: rename the file with a record suffix, or
  keep it outside the node folder.
- A node's agents and its `setup.sh` run without a `VIRTUAL_ENV` (see Fixed),
  where 1.3.0 exported the repo's `.venv` or, with none, the launching shell's
  venv. With no repo `.venv`, a venv activated outside the repo no longer
  reaches `uv pip`: a `setup.sh` or an agent command running `uv pip install`
  finds no environment and fails, and each iteration whose `setup.sh` fails is
  skipped. `pip` and every CLI on `PATH` still resolve from that venv. Pass
  `uv pip` the venv's interpreter (`--python <venv>/bin/python`), or use `pip`.
- A node's Claude session loads the worktree's project and local settings, the
  node's own `settings.json`, and no MCP server, and none of the instruction
  files above its worktree or in the user's config home (see Changed). The
  user's own settings (`~/.claude/settings.json`: permissions, hooks, plugins,
  model and effort defaults), user skills, MCP servers, claude.ai connectors,
  and a project's `.mcp.json` servers stay out of every node. A host whose nodes
  rely on them, such as an `apiKeyHelper` or a provider `env` in the user's
  settings, runs `fractal node config set user_settings=true` from the main
  checkout to opt the whole tree back in, or moves what nodes need into the
  station's `agents/claude/settings.json`. Instructions a node needs belong in
  the project's own `CLAUDE.md` or the node's charter.
- `fractal node merge` refuses an untracked file under the project wiki, or in
  another wiki folder whose indexes it refreshes, naming the file (see Fixed):
  the refresh would index it into the squash commit, where its row dangles in
  every clean checkout. 1.3.0 merged past it. Commit the file or move it aside,
  and merge again. A wiki declared at the worktree root (a tracked
  `.wiki/settings.json` there) refuses every merge: declare it in a folder
  instead.
- A scoped node's `fractal commit` refuses a tracked file moved (`git mv`) into
  its scope from outside it, naming the old path (see Fixed); 1.3.0 committed
  the move, and with it a deletion outside the scope. Copy the file instead of
  moving it, or commit the move with `--ignore-scope` when the deletion is
  meant.
- `fractal node cost remaining`, `spent`, and `breakdown` exit 2 on a `--run`,
  `--iter`, or `--step` id that is not the target's own (see Fixed): another
  node's id refuses with `Run N belongs to '<owner>', not '<target>'.`, and an
  id no row carries with `No run N is recorded.` 1.3.0 answered both in the
  target's name, so a script reading a child's run from the parent fails: name
  the owning node, as in `fractal node cost spent <child> --run=N`.
- `fractal pause` and `fractal node pause` refuse a `--reason` of `parked`, or
  one starting with `via pause latch` or `resume preflight failed:`, which 1.3.0
  accepted (see Fixed): give the pause another reason.
- Every loop boot refuses an `OFFLINE_MODE` that holds a value other than `true`
  or `false` (case-insensitive, whitespace stripped; empty or unset reads as
  online), aborting on record (see Added): a start or continue ends `exited`
  with the reason on its run, and a resume stays paused. 1.3.0 never read the
  switch, and the `wiki` tool reads it only at `wiki init` and `wiki config`, so
  a host whose `OFFLINE_MODE` holds another value now has every boot refuse. Set
  it to `true` or `false`, or unset it.

### Added

- `fractal node status` reads `idle (starting)` for a node in its boot window:
  between `start` and the loop's `active` stamp after preflight, while its loop
  runtime is already live. `fractal node list` carries the qualifier as a
  `starting` detail and adds a `starting` column to every row: true only in that
  window, false otherwise, and null when the listing could not look (tmux gave
  no answer for a node that records no runtime of its own). The plain listing
  keeps the stored `idle` status, and `--live` keeps reading the row as `active`
  so drains still wait for it. The stored status stays `idle`. A boot whose
  `active` stamp fails says so and names the status the node keeps for the run:
  `idle (starting)` for a start, `paused` for a resume.
- A no-progress watchdog for Claude steps: 30 minutes of the agent's own idle
  time, counted only while it holds control (paused while a tool runs, while it
  thinks, after its turn ends while Claude Code waits on background work, and
  through an API retry's backoff), marks the launch stuck exactly like a
  thinking cap — the first steers the step, a second stalls it — with the step
  row naming which trigger fired. Codex is not watched.
- The steer for a Claude step stuck at a thinking cap (see Fixed) runs one
  effort level lower: a `max` step's steer runs at `xhigh`, an `xhigh` step's at
  `high`. The step's effort is its `effort:` frontmatter, else the node's
  `effort`, else Claude's own `effortLevel`. The lowered level lasts only for
  the steer, the steer's row records it in its `effort` column, and the pane
  prints `(effort xhigh -> high for the steer)`. By default Claude never lowers
  below `high`, and a step at or below that floor, or at a level off the ladder,
  steers at its own effort. The no-action watchdog's steer keeps the effort, and
  Codex never lowers. A project can set an agent's levels and floor with a new
  `effort_ladder` key in `<project>/.fractal/.settings.json`, read from the
  tree's root branch at each start or resume. A ladder with a bad shape refuses
  wherever the file is read. `fractal node start` (with or without
  `--continue`), `fractal node resume`, and `fractal resume` refuse an invalid
  ladder (a bad shape, an unregistered agent, or the agent's own levels out of
  order) before they change anything, naming the setting, its file, and its
  fault; a resume checks every node it would relaunch. A ladder committed after
  that check aborts the loop's boot on record: a start or continue ends `exited`
  with the reason on its run, and a resume stays paused for the next resume.
- `fractal node merge` lands a paused node's committed work into its merge
  target without leaving `paused`: the run, iteration, and step rows stay open
  for `fractal node resume`, and the frozen step's uncommitted state stays in
  the node's worktree. The merge-base advance carries that state the way
  `git checkout` moves a branch; an advance that would touch a dirty path or an
  untracked or ignored file refuses the whole merge by name, and a failure after
  the squash commit rolls back both the target and the node (a `--continue`
  keeps the operator's resolution staged for the re-run); the rollback returns
  only what the merge wrote, leaving and naming a file something else wrote in
  the paused worktree during the merge. A step frozen inside a git operation (a
  conflicted merge, squash, cherry-pick, or revert, a rebase stopped part-way,
  or a git command's `index.lock`) refuses the merge before anything changes,
  naming the operation. A resumed loop waits for a running merge before it goes
  `active`, and a commit the node makes during the merge refuses it. A live
  node, or a child landing into a live or paused parent, still refuses.
- `fractal node merge --message=<text>` sets the squash commit's text in place
  of `merge <branch>`, so a descriptive message needs no amend (an amended
  squash orphans the merge-base advance recorded against it).
- A passed `codex` preflight probe is logged: the loop prints
  `=== Preflight: codex probe passed for model '<name>': <N> tokens, $<cost>, outside the ledger ===`
  from the usage the probe's own stream reports, priced at the model's rates
  (`unpriced` when the rates cannot price the model, `usage unreported` when the
  stream does not describe one complete turn), and books a `preflight` event
  carrying the same line, so `node activity` keeps it. The probe's spend still
  lands on no step row and, events carrying no cost, counts toward no cap.
- The shared project-wiki folder — the one folder every node commits to
  regardless of its scope — is a setting. A project names it in a committed
  `<project>/.fractal/.settings.json` (`{"wiki": "docs"}`, relative to the
  project; `wiki` and `effort_ladder` are the file's only keys). `fractal init`
  reads the file and records the folder as the user node's immutable `wiki`
  config key, and `fractal commit --init` commits the file beside the wiki,
  refusing a file that names another folder than the one recorded. Every spawn
  reads the setting committed on the tree's root branch: a child in its parent's
  project inherits the parent's folder and refuses when the root branch names
  another, and a child that selects another sub-project takes that project's own
  setting. The folder drives the commit scope exemption and the merge footprint
  check, the commit-time and merge-time index refresh, the `node init` base-ref
  precondition, `$WIKI_DIR` in node prompts, the seeded `lint.sh`, the
  unmerged-work check of `node delete`, and the `destroy` report. The merge's
  index refresh regenerates the node's own project wiki under the target
  checkout, the folder its spawn gave it, whatever the target is (a node in
  another sub-project, a root checked out in a linked worktree, or a `--base`
  branch that is no node). A direct `merge.sh` call that passes no
  `--target-wiki` reads the folder and its project from the target's config, or
  from the merging node's when the target's cannot be read, and refuses the
  merge, restoring the target, when neither answers. A folder that is absolute,
  `.`, `null`, carries a `..`, `.fractal`, `.worktrees`, or `.git` component, or
  is not canonical refuses init, and a hand-edited bad value fails every commit
  and merge scope check, while `destroy` falls back to `wiki/` in its report so
  the teardown never blocks on it; a merge also refuses a node whose
  `config.json` was edited to another valid folder than its spawn gave it, and a
  node in another sub-project than its parent whose project's setting changed on
  the root branch since its spawn. A re-init adopts a changed setting only once
  the tree has no nodes (`fractal reset` first); a setting naming `wiki` counts
  as no change. With no file, or no `wiki` key in it, the folder is `wiki/` and
  no config records the key.
- `node activity` rows carry `agent`, `model`, and `effort`: on a step's rows,
  the agent that ran it and the model that served it, as the step's own stream
  named them, and the effort its launch was handed (the step's `effort:` or the
  node's); blank on run and iteration rows and on events recorded outside a
  step, while an event recorded during a step carries its step's. All three are
  read through the listing's join on the step row. `effort` is a new `steps`
  column, and the central database takes it without a rebuild: every handle
  reads the schema version (`PRAGMA user_version`) on open, and an older
  database is lifted in place, one immediate transaction per version (two
  writers racing a step serialize, the second finds it done; a step that fails
  leaves the database at the version before it, readable as before). Steps
  recorded before the lift read a blank effort.
- Every step launch checks the node's worktree for a git operation left
  unfinished — a merge, squash merge, cherry-pick, revert, rebase, or held
  `index.lock` — and, when it finds one, adds a notice to the prompt beneath the
  node's charter, naming each and saying to finish or abort it before starting
  any other git work. This covers retried, resumed, and steered launches too; a
  steer's prompt carries no charter, so the notice opens it. A squash merge
  points at `fractal node merge <child> --continue` and `git reset --merge`, a
  held `index.lock` is named by its resolved path and age, and a clean
  worktree's prompt is unchanged. `fractal node start --continue` over such an
  operation leaves the worktree as found, skipping its operator-edit commit and
  clean, and the continued node's prompt says so.
- `fractal commit` warns, without refusing, when it stages a new path at the
  worktree root whose top-level name matches an entry of the node's own folder
  (`plans/x.md` beside `.fractal/<node>/plans`) and the project had no top-level
  path of that name when the node started. The warning names each path and the
  entry it shares a name with, and says to move node files under the node's
  folder and to ignore it for project files. It stays quiet during a merge, a
  failure inside the check never fails the commit, and a force commit folds the
  warning into its body.
- A template can include a shared file from anywhere in the repository: a Jinja
  include, import, or extends name with a leading `/`, such as
  `{% include '/campaign/stations/DOCTRINE.md' %}`, names the file by its
  repo-relative path, so several templates open with one committed text instead
  of a copy each. The include statement is the declaration: `node init`,
  `node diff`, and `node reseed` parse the template's sources without rendering
  them, then read each named file at the template's commit from git, never from
  disk, through the filters an archived template file passes, and parse those
  files the same way, so a shared file may include another. A shared file
  renders only inside the output that includes it; it never deploys into the
  node and `--include`/`--exclude` cannot select it. The name must be literal: a
  computed name refuses at render time, saying so. A `..` step, a `.git`,
  `.fractal`, or `.worktrees` component, a credential-named file, a symlink, a
  folder, a submodule, and a path the commit does not track refuse before any
  worktree exists, naming the template, the source or shared file holding the
  include, and the name. The node's `_template.toml` records each shared path
  with the blob id read in a `[shared]` table, which `node diff` and
  `node reseed` validate, and a `--values` sheet in the record's shape ignores
  it like the record's other keys. The root-differs notice at init and at a
  `node reseed --template` re-point also compares each shared file's blob id
  with the root branch's copy, naming every one that differs. Reseed never
  rewrites `NODE.md`, so a shared file the charter includes reaches an existing
  node only through a hand edit of `NODE.md`; `node diff` after the reseed
  prints the exact delta to apply. An older fractal refuses a template that uses
  the feature, reporting the include as not found, or renders nothing in its
  place under `ignore missing`.
- `OFFLINE_MODE=true` in the loop's environment, the switch the `wiki` tool
  honors, keeps the price refreshes off the network: the cached price table
  serves with the could-not-refresh warning, and a codex or openrouter-routed
  run with no cached table aborts at preflight. Any value other than `true` or
  `false` aborts the boot.

### Changed

- A failed step whose agent names its provider as unavailable retries on a
  doubling wait: Claude's `API Error:` with a 429 or 5xx status (529 overloaded
  included), an overloaded, server, or rate-limit error, or Claude Code's own
  `API Error:` for a response stream that broke off (a lost connection, a server
  error, or a stall), and codex's give-up after its reconnects, a 429 or 5xx
  status, or a model-at-capacity refusal. The first retry waits
  `step_retry_backoff`, each consecutive one doubles it to a one-hour cap
  (`retrying in 20s (provider unavailable)`), and a completed launch resets the
  streak. `step_retries` still bounds the attempts; other failures keep the
  fixed backoff. An outage that outlasts the retries still fails the iteration,
  but the next step's first launch waits the same clock
  (`=== Provider unavailable — N consecutive failure(s); probing again in Ns ===`),
  so the outage paces the iterations after it too, with `step_retries` 0
  included. A named outage never arms the billing breaker, however fast and
  unpriced its failure, and the failed step row's reason leads with
  `provider unavailable:`, so `fractal node list` never reads such a run as
  `PAUSED: billing` either.
- A node's record directories admit `.py`, `.diff`, and `.patch` files — plain
  text like the seeded `.sh` scripts — so a Python checker under `memory/` or
  `scripts/`, or a patch kept under `plans/`, commits instead of being withheld
  as not a node record. Keys, archives, binaries, images, and run output
  (`.png`, `.log`, `.err`) stay refused.
- `fractal commit`'s ignore-rule warning names the paths it counts: the first
  ten, each with its rule as `git check-ignore -v` reports it (source file,
  line, and pattern), then `... and N more`. It says the paths are held by
  repository or host ignore rules and are not node-record refusals, and it
  leaves out every estate file the estate warnings name, an ignored one the
  force-add refused included, so it is not mistaken for a recount of the estate
  warning above it. Rule sources outside the repository carry no machine path:
  the shared exclude reads `.git/info/exclude` and the host's global ignore file
  `core.excludesFile`.
- `fractal commit` ends on a
  `Held out: N estate file(s) not staged; N path(s) ignored` line (non-zero
  parts only) whenever either warning fired, after any hook or gate output and
  on a no-op commit too. The estate count covers every estate file left
  unstaged: refused on either staging path, or a record the force-add could not
  stage.
- `fractal commit` appends each report to `tmp/commit.log` in the node's
  directory before printing it, so the report the command prints survives a
  caller whose output is lost, such as a shell redirect whose session ended
  while the commit went on to land: the warnings, held-out counts, git's commit
  output, the push notice, and, when the commit fails, a failing hook's output
  in its error. Each entry opens with `=== Commit at <UTC time> (<sha>) ===`,
  naming the commit it landed, or `(no commit)`; a failed commit's entry holds
  its `Error:` text and reads `(failed)`, or the sha when the commit landed
  before the failure (a failed push). `--check` logs nothing. The log is
  git-ignored scratch: it is never committed and survives
  `node start --continue --clean`.
- The packaged node charter and memory skill tell a node to name its own files
  through `$MEMORY_DIR`, `$PLANS_DIR`, and `$NODE_DIR`, with scratch in
  `$NODE_DIR/tmp/` — a path at the worktree root is the project, not the node,
  since file tools resolve relative paths against the worktree root. A template
  that ships both its own charter and its own skills must carry the rule itself.
- A node's Claude session reads only its worktree's own instruction files. Each
  launch passes the node's `settings.json` composed with a `claudeMdExcludes`
  list naming the `CLAUDE.md`, `CLAUDE.local.md`, `.claude/CLAUDE.md`,
  `.claude/rules/`, and `AGENTS.md` files of every directory above the worktree
  and the user's own `CLAUDE.md` and rules, so the main checkout's, a parent
  directory's, and the user's instructions stay out of the session. The node's
  file on disk stays as written, and a node with none passes the excludes alone.
- A node's Claude session loads only the project and local setting sources and
  the MCP servers it is handed: each launch passes
  `--setting-sources project,local` and `--strict-mcp-config`. The
  `user_settings` config key opts a node back into the user's own settings and
  MCP servers; it resolves at each launch from the node, else its nearest
  ancestor that sets it, so the user node's value is the tree's default. The
  model and effort defaults fractal records for a step read the same setting
  sources the session loads.
- A crash healed by reconciliation — a later read over a dead loop, or the boot
  that finds the previous loop's rows still open — stamps the run row
  `crashed: loop runtime gone, healed by reconcile`, so `node list` renders
  `exited (crashed: loop runtime gone, healed by reconcile)` and `end_reason`
  reads the new token `crashed`. A null `end_reason` is left to a run that never
  landed.
- The packaged codex node seed turns both sub-agent features (`multi_agent` and
  `multi_agent_v2`) on in its `config.toml`: the rollout window prices every
  spawned thread into the step or leaves the step unpriced.
- `codex` steps whose turn spawns or drives sub-agent threads are priced in
  full: each child's session log is summed past its captured length at the
  child's own served model's rates and added to the step's cost, while the step
  row's model and the model-drop check stay the parent's. A child log the window
  cannot bind to the turn — another thread's or turn's rows, a segment not
  ending on a completed turn, an interrupted turn, a segment with no counted
  rows or not naming exactly one served model, a counter the sum disputes, an
  unpriced child model, a driven child's log shorter than its captured length or
  grown across an unterminated line, a child log the window cannot open, a
  second log new or grown since capture naming one spawned thread — records
  `NULL` cost and logs the reason naming the log; so does a new or grown log the
  window cannot explain (one whose first line is not session metadata — a new,
  still empty file is skipped — a log naming a session the node's codex home
  does not hold as a recognized root, a sub-agent of another kind — `review`,
  `compact`, `memory_consolidation` — on the step's thread, a plain-source log
  naming the step's thread as its session, or a spawned log whose id is the
  step's own thread), logging
  `codex usage unpriced: Rollout window saw a rollout it cannot explain: <file>`.
  Another plain-source root's log beside the step's, or any log naming that root
  as its session, whatever its own source, new or grown, is ignored only when
  that root's own rollout is present in the home, named by the log as its
  session, and recognized: its metadata names the root as its own id and carries
  a plain string `source`. A root with an object `source` (`custom`,
  `internal`), one whose metadata names no id, or one with no rollout or two is
  not recognized, and a log naming it leaves the step unpriced.
- The `plasma-wiki` runtime requirement is `>=1.8,<2`: the seeded wiki skill
  relies on `wiki update` pruning stale index rows without a flag and the
  `_index.md` merge driver fractal installs unions both sides' link rows, both
  wiki 1.3 behaviors, 1.5 removes the 1.4 slowdown of `wiki lint` and
  `wiki update` on wikis of several thousand pages, 1.7 keeps a row one side
  deleted out of the merged index and leaves a clean merge's rows in the order
  `wiki update` writes them, the behavior fractal's merge tests pin, and 1.8
  maps each wiki's pages to the merge driver in a `.gitattributes` in the wiki
  root, the layout fractal's merge-driver attributes follow.
- Merge-driver attributes follow the wiki tool's layout: the index mapping
  (`**/_index.md merge=wiki`) sits in the worktree-root `.gitattributes`, and
  the page mapping (`*.md merge=wiki`) in each wiki root's own `.gitattributes`.
  The worktree-root file passes as init's own edit — at a child's
  `fractal commit --init` baseline, at a scoped commit, and at the `node merge`
  footprint check — when HEAD's content is followed by the wiki tool's index
  lines (`# Wiki index merge driver`, `**/_index.md merge=wiki`), with LF or
  CRLF line endings. A page mapping there would take over the merge of every
  Markdown file in the repository, so a page line, like any other added or
  removed line, still makes the file an ordinary out-of-scope path. The memory
  wiki's own `.gitattributes` commits with the node's records, so a child's
  baseline carries it; a `.gitattributes` anywhere else in a node's data
  directory is withheld and named. `fractal init` on an adopted wiki warns when
  the repo-root `.gitattributes` lacks `**/_index.md merge=wiki` or the wiki's
  own `.gitattributes` lacks `*.md merge=wiki` as a whole line, naming each
  missing line and its file.
- A node's config records where its cleanup reserve came from as `reserve_mode`:
  `default` for the 10% `node init` materializes, `explicit` for a figure set by
  `--reserve-budget` (at init or on `node update`), a template preset, or
  `node config set reserve_budget=`. A cap change through
  `node update --max-cost` or `node start --continue --max-cost` re-derives only
  a default reserve that still equals 10% of the old cap, so an explicit reserve
  keeps its figure even at exactly 10%. A config without the key reads as
  default when its reserve equals 10% of its cap and as explicit otherwise, and
  the next cap change records that reading. `config set` refuses `reserve_mode`;
  a `reserve_budget` write records `explicit`, and clearing the reserve clears
  its mode. Both packaged `fractal` skills say to pass `--reserve-budget` again
  to change an explicit reserve with the cap.

### Fixed

- The loop guide's commit pipeline says the seeded `lint.sh` only warns on
  `wiki lint` findings: they appear in the commit output and do not fail the
  commit. It read as if any wiki lint finding failed the commit.
- `fractal node init --help` describes `--values` as the path to a TOML file of
  input values. It described literal TOML values, so TOML text passed in place
  of a path failed with a file name error.
- The stock `NODE.md` no longer tells nodes that background processes die at the
  step boundary. A step that ends normally ends no process, so any background
  job outlives its step unless the agent ends it. The loop reaps only a step it
  cuts short — a step deadline, the no-progress watchdog, a stream failure, the
  crash heal — and that reap, landing while the step still runs, misses an
  orphan outside the agent's session: a process that left the session and lost
  its parent, such as a double-forked daemon or a job backgrounded under a
  `setsid` shell that has since exited. A job a finished step left behind is
  outside every later reap. `fractal node pause` (with a step in flight) and
  `fractal node kill` (with a recorded process group) name such a process in
  their sweep of the node's worktree and leave it running. The seed now says so
  and asks nodes to end every background job they start before the step ends;
  the lifecycle guide and the `node` CLI reference describe the class.
- `node merge` reads the merging node's tip once, before the squash: the squash,
  its collision and `--continue` provenance checks, the wiki-root refresh's
  judgement, and the merge-base advance all take that commit, so a commit the
  node makes during the merge skips the advance with a warning instead of being
  reverted by it.
- Every loop boot (a start, a `--continue`, or a resume) waits for a running
  `node merge` before its continue clean-up and before it goes `active`, saying
  so on its output before each wait. A merge refuses only an `active` node, so a
  boot that landed mid-merge could have its worktree reset or carried by the
  merge while its agent started.
- `node start --continue` discards a project change the operator left staged, as
  it does an unstaged one, and its operator-edit commit carries only the node
  folder's edits. A staged project change survived the clean, and rode the
  operator-edit commit whenever the node folder held edits too.
- `node merge` checks its target again once it holds the merge lock, and refuses
  a target that went `active` or `paused` while the merge waited. A target
  re-armed with `start --continue` during the wait could go live, and the squash
  then landed in its running worktree.
- A resumed run that ends before re-entering its parked iteration, because its
  run deadline ran out or `max_iters` was lowered while it was parked, closes
  that iteration as the run ends: `failed` with `timed out` for the deadline,
  `stopped` for the cap. The iteration stayed `active` until the next run healed
  it as a crash, and the timeout reason named the iteration before it.
- A wait the loop holds a launch through — a retry backoff, a provider outage's
  doubling wait, the billing breaker's — ends at the run or iteration deadline
  instead of sleeping past it by up to its one-hour cap; the launch it was
  holding books the timeout.
- A Claude step killed before its result frame (a deadline, a stall or thinking
  cap, a pause, a dead stream) is priced from Claude Code's own session
  transcript instead of keeping only the stream's partial figure, which was
  often none. A reply Claude Code starts after a result, waking the agent once
  background work ends, reopens the figure, so a step killed in that wake-up is
  priced the same way. Each reply written during the launch counts once, at its
  final token usage and its own model, including the sub-agent replies Claude
  Code keeps in transcripts of their own beside the session's and a workflow's
  sub-agents a folder deeper under `subagents/workflows/`, while a sub-agent
  transcript last written before the launch started is skipped; the sum is
  booked as a non-final figure when it is higher than the streamed one. With no
  readable transcript the step keeps the streamed figure (or `NULL`) and the
  agent logs `launch unpriced: <reason>`; a sub-agent transcript it cannot read
  is left out with `launch partly unpriced: <reason>`.
- Claude's one-hour cache writes are priced at their own rate, the price table's
  `cache_creation_input_token_cost_above_1hr`, instead of the five-minute rate,
  which read them about 37.5% low. Claude Code writes one-hour entries, so this
  raises fractal's own Claude figures: the streaming estimate and the
  killed-step settle. The openrouter route's `modelUsage` table carries no
  split, so it stays at the five-minute rate. A direct step's result-frame cost
  was already right.
- A run with a native Claude step refreshes the price table
  (`~/.fractal/pricing.json`) at run start when it is missing or more than a day
  old. A Claude launch that ends without its result figure (killed, capped,
  paused, or with the figure refused) is priced from its transcript at the
  table's rates, but only a codex or openrouter-routed step refreshed the table,
  so on a host with no cache, or a stale one missing a new model, such a launch
  booked no cost and armed caps counted it as $0. A failed fetch only warns, and
  the run goes on.
- A run with a Grok step refreshes a missing or day-old price table at run start
  too. A Grok stream that reports no cost is priced from its usage at the
  table's rates, so on a host with no cache, or a stale one missing a new model,
  such a step booked no cost. A failed fetch only warns, and the run goes on.
- A Claude step's spend after its result frame is booked: Claude Code outlives
  its result while background sub-agents run, and the replies they complete
  after the result were never counted. Once the process ends — exit 0, a
  non-zero exit, or the deadline — the transcript replies completing after the
  result are priced and added to its figure.
- A Claude step whose record leaves part of its spend out books the spend
  recorded, with no estimate for the missing part, and its row's metadata gains
  `; partly unpriced`. A row that holds no figure is marked `; unpriced`
  instead, even for a completed step, such as a waiting SYNC whose failed launch
  left no transcript. The loop prints a `Warning:` line ending on the row's
  marker, `(partly unpriced)` or `(unpriced)`, and `fractal node cost spent` and
  `breakdown` count the partly unpriced steps on stderr as
  `(some spend missing from the record)`. A transcript leaves part of a reply
  out when it ends on a user turn no reply follows, or on a reply line written
  before the reply completed, which a completed sub-agent's last line can be.
  Anything else the figure leaves out marks it too: a malformed usage count or
  tool id, an unreadable sub-agent transcript, and, with no result frame, a
  missing session transcript or a failed settle. A step whose stream shows a
  sub-agent still running after the result frame is marked when none of that
  later spend can be priced: its transcript is missing or unreadable, its model
  is unpriced, or the settle fails; a step whose stream shows nothing after its
  result stays whole whatever the settle finds, and Claude Code 2.1.300 holds
  its result until background agents finish, so it streams no such frames. A
  reply priced from the transcripts, in a killed launch or past a result, marks
  the step when the price table cannot price all of it, and the step books what
  the table prices: tokens at a model with no price entry (that reply drops out
  of the sum), a web search (Claude Code charges each search a fee beside the
  tokens), a reply served in the `us` inference geography (billed at 1.1 times
  its token cost), a prompt above a long-prompt threshold the table names for
  the model (such as `input_cost_per_token_above_100k_tokens`), and a reply
  whose usage names `speed: "fast"` (billed at twice the table's rates on
  `claude-opus-5-5`, `claude-opus-5` and `claude-opus-4-8`, and six times them
  on `claude-opus-4-6` and `claude-opus-4-7`). A synthetic reply, Claude Code's
  stand-in for an API error, a web fetch, a `global` reply, and a large prompt
  at a model whose table entry names no threshold leave the step whole. A launch
  killed while a tool runs (some of a reply's parallel calls still out), and a
  workflow sub-agent ending on a clean `StructuredOutput` result, are whole, and
  a launch whose result frame named its cost counts only what follows the
  result, booked once from the transcript rather than also from the stream. A
  reply the loop ends at the output cap books the usage the stream recorded for
  it, so a thinking-cap kill reads as whole unless the stream reported no usage.
  A Codex step that ends non-zero is marked the same way when its session log
  ends on a request in flight.
- A Claude step's streamed cost estimate prices each reply once when parallel
  sub-agents interleave their frames on the stream. It priced a reply again at
  each of its frames that followed another reply's, so a step killed while
  sub-agents ran could book several times its spend, above the figure its
  transcripts hold, and unmarked.
- A Claude step's streamed cost estimate prices a sub-agent's reply at the model
  the sub-agent runs, and a frame naming no model at the step's own. It priced
  every frame at the step's model, so a step killed while a cheaper sub-agent
  ran, such as Haiku under Opus, could book above the figure its transcripts
  hold, and unmarked.
- A Claude step that resumes a session books its own spend instead of the
  session's running total. Claude Code 2.1.300 saves the total to the session
  transcript (a `cost-state` record) as each launch exits and counts a resumed
  launch's result figure on from it, so every continuous step after the first,
  every steer, and every SYNC that resumes was overcounted by the session's
  earlier spend. Before such a launch spawns, the loop reads the latest saved
  total and books the result less it (through openrouter, the saved usage table
  priced like the result's). When the session's transcript cannot be found, the
  total cannot be read, or it is above the figure, the figure is refused: the
  step is priced from its transcript as a killed step is, marked
  `; partly unpriced`, and the loop prints a `Warning:` line. A transcript with
  no saved total, as older Claude Code writes, books the result whole as before.
- `fractal node chat` and the cockpit's chat pane show a reply on a resumed or
  forked Claude session at the turn's own cost instead of the session's running
  total. A fork counts its result figure on from the source session's saved
  total just as a resume does, so the turn reads that total before it spawns and
  shows the figure less it, as the loop books a resumed step, or `$?` when the
  total cannot be read.
- A Claude step whose reply hits the output-token cap while still thinking no
  longer spends the step's time restarting one thought. Claude Code's
  auto-continuation drops the cut-off thinking, so the agent restarted the
  thought and capped again. The loop now ends the agent at the first such cap
  and resumes the same session once with `modes/STALL.md`, which tells the agent
  to write down what it has and take the next concrete action, on a `steer` row
  that uses no `step_retries`. The steered launch's deadline runs from the stuck
  launch's start, and `fractal node time remaining` and the cockpit's step clock
  count it the same way. A second stuck launch after the steer ends the step
  `exited` as stalled, never retried, fails the iteration as a timeout does, and
  posts a `step stalled` notice to the node's outbox for the parent.
- `fractal node pause`, `fractal node kill`, a step deadline, a stream failure,
  the crashed-node heal, and a timed-out `codex` preflight probe end the agent's
  whole process tree instead of only its process group. Agent CLIs run tool
  commands in groups or sessions of their own, so those kept running after the
  agent died — an evidence replay or a validation script holding a build lock
  had to be found and killed by hand. The reap finds every process in the
  agent's session or below it before the first signal, re-walks after each round
  of TERMs, and KILLs what remains after the grace; it spares any other node's
  loop the agent launched, but never the agent's own group, even when another
  node's stale record names it, and names any survivor, the heal in warnings
  naming the node. Pause and kill also name any other process working in the
  node's worktree that is not a node's loop, which they report but leave
  running; each line names the node, so a tree-wide pause's lines can be told
  apart. Any git operation left unfinished in the node's worktree (a merge,
  squash, cherry-pick, revert, or rebase, or an `index.lock`) is named too, to
  finish or abort before the node is merged. A pause the agent runs from inside
  its own tree ends nothing: the step finishes with every tool it started, the
  loop parks at its next checkpoint, and the confirmation says the caller's own
  agent was not aborted. `fractal node _reap` reports that case with its own
  exit 3, so a helper that cannot run at all (a broken install's failed import
  exits 1) still ends the step through the pause's own TERM of its group.
- Run and iteration deadlines credit a pause from the moment the loop parks to
  the resume, in the loop and in `fractal node time remaining` alike. The credit
  ran from the pause request, so the time a step worked on past the request (an
  agent pausing its own node finishes its step before the loop parks) was
  refunded to the deadlines as paused time, and a pause that a resume withdrew
  before the loop parked credited the time the node kept working.
  `fractal pause` and `fractal node pause` refuse a `--reason` of `parked`, or
  one starting with `via pause latch` or `resume preflight failed:`, the text
  the loop records its own parks with, so a request can never count as a park.
- A mid-run edit of a node's spawn limits (`fractal node update --max-children`,
  `--max-depth`, `--max-descendants`) reaches the next step's environment — each
  step re-derives the template variables (the paths, the branch, and the spawn
  limits such as `$MAX_CHILDREN`) from live config once, for its prompt and its
  environment alike, instead of exporting their boot values for the whole run. A
  config read that fails at that point fails the step, never the run. Of those
  variables, only the mode flags (`$DETACHED_MODE`, `$META_MODE`,
  `$META_TARGET`) stay pinned to their boot values, as does `$FRACTAL_HEADLESS`,
  and the prompt now takes `$META_TARGET` from the same pinned set.
- `node merge` refreshes every wiki root its squash touches, not only the
  project wiki: each folder declaring a tracked `.wiki/settings.json` that holds
  a file the squash adds, modifies, or deletes (a move counts at both ends, and
  so does an edit to the root's `.wiki/settings.json` or `.wiki/wiki.py`) gets a
  `wiki update` over the whole root before validation, and the refresh rides the
  squash commit, so a `--validate` script running `wiki update --check` on each
  root passes. A page whose `updated:` stamp still reads as the target's — an
  edit committed without a restamp, or one both sides made, where the page
  driver keeps the later stamp, the target's — lands restamped. An index the
  driver cannot finish — one not in its wiki class's form, one whose
  `.wiki/wiki.py` hook fails, a conflict resolved by hand, a file committed
  without its row or deleted with its row left in place, or a folder added or
  removed without the row above it — lands current. A parent whose root already
  needed `wiki update` gets that fix in the squash too. Every root is matched
  literally, so a glob character in a root's name never refuses or stages a
  sibling's files; an index in a folder its wiki excludes lands as merged, and
  so, with a warning, does a root the wiki refuses to sweep because its walk
  reaches another declared wiki, while a root whose settings exclude that wiki's
  folder refreshes like any other; an untracked file under the inner wiki
  belongs to it and refuses nothing at the outer root. The refresh reads the
  disk, so the merge refuses an untracked file under the project wiki or in a
  refreshed root, naming it, instead of indexing it into the squash commit,
  where its row would dangle in every clean checkout. Strays are judged by the
  wiki's ignore and dot rules: a file only a personal `core.excludesFile` hides
  refuses too, and one under a dot-prefixed folder, which the wiki never
  indexes, neither refuses the merge nor rides the squash commit. A symlink, or
  a file the wiki's `exclude.patterns` matches, still refuses though the wiki
  would skip it, which is safe, while in a root other than the project wiki a
  file inside a folder its wiki excludes refuses nothing; committing or moving
  the file clears the refusal. A refresh that fails after creating an index
  removes it along with the rest of the squash, so the retry lands. A wiki
  declared at the worktree root refuses the merge by name, since every refresh
  would walk the whole worktree and leave the target dirty.
- The wikis fractal creates, the project wiki `fractal init` scaffolds and each
  node's memory wiki, accept dotted file names such as `controls.json`,
  `notes.txt`, and `fit.py`: their seeded ascii/identifier naming policy allows
  `.`. The identifier rule judged a non-markdown file by its whole name,
  extension included, so `wiki update` skipped the file and `wiki lint` refused
  it. A name with a hyphen or a space is still refused. An existing wiki keeps
  its settings: to accept dotted names there, add `"allow": "."` to the `naming`
  block of its `.wiki/settings.json`, and commit the change for a project wiki.
- `fractal commit` keeps the files it refuses out of the memory wiki's committed
  indexes: no committed row links a binary, an archive, a log, or any other file
  the commit leaves out of the node's memory, and a folder holding only such
  files keeps its index, without their rows. The commit rebuilds the staged
  indexes without them, `--force` saves included, and says so beside the warning
  that names each refused file. An index unchanged but for those rows keeps its
  committed bytes, `updated:` stamp included, and the node's own edits to an
  index survive. In the working tree the rows come back at the next
  `wiki update`. A failed rebuild warns in one line and the commit lands with
  the indexes as staged, the working tree still matching them. The refresh
  indexed every file on disk, so each refused file's row dangled in every clean
  checkout.
- `fractal commit` waits out an `index.lock` another process holds briefly: a
  staging or commit call that finds it waits two seconds and retries once, and a
  lock still held then fails the commit with git's own message, not as a hook
  failure. The lock is never removed. fractal's own git reads never take the
  lock, so they never fail a `git add` or `git commit` running beside them: each
  read of the index or the working tree, in the engine and the lifecycle
  scripts, passes `--no-optional-locks`, and the working-tree checks read
  `git status`. fractal's `git status` and working-tree `git diff` calls rewrote
  the index under the lock, and a commit meeting any held lock failed at once.
- A node created without spawn limits renders `$MAX_DEPTH`, `$MAX_CHILDREN`, and
  `$MAX_DESCENDANTS` as `-1` (unlimited, as the node skill documents) instead of
  `None` in its charter and step prompts and in each step's environment. The
  charter's advice on resourcing children names the limit flags (`--max-depth`,
  `--max-children`, `--max-descendants`) instead of rendering the node's own
  values.
- `node cost remaining`, `spent`, and `breakdown` refuse a `--run`, `--iter`, or
  `--step` id that is not the target's own: another node's run, iteration, or
  step is refused naming its owner, and an id no row carries is refused as
  unrecorded, instead of answering in the target's name from the other row's
  lineage.
- Behind an `ANTHROPIC_BASE_URL` gateway the Claude close prices every model in
  the result frame's `modelUsage` table and sums them, so a sub-agent's spend on
  another model reaches the step's cost; a model the pricing chain cannot
  resolve closes unpriced instead of booking the parent alone.
- `node merge` refreshes the index of the project wiki the merged pages landed
  in, the folder the node's spawn gave it: a node in a sub-project merging into
  a target in another project, such as the root, refreshed the target project's
  `wiki/` instead and left its landed pages out of their index.
- A codex `error` frame inside the active turn — the frame codex writes when it
  retries a stream error and then completes the turn — no longer fails a step
  whose process exits 0; the recovered step is priced normally. A `turn.failed`
  frame, an error frame outside the active turn, an error frame in a turn that
  never completes, or a non-zero exit still fails the step.
- A `codex` step that ends non-zero — a request refused because the model is at
  capacity, a crash, or a kill — books its spend instead of no cost. Once the
  process exits, the step is priced from the growth of its session log's
  cumulative token counters since the launch, plus each sub-agent log's, at
  their own served models, so a failed attempt and its retry both count toward
  the run's spend and its cost caps, and a run of repeated provider failures can
  end on its budget. A refused request is not billed, so a refused attempt books
  what came before the refusal, or `$0`; a request in flight when codex died is
  in no counter, so the step books what was recorded and is marked
  `; partly unpriced`, or keeps no cost when nothing was. A log that cannot be
  bound to the launch or priced leaves the step without a cost and logs
  `codex usage unpriced: <reason>`.
- A `--values` file in the provenance shape — a `[values]` table holding the
  inputs, as `_template.toml` records them and a commission file is written — is
  read as the input table, instead of as one input named `values` holding a
  table, which the record showed as `[values.values]` while every real input
  silently kept its default. The record's other keys (`path`, `commit`,
  `include`, `exclude`) beside the table are ignored, so one node's record can
  seed another, and a `[values]` table beside any other top-level key refuses,
  naming the keys.
- `fractal node diff` never judges the trust stanza for this repository that
  Codex appends to a node's `.codex/config.toml` (a `[projects."<path>"]` header
  keyed to the repository's main worktree, or to the node's own worktree, and
  `trust_level = "trusted"`), so a node that has run Codex diffs clean instead
  of reporting drift. Any other change to the file still reports, diffed without
  the stanza. A stanza trusting any other path is drift, since trust enables
  project-local settings, as is a projects table carrying more than the trusted
  level.
- The billing breaker does not count a step refused before its launch — a cost
  cap over a model the price table cannot price, or a per-step agent or provider
  that cannot run — as an instant zero-cost failure: such a refusal bought no
  inference and proves nothing about credits, so three of them never park the
  node as `PAUSED: billing`. The refused step's row reason leads with
  `not launched:`, so `fractal node list` never shows such a run as
  `PAUSED: billing` either.
- With no before-step SYNC, an armed billing breaker holds a step's launch once.
  The step waited out the backoff twice before its probe launch, up to two hours
  at the cap.
- A step whose agent names an error on its stream and then exits non-zero
  reports the real exit status: the step banner and the row's reason read
  `agent error (exit N)` with the stream detail and the stderr tail behind it,
  instead of the bare `agent error` label that reads as a clean-exit failure.
- The loop guide and the budgets and steps wiki pages describe the two budget
  stops as the loop books them: a step that reaches its launch with no budget
  left is recorded `stopped` with reason `over budget`, while the steps the
  between-steps subtree-ceiling check cuts off are never launched and book no
  row. The agents guide and the cost wiki pages state that the `codex`
  model-acceptance probe at run start is a paid invocation whose spend stays off
  the ledger — it lands in no step row and counts toward no cap.
- Under a cost cap, a token-priced step whose effective model the price table
  cannot price aborts the run at preflight, before the run row commits and
  before the paid `codex` probe, naming the step and the gap
  (`a cost cap requires a model for <agent> in <step>`, or
  `cost cap set but model '<name>' (<step>) has no pricing entry`); the same gap
  met at launch, from a step file edited mid-run, stays a step failure naming
  the gap.
- A drain run's lineage guard recognizes its seat's commands: it looks for the
  recorded agent invocation among the caller's ancestors, so a command the agent
  CLI starts in a process group or a session of its own (Claude Code starts each
  tool command in a new session) still refuses spawns and re-arms after
  scrubbing `_DRAIN` and leaving its worktree. A command whose parent chain was
  cut (a double fork, or an intermediate that exited) still matches while it
  stays in the agent's session, and escapes under a CLI that starts each command
  in a new session.
- A step file's `timeout:` frontmatter now reaches every report of that step's
  limit, not only its enforcement. `$TIME_BUDGET` is rebuilt for each step and
  names that step's own ceiling (a 6h step on a 2h node reads `6h/step`). Each
  launch records the ceiling it enforces on its step row, and
  `fractal node time remaining` counts down, and `Time.limit('step')` returns,
  that recorded ceiling, so a step file edited mid-iteration never shows a
  ceiling the loop is not enforcing; the node's own seat reads the same value
  from its launch's export, and an idle node whose step files carry their own
  `timeout:` reads `not running` for the step scope, not `no limit`. The
  `node list` stale flag waits out the active step's ceiling, and the cockpit's
  step time ceiling shows it. `timeout` is a new `steps` column taken without a
  rebuild: the schema version is now 3, and an older database is lifted in place
  as for the `effort` column; a step recorded before the lift reads its step
  file instead. The soft-cap warning stays quiet when every launch has a
  timeout, counting each step file's own. The boot banner labels the node value
  `step-timeout: 2h (default)`, and a timed-out run's reason keeps naming the
  node's walls.
- A timeout key in `config.json` holding a bare number (a hand edit such as
  `"step_timeout": 3600`) reads as no limit in `fractal node time remaining` and
  `node list` instead of raising `AttributeError`. One active node holding such
  a value failed `node list` for its whole tree, and with it the resolution of
  short node names from an ancestor.
- A scoped node's `fractal commit` refuses a tracked file moved (`git mv`) into
  its scope from outside it, naming the old path, as the merge's footprint check
  does. The scope check read git's rename-detecting diff, which names only a
  rename's new path, so the deletion outside the scope committed unchecked.
- On git 2.54 and 2.55, `fractal commit` stages the new files of a node in a
  sub-project: a scoped child's seed at `--init`, a new file in its scope at a
  work commit, and the project wiki a user node's baseline creates there. Those
  git versions misread fractal's runtime-file excludes once the paths a commit
  stages share a directory of five or more characters (`backend`, `apps/web`,
  but not `app`), so the commits took edits to tracked files and no new file,
  without a warning. The new work reached history only through the loop's
  backstop save, which skips the lint and the scope check, and a user baseline
  that left the wiki untracked made the next `node init` in that project refuse.
- `fractal destroy --help` and `fractal reset --help` say the command deletes
  the tree's local node branches, unmerged work included, while the root branch
  and remote branches remain. Only the confirmation prompt said so, and
  `--force` skips it.
- A node's agents and its `setup.sh` run without a `VIRTUAL_ENV`, whether a node
  start, the tmux server, or the launching shell supplied it, so `uv run` in a
  node worktree uses the worktree's project environment without warning on every
  call that `VIRTUAL_ENV` does not match it. `fractal node chat` launches its
  agent the same way, and the repo venv's bin stays first on `PATH`.
- A user node's `fractal commit --init` baseline on a tracked seed commits only
  the seed's records. It stages the seed by the rules a child's node directory
  commits by, so the runtime files fractal's exclude block holds (`tmp/`, an
  agent's `.err` capture, `.session`, `setup.log`, `__pycache__/`) stay out,
  while a record held out only by a machine-local ignore rule is still
  force-added, and the baseline's output names it. The baseline force-added the
  whole seed directory, so every ignored file in it rode the commit onto the
  top-level branch.
- `fractal node resume` and `fractal resume` re-validate the `config.json` of
  every node they would relaunch before they change anything, with the checks
  and messages `fractal node start` uses, and name the node that fails. A config
  edited while a node was paused (a malformed duration, a cost cap the launch
  rules refuse, an unknown or missing agent) killed the resumed loop's boot with
  nothing recorded, after the resume had closed the node's pause credit span, so
  the parked time counted against the run's deadlines. A config broken after a
  start's or resume's check aborts the loop's boot on record: a start or
  continue ends `exited` with the reason on its run, and a resume stays paused
  with its paused time still credited.
- A tree's `agents.py` hook file that fails to load aborts a loop's boot on
  record, as a bad `config.json` value does, instead of killing it with nothing
  recorded. The recorded reason names the file from the repo root.
- A `node start --continue --max-cost` refused over the node's stored config or
  agent (a hand-edited duration without a unit, a mistyped agent) keeps the old
  cap. The new cap stayed in the node's config and registry row although nothing
  launched.

## [1.3.0] - 2026-09-17

### Breaking

- Seed templates use Jinja syntax: `{% ... %}` statements and `{# ... #}`
  comments are active, source line endings normalize to LF, and trailing
  newlines are retained. `--set KEY=VALUE` requires a TOML literal: text is
  quoted as `--set 'role="reviewer"'`, while `--set enabled=false` supplies a
  boolean; an unquoted text value refuses.
- `node init --template=<path>[@<ref>]` replaces `--steps` and `--profile`, and
  the `.fractal/profiles/` location goes away with no successor: a template is
  any tracked folder holding `config.json`, so a steps-only template is such a
  folder holding `steps/`, and an ad hoc step set is committed on the spawning
  node's own branch before the spawn (its children fork from that tip). A
  template is read from git at the child's fork commit — seeding from an
  uncommitted directory is gone with the flags. A 1.2.0 tree with
  `.fractal/profiles/<name>/` moves each profile folder out of `.fractal/` (a
  path under it is node machinery, which `--template` refuses), adds a
  `config.json` to it, and commits it before naming it with `--template=<path>`.

### Added

- The loop warns once per loop process when cost caps are set and the run mixes
  priced and unpriced steps: a `NULL`-cost step adds nothing to the budget
  guards' figure, so the caps undercount. An all-unpriced run keeps its own
  warning.
- `node start --headless` / `--tmux`: the loop runs in a detached process group
  instead of a tmux session, its output appended to the node's `headless.log`
  with one `=== Launched ... ===` banner per launch, so a tree runs on a host
  without tmux. The backend is sticky per node: the `.headless` marker records
  the backend the node last launched with, an unflagged relaunch (`--continue`
  or `resume`) reuses it, and on `start` the flags or the seat-exported
  `FRACTAL_HEADLESS` (exactly `true`/`false`, carrying the parent's backend into
  every delegated child start) force and re-record it. `attach` refuses on a
  headless node and names the log to follow. Liveness, crash healing, kill,
  teardown, and the relaunch guards judge a headless or bare loop by its
  recorded `.pgid` group and verify the group's identity through `ps` (a group
  owned by another user is arbitrated the same way); a tmux boot records its
  `.socket` server only after the server confirms it lists the node's own
  session, so a bare loop launched inside an unrelated pane is judged by its
  group, never healed against a server it does not live on; kill vets
  `.pgid`/`.step_pgid` under the `.worktrees` flock and refuses over a group
  whose identity `ps` cannot verify (naming the check to run) or a record still
  naming no pid — a launch's claim in flight — naming the record to clear; a
  fan-out kill retries a descendant refused over such a claim once it resolves;
  destroy/reset's blind-probe refusal binds to rows that could still hide a
  runtime (unsettled, or holding a `.pgid`/`.socket`/`.headless` record), so a
  settled, record-less node — the state their own reconcile leaves after healing
  a dead bare loop on a blind host — proceeds instead of refusing.
- `node init --template=<path>[@<ref>]`: a template is any tracked folder
  holding `config.json` — the preset-and-marker file — read from git at the
  child's fork commit (append `@<ref>` for another commit; one notice names the
  `@<root-branch>` form when the root branch's copy differs from the commit
  read), so uncommitted edits never deploy and the recorded version is exactly
  what a later `diff` or `reseed` re-renders. Its surfaces (`NODE.md`, `steps/`,
  `scripts/`, `skills/`, `agents/<agent>/` — the last deploying into the node's
  live agent config dirs, where a template file beats the parent's live copy)
  seed the node; a surface it lacks falls back to the inherit-or-package source,
  `--inherit` of a bundled surface is refused, and a bundled `steps/` must
  satisfy the loop's discovery contract at init. The `config.json` preset fills
  each unset run-config flag (a flag wins over the preset, the preset over an
  inherited value; only budget, limit, duration, model, and mode keys may
  appear, and the merged values pass the same validation the flags do).
  `--include`/`--exclude` (repeatable; mutually exclusive; a directory entry
  covers its subtree) cut the deploy to an effective set that `node diff` and
  `node reseed` judge by, so a trimmed spawn stays trimmed. A template refuses
  machinery paths (`.fractal`, `.git`, `.worktrees` components), symlinks (a
  template is self-contained), and non-UTF-8 rendering inputs by name. The
  package seed's per-agent files ship under `fractal/_node/agents/`, the
  template layout's own `agents/` shape.
- `_template.toml`: the node's template provenance record — the
  worktree-relative template path, the commit actually read, the include/exclude
  listing, and the complete resolved inputs — written into the node data
  directory at init; its presence marks a node as seeded from a template, it
  counts as a node record file (the estate content law commits it with the
  seed), and a `--reset` without `--template` drops it. Hand-editable, and
  validated wherever it is read.
- Seed-time Jinja: selected template outputs support expressions, includes,
  imports, macros, inheritance, conditions, loops, and raw blocks. The optional
  template-local `_template.toml` carries literal `[values]` defaults;
  `--values <file.toml>` overrides them and repeatable `--set KEY=VALUE` TOML
  literals win over the file. Values preserve TOML types, replace whole
  top-level inputs, and are never rendered recursively. `--pin` fills `{{pin}}`,
  overriding a default but requiring agreement with an explicit values-file or
  set pin. Missing required inputs, includes, syntax errors, and invalid
  rendered step frontmatter refuse before deployment. The rendered charter
  passes the fill-sheet gate (authored sections present, `pin:` lines resolving
  and matching `--pin`, `docket:` rows resolving at the pin — anchored at the
  fork commit when the seed is pinless); prompt-time `$VAR` text passes through
  untouched.
- Template includes read immutable source from the same committed bundle.
  `_partials/` holds source-only helpers, and documentation does not render
  independently. `--include`/`--exclude` select deployment outputs, not include
  dependencies: an excluded output remains available as source for another
  output. Rendering preserves list order and sorts table keys recursively; an
  immutable sandbox prevents input mutation, and nondeterministic helpers are
  unavailable.
- `node diff`: shows a node's drift from its recorded template by re-rendering
  the recorded folder at its recorded commit with its recorded values and
  diffing the effective set against the live seed surfaces — `NODE.md`,
  `steps/`, `scripts/`, `skills/`, and each `agents/<agent>/` file against the
  live `.<agent>/` copy. A live symlink and a file the bundle does not carry are
  never judged; a bundle file the node lacks is drift, and literal braces are
  compared as ordinary text. Exact recorded values replay without merging source
  defaults. Exits 1 on drift, 0 clean, 2 on a command error, so scripts branch
  on the exit code.
- `node reseed`: rewrites a node's seed surfaces from its recorded template —
  files the node lacks are added, files it has are overwritten, nothing is
  deleted, and `NODE.md`, `config.json`, and `memory/` are never touched.
  `--ref` reads the recorded folder at another commit (a ref where the folder is
  absent refuses naming the re-point remedy); `--template <path>[@<ref>]`
  re-points the node, recording the new path and the commit read with the
  unchanged listing, and prints the root-differs notice when the root branch
  holds another copy. The verb refuses over an active or paused node without
  `--force` and always from the node's own worktree (a node may not edit its own
  seed), records a `reseed` event, and advances the recorded commit; a recorded
  listing entry the template no longer carries warns instead of refusing. Bare
  reseed uses exactly the recorded inputs; an explicit `--ref` or `--template`
  adds target defaults only for missing keys and records the complete map.
  Existing values win, including values obtained from defaults. The preserved
  charter can remain drifted after a successful reseed.
- Template content guard: a template refuses a credential-named file anywhere
  and, under `agents/`, any dot-file; a file inside a seed surface that the seed
  would skip — a non-step file under `steps/`, an underscore-prefixed script, a
  loose file directly under `skills/` or `agents/` — refuses too, so every
  selected output is one the seed deploys and `node diff` never reports phantom
  drift. The credential names refused are `auth.json`, `credentials.json`,
  `*.key`, `*.pem`, `*.p12`, `*.pfx`, `id_rsa`, `id_ed25519`, `id_ecdsa`,
  `id_ecdsa_sk`, `id_ed25519_sk`, `id_dsa`, and `*.ppk`, matched case-blind at
  every materialize — init, `node diff`, and `node reseed` alike — naming the
  file; credentials never deploy from a template — a node links its own at seed
  time.
- `node merge --validate <script>`: runs a repository gate on the destination
  before the squash commit — bash runs `<script>`, a path relative to the target
  worktree root, from that root after the `.fractal/` restore and wiki index
  refresh, on a fresh merge and on `--continue` alike. The script must exit 0
  without changing the staged tree or leaving tracked unstaged changes (the
  merge stages none of its output); a failure restores a fresh merge's target
  and, on `--continue`, leaves the staged resolution in place for repair. A
  no-op merge (`Nothing to merge`) skips it. An absolute path, a `..` component,
  a symlink script, or a path escaping the target worktree is refused.

### Changed

- `codex` steps are priced from the per-response usage records codex writes to
  its session log during the step, read once the process exits, so a resumed
  thread's step records its own tokens rather than the cumulative total codex
  reports on stdout. A step that exits non-zero records `NULL` cost silently
  (the exit is the loop's to attribute); one that exits cleanly but runs on
  codex older than 0.153 (whose log carries no per-response records), whose log
  cannot be bound to its process, or whose turn spawned or drove sub-agent
  threads (each child writes its own log, and that spend is not priced), records
  `NULL` cost — never `$0` — and logs the reason.
- `codex` preflight: the model-acceptance probe runs as the leader of its own
  process group, recorded in `.step_pgid` for the probe's lifetime so `kill`
  reaps it by the same handle as a step, and is cancelled after the preflight
  timeout without an answer — TERM, a short grace, then KILL on the whole group.
  A kill or retire that lands during the probe stands the boot down as that
  terminal — the run row names it (`killed before boot`) rather than the probe,
  and a resume boot records no `pause` event over it.
- The loop boot reaps a live process group left under `.step_pgid` by a boot
  that died during its preflight probe (a pane killed out of band while codex
  was probed) before it records anything of its own, logging an `orphan` event:
  the probe runs before the `active` stamp, so no crash heal judges it, and the
  next boot would otherwise overwrite its only handle.
- The run-start pricing refresh runs for every step that runs a token-priced
  agent, configured model or not, since a `codex` step is priced at the served
  model its session log names; a `codex` node with no model set aborts preflight
  when no table can be fetched and none is cached
  (`Could not fetch pricing and no cached pricing.json exists.`), as a node with
  a pinned model does.
- The
  `no model set for <agent>; its cost cannot be priced and will not be tracked`
  preflight warning is removed: with no model set the spend is priced at the
  served model, a served model missing from the table is reported per step
  (`codex usage unpriced: ...`), and a cost cap over a model-less token-priced
  agent is still refused at the step launch.
- `node init`'s uncapped-spend advisory
  (`Warning: no --max-cost/--max-iters -- this node can run and spend without bound.`)
  fires for a token-priced agent with no model set, since its spend is priced at
  the served model, and stays quiet only for a model — pinned by flag, by
  template preset, or by `--inherit config` — that the price table lacks.
- `node merge` holds the squash to the node's commit scope: before committing,
  the staged paths outside `.fractal/` are judged by the node's scope roots and
  its project wiki (a repo-root node without a scope is unrestricted; a
  sub-project node without one is bounded to its project directory) — the same
  law `fractal commit` applies — and a path outside them refuses the merge. The
  worktree-root `.gitattributes` is admitted, at merge and at `fractal commit`
  alike, only when the whole change is init's own edit — HEAD's content followed
  by exactly the two lines the wiki tool appends (`# Wiki index merge driver`,
  `**/_index.md merge=wiki`); any other added or removed line makes it an
  ordinary out-of-scope path. The refusal names the paths and both remedies:
  widen the scope with
  `fractal node config set scope=<dirs> --path=<node worktree>` and commit it
  with `fractal commit "widen scope" --path=<node worktree>` (an uncommitted
  config change makes the rerun skip the merge-base advance), or rerun with
  `node merge --ignore-scope`, which lands the paths. A fresh merge restores the
  target on refusal; a `--continue` leaves the staged squash in place on every
  refusal, and its footprint remedies are `--continue --ignore-scope` or
  widening the scope and redoing the squash, since the widening commit lands
  after the hand squash. `--continue` also refuses unstaged tracked changes in
  the target (a hand-resolved squash must be fully staged: save any copy you
  need, stage the paths that belong to the resolution, and discard the rest with
  `git -C <target worktree> checkout -- <path>` — the merge restores every
  `.fractal/` path to the target's HEAD) and a node commit newer than the hand
  squash (an iteration or a nested child's merge landed after the operator's
  `git merge --squash`; the refusal names the redo,
  `git -C <target worktree> reset --hard HEAD && git -C <target worktree> merge --squash <branch>`).
- Leaked seeds on the user node are named and, where the merge owns them,
  cleared: before a squash into the user node, `node merge` judges the root's
  committed tree for seed directories of the root's own dotted nodes
  (`.fractal/<target>.*/`, so a `--base` merge into another tree's root judges
  that root) — the root owns no seed, so every one is a leak. Exactly what the
  strip removes — the merging node's seed at its own project prefix and its
  descendants' seeds at any depth — is named in one warning
  (`tracks seeds of <branch> or its descendants, leaked by an earlier merge: <dirs>; this merge removes them`);
  the rest, a same-named copy of the node's seed under another project prefix
  (the node re-created at a different project path) included, get a second
  warning with a
  `git -C <target worktree> rm -r -- <dirs> && git -C <target worktree> commit -m 'drop leaked node seeds'`
  remedy line that removes them from the tree and from the root worktree's disk
  (the copies are never live seeds, which sit in each node's own worktree; the
  check reads the committed tree, so a `--continue` never reports the
  hand-staged seed). A node target is not judged, since its branch legitimately
  carries other nodes' seeds (its ancestors' by fork, its descendants' by
  PREPARE merges, a sibling's by the merge-base advance). Whether the target is
  the user node is read from the repo's record of the target branch (so a root
  checked out in a linked worktree is still stripped and leak-checked), and a
  direct `merge.sh` call that cannot read the target's node config warns
  `could not read <target>'s node config; treating it as a node target` instead
  of judging it silently. A fresh squash whose only conflicts sit under
  `.fractal/` outside the node's scope roots resolves to the target's content (a
  path the target tracks returns to its content, a path it lacks is removed; on
  the user node the node's own seed is then stripped, while a node target keeps
  the copy it tracks) and continues with a warning naming the paths, while any
  other conflict fails and restores the target.
- Every mode prompt (`CHAT`, `CONTINUE`, `DETACHED`, `DRAIN`, `META`, `RESERVE`,
  `RESUME`, `SYNC`) holds the mode inside the commission's boundaries — frozen
  input, sealed or excluded channels, permitted reads, and commit and merge
  authority — and RESERVE's first step is `Commit only when authorized`, with
  useful artifacts otherwise retained at the commissioned private handoff path,
  rather than a blanket instruction to bring whatever is open to a committed
  state.
- Runtime dependencies gain `jinja2>=3.1,<4` (the template renderer) and
  `tomli-w>=1,<2` (the `_template.toml` record writer); environments synced
  before this release need a `uv sync` or a reinstall.

### Fixed

- `node merge` advances the node's merge-base with the target's content: after
  the squash commit lands, the node's branch gains a two-parent commit
  (`merge <target> (post-squash)`, parents the node's HEAD and the target's
  HEAD) whose tree is the target's post-squash tree with the node's own seed and
  descendant seeds kept, and the node's worktree takes it — so the node
  converges to what the target adjudicated (a hunk resolved against it, a file
  dropped from the squash, a restore to base content) and a later merge in
  either direction never lands a stale copy of a file the node did not edit. The
  advance is skipped with a warning when the node's worktree is dirty, on
  another branch, or holds an untracked or ignored file or directory in the way
  of a path the target now tracks — a rename on the target that lands where the
  node keeps a private file, or an untracked case-only alias on a
  case-insensitive filesystem, included, while a path the node tracks under a
  different case is not a collision (the update renames it), and neither is a
  path the node tracks at, under, or above the hit (the target turned a file
  into a directory or back — a type change the update performs); move it aside,
  and the next merge that lands work advances it (a fresh merge offering nothing
  exits at "Nothing to merge" before the advance — unless the restore dropped a
  `.fractal/` change outside the node's own seed and its descendants', the paths
  the restore warnings name, or a `.fractal/` conflict outside them resolved to
  the target's content, either of which still advances the merge-base so the
  node converges and the warning does not repeat; a node whose only offering is
  an edit to its own seed exits without advancing, and its next work merge
  advances it), and a failed worktree update rolls the worktree back before
  skipping. Recovery for existing trees: a merge run on any earlier release
  (1.0.0 through 1.2.0), whenever the tree was created, records the node's
  merge-base commit without content, and the first merge of such a node after
  upgrading still squashes from that base and can land stale copies of files the
  node never edited. A poisoned node with unmerged work lands that work with a
  merge first. The stale copies ride the squash onto the target as reverts; the
  footprint refusal names only a scoped node's stale copies outside its scope
  roots (restore those paths from the base on the node's branch, commit with
  `fractal commit "<message>" --ignore-scope --path=<node worktree>`, and
  rerun), while stale copies inside its roots ride the squash exactly like the
  unscoped case — so in both cases review the squash commit and restore any
  reverted file from the target's history, or run the recipe below before the
  first post-upgrade merge. A node that merges real work needs no recipe: that
  landed work merge advances its merge-base, and the advance converges the node.
  A node with nothing new still offers its stale copies: merging it lands them
  on the target as a revert commit and then advances the node onto the reverted
  target, so do not merge such a node — run the recipe first, closing step
  included. A scoped node whose stale copies all fall outside its roots is
  refused by the footprint check and never advances, so it needs the recipe too.
  The recipe adopts the base's tree in the node's clean worktree, discarding any
  unmerged work on the branch. Its checkout writes the base's copy over any
  untracked or ignored file in the node's worktree at a path the base tracks, so
  first check `git -C <node worktree> status --ignored --porcelain` and move
  such files aside. The steps:
  `git checkout <base> -- . ':(exclude,glob)**/.fractal/**'`, `git rm` any path
  `git diff --name-only <base> -- . ':(exclude,glob)**/.fractal/**' ':(exclude).gitattributes'`
  still lists, then, if `.gitattributes` lacks `**/_index.md merge=wiki`, append
  init's two lines (`# Wiki index merge driver`, `**/_index.md merge=wiki`),
  commit (the `.fractal/` exclude keeps the node's seed, at any depth, in place;
  the checkout adopts the base's `.gitattributes`, so only the `git rm` step
  excludes it), then, before the base moves again, run
  `git -C <node worktree> merge -s ours --no-edit <base>` — the node's tree
  already equals the base's, so recording the base's tip as a parent gives a
  correct merge-base with correct content (the step records that tip only when
  the base has moved since the poisoned merge; otherwise git reports
  `Already up to date`, and the adopt commit alone fixes the node). A plain
  `git merge <base>` does not fix this — the stale copy is the only changed
  side, so it wins without a conflict.
- Nothing under `.fractal/` rides a squash onto the target except a scope root
  of the merging node that is, or lies under, a `.fractal/` directory (a
  `--meta` node's scope is the target's seed directory, its work product): every
  other `.fractal/` path at any depth returns to the target's HEAD — a child's
  edit to the target's estate, a foreign node's seed, a sub-project descendant's
  seed under `<project>/.fractal/`, a stray file at the `.fractal/` root — with
  two warnings naming what the restore dropped: paths the target tracks are
  restored to its content, paths it does not track are removed, and the node's
  copy survives only in its branch history once the merge-base advance brings
  the target's tree into the node's worktree
  (`git -C <node worktree> log --full-history -- <path>` lists the advance that
  dropped the path first and the node's own commit below it;
  `git show <commit>:<path>` on that lower commit, or
  `git show <advance>^:<path>`, reads the copy; a plain `git log` follows the
  target's side and lists nothing). The squash therefore never adds the node's
  own seed or its descendants' seeds; on the user node's branch a copy the
  branch already tracks is stripped as well (a leak there), while a node target
  keeps a copy its PREPARE `git merge --no-ff` of the child tracks until it
  merges upward itself, so a child whose advance was skipped never inherits a
  deletion of its own live seed on its next merge of the parent. A fresh merge
  refuses before the squash when it would write over any file that exists
  untracked on the target's disk — an ignored private file such as `local.env`,
  or the user node's own live seed, self-ignored on the root but committable
  from a child — judged over every path the node added or changed since the
  merge-base that the target's HEAD does not track, a file sitting where the
  squash would create a directory included ("would overwrite untracked files in
  `<target>`'s worktree"), naming the files to move aside or drop from the
  branch; a tracked file the node replaced with a directory is the squash's own
  type change, not a collision, and a `--continue` cannot prevent that
  overwrite, since the hand squash has already done it.
- `node merge` runs one squash at a time per repository: a repo-wide merge lock
  (`.worktrees/.merge.lock`, removed by `fractal destroy` with the rest of the
  plumbing) queues two sibling merges into one target instead of letting them
  interleave their index writes and leave the target half-merged, and an
  interrupt (SIGINT) delivered to the `fractal node merge` process is forwarded
  to the merge script: before the squash commit its restore trap resets the
  target and marks the merge event failed instead of leaving the squash staged
  (an interrupt that lands while the event is still being opened closes it as
  failed too); once `git commit` has moved the target's ref the squash has
  landed, and the merge finishes it — the merge-base advances, the event closes
  as completed, and the command prints `Squash-merged ...` and exits 0 — rather
  than reporting a restore. An interrupt during the advance finishes the node's
  worktree update or rolls it back, warning only when an advance was underway;
  one during a no-op merge's bookkeeping prints that arm's own summary
  (`Nothing to merge: ...`) with no advance warning. The "restored" verdict is
  judged by the target's state, not by git's exit code, and a squash that fails
  after git wrote the index (a stale or unwritable `SQUASH_MSG`) is reset and
  its markers cleared, reported as failed after staging.
- A fresh `node merge` that exits at `Nothing to merge` now clears git's
  `SQUASH_MSG`/`MERGE_MSG`/`AUTO_MERGE` markers in the target, so a later bare
  `git commit` there no longer prefills the stale squash message (1.0.0 through
  1.2.0 left them behind).
- `fractal init` warns when an adopted `wiki/_index.md` carries no frontmatter
  stamps, naming the `wiki update --path=wiki` and commit to run before
  initializing nodes, instead of letting sibling nodes conflict on its
  `created:` line when they merge. It also warns when `.gitattributes` lacks the
  `**/_index.md merge=wiki` line, naming the append and commit to run first,
  since git reads the attribute from the target's own tree and an adopted wiki
  without it conflicts on its index at the first merge where both sides changed
  the index.
- `node init` into a fresh worktree whose fork point already carries any file
  under `.fractal/<branch>/` (a whole or partial copy of an earlier node of the
  same name, PREPARE-merged or leaked) warns, removes the directory whole, and
  seeds it afresh, so the init's flags hold and a leaked `NODE.md` alone never
  becomes the charter.
- `node init --path <dir>` refuses a `<dir>` below a node worktree's root,
  naming `--path <repo root>/<project>` as the form to use, since under
  `.worktrees/` the path stands for the parent node and a sub-project below it
  cannot be carried.
- `node delete` prints the unmerged-work warning before the confirmation prompt
  (and before the teardown under `--force`), and
  `Deleted branch: <branch> (was <sha>)` names the discarded tip.
- `node init --meta` spells the scope as the target's seed directory relative to
  the meta node's own project, so a meta node for a sub-project target
  initialized from that target's worktree (or from the repo root) commits and
  merges within its scope; one initialized from a different sub-project is
  refused at init, naming both projects.
- `node delete` counts a `--meta` node's edits to its target's seed directory as
  unmerged work: a scope root that is, or lies under, a `.fractal/` directory is
  judged like any other path (only the node's own seed and its descendants' are
  waived), so an unlanded edit to the target's contract warns before the prompt
  and on the teardown instead of being discarded silently.
- `node delete` prints the unmerged-work warning for every live descendant
  before the confirmation prompt (and before the teardown under `--force`), each
  judged against the deleted node's surviving merge target, and each warning
  reads once.
- `node init --meta` refuses when the derived scope root would contain
  whitespace (a target in a sub-project directory with a space), naming the root
  and the remedies, since the scope list splits on whitespace and would store
  the root as two; nothing is created.
- `node retire` refuses an already-retired node
  (`Cannot retire: node is already retired.`), so the recorded pre-retire status
  stays the real one and `unretire` restores it exactly.
- A cost-ledger read that fails before the run's first good reading holds the
  budget probes without blaming unpriced steps: the untracked-spend warning
  fires only once a successful read proves the run untracked, so a contention
  window at run start spends neither that warning's once-per-loop-process latch
  nor its attribution.
- The reserve-entry probe at each iteration top reads the run's spend through
  the same guarded reader as the other budget probes and holds on unknown spend,
  so a ledger read that fails before the run's first good reading — one failed
  read is enough on a resumed run whose steps are all unpriced — never enters
  RESERVE, which would run the iteration as a wind-down with every approval gate
  skipped.
- The process-group identity check arbitrates a leaderless group by its members:
  when `ps -p` finds no leader for a recorded `.pgid`/`.step_pgid` group, the
  group counts as alive only if a process-table walk lists a member in it, so a
  reaped loop whose group id still answers `killpg` for a few milliseconds
  during another walk is judged dead instead of standing down the crash heal or
  a lifecycle refusal until the next probe.
- The process-group identity check reads the leader's start instant in UTC: `ps`
  prints a local wall-clock instant, ambiguous through the hour a DST fall-back
  repeats, so a loop or agent group spawned in that hour's first pass dates no
  later than its own record instead of reading as a recycled id for the whole
  run — which would reap the live loop's record through the crash heal and close
  its rows while it keeps running, boot a second loop over it on a later
  `start`, and drop the record before `kill` signals.
- The pricing refresh reports an unwritable cache directory (a read-only or
  foreign-owned `~/.fractal`, a full disk) as a failed fetch — `stale` with a
  cache, `missing` without — so the loop's preflight aborts with
  `Could not fetch pricing and no cached pricing.json exists.` and an exited run
  row, instead of a raw `PermissionError` escaping ahead of the run row and
  stranding `.status` at `idle`.

## [1.2.0] - 2026-08-24

### Breaking

- Every command reserves exit 1 for its own nonzero outcome — a dirty
  `commit --check`: a command error (an unresolvable node, a refused lifecycle
  signal, a rejected commit message) exits 2 with an `Error:` line on stderr,
  beside typer's usage errors — a script gating on exit codes must branch
  accordingly, never reading a failed run as a command's own nonzero outcome.

### Added

- `node init --profile=<name>` + init-time fill-sheet validation: a profile is a
  repo-provided seed bundle under `.fractal/profiles/<name>/` (`steps/` seeds
  the step list, `NODE.md` a deployment-ready charter), and the charter's
  fill-sheet is validated before any worktree exists — its two authored sections
  must be present, every `pin:` line must resolve to a commit and match `--pin`,
  and every `docket: <path>` line must resolve at the pin — so stale pins, stale
  docket rows, and truncated seeds die at init instead of costing the
  commission's opening seat. (Profile config presets are a follow-up; caps and
  modes stay flags.)
- Resumed iterations are no longer context-blind: the harness re-reads the
  node's unread inbox and appends the digest (metadata, priority first; sealed
  mailboxes stay sealed) to every seat of a resumed iteration, so directives
  that arrived after the plan froze are in context before any replayed decision
  executes.
- `node start --continue --drain`: the harness runs the continued run as a drain
  — `_DRAIN` rides every seat's environment,
  `node init`/`node start`/`node update`/`node resume` refuse under it (spawns,
  re-arms, and subtree wake-ups are blocked, not just discouraged), and the
  DRAIN mode doc directs every seat to close out.
- Billing-class breaker: three consecutive instant zero-cost step failures (the
  dead-credits signature) back the loop off exponentially (60s doubling to 1h)
  instead of redispatching hot, announce themselves as `PAUSED: billing` on the
  pane and in the `node list` detail column, and self-clear on the first
  completed launch — the probe; a failure that spent real money never reads as
  an outage.
- Iteration-gap alarms: iteration numbers that advance with no recorded row
  (iterations consumed but never executed — a fleet-wide transient once ate four
  in eleven minutes with zero trace) flag the `node list`/`node status` detail
  column with the missing span (`iteration gap 2.19-2.22`), and the loop warns
  on stderr the moment a fresh row lands past a gap.
- Sealed mailboxes (`sealed` config key; `node init --sealed`): while sealed,
  every message a node hosts is held out of its own seat's context — empty
  listings with an `inbox sealed` notice, a refused `radio read`, hosted rows
  dropped from threads — keyed on the loop-exported `_NODE`, so operator shells
  adjudicate freely and the node's own writes (verdicts) still file;
  `config set sealed=false` unseals. The enforcement half of verifier isolation:
  sealed traffic can no longer leak into a verifier's context through routine
  triage.
- Radio fan-out with per-recipient receipts and relay lineage: `radio send`
  takes a repeated `--node` (every recipient validated before any copy lands),
  and every `--node` send prints one `<uuid> <node>` receipt per recipient on
  stdout — one contract whatever the roster's length, while bare and `--parent`
  sends keep the bare UUID. `--relay-of <uuid>` marks a copy as the relay of an
  order, and the new `radio relays <uuid>` lists every recorded relay — the
  check that a descendant-relay obligation actually executed — keyed on the
  recorded marks alone, so a withdrawn original (`unsend` deletes the original,
  never the copies) stays auditable.
- `node list --json`: a JSON array of typed row objects (mutually exclusive with
  `--csv`), completing the machine-readable trio with `node activity --json` and
  the radio listings' `--json` — operator instruments no longer need comma-split
  CSV scraping that an odd title can corrupt.
- Unmistakable failure frames: every failed `fractal` command closes with a
  `FAILED (exit N)` line as the LAST line of output (bold red on a tty, bare
  text in pipes), so an error frame read through `tail -1` can never pass as
  success; unknown options keep the usage line naming the correct invocation.
- `node list` gains a typed `end_reason` column (riding `--json` and CSV alike):
  a closed vocabulary naming a settled row's landing — `goal_met`,
  `run_exhausted`, or `final_iteration_failed` on a completed row;
  `cost_budget`, `timeout`, `setup_abort`, `final_iteration_failed`, or `other`
  (recorded but unmapped) on an exited one — derived from the run row's typed
  facts and the loop's own recorded reason strings, null when nothing is
  recorded (a reconcile-healed crash) and on every other status, so machine
  consumers stop literal-matching the `detail` prose to tell landings apart.

### Changed

- `node list`'s documented schema matches what it prints: the `detail` and
  `spend` columns are listed, and the `detail` vocabulary is enumerated (pending
  signals, exit reasons, `run exhausted:`, `orphaned`, `model drop`,
  `iteration gap`, `PAUSED: billing`).

- The wiki contract tests pin plasma-wiki's new merge and lint contracts (the
  union merge driver — both sides' link rows survive an `_index.md` merge,
  deduplicated, with `wiki update` re-sorting and pruning stale rows — and typed
  lint issues with exit 0 clean / 1 issues / 2 command error). The suite now
  requires a plasma-wiki carrying those contracts (newer than 1.2.0); no fractal
  runtime code needed changes — it consumes lint by boolean exit code only,
  which is unchanged.

- The census distinguishes the two `completed` landings: a run that ended on its
  iteration cap surfaces as `run exhausted: Reached max iterations (N)` in the
  `node list`/`node status` detail column, while a drained finish stays bare — a
  run-out lane (usually a re-continue candidate) can no longer pass as
  done-conditions-met; `--continue` keeps looping per its per-run `max_iters`,
  pinned by test.

- The seeded COMMIT step's sign-off is unconditional: the parent-is-root
  conditional is gone, so a finishing node posts its sign-off (and any
  operator-ordered signal with it) whatever its position in the tree — the
  mechanical cause of silently dropped ordered signals at closeout. Existing
  nodes keep their seeded step copies; re-seed (`node init --reset`/`--steps`)
  to pick the new text up.

- Model pins are honored or the step fails loudly: the ambient
  `CLAUDE_CODE_SUBAGENT_MODEL` forcing var is unset at invocation compose (like
  the effort knobs) and removed from the seeded node settings — it silently
  rerouted every pinned fan-out sub-agent onto the session model once — and a
  model drop the one re-dispatch cannot resolve now books the step and iteration
  failed with the drop named, never a clean completion over wrong-model output
  (the node is never killed: the loop warns at the next iteration start and
  moves on). The iteration row records the model that actually served when its
  steps agree, so divergence from the pin is visible in the row and the
  `node list` detail column.

- Config edits take effect live at each key's natural boundary — pacing
  (`interval`/`sleep`) now re-reads at the next sleep call and `iter_timeout` at
  the next iteration, joining the already-live
  `max_iters`/`step_timeout`/`wait`/cost caps — and the per-key boundary table
  is documented, so a mid-run edit can never silently no-op.

- Seat-death backstop commits carry their context: the auto force-commit's
  subject names the step it follows (`auto after EXECUTE`) and its body the step
  and the newest plan's title — buried real work no longer costs archaeology at
  forensics and merge screens.

- fractal owns its estate staging: any estate file an ignore rule held out of a
  commit is re-evaluated against fractal-normal rules alone (the shipped exclude
  template plus committed per-directory `.gitignore` files) and force-added when
  only a machine-local layer — a foreign `info/exclude` line,
  `core.excludesFile` — held it, so one stray broad exclude can no longer
  silently unstage (or hard-fail) the records canon requires nodes to commit;
  the generated exclude block and the stage excludes also cover the legacy
  `registry.db` spelling and its SQLite sidecars (`registry.db-*`), mirroring
  the modern `.db`/`.db-*` pair — a hot WAL or journal swept into a commit is a
  torn byte capture of a database another process is mid-write on.

- Radio listings are read-your-writes and watermarked: `messages`, `sent`,
  `feed`, `thread`, and `subs` resolve the acting node exactly like the writing
  verbs (loop-exported `_NODE` first, else the cwd; `--path` still selects
  another mailbox), so a delivered send is visible in its sender's own next
  outbox listing; every listing closes with an
  `as of <instant> (acting as <branch>)` freshness watermark on stderr — the
  recorded cut to quote when grading from a listing, read before the query so a
  row a concurrent sender lands mid-render is never endorsed as absent.

- `node stop`'s wait-for-the-seat contract is pinned by test and documented: a
  stop landing mid-step waits for the in-flight agent to complete — it never
  signals or tears the running seat (`node kill` remains the immediate path) —
  and the docs now state prominently that stop cascades over the target's entire
  subtree, children first.

- `node kill` lands on `idle` nodes: a booting spawn is reaped and a
  never-started spawn is stamped `killed` so it can never activate — an unwanted
  spawn no longer gets a head start while an operator poll-watches for its
  activation.

### Fixed

- A credential parked in a node's estate no longer rides a commit silently.
  Containment was inverted against risk: the record allowlist bounded only the
  force-add that overrides a host's ignore rules, so the same dotenv, private
  key, or downloaded token was loudly refused where a host rule already fenced
  it — and swept into history by the plain add wherever nothing did, which is
  the default state of a fresh clone. One content law now bounds both paths, so
  what a node's own directory folds into history never turns on whether an
  ignore rule happens to cover it, and a refusal is named in the commit output
  either way rather than inferred from an absent file. Because the law must hold
  for a normal node, it describes everything an estate legitimately holds — the
  canon-required records at their text suffixes, plus the estate's own tool
  state: git's empty-directory placeholder (`plans/.gitkeep`) and the memory
  wiki's settings directory (`memory/.wiki/`), whose declared-root marker the
  wiki CLI reads the memory back through. Both already committed and still do;
  no file class is newly admitted to history, and the classes now withheld are
  exactly those outside the law (keys, certificates, archives, binaries, and
  anything a node parks at the estate root). The clean check learns the same law
  for untracked estate paths, for the reason it already rides the stage's own
  excludes: content no pass may ever stage would otherwise read as permanently
  dirty and fire the loop's force-commit net every iteration over a file that
  can never clear.
- A draining seat can no longer spawn its way out by moving. The drain's
  spawn/re-arm refusals resolved the acting node from `_NODE`, else the working
  directory — both the seat's to rewrite — so
  `env -u _DRAIN -u _NODE -C <sibling worktree> fractal node init ...` resolved
  to a real but *wrong* node the drain never binds, and the same command from
  outside every worktree resolved to no node at all and failed open. Two nodes
  were spawned from a live drain that way. The guard now also asks the operating
  system: the loop makes each agent invocation its own process group leader and
  records the id, so the tree can ask which of its open draining runs owns the
  calling process — attribution no `env -u` or `cd` rewrites. An operator's own
  shell is in another group and acts normally, as before.
- A child in its boot window no longer escapes a `stop`/`finish` cascade
  permanently. Both verbs made a single pass over the descendants live at that
  instant, so a child still `idle` for the moment between `node start` returning
  and its loop's `active` stamp got no signal row at all — while the operator's
  command reported success. It then ran on unattended after its manager settled,
  and under `finish` blocked the manager's drain-wait until its own `max_iters`
  ran out. The sweeps now re-enumerate to a fixpoint (as `kill` and `pause`
  already did), and a loop that boots while an ancestor still carries a pending
  stop or finish adopts that signal onto its own run and honors it at the first
  boundary — the graceful-signal twin of the pause latch a booting loop parks
  itself against.
- A read-only census no longer SIGKILLs a healthy loop that has no tmux session.
  `fractal node _loop` is a supported bare entry point (`start.sh` execs it, and
  a tmux-less host has no other), but crash reconciliation read the tmux probe's
  "no such session" as proof the loop had died — so any command reaching
  `Node.status_detail`, `fractal node list` included, stamped the node `exited`
  and TERM/KILLed the running loop's whole process group, in-flight agent and
  all, leaving one `orphan` event as the only trace. A bare launch records no
  socket, so that answer is about a server the loop never joined; its own
  recorded process group now overrules the probe.
- A mailbox selector no longer selects who is reading.
  `radio messages --json --body`, `radio messages --saved`,
  `radio feed --saved`, and `radio thread` all emit message bodies, but resolved
  their acting node from `--path` — so the owner-only rule `radio read` enforces
  was decorative for anyone who could pass the flag, and the same bodies rode
  out through a listing with no read receipt. Worse, it broke the mailbox seal
  outright: a sealed seat that unset `_NODE` and stepped into a sibling worktree
  resolved to a real but wrong actor the seal never binds, and got every held
  message and the pre-seal archive. Those four surfaces now resolve the reader
  the way `read` does (never from `--path`) and refuse a foreign mailbox's
  read-only channels and its archive; a caller with no resolvable identity is
  refused too, instead of failing open. Plain metadata listings are unchanged —
  they name rows, not contents, and acting as another node through `--path` is
  the operator surface they exist for.
- The estate-record force-add survives a record it cannot stage: git stages
  nothing when any one path in a batched `git add -f` is dead or unindexable
  (exit 128), so a single vanished or permission-dead estate file aborted the
  whole commit — the `--force` backstop save included, leaving the node unable
  to commit at all until a human cleared the path. The pass now retries per
  path, stages every record it can, and names the ones it could not.
- A force commit's body folds in the record pass's notices — the force-staged
  list and the non-record refusals — beside the staged-sweep warnings: the
  console notice dies with the run's pane, so the one durable record that a
  backstop save overrode a host ignore layer (and that credential-shaped files
  sat in the estate) is now in git history.
- The "skipped by ignore rules" alarm covers user lines in `.git/info/exclude`:
  the suppression keys on fractal's managed block by its line span, never the
  whole file, so a foreign pattern in the file's user territory no longer eats a
  deliverable in silence.
- The force-add notice names worktree-relative paths, matching the refusal
  notice beside it — absolute machine-local paths no longer print, nor land in a
  force commit's body.
- An empty `--node` value refuses instead of resolving to self: `--node "$PEER"`
  with an unset variable landed an urgent fleet order in the sender's own inbox
  under a clean exit 0.
- The fill-sheet pin gate reads every `pin:` spelling git accepts: uppercase hex
  and short (4+ hex) abbreviations validate and gate against `--pin` case-blind,
  and a spelling the gate cannot read as a sha (symbolic, or below the four-hex
  floor) refuses outright — any such line was silently invisible to the gate,
  deploying unvalidated and anchoring the charter's docket rows at HEAD instead
  of the declared commission pin.
- A profile-seeded node's init banner says the seeded task is ready to review
  and start, instead of instructing the operator to author the charter the
  profile already authored (following that instruction invited overwriting a
  pinned commission).
- `node list --csv --count` refuses like `--json --count` already did: `--count`
  silently won and handed a CSV consumer a bare number — a shape it never asked
  for, with no error.
- Seal enforcement closes its archive and environment bypasses: a sealed seat
  can no longer `radio save` a hosted message and read the body back through
  `messages --saved` (the archive is a body surface; pre-seal archives are held
  too), and the seal resolves its actor env-first *then* by the working
  directory, so scrubbing `_NODE` inside the seat's own worktree no longer lifts
  it.
- Drain enforcement is durable, not advisory: `--continue --drain` records the
  drain on the run itself, so the spawn/re-arm refusals survive an environment
  scrub and a pause/resume of the drain run (a resumed drain silently became an
  ordinary run before).
- The resumed-iteration inbox digest renders sender-controlled headers as
  quoted, single-line, length-bounded data with block-opening markup stripped,
  under a banner naming it untrusted and non-authoritative — a crafted subject
  can no longer read as an instruction in another node's context.
- The estate force-add is bounded to the node-record allowlist (known record
  dirs and files at text suffixes, no dotfiles): the pass overrides the ignore
  layer a host fences secrets in, so a parked `.env`, key, or archive is refused
  by name instead of staged, and every force-add is reported on the commit
  output.
- Every alarm this wave added is now proved in both directions — the billing
  breaker's non-arming guards (exit 127, slow, and paid failures), the loop-side
  iteration-gap alarm, the census billing detector against the step sequences a
  real run books (never-run tails and open rows are bookkeeping, a paid failure
  breaks the streak), the seal's hold on the resumed-iteration digest and on
  threads, served-model recording when divergence beats the seeded pin, the
  `--drain` launch wiring, the killed-before-boot stand-down, the live
  `iter_timeout` re-read, `send_many`'s all-or-nothing dry pass, the baseline
  force-add under a hostile external ignore, and `--pin` without a profile.
- An iteration whose step sequence a budget ceiling cut short books `stopped`,
  not `completed`: a gate interrupt could book a goal-met lap whose steps all
  read `stopped` and whose launches never happened.
- The registry database's SQLite sidecars (`registry.db-wal`/`-shm`/ `-journal`)
  are excluded from every stage, so a mid-write snapshot can never be committed
  beside an excluded main file.
- A live retune the loop cannot honor (an `interval` under the live
  `iter_timeout`) warns once per distinct value instead of once per iteration,
  so the rejection no longer buries every later warning.
- The force-commit backstop survives a non-UTF-8 plan file: the plan title is a
  cosmetic context line and now degrades instead of raising out of the save that
  exists to rescue the work.
- `radio relays` refuses an unknown UUID instead of answering "0 relays
  recorded" — an empty listing means the relay never happened, so a typo'd UUID
  would indict a node that relayed faithfully.
- Fan-out receipts print as each copy lands, so a mid-fan-out failure no longer
  discards the record of deliveries already made (silence there invites a
  re-send that double-delivers).
- `node list --json --count` refuses instead of silently printing the bare count
  a JSON consumer never asked for.
- The estate-record force-add stages what still exists: a held file deleted
  between the pass's `ls-files` snapshot and its `git add -f`
  (ignored-and-untracked estate files are exactly what a user's `git clean -X`
  removes, and estates churn under the node's own housekeeping) no longer fails
  the add and aborts the whole commit after the scope sweep already staged the
  iteration's real work.
- An interrupted billing-gate wait books the gated step and the never-run tail
  as `stopped` rows (`billing gate interrupted`, knowable-zero spend), so the
  one path to a zero-row completed iteration — the gate guards step 1 too — now
  leaves `node activity` a trace of which steps the outage plus interrupt
  consumed; the iteration and run labels are unchanged.
- The retry/breaker backoff polls `finish` alongside pause, stop, and the
  subtree ceiling, so a cascaded budget finish — the very signal a billing
  outage produces — lands within seconds instead of sleeping out a breaker wait
  of up to an hour and buying one more dead probe launch (a pending finish
  silences the ceiling poll, so nothing else could fire).
- The census `PAUSED: billing` mirror excludes cannot-exec launches (recorded
  `agent launch failed`) exactly like the loop's breaker, so a broken agent
  install — whose loop is hot-retrying with no breaker armed — renders as the
  fault it is instead of steering the operator at a credit refill.
- An idle-target kill stamps `killed` under the `.worktrees` flock before the
  reap, so a kill racing a mid-validation `start` is fully serialized against
  the loop's flock'd boot check: kill-first stands the boot down, loop-first
  keeps the reap a live target — a post-reap stamp let the reap no-op on the
  not-yet-booted session, the loop boot in the window, and a live loop burn
  spend indefinitely under a `killed` census row with nothing left to reap it.
- Adversarial-review hardening of this wave's own changes: the resumed-seat
  digest reads the inbox channel only; relay UUIDs normalize case like every
  other verb; a kill that wins the boot window stands the loop down instead of
  being overwritten `active`; the seal also covers `feed` self-subscriptions and
  `radio relays`, and the seat-facing refusals stop naming the unseal command; a
  non-billing failure breaks the breaker's streak and an interrupted breaker
  wait never buys a hot launch; a goal-met finish with a cap-overshoot note no
  longer renders as `run exhausted`.
- The repo-hygiene version-agreement test pins the `.cruft.json` project version
  too (mutation-checked), so a bump that misses the cruft context fails on the
  PR instead of at the tag-time build gate.
- The finish ceremony is idempotent across a swallowed commit: a deliberate
  `node finish` whose run died before the terminal cascade consumed it (a torn
  seat, a stop interrupting the drain, the force-commit backstop racing the
  wind-down) carries onto the next `--continue` run and books immediately — a
  docket-met node can no longer keep iterating and burning budget;
  budget-stemmed finishes stay with their run. A timed-out step whose backstop
  finds nothing to stage is named loudly (`timed out with no committed output`)
  instead of silently voiding the pass.
- A deliberate finish whose final iteration died no longer lands byte-identical
  to a clean one: the run row records `final iteration failed` and the census
  detail column names it, the same honesty the max-iters leg already enforced —
  the dead tail was visible only in `node activity` before.
- Killing an idle node is quiet: a never-started spawn has no run for the
  run-scoped kill signal to hang off, so the write is skipped instead of warning
  `no runs found; signal not set` on every successful reap (the kill event still
  carries the attribution).
- A sealed seat can no longer unseal itself: `config set sealed=false` refuses
  from inside the node the seal binds, so the one call that would hand the seat
  every held message — and render every other seal guard decorative — is now the
  operator's or the parent's alone.
- The seal covers the verbs that curate or adjudicate a held row, not only the
  ones that read it: `radio unsave` no longer lets a sealed seat destroy an
  archive it cannot read (the seal protects the archive's integrity, not just
  its confidentiality), and `radio react`/`radio reply` refuse over a hosted
  message instead of moving counts the adjudicator will later read and, in
  reply's case, disclosing the held message's sender in the confirmation.
- The drain's re-arm refusal reaches the loop entry the guarded verbs front:
  `node _loop` is what `start.sh` execs, so a draining seat could re-arm any
  node in the tree by calling it directly — the front doors locked over an open
  back one, and the re-armed run was invisible to the one-loop-per-node
  invariant. The drain run's own relaunch after a park stays exempt.
- `fractal init` refuses under a drain like every other creation verb: the
  user-node branch returned before the guard, so a draining seat could stand up
  a whole new tree — its own database, radio, and a root to spawn from.
- The census `PAUSED: billing` mirror also excludes the other cannot-exec shape:
  an agent or wrapper that runs and exits 127 books `agent error (exit 127)`,
  and only the spawn-level `agent launch failed` was disqualifying the streak —
  so a broken install had the census screaming credit outage at an operator
  while the loop burned launches at full speed, the exact misdirection the guard
  exists to prevent.
- `--since` refuses anything that is not an ISO 8601 date or timestamp on every
  listing that takes it (`radio messages`, `sent`, `feed`, `--saved`). The value
  went straight into a lexicographic comparison, so a mistyped or wrongly
  formatted cut (a US-style date, a Unix epoch) either emptied the whole mailbox
  under an affirmative `0 unread (0 total)` or filtered nothing at all while
  looking like it had.
- A listing filter that could only ever be empty refuses instead of narrating a
  false record: `radio messages --channel` over a channel the mailbox does not
  host, and `radio feed --node`/`--channel` over an unregistered node or a
  channel held by no subscription. The write side already refused the identical
  typo loudly; a real-but-empty channel still lists quietly.
- The billing breaker gates every agent launch, not just the work step: the
  before-step SYNC fired ahead of the gate, so an armed breaker on a sync-mode
  node (the shipped default) still bought one hot invocation per gated iteration
  — one per hour even at the backoff cap. SYNC outcomes now arm and clear the
  streak too, so an outage trips the breaker after three dead launches instead
  of six.
- The wiki tool's self-ignored derived cache (`<wiki>/.wiki/cache/`) stays out
  of git history on every commit path. The baseline's force-add overrode the
  cache's own ignore, and the cache embeds per-page mtimes that every
  `wiki update` rewrites — so once tracked it churned in every node commit,
  sibling copies never byte-matched (a guaranteed merge conflict on otherwise
  disjoint wiki work), and a re-merge whose only surviving offering was that
  churn died at the squash commit as a false hard failure. The stage excludes
  now bar the cache from the baseline and every work commit alike, a work commit
  that finds the cache tracked drops it from the index (the tool keeps the
  on-disk copy), and the merge re-checks the staged squash after the parent's
  wiki refresh — a squash the refresh fully reverts lands on the designed
  "Nothing to merge" no-op instead of dying on the empty index.

## [1.1.0] - 2026-07-28

### Added

- Cost and model accounting: every assistant row records its served model and
  running cost, `node list` shows each node's run spend, and the status
  qualifier sits in its own detail column.
- Model-drop enforcement: a step whose served model drops off the pinned model
  is re-dispatched once, and unresolved drops are marked in the detail column.
- Step session attribution: a radio message stamps the acting step's recorded
  session (via the loop-exported `STEP_ID`; own-node steps only, so sessions
  stay sender-owned), falling back to the node's woven session outside a step.
- `node merge --continue` finishes a hand-resolved squash merge and warns which
  files the continue resolved against the node; merges chain into delete and
  report each reaped worktree's size.
- TUI: chat sends queue while a turn is running and `ctrl+g` interrupts; the
  node/descendants log scope persists per branch; the radio composer clears
  subject and thread after a send.
- `node init --steps` seeds the step prompts from an explicit directory instead
  of the package seed.
- The README warns that nodes run their agents without permission prompts by
  default.

### Changed

- Radio identity: every verb that writes a row attributed to the acting node
  (`send`, `post`, `reply`, `react`, `unsend`, `save`, `unsave`, `sub`, `unsub`,
  `channel create`, `channel delete`) resolves the actor env-first — an explicit
  `--path` wins, else the loop-exported `_NODE` names the calling node, else the
  cwd's node acts; pure listings keep `--path` as a subject selector.
- Tree scoping: `reset`, `destroy`, and the tree-wide verbs (`pause`, `resume`,
  `track`, `untrack`, `open`) take the root branch as an optional argument and
  otherwise infer it from the caller's branch; `destroy --all` is the only
  repo-wide verb.
- Effort is flag-only: ambient `CLAUDE_EFFORT` / `CLAUDE_CODE_EFFORT_LEVEL`
  variables are unset when composing an agent invocation, so an operator shell's
  effort never overrides a step's pinned effort.
- Each seed directory hides behind its own ignore entry instead of the shared
  block, and codex's engine-materialized `skills/.system/` tree stays out of git
  and out of every work commit; `resume` refreshes the repo's exclude block so a
  stale worktree heals itself.
- Top-level nodes are directed to radio the user inbox to report out, and the
  fractal skill always asks about decomposition before running.
- Parent codex instructions files carry to spawned children.
- User-facing output renders em dashes.
- A `--max-cost` retune below the enforcement floor names the floor it sits
  under.
- The `plasma-fractal` dist and its `fractal` pointer declare themselves
  POSIX-only via an `Operating System :: POSIX` classifier: the config and
  worktree locks use `fcntl` file locking, and the node machinery drives tmux
  through POSIX shell scripts, so the package does not import on Windows.

### Fixed

- Drain-wait syncs render correctly in the TUI.
- List-valued config keys normalize their entries at the setter.

## [1.0.0] - 2026-07-21

Initial release of `plasma-fractal`, with the `fractal` pointer dist on PyPI
pinning it in lockstep.

[1.0.0]: https://github.com/plasma-ai/fractal/releases/tag/v1.0.0
[1.1.0]: https://github.com/plasma-ai/fractal/compare/v1.0.0...v1.1.0
[1.2.0]: https://github.com/plasma-ai/fractal/compare/v1.1.0...v1.2.0
[1.3.0]: https://github.com/plasma-ai/fractal/compare/v1.2.0...v1.3.0
[1.4.0]: https://github.com/plasma-ai/fractal/compare/v1.3.0...v1.4.0
[unreleased]: https://github.com/plasma-ai/fractal/compare/v1.4.0...HEAD
