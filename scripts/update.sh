#!/bin/sh
# Update a Tailorbird copy to a commit that was just merged into main.
#   scripts/update.sh --check          show what would change; change nothing
#   scripts/update.sh --to <commit>    update to that commit
# The README section "Updating the app" explains it. The work is done by update.py.
set -e
here="$(cd "$(dirname "$0")/.." && pwd)"
python="$here/.venv/bin/python"
[ -x "$python" ] || python="$(command -v python3)"
exec "$python" "$here/scripts/update.py" "$@"
