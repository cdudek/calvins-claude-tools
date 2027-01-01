"""Every UX audit checks the words on screen, and the rules it checks live in one place."""

import re
import unittest
from pathlib import Path

CCT = Path(__file__).resolve().parent.parent / "plugins/cct"
AUDITS = (
    "skills/ux-usability-audit/SKILL.md",
    "skills/ux-assessment-run/SKILL.md",
    "skills/ux-build-validate/references/build.md",
    "skills/ux-spec-validate/references/spec.md",
    "skills/ux-rules-validate/SKILL.md",
    "skills/ux-rules-validate/references/spec.md",
    "skills/design-surface-review/SKILL.md",
    "agents/ux-usability-reviewer.md",
)


class WordsPass(unittest.TestCase):
    def test_every_audit_runs_the_words_pass(self):
        for name in AUDITS:
            text = (CCT / name).read_text()
            self.assertIn("Words pass", text, name)
            self.assertIn("writing.md", text, name)

    def test_a_change_review_always_runs_it(self):
        always = (CCT / "references/dispatch.md").read_text().split("## 2.")[1].split("## 3.")[0]
        self.assertIn("**`words`.**", always)

    def test_the_ten_rules_are_in_the_writing_skill_only(self):
        rule = re.compile(r"^### UW(\d+)\. ", re.M)
        found = {str(f.relative_to(CCT)): rule.findall(f.read_text()) for f in CCT.rglob("*.md") if "examples" not in f.parts}
        found = {f: ids for f, ids in found.items() if ids}
        self.assertEqual(found, {"skills/ux-copy-write/SKILL.md": [str(n) for n in range(1, 11)]})
        self.assertIn("skills/ux-copy-write/SKILL.md", (CCT / "references/writing.md").read_text())


if __name__ == "__main__":
    unittest.main()
