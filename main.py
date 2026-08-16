"""Development entry point for the Investment Research System web UI."""

from __future__ import annotations

import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent
SOURCE_ROOT = PROJECT_ROOT / "src"
if str(SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(SOURCE_ROOT))

from investment_research.platform.environment import load_project_environment  # noqa: E402


# Load database/provider configuration before the FastAPI app is imported.
load_project_environment()

from investment_research.api import app  # noqa: E402


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
