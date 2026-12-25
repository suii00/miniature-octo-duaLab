#!/usr/bin/env python3
"""List places in a duaLab page worth re-reading. Every hit is a candidate, not an error.

usage: check_writing.py pages/Page.md [...]

  LEAD     a section opens with a claim or definition and no sentence before it
  SYMBOL   a sentence starts with a formula
  LOGIC    logical symbols or abbreviations in prose
  CLEAR    "clearly", "明らかに" and the like
  POINT    "above/below" style references that break when text moves
"""
import re
import sys
from pathlib import Path

CLAIM = re.compile(r"^### (?:Definition|Theorem|Proposition|Lemma|Corollary|定義|定理|命題|補題|系)(?=$|[ :（({])")
QUIET = {"references", "related concepts", "参考文献", "関連概念"}
MATH = re.compile(r"\$[^$\n]+\$")
RULES = (
    ("LOGIC", re.compile(r"[∀∃⇒⟹⟺]|\biff\b|\bs\.t\.|\bw\.r\.t\.")),
    ("CLEAR", re.compile(r"\b(?:clearly|obviously|trivially|easily seen)\b|明らかに|自明に|容易に(?:分か|わか|示)", re.I)),
    ("POINT", re.compile(r"(?:上の|下の|前の|上記の|下記の)(?:図式|図|定義|定理|命題|補題|系|例|式)")),
)


def check(path: Path) -> list[tuple[int, str, str]]:
    hits, fence, display, section = [], None, False, None
    lines = path.read_text(encoding="utf-8").splitlines()
    for i, raw in enumerate(lines, 1):
        line = raw.strip()
        mark = re.match(r"(`{3,}|~{3,})", line)
        if fence:
            if mark and mark[1][0] == fence[0] and len(mark[1]) >= len(fence) and line == mark[1]:
                fence = None
            continue
        if mark:
            fence = mark[1]
            continue
        if line.count("$$") % 2:
            display = not display
            continue
        if display or not line or line.startswith("$$"):
            continue
        if line.startswith("## "):
            section = re.sub(r"\s*\{#[^}]*\}\s*$", "", line[3:]).strip().casefold()
            following = next((x for x in lines[i:] if x.strip()), "")
            if section not in QUIET and CLAIM.match(following):
                hits.append((i, "LEAD", line))
            continue
        if line.startswith("#"):
            continue
        if section in QUIET:
            continue
        text = MATH.sub("⟨M⟩", re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", line)).replace("*", "")
        for sentence in re.split(r"(?<=[。．.!?？])\s*", text):
            if re.match(r"⟨M⟩(?!\s*[をはがに])", sentence) and len(sentence) > 6:
                hits.append((i, "SYMBOL", sentence[:70]))
        for code, rule in RULES:
            if m := rule.search(text):
                hits.append((i, code, text[max(0, m.start() - 20):m.end() + 20]))
    return hits


def main() -> int:
    paths = [Path(p) for p in sys.argv[1:]]
    if not paths:
        print(__doc__)
        return 2
    total = 0
    for path in paths:
        for line, code, text in check(path):
            total += 1
            print(f"{path.name}:{line}\t{code}\t{text}")
    print(f"{total} place(s) to re-read.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
