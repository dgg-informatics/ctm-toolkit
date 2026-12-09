"""Pieces the ctm-mm subcommand modules share: flag sentinels and the --out rule."""
import logging
from pathlib import Path

log = logging.getLogger(__name__)


# Sentinels for a bare `--ddots` / `--amc` (no path): pull from the source rather
# than read a file. Omitting the flag entirely still means "skip this source", so a
# forgotten flag never triggers a live pull.
_DDOTS_FETCH = "<fetch>"
_AMC_FETCH = "<fetch>"

# Sentinel for a bare `--west` (no path): read the default location
# (west_trials_path(), overridable with WEST_TRIALS_PATH) rather than requiring an
# explicit path every run. Omitting the flag entirely still means "no West trials
# this run", same as the fetch sentinels above.
_WEST_DEFAULT = "<default>"



def _resolve_out(args, default_path: Path | None) -> Path | None:
    """The JSON export path for this run, or None for MongoDB-only.

    ``--out`` wins; ``--no-disk`` forces MongoDB-only; otherwise the stage's
    ``default_path`` (a canonical export path, or None for stages that write no
    file by default).
    """
    if args.disk is False:          # explicit --no-disk
        return None
    if args.out:
        return Path(args.out)
    return default_path


