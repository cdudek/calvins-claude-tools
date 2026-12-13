"""Step `maintain-verify`, eval phase: see factory_engine.stepkit.verify_skill.maintain_eval."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from factory_engine.stepkit.entry import main  # noqa: E402

raise SystemExit(main("verify_skill", "maintain_eval"))
