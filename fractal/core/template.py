"""Functions for node seed templates."""

from __future__ import annotations

import difflib
import fnmatch
import io
import json
import pathlib
import re
import subprocess
import tarfile
import tempfile
import tomllib
from typing import Any, Optional

import tomli_w

import fractal.util
from fractal.constants import CONFIG_FILE, FRACTAL_FOLDER, WORKTREES_FOLDER
from fractal.typing import PathLike

from .agent import command_base, resolve, supported
from .config import KEYS
from .render import render_seed, rooted_references

__all__ = []

#: template-local defaults and per-node provenance filename
TEMPLATE_FILE = '_template.toml'

#: top-level input names stay distinct from runtime $UPPER variables
_VALUE_NAME = re.compile(r'[a-z_][a-z0-9_]*')

#: Jinja names that cannot refer to a supplied context input
_RESERVED_NAMES = ('true', 'false', 'none', 'not', 'self')

#: the keys a provenance record carries beside its [values] table
_PROVENANCE_KEYS = frozenset({'path', 'commit', 'include', 'exclude', 'shared'})

# a recorded commit is the full sha the folder deploys at -- the verbs
# that act on a record resolve it verbatim, so anything shorter refuses
_COMMIT_SHA = re.compile(r'[0-9a-f]{40}')

# refusal for a template ref that resolves to no commit -- materialize and
# the node verbs' own resolve sites raise it, so the wording stays identical
_UNRESOLVED_REF = 'Template ref does not resolve to a commit: {ref!r}.'

# codex trusts the project it runs in by appending a stanza to the
# config.toml in its CODEX_HOME (the node's .codex/): a blank line, a
# [projects.<path>] header quoting the path as a TOML basic or literal
# string, and trust_level = "trusted", keyed to the repository's main
# worktree; diff never judges the trust stanza for this repository at the
# end of the file (the node's own worktree is accepted too); one trusting
# any other path is drift, since trust enables project-local settings
_CODEX_CONFIG = '.codex/config.toml'
_CODEX_STANZA = re.compile(
    rb'\n\[projects\.(?:"(?:[^"\\\n]|\\.)*"|\'[^\'\n]*\')\]\n'
    rb'trust_level = "trusted"\n'
)
_CODEX_TRUST = re.compile(rb'(?:' + _CODEX_STANZA.pattern + rb')+\Z')

#: config keys a template preset may carry -- the budget, limit, duration,
#: model, and mode subset of a node's config keys; identity and immutable
#: keys (title, scope, base, ...) refuse at init by name
PRESET_KEYS = (
    'agent',
    'provider',
    'model',
    'effort',
    'max_iters',
    'max_depth',
    'max_children',
    'max_descendants',
    'timeout',
    'iter_timeout',
    'step_timeout',
    'step_retries',
    'step_retry_backoff',
    'interval',
    'sleep',
    'wait',
    'max_cost',
    'max_iter_cost',
    'max_step_cost',
    'reserve_budget',
    'sync',
    'detached',
)

#: credential file names refused anywhere in a template -- codex and grok
#: symlink their OAuth stores into the node's agent dir as auth.json
#: (opencode's global store shares the name), omp relocates credentials.json
#: into its node dir, and the rest are the generic key shapes; a dot-file
#: (claude's .credentials.json among them) refuses beside these under
#: agents/, the one subtree that deploys into live agent dirs
CREDENTIAL_NAMES = (
    'auth.json',
    'credentials.json',
    '*.key',
    '*.pem',
    '*.p12',
    '*.pfx',
    'id_rsa',
    'id_ed25519',
    'id_ecdsa',
    'id_ecdsa_sk',
    'id_ed25519_sk',
    'id_dsa',
    '*.ppk',
)


def locate(
    value: str,
    *,
    repo_dir: pathlib.Path,
) -> tuple[str, Optional[str], pathlib.Path]:
    """Resolve a ``--template`` flag value to its tracked folder.

    Splits the optional ``@<ref>`` suffix at the last ``@`` and resolves
    the path half -- absolute or cwd-relative -- to its containing
    worktree, which must be the main checkout or one of its
    ``.worktrees/`` entries. Tab-completion therefore works from the root
    and from inside a node worktree, and the recorded form is the same
    repo-relative POSIX path either way.

    Args:
        value: The flag value (``<path>[@<ref>]``).
        repo_dir: Main repo root.

    Returns:
        Tuple of the worktree-relative POSIX path, the ref (``None``
        when the value carries no suffix), and the containing worktree.

    Raises:
        ValueError: If the value does not parse or the path is refused.

    """
    # a folder name carrying '@' cannot be told from a ref suffix -- when
    # the whole value names a folder on disk, refuse it before the split
    # eats the '@' (the post-split component check covers the rest)
    if '@' in value and pathlib.Path(value).is_dir():
        raise ValueError(
            f'--template folder name contains "@": {value!r};'
            ' "@" separates the ref (<path>[@<ref>]).'
        )
    # split the ref suffix at the last '@' -- a folder name never carries
    # one, so the split is unambiguous
    head, sep, tail = value.rpartition('@')
    if sep and head and tail:
        given, ref = head, tail
    elif sep:
        raise ValueError(
            f'Invalid --template value: {value!r} (expected <path>[@<ref>]).'
        )
    else:
        given, ref = value, None
    # a '..' step is refused before resolution -- the recorded form is a
    # plain worktree-relative path
    if '..' in pathlib.Path(given).parts:
        raise ValueError(f'--template path may not contain ".." steps: {given!r}.')
    resolved = pathlib.Path(given).resolve()
    # locate the containing worktree through the nearest existing ancestor, so a
    # folder deleted from disk but tracked at the fork commit still resolves
    probe = resolved
    while not probe.is_dir() and probe.parent != probe:
        probe = probe.parent
    found = fractal.util.git.toplevel(probe, check=False)
    if found is not None:
        found = found.resolve()
    inside = False
    if found is not None:
        main = found == repo_dir
        nested = found.parent == repo_dir / WORKTREES_FOLDER
        inside = main or nested
    if not inside or found is None or not resolved.is_relative_to(found):
        raise ValueError(
            f'--template path is outside this repository: {given!r};'
            ' a template is a tracked folder in the repo (the main'
            ' checkout or a node worktree).'
        )
    rel = resolved.relative_to(found)
    if not rel.parts:
        raise ValueError(
            '--template names the worktree root; point it at a folder inside the repo.'
        )
    relpath = rel.as_posix()
    # machinery components are refused casefolded, so every rule written
    # for node data stays blind to templates
    parts = tuple(part.casefold() for part in rel.parts)
    if FRACTAL_FOLDER in parts or '.git' in parts:
        raise ValueError(
            f'--template path contains a fractal machinery component:'
            f' {relpath!r}; a template is ordinary project content, outside'
            f' {FRACTAL_FOLDER}/ and .git/.'
        )
    if parts[0] == WORKTREES_FOLDER:
        raise ValueError(
            f'--template path leads into {WORKTREES_FOLDER}/: {relpath!r};'
            ' worktree checkouts are tracked at no commit -- name the'
            " folder by the repo's own path."
        )
    if any('@' in part for part in rel.parts):
        raise ValueError(
            f'--template folder name contains "@": {relpath!r};'
            ' "@" separates the ref (<path>[@<ref>]).'
        )
    return relpath, ref, found


def validate_values(values: Any, *, source: str) -> dict[str, Any]:
    """Validate a TOML input table at its read boundary.

    Args:
        values: Parsed TOML inputs.
        source: Input source name for messages.

    Returns:
        The validated input table.

    Raises:
        ValueError: If the inputs are not a table, a top-level name is
            invalid or reserved, or a commission pin is not text.

    """
    if not isinstance(values, dict):
        raise ValueError(f'{source} values is not a table.')
    for key in values:
        if not _VALUE_NAME.fullmatch(key):
            raise ValueError(
                f'{source} key is not an input name: {key!r}'
                ' (an input name is lowercase [a-z_][a-z0-9_]*).'
            )
        if key in _RESERVED_NAMES:
            raise ValueError(f'{source} key is reserved by Jinja: {key!r}.')
    if 'pin' in values and not isinstance(values['pin'], str):
        raise ValueError(f'{source} pin must be text.')
    return values


def collect_values(
    *,
    values: Optional[PathLike],
    sets: Optional[list[str]],
    pin: Optional[str],
) -> dict[str, Any]:
    """Merge the inputs a spawn supplies, with later sources winning.

    The ``--values`` TOML file supplies inputs -- flat at its top level,
    or under a ``[values]`` table in the shape :func:`write_provenance`
    records, so a node's own ``_template.toml`` can seed another node --
    and repeatable ``--set KEY=VALUE`` pairs override whole top-level
    values. Each override is a TOML literal; text requires quotes.
    ``--pin`` must agree with a pin supplied through either source.

    Args:
        values: The ``--values`` path, or ``None``.
        sets: The ``--set`` pairs (``KEY=VALUE``), or ``None``.
        pin: The commission pin from ``--pin``, or ``None``.

    Returns:
        The merged input map, without template defaults.

    Raises:
        ValueError: If a file or override is malformed, an input name
            is invalid, a ``[values]`` table stands beside other
            top-level inputs, or two explicit commission pins disagree.

    """
    collected: dict[str, Any] = {}
    # the external TOML table supplies per-spawn inputs
    if values is not None:
        sheet = pathlib.Path(values)
        if not sheet.is_file():
            raise ValueError(f'--values file does not exist: {sheet}')
        try:
            data = tomllib.loads(sheet.read_text(encoding='utf-8'))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
            raise ValueError(f'--values file is not valid TOML: {sheet}: {e}') from e
        # a top-level [values] table is the input table in the provenance
        # shape: the record's own keys beside it are ignored, and any other
        # key beside it reads two ways, so it refuses rather than guessing
        if isinstance(data.get('values'), dict):
            foreign = sorted(set(data) - {'values'} - _PROVENANCE_KEYS)
            if foreign:
                names = ', '.join(foreign)
                raise ValueError(
                    f'--values file is ambiguous: {sheet} holds a [values] table'
                    f' beside top-level keys {names}; name every input in one'
                    ' place, flat or under [values].'
                )
            data = data['values']
        collected.update(validate_values(data, source='--values'))
    # --set replaces a whole top-level value, never a nested merge
    for pair in sets or []:
        key, sep, value = pair.partition('=')
        if not sep:
            raise ValueError(f'Invalid --set value: {pair!r} (expected KEY=VALUE).')
        validate_values({key: ''}, source='--set')
        try:
            data = tomllib.loads(f'value = {value}')
        except tomllib.TOMLDecodeError as e:
            raise ValueError(
                f'--set {key} is not a TOML literal: {e}; quote text values.'
            ) from e
        if set(data) != {'value'}:
            raise ValueError(f'--set {key} must contain one TOML literal.')
        collected.update(validate_values({key: data['value']}, source='--set'))
    # explicit pins are one commission instruction, not competing defaults
    if pin is not None:
        merged = collected.get('pin')
        if merged is not None and merged != pin:
            raise ValueError(
                f'pin supplied twice: --pin {pin!r} and --set/--values'
                f' pin={merged!r} disagree.'
            )
        collected['pin'] = pin
    return collected


def read_defaults(bundle: pathlib.Path, *, path: str) -> dict[str, Any]:
    """Read literal defaults from a template's optional metadata file.

    Args:
        bundle: The untrimmed bundle root.
        path: Worktree-relative template folder path, for messages.

    Returns:
        The template's default inputs, or an empty table.

    Raises:
        ValueError: If the metadata is malformed or carries fields
            outside its ``[values]`` table.

    """
    metadata = bundle / TEMPLATE_FILE
    if not metadata.is_file():
        return {}
    source = f'Template defaults {path}/{TEMPLATE_FILE}'
    try:
        data = tomllib.loads(metadata.read_text(encoding='utf-8'))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise ValueError(f'{source} is not valid TOML: {e}') from e
    for key in data:
        if key != 'values':
            raise ValueError(
                f'{source} has an unknown field: {key!r}; only [values] is allowed.'
            )
    values = data.get('values', {})
    return validate_values(values, source=source)


def read_sources(bundle: pathlib.Path) -> dict[str, bytes]:
    """Snapshot committed source bytes before output selection or rendering.

    Args:
        bundle: The untrimmed bundle root.

    Returns:
        Exact template-relative filenames mapped to their source bytes.

    """
    result: dict[str, bytes] = {}
    for entry in sorted(bundle.rglob('*')):
        if not entry.is_file():
            continue
        relfile = entry.relative_to(bundle).as_posix()
        blob = entry.read_bytes()
        result[relfile] = blob
    return result


def read_shared(
    sources: dict[str, bytes],
    *,
    worktree: pathlib.Path,
    path: str,
    commit: str,
) -> tuple[dict[str, bytes], dict[str, str]]:
    """Read the shared files a source snapshot includes, at the same commit.

    An include, import, or extends name with a leading ``/`` names a
    shared file by its repo-relative path. Every literal one is collected
    by parsing the snapshot, then each shared file the same way, so a
    shared file may include another. Each resolves through the commit's
    own tree (``git ls-tree``, run from the worktree root), never the
    disk, so an uncommitted edit never deploys. A shared file is source
    only: it never renders as an output or deploys into the node.

    Args:
        sources: The folder's source snapshot (:func:`read_sources`).
        worktree: Worktree root the path is recorded against.
        path: Worktree-relative template folder path (POSIX), for messages.
        commit: The commit the folder was read at.

    Returns:
        Tuple of the shared sources -- each repo-rooted include name
        mapped to its bytes, for the snapshot -- and the shared record:
        each repo-relative path mapped to its blob id.

    Raises:
        ValueError: If a repo-rooted include names no repo-relative file,
            carries a ``..`` step or a ``.git``, ``.fractal``, or
            ``.worktrees`` component, or names a credential-named file
            (:data:`CREDENTIAL_NAMES`), a symlink, a folder, a submodule,
            or a path untracked at the commit; each refusal names the
            source holding the include.
        RuntimeError: If git cannot read a shared file's blob.

    """
    blobs: dict[str, bytes] = {}
    shared: dict[str, str] = {}
    # each pending name rides with the source that holds it, for messages
    pending = [
        (f'source {relfile}', name)
        for relfile, blob in sources.items()
        for name in rooted_references(blob)
    ]
    while pending:
        origin, name = pending.pop(0)
        if name in blobs:
            continue
        where = f'Template {path!r} {origin} includes'
        # past its leading '/', the name is a plain path from the repo root
        relname = pathlib.PurePosixPath(name[1:])
        parts = tuple(part.casefold() for part in relname.parts)
        if not parts or relname.is_absolute():
            raise ValueError(
                f'{where} {name!r}, which names no repo-relative file; a'
                ' repo-rooted include is one "/" and a file path from the repo'
                ' root.'
            )
        if '..' in parts:
            raise ValueError(
                f'{where} {name!r}, which contains ".." steps; a repo-rooted'
                ' include names its file from the repo root.'
            )
        if '.git' in parts or FRACTAL_FOLDER in parts or WORKTREES_FOLDER in parts:
            raise ValueError(
                f'{where} {name!r}, which contains a .git, {FRACTAL_FOLDER} or'
                f' {WORKTREES_FOLDER} component; a shared file is ordinary'
                f' project content, tracked outside .git/, {FRACTAL_FOLDER}/'
                f' and {WORKTREES_FOLDER}/.'
            )
        if any(fnmatch.fnmatchcase(parts[-1], shape) for shape in CREDENTIAL_NAMES):
            raise ValueError(
                f'{where} a credential-named file: {name!r}; credentials never'
                ' deploy from a template -- a node links its own at seed time.'
            )
        # the commit's own tree is the only source, so no path can escape
        # the repository -- a symlink refuses, never followed
        relpath = relname.as_posix()
        cmd = ['ls-tree', commit, '--', f':(literal){relpath}']
        listing = fractal.util.git.run(cmd, cwd=worktree)
        if not listing:
            on_disk = _disk_hint(worktree, relpath)
            raise ValueError(
                f'{where} {name!r}, which is not tracked at commit'
                f' {commit}{on_disk}; commit the file on the branch the child'
                ' forks from, or pass @<ref> to read the template at another'
                ' commit.'
            )
        info, *_ = listing.partition('\t')
        mode, kind, blob_id = info.split()
        if mode == '120000':
            raise ValueError(
                f'{where} {name!r}, a symlink at {commit}; a link is never'
                ' followed -- include its target file instead.'
            )
        if kind == 'tree':
            raise ValueError(
                f'{where} {name!r}, a folder at {commit}; include a file inside it.'
            )
        if kind == 'commit':
            raise ValueError(
                f'{where} {name!r}, a submodule at {commit}; a shared file is'
                ' tracked by this repository itself.'
            )
        # the blob joins the snapshot through the filters an archived folder
        # file passes (smudge, eol, ident -- the worktree's attributes pick
        # them), and its own includes queue behind it
        cmd = ['cat-file', '--filters', f'--path={relpath}', blob_id]
        blob = fractal.util.git.run_bytes(cmd, cwd=worktree)
        if blob is None:
            raise RuntimeError(
                f'git cat-file failed reading shared file {relpath!r} at {commit}.'
            )
        blobs[name] = blob
        shared[relpath] = blob_id
        pending.extend(
            (f'shared file {relpath}', ref) for ref in rooted_references(blob)
        )
    return blobs, shared


def materialize(
    *,
    worktree: pathlib.Path,
    path: str,
    commit: str,
    dest: pathlib.Path,
) -> pathlib.Path:
    """Extract a template folder at a commit into a directory.

    Reads the folder from git (``git archive``, run from the worktree
    root -- a pathspec is cwd-relative), so uncommitted edits never
    deploy. The archive keeps the path prefix, so the bundle lands at
    ``<dest>/<path>``.

    Args:
        worktree: Worktree root the path is recorded against.
        path: Worktree-relative template folder path (POSIX).
        commit: Commit to read the folder at.
        dest: Directory to extract into.

    Returns:
        The bundle root (``<dest>/<path>``).

    Raises:
        ValueError: If the folder is untracked at the commit, the commit
            is unknown, the path is not a template folder, the folder
            carries a symlink or a credential-named file
            (:data:`CREDENTIAL_NAMES`), or its ``agents/`` subtree
            carries a dot-file.

    """
    archive = subprocess.run(
        ['git', 'archive', commit, '--', f':(literal){path}'],
        capture_output=True,
        cwd=worktree,
    )
    if archive.returncode != 0:
        stderr = archive.stderr.decode(errors='replace')
        # git exits 128 with a distinct message per missing half: the
        # pathspec miss (folder untracked at the commit) and the unknown rev
        if 'did not match any files' in stderr:
            on_disk = _disk_hint(worktree, path)
            raise ValueError(
                f'Template folder {path!r} is not tracked at commit'
                f' {commit}{on_disk}; commit the folder on the branch the'
                ' child forks from, or pass @<ref> to read it at another'
                ' commit.'
            )
        if 'not a valid object name' in stderr:
            raise ValueError(_UNRESOLVED_REF.format(ref=commit))
        raise RuntimeError(f'git archive failed: {stderr.strip()}')
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as bundle:
        # a template is self-contained: init.sh dereferences skill links
        # and copies steps and scripts as regular files only, so a link
        # pointing outside the folder would dangle after extraction --
        # refuse by name instead
        for member in bundle.getmembers():
            if member.issym() or member.islnk():
                raise ValueError(
                    f'Template folder {path!r} carries a symlink:'
                    f' {member.name!r}; a template is self-contained --'
                    ' commit the target file in its place.'
                )
            # a leaked credential would do harm wherever it deploys --
            # refuse a credential-named entry (CREDENTIAL_NAMES,
            # casefolded) anywhere in the folder, whatever commit carried
            # it; a dot-file refuses only under agents/, the one subtree
            # that deploys into live agent dirs (a template's own tracked
            # dot-files elsewhere are not credentials by name; the
            # archive lists the path's ancestors too -- only the members
            # under the path are judged)
            relfile = pathlib.PurePosixPath(member.name)
            if not relfile.is_relative_to(path):
                continue
            parts = relfile.relative_to(path).parts
            # the member at the path itself (a --template naming a file)
            # is judged as a non-folder below, not by name here
            if not parts:
                continue
            if len(parts) >= 2 and parts[0] == 'agents':
                if any(part.startswith('.') for part in parts[1:]):
                    raise ValueError(
                        f'Template folder {path!r} carries a dot-file under'
                        f' agents/: {member.name!r}; dot-files hold live agent'
                        ' state and credentials, never template content.'
                    )
            if member.isfile():
                name = parts[-1].casefold()
                if any(fnmatch.fnmatchcase(name, shape) for shape in CREDENTIAL_NAMES):
                    raise ValueError(
                        f'Template folder {path!r} carries a credential-named'
                        f' file: {member.name!r}; credentials never deploy'
                        ' from a template -- a node links its own at seed'
                        ' time.'
                    )
        bundle.extractall(dest, filter='data')
    root = dest / pathlib.PurePosixPath(path)
    if not root.is_dir():
        raise ValueError(f'--template points at a file, not a folder: {path!r}.')
    if not (root / CONFIG_FILE).is_file():
        raise ValueError(
            f'{path!r} is not a template folder: no {CONFIG_FILE} at'
            f' {commit}; the config preset (even empty) is what marks a'
            ' template folder.'
        )
    return root


def read_preset(
    bundle: pathlib.Path,
    *,
    path: str,
) -> dict[str, Any]:
    """Read the config preset from a materialized bundle.

    The preset is the template's ``config.json`` -- a subset of a node's
    own config keys, typed the same way -- and fills each init flag the
    spawn left unset. Only budget, limit, duration, model, and mode keys
    (:data:`PRESET_KEYS`) may appear: identity and immutable keys belong
    to the spawn, and an unknown key is a typo that would otherwise
    silently preset nothing.

    Args:
        bundle: The bundle root.
        path: Worktree-relative template folder path (POSIX), for messages.

    Returns:
        The preset mapping, with null (unset) values dropped.

    Raises:
        ValueError: If the preset is not valid JSON, is not a JSON
            object, or carries a key outside :data:`PRESET_KEYS`.

    """
    # the file always exists -- its presence is what marked the folder a
    # template in materialize -- but its content is external input
    text = (bundle / CONFIG_FILE).read_text(encoding='utf-8')
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(
            f'Template preset {path}/{CONFIG_FILE} is not valid JSON: {e}'
        ) from e
    if not isinstance(data, dict):
        raise ValueError(
            f'Template preset {path}/{CONFIG_FILE} does not hold a JSON object.'
        )
    # identity and immutable keys are the spawn's own, and an unknown key
    # would silently preset nothing -- both refuse by name
    for key in data:
        if key in PRESET_KEYS:
            continue
        if key in KEYS:
            raise ValueError(
                f'Template preset may not set {key!r}: identity and'
                ' immutable keys are never preset -- a preset carries only'
                ' budget, limit, duration, model, and mode keys.'
            )
        raise ValueError(f'Unknown template preset key: {key!r}.')
    # null is config.json's spelling for unset: the key defers to the
    # inherit-or-default source, exactly as an omitted key does
    return {key: value for key, value in data.items() if value is not None}


def trim(
    bundle: pathlib.Path,
    *,
    include: Optional[list[str]] = None,
    exclude: Optional[list[str]] = None,
    strict: bool = True,
) -> list[str]:
    """Reduce a materialized bundle to its effective set.

    A directory entry covers its subtree. Files outside the selected
    outputs are deleted from the deployment bundle and emptied directories
    are dropped, so a fully trimmed surface falls back to the
    inherit-or-package source. The separate source snapshot remains
    available to Jinja includes regardless of output selection.

    Args:
        bundle: The bundle root.
        include: Template-relative paths to keep (exclusive of ``exclude``).
        exclude: Template-relative paths to drop (exclusive of ``include``).
        strict: Refuse an entry matching nothing. ``False`` warns
            instead: a recorded listing may outlive the file it named.

    Returns:
        Warning lines for the entries matching nothing (always empty
        under ``strict``).

    Raises:
        ValueError: If an entry matches nothing in the template (under
            ``strict``), or names machinery or source-only files.

    """
    warnings: list[str] = []
    if not include and not exclude:
        return warnings
    flag = 'include' if include else 'exclude'
    files = sorted(
        entry.relative_to(bundle).as_posix()
        for entry in bundle.rglob('*')
        if entry.is_file()
    )
    covered: set[str] = set()
    for entry in include or exclude or []:
        normalized = pathlib.PurePosixPath(entry).as_posix()
        if normalized in (CONFIG_FILE, TEMPLATE_FILE):
            raise ValueError(
                f'--{flag} may not name {normalized!r}'
                ' (template machinery, not a seed surface).'
            )
        matched = [
            file
            for file in files
            if file == normalized or file.startswith(f'{normalized}/')
        ]
        if not matched:
            if strict:
                raise ValueError(
                    f'--{flag} entry matches nothing in the template: {entry!r}.'
                )
            warnings.append(
                f'{flag} entry matches nothing in the template: {entry!r}'
                ' (the template may have dropped it).'
            )
            continue
        outputs = []
        for file in matched:
            parts = file.split('/')
            in_surface = parts[0] in ('steps', 'scripts', 'skills', 'agents')
            surface_file = (len(parts) > 1) and in_surface
            if file == 'NODE.md' or surface_file:
                outputs.append(file)
        if not outputs:
            raise ValueError(
                f'--{flag} entry is source-only: {entry!r};'
                ' select deployed seed surfaces, not documentation or helpers.'
            )
        covered.update(matched)
    # metadata always stays; it is not a selectable seed surface
    for file in files:
        if exclude:
            keep = file not in covered
        else:
            keep = file in covered or file in (CONFIG_FILE, TEMPLATE_FILE)
        if not keep:
            (bundle / file).unlink()
    # drop emptied directories, deepest first
    for folder in sorted(
        (entry for entry in bundle.rglob('*') if entry.is_dir()),
        reverse=True,
    ):
        if not any(folder.iterdir()):
            folder.rmdir()
    return warnings


def vet(bundle: pathlib.Path) -> None:
    """Refuse effective-set files the seed would skip or the commit never stores.

    The copy loops deploy a fixed shape per surface: ``steps/`` copies
    top-level ``*.md`` files, ``scripts/`` copies top-level files
    skipping underscore-prefixed machinery, ``skills/`` copies per
    skill directory, and ``agents/`` deploys per registered agent
    directory. A file outside those shapes would deploy nothing, print
    success, and drift on every later diff -- refused here, post-trim,
    so an excluded stray can neither refuse the seed nor slip past it.
    Root-level extras outside the surfaces (a ``README.md`` beside
    them) are documentation and pass. The ``steps/``, ``scripts/``, and
    ``skills/`` files deploy into the node's estate, so each must also
    pass the commit's estate content law: a file it refuses would deploy
    but never commit, and every clone would lack it.

    Args:
        bundle: The bundle root.

    Raises:
        ValueError: If a surface directory is named in the wrong case,
            ``steps/`` or ``scripts/`` holds a file the copy loop would
            skip, ``skills/`` holds a loose file or hidden directory,
            ``agents/`` holds an unknown or loose entry or a ``skills``
            entry shadowing the mount, or a ``steps/``, ``scripts/``, or
            ``skills/`` file is no record the commit stores.

    """
    from .commit import _RECORD_SUFFIXES, _is_committable

    # surface names are exact: a case-variant folder (Steps/) deploys
    # through the seed's case-insensitive filesystem lookups on macOS
    # yet diff's case-sensitive compare never judges it, and deploys
    # nothing at all on a case-sensitive checkout -- refused either way
    surfaces = ('steps', 'scripts', 'skills', 'agents')
    for entry in sorted(bundle.iterdir()):
        if not entry.is_dir():
            continue
        if entry.name.casefold() in surfaces and entry.name not in surfaces:
            raise ValueError(
                f'Template folder names a seed surface in the wrong'
                f' case: {entry.name}/ (surfaces are lowercase: steps/,'
                ' scripts/, skills/, agents/).'
            )
    # steps: the copy loop deploys top-level *.md files only, and its
    # glob never matches a hidden entry
    steps_dir = bundle / 'steps'
    if steps_dir.is_dir():
        for entry in sorted(steps_dir.rglob('*')):
            if not entry.is_file():
                continue
            top_level = entry.parent == steps_dir
            step_shape = (entry.suffix == '.md') and not entry.name.startswith('.')
            if top_level and step_shape:
                continue
            relname = entry.relative_to(steps_dir).as_posix()
            raise ValueError(
                f'Template steps/ has a file the seed would skip:'
                f' {relname} (steps deploy as top-level, non-hidden'
                ' *.md files).'
            )
    # scripts: top-level regular files, underscore machinery skipped,
    # and the copy loop's glob never matches a hidden entry
    scripts_dir = bundle / 'scripts'
    if scripts_dir.is_dir():
        for entry in sorted(scripts_dir.rglob('*')):
            if not entry.is_file():
                continue
            if entry.parent == scripts_dir and not entry.name.startswith(('_', '.')):
                continue
            relname = entry.relative_to(scripts_dir).as_posix()
            raise ValueError(
                f'Template scripts/ has a file the seed would skip:'
                f' {relname} (scripts deploy as top-level, non-underscore,'
                ' non-hidden files).'
            )
    # skills: whole skill directories -- a loose file deploys nowhere,
    # and the copy loop's glob never matches a hidden directory
    skills_dir = bundle / 'skills'
    if skills_dir.is_dir():
        for entry in sorted(skills_dir.iterdir()):
            if entry.is_dir():
                if entry.name.startswith('.'):
                    raise ValueError(
                        f'Template skills/ has a skill directory the seed'
                        f' would skip: {entry.name} (skills deploy per'
                        ' non-hidden directory).'
                    )
                continue
            raise ValueError(
                f'Template skills/ has a loose file outside a skill'
                f' directory: {entry.name} (skills deploy per directory).'
            )
    # agents: an entry deploys only as a registered agent's directory --
    # an unknown name (a typo) refuses like a credential, and a loose
    # file in a directory's place refuses beside it
    agents_dir = bundle / 'agents'
    if agents_dir.is_dir():
        supported_agents = ', '.join(supported())
        for entry in sorted(agents_dir.iterdir()):
            if entry.name not in supported():
                raise ValueError(
                    f'Template agents/ names an unknown agent:'
                    f' {entry.name!r}'
                    f' (supported: {supported_agents}).'
                )
            if not entry.is_dir():
                raise ValueError(
                    f'Template agents/ has a loose file, not an agent'
                    f' directory: {entry.name} (per-agent files live'
                    ' under agents/<agent>/).'
                )
            # the agent's skills/ is a mount of the node's skills
            # directory: a bundle entry there would pre-empt the mount
            # at init and write through the live link at reseed
            if (entry / 'skills').exists():
                raise ValueError(
                    f'Template agents/{entry.name}/ carries a skills'
                    f' entry: agents/<agent>/skills is the mount of the'
                    " node's skills/ -- put skill directories under the"
                    " template's top-level skills/ instead."
                )
    # records: steps, scripts, and skills deploy into the node's estate,
    # where the commit's content law stages only text records -- the law
    # itself judges each file (the bundle root stands in for the estate
    # root), so the two can never disagree about what a clone receives
    unstored = []
    for surface in ('steps', 'scripts', 'skills'):
        surface_dir = bundle / surface
        if not surface_dir.is_dir():
            continue
        for entry in sorted(surface_dir.rglob('*')):
            relfile = entry.relative_to(bundle).as_posix()
            if entry.is_file() and not _is_committable(relfile, '.'):
                unstored.append(relfile)
    if unstored:
        listing = ', '.join(unstored)
        suffixes = ', '.join(_RECORD_SUFFIXES)
        raise ValueError(
            f'Template has seed files the commit never stores: {listing}'
            ' (the commit stores only non-hidden text records with these'
            f' suffixes: {suffixes}); rename each with a record suffix, or'
            ' keep it outside the seed surfaces.'
        )


def vet_steps(
    bundle: pathlib.Path,
    *,
    agent: Optional[str],
    provider: Optional[str],
    root: pathlib.Path,
    detached: Optional[bool],
) -> None:
    """Validate rendered step overrides against the node's effective settings.

    Args:
        bundle: The rendered deployment bundle.
        agent: The node's effective agent command.
        provider: The node's effective provider route.
        root: Tree data directory for registered deployment agents.
        detached: Whether the node runs detached.

    Raises:
        ValueError: If a rendered override has an invalid boolean,
            duration, agent, provider, or detached-mode combination.

    """
    from .loop import Step, _parse_duration

    for entry in sorted((bundle / 'steps').glob('*.md')):
        step = Step.load(entry)
        try:
            # init.sh refuses any detached: line between its first two exact
            # fences; the loop also recognizes indented frontmatter fields
            if detached:
                has_detached = bool(step.detached_raw)
                delimiters = 0
                for line in entry.read_text(encoding='utf-8').splitlines():
                    if line == '---':
                        delimiters += 1
                        if delimiters >= 2:
                            break
                        continue
                    if delimiters == 1 and line.startswith('detached:'):
                        has_detached = True
                        break
                if has_detached:
                    raise ValueError(
                        f'detached: in {entry.name} is invalid'
                        ' in detached mode (already detached)'
                    )
            for key in ('requires_approval', 'detached'):
                value = step.frontmatter.get(key)
                if value is not None and value not in ('true', 'false'):
                    raise ValueError(f'{key}: must be true or false')
            if step.timeout is not None:
                _parse_duration(step.timeout, 'timeout')
            command = step.agent or agent
            if command is None:
                raise ValueError(
                    'No agent configured; set one with fractal init --agent.'
                )
            backend = resolve(command_base(command), root=root)
            route = step.provider
            if route is None and backend.providers:
                route = provider
            if route is not None and route not in backend.providers:
                supported_providers = ', '.join(backend.providers) or 'none'
                raise ValueError(
                    f'Unsupported provider: {route!r}'
                    f' (supported: {supported_providers})'
                )
        except ValueError as e:
            raise ValueError(f'Template step steps/{entry.name}: {e}') from e


def fill(
    bundle: pathlib.Path,
    *,
    sources: dict[str, bytes],
    path: str,
    values: dict[str, Any],
    remedy: Optional[str] = None,
) -> None:
    """Render selected deployment outputs from an immutable source snapshot.

    Source-only files remain available to includes but never render as
    standalone outputs. All selected files render before any output is
    written, so a failure cannot leave a partly rendered bundle.

    Args:
        bundle: The selected deployment bundle.
        sources: Committed bytes captured before selection or rendering.
        path: Worktree-relative template folder path, for messages.
        values: The resolved input map.
        remedy: Undefined-input remedy for replaying a recorded seed.

    Raises:
        ValueError: If selected source is not UTF-8 text or Jinja cannot
            render an output with the supplied inputs.

    """
    files = []
    for entry in sorted(bundle.rglob('*')):
        if not entry.is_file():
            continue
        relfile = entry.relative_to(bundle).as_posix()
        parts = relfile.split('/')
        in_surface = parts[0] in ('steps', 'scripts', 'skills', 'agents')
        surface_file = (len(parts) > 1) and in_surface
        if relfile == 'NODE.md' or surface_file:
            files.append(relfile)
    rendered = render_seed(sources, files, values=values, path=path, remedy=remedy)
    for relfile, blob in rendered.items():
        (bundle / relfile).write_bytes(blob)


def root_notice(
    *,
    repo_dir: pathlib.Path,
    root: str,
    path: str,
    commit: str,
    shared: dict[str, str],
) -> Optional[str]:
    """Return one notice when the root branch's copy differs from the commit read.

    The same tree-id comparison for every verb that reads a fresh folder
    choice (init, and a reseed re-point): a parent deep in the tree
    carries the root's copy only as of its last merge, so the notice
    names the ``@<root>`` form that reads the root's current copy. A
    path absent on the root is no notice. Each shared file the folder
    includes compares by blob id the same way, and the notice names
    every one that differs.

    Args:
        repo_dir: Main repo root (both revisions resolve there).
        root: The tree's root branch.
        path: Worktree-relative template folder path (POSIX).
        commit: The commit the folder was read at.
        shared: The shared record read with the folder
            (:func:`read_shared`).

    Returns:
        The notice line, or ``None`` when the copies match or the root
        does not carry the folder.

    """
    cmd = ['rev-parse', '-q', '--verify', f'{root}:{path}']
    root_tree = fractal.util.git.run(cmd, cwd=repo_dir, check=False)
    cmd = ['rev-parse', '-q', '--verify', f'{commit}:{path}']
    read_tree = fractal.util.git.run(cmd, cwd=repo_dir, check=False)
    if root_tree is None:
        return None
    # a shared file compares by blob id, and one absent on the root is no notice
    differing = []
    for relpath, blob_id in sorted(shared.items()):
        cmd = ['rev-parse', '-q', '--verify', f'{root}:{relpath}']
        root_blob = fractal.util.git.run(cmd, cwd=repo_dir, check=False)
        if root_blob is not None and root_blob != blob_id:
            differing.append(repr(relpath))
    if root_tree == read_tree and not differing:
        return None
    detail = ''
    if differing:
        names = ', '.join(differing)
        detail = f' (differing shared files: {names})'
    return (
        f'Notice: template {path!r} differs on the root branch{detail}; pass'
        f" --template={path}@{root} to read the root's copy."
    )


def write_provenance(
    bundle: pathlib.Path,
    *,
    path: str,
    commit: str,
    values: dict[str, Any],
    include: Optional[list[str]] = None,
    exclude: Optional[list[str]] = None,
    shared: Optional[dict[str, str]] = None,
) -> None:
    """Write the ``_template.toml`` provenance file into a directory.

    The file records what seeded the node: the repo-relative template
    ``path``, the ``commit`` actually read, the mutually exclusive
    ``include``/``exclude`` listing when one was given, the ``[shared]``
    table of each shared file's repo-relative path and the blob id read
    when the folder includes any, and the ``[values]`` table of resolved
    inputs. The tables go last so the scalar keys stay at the top level.
    Init writes into the bundle (init.sh places the record with the
    other surfaces); reseed rewrites the node data directory's copy in
    place.

    Args:
        bundle: The directory to write the record into (the bundle
            root, or the node data directory on reseed).
        path: Worktree-relative template folder path (POSIX).
        commit: The commit the folder was read at.
        values: Resolved inputs to record.
        include: Template-relative paths kept (exclusive of ``exclude``).
        exclude: Template-relative paths dropped (exclusive of ``include``).
        shared: The shared record read with the folder (:func:`read_shared`).

    """
    data: dict[str, Any] = {'path': path, 'commit': commit}
    if include:
        data['include'] = list(include)
    if exclude:
        data['exclude'] = list(exclude)
    if shared:
        data['shared'] = dict(sorted(shared.items()))
    data['values'] = dict(values)
    text = tomli_w.dumps(data)
    (bundle / TEMPLATE_FILE).write_text(text, encoding='utf-8')


def read_provenance(node_dir: pathlib.Path) -> dict[str, Any]:
    """Read a node's ``_template.toml`` provenance record.

    The counterpart of :func:`write_provenance` for the verbs that act
    on a recorded template. The record is hand-editable, so every field
    a consumer trusts is validated here; a listing entry the template no
    longer carries is judged where the listing is applied
    (:func:`trim`).

    Args:
        node_dir: The node data directory holding the record.

    Returns:
        The record mapping (``path``, ``commit``, the optional
        ``include``/``exclude`` listing, the optional ``shared`` table,
        and ``values``).

    Raises:
        ValueError: If the node records no template, the record is not
            valid TOML, ``path`` is absolute or carries a ``..`` step,
            ``commit`` is not a full 40-hex sha, ``include`` appears
            beside ``exclude``, a listing is not a list of paths,
            ``shared`` is not a table of repo-relative paths to full
            40-hex blob ids, or ``values`` is not a valid input table.

    """
    record = node_dir / TEMPLATE_FILE
    if not record.is_file():
        raise ValueError(
            f'No template recorded for this node: {record} does not exist.'
        )
    try:
        data = tomllib.loads(record.read_text(encoding='utf-8'))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise ValueError(f'{record} is not valid TOML: {e}') from e
    # the recorded path is worktree-relative: an absolute path or a '..'
    # step would escape the repo the commit is read from
    path = data.get('path')
    if not isinstance(path, str) or not path:
        raise ValueError(f'{record} records no template path.')
    posix = pathlib.PurePosixPath(path)
    if posix.is_absolute() or '..' in posix.parts:
        raise ValueError(f'{record} template path is not worktree-relative: {path!r}.')
    commit = data.get('commit')
    if not isinstance(commit, str) or not _COMMIT_SHA.fullmatch(commit):
        raise ValueError(f'{record} commit is not a full 40-hex sha: {commit!r}.')
    include, exclude = data.get('include'), data.get('exclude')
    if include is not None and exclude is not None:
        raise ValueError(
            f'{record} carries include beside exclude; the listing is one or the other.'
        )
    for key in ('include', 'exclude'):
        listing = data.get(key)
        if listing is None:
            continue
        listed = isinstance(listing, list)
        strings = listed and all(isinstance(entry, str) for entry in listing)
        if not strings:
            raise ValueError(f'{record} {key} is not a list of paths.')
    # a shared path is repo-relative like the template path, and its blob
    # id takes the recorded commit's full 40-hex shape
    shared = data.get('shared', {})
    if not isinstance(shared, dict):
        raise ValueError(f'{record} shared is not a table of paths to blob ids.')
    for relpath, blob_id in shared.items():
        posix = pathlib.PurePosixPath(relpath)
        if not posix.parts or posix.is_absolute() or '..' in posix.parts:
            raise ValueError(f'{record} shared path is not repo-relative: {relpath!r}.')
        if not isinstance(blob_id, str) or not _COMMIT_SHA.fullmatch(blob_id):
            raise ValueError(
                f'{record} shared blob id is not a full 40-hex id: {blob_id!r}.'
            )
    validate_values(data.get('values', {}), source=str(record))
    return data


def diff(
    *,
    node_dir: pathlib.Path,
    worktree: pathlib.Path,
    repo_dir: pathlib.Path,
) -> tuple[list[str], list[str]]:
    """Diff a node's live seed surfaces against its rendered template.

    Re-renders the recorded folder at its recorded commit with its
    recorded values, applies the effective set, and compares each bundle
    surface against the node's live copy: ``NODE.md``, ``steps/``,
    ``scripts/``, and ``skills/`` in the node data directory, and each
    ``agents/<agent>/`` file as the live ``.<agent>/`` file. A live
    symlink, a file the bundle does not carry, and the trust stanza for
    this repository that codex appends to its ``config.toml``
    (:func:`_cut_trust`) are never judged; a bundle file the node lacks
    is drift. Literal braces are ordinary
    output and are judged only by the byte comparison. The shared files
    the folder includes re-read at the recorded commit too.

    Args:
        node_dir: The node data directory (the live surfaces and the
            provenance record).
        worktree: The node's worktree (a codex trust key it may carry).
        repo_dir: Main repo root (the recorded commit resolves there).

    Returns:
        Tuple of the per-file drift reports -- unified diffs and
        one-line findings -- and the stale-listing warnings.

    Raises:
        ValueError: If the provenance record refuses
            (:func:`read_provenance`), the recorded folder or a shared
            file it includes does not read at its commit
            (:func:`materialize`, :func:`read_shared`), or the effective
            set carries a file init and reseed refuse (:func:`vet`).

    """
    record = read_provenance(node_dir)
    reports: list[str] = []
    with tempfile.TemporaryDirectory(prefix='fractal-template-') as tmp:
        bundle = materialize(
            worktree=repo_dir,
            path=record['path'],
            commit=record['commit'],
            dest=pathlib.Path(tmp),
        )
        sources = read_sources(bundle)
        blobs, _ = read_shared(
            sources,
            worktree=repo_dir,
            path=record['path'],
            commit=record['commit'],
        )
        sources |= blobs
        read_defaults(bundle, path=record['path'])
        warnings = trim(
            bundle,
            include=record.get('include'),
            exclude=record.get('exclude'),
            strict=False,
        )
        # a file init and reseed refuse is a refusal here too, never a
        # missing-file finding no reseed could clear
        vet(bundle)
        fill(
            bundle,
            sources=sources,
            path=record['path'],
            values=record.get('values', {}),
            remedy=(
                "add the value to the [values] table in the node's"
                ' _template.toml, or re-init the node with --set'
            ),
        )
        files = sorted(entry for entry in bundle.rglob('*') if entry.is_file())
        for entry in files:
            relfile = entry.relative_to(bundle).as_posix()
            parts = relfile.split('/')
            # map the bundle file to its live counterpart; anything else
            # (the config preset, stray root files -- a root file named
            # like a surface included) deploys nowhere
            in_surface = parts[0] in ('steps', 'scripts', 'skills')
            surface_file = (len(parts) > 1) and in_surface
            if relfile == 'NODE.md' or surface_file:
                target = relfile
            elif parts[0] == 'agents' and len(parts) > 2:
                target = '/'.join([f'.{parts[1]}', *parts[2:]])
            else:
                continue
            live = node_dir / target
            # a live symlink (the skills mount, a linked credential) is
            # machinery, never judged content
            if live.is_symlink():
                continue
            if not live.is_file():
                reports.append(f'{target}: missing from the node.')
                continue
            rendered = entry.read_bytes()
            actual = live.read_bytes()
            # cut the trust stanza for this repository; other drift reports
            if target == _CODEX_CONFIG:
                actual = _cut_trust(actual, worktree=worktree, repo_dir=repo_dir)
            if actual == rendered:
                continue
            rendered_lines = rendered.decode('utf-8').splitlines(keepends=True)
            actual_text = actual.decode('utf-8', errors='replace')
            actual_lines = actual_text.splitlines(keepends=True)
            lines = difflib.unified_diff(
                a=rendered_lines,
                b=actual_lines,
                fromfile=f'template/{target}',
                tofile=f'node/{target}',
            )
            report = ''.join(lines)
            reports.append(report.rstrip('\n'))
    return reports, warnings


# ------ helper functions


def _disk_hint(worktree: pathlib.Path, relpath: str) -> str:
    """Describe what the disk holds at a path a commit does not track.

    An untracked copy under the exact name is the uncommitted-copy hint.
    A name that reaches an entry on disk only through a symlink or another
    letter case (a case-insensitive filesystem) says so instead:
    committing that entry would not track the name.

    Args:
        worktree: Worktree root the path is relative to.
        relpath: Worktree-relative POSIX path.

    Returns:
        The hint with its leading space, or ``''`` when the disk holds
        nothing at the path.

    """
    posix = pathlib.PurePosixPath(relpath)
    target = worktree / posix
    if not target.exists():
        return ''
    inexact = (
        ' (a copy on disk matches the name only through a symlink or a'
        ' letter-case difference)'
    )
    # the exact name resolves to itself, with no symlink on the way
    root = worktree.resolve()
    resolved = target.resolve()
    if not resolved.is_relative_to(root):
        return inexact
    if resolved.relative_to(root).as_posix() != posix.as_posix():
        return inexact
    # and spells each component as its parent directory lists it
    parent = worktree
    for part in posix.parts:
        if part not in {entry.name for entry in parent.iterdir()}:
            return inexact
        parent = parent / part
    return ' (an uncommitted copy exists on disk)'


def _cut_trust(
    live: bytes,
    *,
    worktree: pathlib.Path,
    repo_dir: pathlib.Path,
) -> bytes:
    """Cut the trust stanza for this repository from a live codex config.

    Reads only the run of stanzas ending the file. Each key unquotes
    through a TOML parse and is cut when it resolves to the main repo
    root or the node's worktree, so a symlinked or trailing-slash
    spelling still matches; a stanza for any other path, a relative one
    included, stays in the bytes and is judged.

    Args:
        live: The live ``.codex/config.toml`` bytes.
        worktree: The node's worktree.
        repo_dir: Main repo root.

    Returns:
        The live bytes without the trust stanzas for this repository.

    """
    run = _CODEX_TRUST.search(live)
    if run is None:
        return live
    roots = {worktree.resolve(), repo_dir.resolve()}
    kept: list[bytes] = []
    for stanza in _CODEX_STANZA.finditer(live, run.start()):
        # a key that fails to parse or resolve names no root, and neither
        # does a relative key, which would resolve against the shell's cwd
        try:
            projects = tomllib.loads(stanza.group().decode('utf-8'))['projects']
            path = pathlib.Path(next(iter(projects)))
            trusted = path.is_absolute() and path.resolve() in roots
        except ValueError:
            trusted = False
        if not trusted:
            kept.append(stanza.group())
    return live[: run.start()] + b''.join(kept)
