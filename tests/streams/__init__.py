"""Captured agent streams for the ``fractal`` test suite.

Each stream is a copy of a live agent capture, its session id written as
``@SESSION@`` for a test to fill in:

- ``agy_tool`` (Antigravity CLI 1.6.1, ``stream-json``): one ``run_command``
  step emits ACTIVE and DONE, then the reply arrives in two deltas. The
  working directory reads ``/work`` and the tools list is abbreviated.
- ``claude_background_wait`` (claude 2.1.300, trimmed ``stream-json``): the
  agent backgrounds a command and ends its turn, its result on line 18;
  claude waits, then wakes it on the task's notice for a new reply (from
  line 23) closed by its own result on line 33.
- ``muse_subagent`` (Muse Code 1.4.25, ``muse exec --json --model
  muse-spark-1.3``, whole): the agent spawns one sub-agent and waits on it
  (the two ``tool.result`` frames, lines 26 and 48), then answers in three
  ``run.output.delta`` frames; the run's sole ``run.model.configured``
  (line 3) and ``run.usage`` (line 73) name the pinned model only, and a
  completed ``run.terminal`` closes it on line 74. The user's home reads
  ``/home/user``.

Each ``<name>.jsonl`` beside this file loads as the attribute ``name``: the
stream's lines in order, each ending in its newline, as the agent printed
them.
"""

import pathlib


def __getattr__(name: str) -> list[str]:
    path = pathlib.Path(__file__).parent / f'{name}.jsonl'
    if path.exists():
        return path.read_text(encoding='utf-8').splitlines(keepends=True)
    raise AttributeError(name)
