"""Step `refresh-from-tip`, run phase: see factory_engine.stepkit.simple.refresh_run."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from factory_engine.stepkit.entry import main  # noqa: E402

raise SystemExit(main("simple", "refresh_run"))
