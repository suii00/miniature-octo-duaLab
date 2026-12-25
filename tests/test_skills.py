import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / ".agents" / "skills"


class SkillTests(unittest.TestCase):
    def test_each_skill_is_named_described_and_listed(self):
        index, agents = (SKILLS / "README.md").read_text(encoding="utf-8"), (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        folders = sorted(p for p in SKILLS.iterdir() if p.is_dir())
        self.assertTrue(folders)
        for folder in folders:
            with self.subTest(skill=folder.name):
                head = (folder / "SKILL.md").read_text(encoding="utf-8").split("---")[1]
                self.assertIn(f"name: {folder.name}\n", head)
                self.assertRegex(head, r"description: \S.{20,}")
                self.assertIn(f"({folder.name}/SKILL.md)", index)
                self.assertIn(f"`{folder.name}`", agents)

    def test_links_and_commands_point_to_files(self):
        for doc in SKILLS.rglob("*.md"):
            text = doc.read_text(encoding="utf-8")
            for target in re.findall(r"\]\((?!https?:|#)([^)]+)\)", text):
                self.assertTrue((doc.parent / target).exists(), f"{doc}: {target}")
            for script in re.findall(r"python3 (\.agents/\S+\.py)", text):
                self.assertTrue((ROOT / script).is_file(), f"{doc}: {script}")

    def test_checkers_find_a_planted_problem(self):
        page = ("## 性質\n\n### 命題（見本）\n\n明らかに成り立つ。\n\n## 話\n\n**新語**とは、ここで定める語である。\n\n"
                "### 証明\n\n" + "射の合成は可換である。普遍性から従う。" * 30 + "\n")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "見本.md"
            path.write_text(page, encoding="utf-8")
            for script, words in (("math-writing/scripts/check_writing.py", ("LEAD", "CLEAR")),
                                  ("block-or-prose/scripts/check_blocks.py", ("REVIEW prose",)),
                                  ("short-proofs/scripts/check_proofs.py", ("SPLIT?", "DIAGRAM?"))):
                out = subprocess.run([sys.executable, "-B", str(SKILLS / script), str(path)],
                                     capture_output=True, text=True, encoding="utf-8")
                for word in words:
                    self.assertIn(word, out.stdout, script + out.stderr)


if __name__ == "__main__":
    unittest.main()
