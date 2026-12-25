#!/usr/bin/env python3
"""Check duaLab pages (Japanese or English) for blocks/proofs where arrow compositions lack tikzcd
diagrams, or where inline formulas are long enough to overflow mobile viewports.

usage: check_proofs.py pages/Page.md [...]
"""
import argparse
import re
import sys
from pathlib import Path

HEADING = re.compile(r"^(#{2,5})\s+(.*?)\s*(?:\{#([^}]+)\})?\s*$")
PROOF_HEAD = re.compile(r"^(?:Proof|証明)(?=$|[ :（({])")
MATH_BLOCK_HEAD = re.compile(r"^(?:Definition|Theorem|Proposition|Lemma|定義|定理|命題|補題)(?=$|[ :（({])")
ARROW_WORDS = re.compile(
    r"(\b(?:commut\w*|pullback|pushout|factor\w*|cocone|cone|adjoint|adjunction|natural\w*|"
    r"universal property|composite|homomorphism|lax monoidal)\b|"
    r"可換|引き戻し|押し出し|分解|普遍|随伴|自然変換|準同型|合成写像|"
    r"\\circ\b|\\xrightarrow|\\twoheadrightarrow|\\hookrightarrow)",
    re.I,
)


def approx_units(text: str) -> int:
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"\$\$.*?\$\$|\$[^$\n]+\$", " FORMULA ", text, flags=re.S)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    cjk = len(re.findall(r"[\u3040-\u30ff\u3400-\u9fff]", text))
    latin = len(re.sub(r"[\u3040-\u30ff\u3400-\u9fff]", " ", text).split())
    return latin + (cjk // 2)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("pages", nargs="+", type=Path)
    args = ap.parse_args()
    found = 0
    for path in args.pages:
        lines = path.read_text(encoding="utf-8").split("\n")
        heads = [(i, m) for i, line in enumerate(lines) if (m := HEADING.match(line))]
        for k, (i, m) in enumerate(heads):
            if m[1] != "###":
                continue
            title = m[2]
            is_proof = bool(PROOF_HEAD.match(title))
            is_claim_or_def = bool(MATH_BLOCK_HEAD.match(title))
            if not (is_proof or is_claim_or_def):
                continue
            end = heads[k + 1][0] if k + 1 < len(heads) else len(lines)
            block_lines, in_fence = [], False
            for bl in lines[i + 1:end]:
                if bl.startswith("```"):
                    in_fence = not in_fence
                elif not in_fence and bl.strip() == "---":
                    break
                block_lines.append(bl)
            body = "\n".join(block_lines)
            n = approx_units(body)
            arrows = len(ARROW_WORDS.findall(body))
            diagram = "```tikzcd" in body
            where = f"{path.name}:{i + 1} #{(m[3] or '-').split()[0]}"
            if is_proof and n > 140:
                print(f"SPLIT?    {where}: ~{n} units (consider extracting an independent Lemma)")
                found += 1
            if arrows >= 2 and not diagram:
                kind_tag = "proof" if is_proof else "def/claim"
                print(f"DIAGRAM?  {where} ({kind_tag}): {arrows} composition/morphism cues without tikzcd")
                found += 1
        for i, line in enumerate(lines):
            for m in re.finditer(r"(?<![\\$])\$(?!\$)([^$\n]+)\$", line):
                size = len(re.sub(r"\\[a-zA-Z]+|[{}\\ ^_]", "x", m[1]))
                links = len(re.findall(r"=|\\to\b|\\iff|\\le\b|\\cong|\\simeq|\\xrightarrow|\\mapsto|\\mid", m[1]))
                if size > 42 and links >= 2:
                    print(f"INLINE    {path.name}:{i + 1}: ${m[1][:50]}…$")
                    found += 1
    print(f"{found} candidate(s) to review.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
