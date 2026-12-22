#!/usr/bin/env bash
set -euo pipefail

# Sync the requested groups and extras into the active environment or
# the project's own environment, then install the hooks from that same one.

ALL_EXTRAS=false
NAMED_EXTRAS=false
ARGS=(sync)

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

usage() {
    cat <<USAGE
Usage: $(basename "$0") [options]

Install the project (editable), requested extras and groups, and pre-commit hooks.
With an active virtual environment, sync it in place. This can remove packages
outside the requested groups. Deactivate it to use the project environment.

Options:
    --all-extras         Install all optional dependency extras
    --extras=<extras>    Comma-separated optional dependency extras
    --groups=<groups>    Comma-separated dependency groups (e.g. lint,docs)
    --help|-h            Show this help message
USAGE
    exit "${1:-0}"
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --all-extras)
            ALL_EXTRAS=true
            shift
            ;;
        --extras | --extras=* | --groups | --groups=*)
            OPTION="${1%%=*}"
            if [[ "$1" == *=* ]]; then
                VALUE="${1#*=}"
            else
                shift
                VALUE="${1:-}"
            fi

            # Reject a partial selection before an exact sync can remove packages.
            if [[ ! "$VALUE" =~ ^[[:alnum:]][[:alnum:]_.-]*(,[[:alnum:]][[:alnum:]_.-]*)*$ ]]; then
                echo "Error: $OPTION requires a comma-separated list of names" >&2
                exit 1
            fi
            shift
            if [[ "$OPTION" == --extras ]]; then
                NAMED_EXTRAS=true
            fi
            IFS=',' read -ra ITEMS <<<"$VALUE"
            for ITEM in "${ITEMS[@]}"; do
                ARGS+=("${OPTION%s}" "$ITEM")
            done
            ;;
        --help | -h)
            usage
            ;;
        *)
            echo "Error: unknown argument: $1" >&2
            usage 1
            ;;
    esac
done

if [[ "$ALL_EXTRAS" == true && "$NAMED_EXTRAS" == true ]]; then
    echo "Error: --all-extras and --extras are mutually exclusive" >&2
    exit 1
fi

if ! command -v uv &>/dev/null; then
    echo "Error: uv is required (brew install uv)" >&2
    exit 1
fi

# Pin an active environment to its interpreter so an incompatible version
# fails the sync instead of triggering environment replacement.
VENV="${VIRTUAL_ENV:-${PYENV_VIRTUAL_ENV:-}}"
if [[ -n "$VENV" ]]; then
    export VIRTUAL_ENV="$VENV"
    ARGS+=(--active --python "$VENV/bin/python")
else
    VENV="${UV_PROJECT_ENVIRONMENT:-.venv}"
fi
if [[ "$ALL_EXTRAS" == true ]]; then
    ARGS+=(--all-extras)
fi

uv "${ARGS[@]}"

# The lint group already supplies pre-commit. Keep hooks working after a
# sync without that group, too.
if [[ ! -x "$VENV/bin/pre-commit" ]]; then
    uv pip install --python "$VENV/bin/python" pre-commit
fi
if ROOT=$(git rev-parse --show-toplevel 2>/dev/null) && [[ . -ef "$ROOT" ]]; then
    "$VENV/bin/pre-commit" install
fi
