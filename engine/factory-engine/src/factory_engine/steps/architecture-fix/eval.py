"""Step `architecture-fix`, eval phase: see factory_engine.stepkit.simple.architecture_fix_eval."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from factory_engine.stepkit.entry import main  # noqa: E402

raise SystemExit(main("simple", "architecture_fix_eval"))
