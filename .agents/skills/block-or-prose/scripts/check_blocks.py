#!/usr/bin/env python3
"""Check that a duaLab page (Japanese or English) is structured by clear single-role blocks.

A block starts at a third-level heading (Definition/定義, Proposition/命題, ...) and runs to the next
second- or third-level heading. Prose is whatever follows a section heading or a plain subsection
heading. Flags structural issues (multiple unseparated prose paragraphs crammed inside a single
definition/claim block, or bold term definitions buried in prose outside a Definition block).

Usage: check_blocks.py PAGE.md [--only ANCHOR ...]
"""
import re
import sys

KIND_MAP = {
    "Setting": "Setting", "設定": "Setting",
    "Notation": "Notation", "記法": "Notation",
    "Definition": "Definition", "定義": "Definition",
    "Proposition": "Proposition", "命題": "Proposition",
    "Theorem": "Theorem", "定理": "Theorem",
    "Lemma": "Lemma", "補題": "Lemma",
    "Corollary": "Corollary", "系": "Corollary",
    "Fact": "Fact", "事実": "Fact",
    "Example": "Example", "例": "Example",
    "Remark": "Remark", "注意": "Remark",
    "Problem": "Problem", "問題": "Problem",
    "Question": "Question", "問い": "Question",
    "Proof": "Proof", "証明": "Proof",
}
KINDS_RE = re.compile(r"^(" + "|".join(sorted(KIND_MAP, key=len, reverse=True)) + r")(?=$|[ :（({])")
QUIET_SECTIONS = {"introduction", "idea", "references", "related concepts", "導入", "アイデア", "参考文献", "関連概念"}
CITE_RE = re.compile(r"^(?:See\b|\[[^\]]+\].*を参照[．.]?$)")


def paragraphs(lines: list[str], *, strip_lists: bool = False) -> list[str]:
    text = "\n".join(lines).strip()
    if not text:
        return []
    # Treat fenced tikzcd blocks and display math blocks as attached illustrations rather than extra prose paragraphs
    without_fences = re.sub(r"```.*?```", "", text, flags=re.S)
    without_display = re.sub(r"\$\$.*?\$\$", "", without_fences, flags=re.S)
    if strip_lists:
        without_display = re.sub(r"(?m)^\s*(?:[-*]|\d+\.)\s+.*$", "", without_display)
    return [p.strip() for p in re.split(r"\n\s*\n", without_display) if p.strip()]


def approx_units(text: str) -> int:
    """Approximate word-equivalent length for both English and Japanese."""
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"\$\$.*?\$\$|\$[^$]*\$", " X ", text, flags=re.S)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    cjk = len(re.findall(r"[\u3040-\u30ff\u3400-\u9fff]", text))
    latin_words = len(re.sub(r"[\u3040-\u30ff\u3400-\u9fff]", " ", text).split())
    return latin_words + (cjk // 2)


def main() -> int:
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return 2
    only = set()
    if "--only" in args:
        k = args.index("--only")
        only, args = set(args[k + 1:]), args[:k]
    items, current, section, in_fence = [], None, "", False
    for line in open(args[0], encoding="utf-8").read().split("\n"):
        if line.startswith("```"):
            in_fence = not in_fence
        if not in_fence and line.strip() == "---":
            if current is not None and current["kind"] is not None:
                current = {"title": f"(prose after {current['title']})", "body": [], "kind": None, "section": section}
                items.append(current)
            continue
        heading = None if in_fence else re.match(r"^(#{2,3})\s+(.*)$", line)
        if not heading:
            if current is not None:
                current["body"].append(line)
            continue
        title = heading[2]
        if heading[1] == "##":
            section = re.sub(r"\s*\{#[^}]*\}", "", title).strip().lower()
        m_kind = KINDS_RE.match(title) if heading[1] == "###" else None
        norm_kind = KIND_MAP[m_kind[1]] if m_kind else None
        current = {"title": title, "body": [], "kind": norm_kind, "section": section}
        items.append(current)
    flagged = 0
    for item in items:
        anchor = re.search(r"\{#([^}]+)\}", item["title"])
        if only and (not anchor or anchor[1] not in only):
            continue
        parts = paragraphs(item["body"], strip_lists=bool(item["kind"]))
        reasons = []
        if item["kind"]:
            cite = len(parts) > 1 and bool(CITE_RE.match(parts[-1])) and approx_units(parts[-1]) <= 40
            core = parts[:-1] if cite else parts
            if len(core) > 2 and item["kind"] not in {"Proof", "Example", "Remark"}:
                reasons.append(f"{len(core)} prose paragraphs inside {item['kind']} block (consider splitting commentary to prose/Remark)")
            label = "block"
        else:
            if item["section"] in QUIET_SECTIONS or not parts:
                continue
            text = "\n\n".join(p for p in parts if not re.match(r"^\s*(?:[-*]|\d+\.) ", p))
            bold = re.findall(r"\*\*([^*]+)\*\*", text)
            if bold:
                reasons.append("bold term(s) " + ", ".join(bold) + " in prose outside a Definition block")
            if len(parts) >= 3 and approx_units(text) > 180:
                reasons.append("long multi-paragraph prose lead; consider structuring into blocks or sub-sections")
            label = "prose"
        status = f"REVIEW {label}" if reasons else "ok"
        flagged += bool(reasons)
        print(f"{status:13} {item['title']}" + (f"  <- {'; '.join(reasons)}" if reasons else ""))
    print(f"\n{flagged} place(s) to review.")
    return 1 if flagged else 0


if __name__ == "__main__":
    sys.exit(main())
