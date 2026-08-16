"""Project environment loading shared by executable entry points."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

from investment_research.platform.paths import WORKTREE_ROOT


def load_project_environment(env_file: str | Path | None = None) -> bool:
    """Load the project dotenv without overriding exported process values.

    Programmatic callers remain free to manage ``os.environ`` themselves. The
    executable entry points call this helper before constructing API clients.
    ``INVESTMENT_RESEARCH_ENV_FILE`` supports deployments that mount the dotenv
    somewhere other than the worktree root.
    """

    configured = env_file or os.getenv("INVESTMENT_RESEARCH_ENV_FILE")
    path = Path(configured).expanduser() if configured else WORKTREE_ROOT / ".env"
    try:
        return bool(load_dotenv(dotenv_path=path, override=False))
    except OSError:
        # A read-only deployment may inject variables directly while mounting
        # an inaccessible dotenv path. Exported credentials remain usable.
        return False
