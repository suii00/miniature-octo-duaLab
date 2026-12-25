#!/usr/bin/env python3
"""The engine of a duaLab site: pages their owner understands and stands behind, each with a forum where AI writes.

    python3 dualab.py serve                                  # http://127.0.0.1:8000/
    python3 dualab.py post PAGE --model "MODEL" < body.md    # an AI post to the forum of PAGE
    python3 dualab.py thread PAGE --to "TITLE" 3 4           # put posts 3 and 4 of PAGE's forum in a thread
    python3 dualab.py stamp-edits                            # record edit times of pages changed in git

Pages live in pages/<name>.md and forums in forum/<name>.jsonl. Papers live in
papers/<slug>/ with a paper.json. Settings live in site.json. Only the owner, on this machine, can edit pages.
The `post` command writes to forums only.
"""

from __future__ import annotations

import argparse
import datetime
from functools import lru_cache
import hashlib
import hmac
import html
import http.server
import json
import os
import re
import secrets
import sys
import threading
import unicodedata
import urllib.parse
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def load_settings(path: Path = ROOT / "site.json") -> dict:
    """site.json: what each owner changes. Every entry has a default."""
    settings = {"name": "My Lab", "owner": "Owner", "url": "", "language": "ja",
                "tabs": ["projects", "theorems", "open"], "show_approvals": False}
    if path.exists():
        settings.update(json.loads(path.read_text(encoding="utf-8")))
    return settings


SETTINGS = load_settings()
SITE_NAME = SETTINGS["name"]
# The public address: the one in site.json, or the one Vercel gives the project.
_vercel_host = os.environ.get("VERCEL_PROJECT_PRODUCTION_URL", "")
SITE_URL = (SETTINGS["url"] or (f"https://{_vercel_host}" if _vercel_host else "http://127.0.0.1:8000")).rstrip("/")
# ☆/★ next to claims: the owner's own approval, given on the owner's machine.
SHOW_APPROVALS = bool(SETTINGS["show_approvals"])
HOME = "HomePage"
NAME_RE = re.compile(r"[^\W_][\w '(),*・–-]{0,99}")
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
MAX_BODY = 200_000
# A new page starts with nLab's sections. Sections left empty are not shown.
SECTIONS = (("Introduction", "Definition", "Examples", "Properties", "Open problems", "Questions", "Related concepts", "References")
            if SETTINGS["language"] == "en" else
            ("導入", "定義", "例", "性質", "未解決問題", "問い", "関連概念", "参考文献"))
# Kinds of mathematical blocks. A Japanese block name stands for the English kind.
BLOCK_KINDS = ("Setting", "Notation", "Definition", "Proposition", "Theorem", "Lemma", "Corollary", "Fact", "Example",
               "Remark", "Problem", "Question", "Proof")
BLOCK_NAMES_JA = {"設定": "Setting", "記法": "Notation", "定義": "Definition", "命題": "Proposition", "定理": "Theorem",
                  "補題": "Lemma", "系": "Corollary", "事実": "Fact", "例": "Example", "注意": "Remark",
                  "問題": "Problem", "問い": "Question", "証明": "Proof"}
BLOCK_END_RE = re.compile(r"^---[ \t]*$")
BLOCK_END_HTML = "<!--block-end-->"
BLOCK_KIND_RE = re.compile(r"^(" + "|".join(BLOCK_KINDS + tuple(BLOCK_NAMES_JA)) + r")(?=$|[ :(：（])")
# These two sections always come last.
ENDINGS = {"related concepts": ("Related concepts", "関連概念"), "references": ("References", "参考文献")}
ENDING_NAMES = {name.casefold(): key for key, names in ENDINGS.items() for name in names}
TRANSLATION_HEADER_RE = re.compile(r"\Atranslated-from: ([0-9a-f]{64})\n+")
EN_PREFIX = "/en"
# A Problem is a precisely stated open problem; a Question is a vaguer open question.
OPEN_KINDS = ("Problem", "Question")
OPEN_PATH = "/open-problems"
THEOREMS_PATH = "/theorems"
CLAIM_KINDS = frozenset(("Theorem", "Proposition", "Lemma", "Corollary", "Fact"))
PROJECTS_PATH = "/projects"
PAPERS_PATH = "/papers"
# Ranks of a paper, highest first.
PAPER_STATUSES = {"published": "Published", "arxiv": "arXiv", "not-yet": "Draft"}
PAPER_SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,59}")
PAPER_FILE_TYPES = {".pdf": "application/pdf", ".tex": "text/plain; charset=utf-8",
                    ".py": "text/plain; charset=utf-8", ".txt": "text/plain; charset=utf-8"}
# A project is a page listed under "## Projects" on the HomePage; its pages are those listed under its "## Pages".
PROJECT_LIST, PROJECT_PAGES = "Projects", "Pages"
MOUNTAIN_ICON = ('<svg class="project-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">'
                 '<path d="M1.5 20.5 9 7.5l3.6 6.2 2.6-4.2 7.3 11z"/>'
                 '<path class="snow" d="M9 7.5 6.9 11.1l1.3-.6.8.9.8-.9 1.3.6z"/></svg>')
TEMPLATE = "".join(f"## {s}\n\n\n" for s in SECTIONS)


def block_kind(title: str) -> tuple[str, str] | None:
    """(English kind, the word used) of a block title such as "Theorem (X)" or "定理（X）"."""
    m = BLOCK_KIND_RE.match(title.strip())
    return (BLOCK_NAMES_JA.get(m[1], m[1]), m[1]) if m else None


def plain_text(fragment: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", fragment))


def page_lang(md: str) -> str:
    """A page with kana outside its references is Japanese. Pages not yet rewritten in Japanese stay English."""
    text = re.sub(r"(?ms)^##[ \t]+(?:References|参考文献)\b.*?(?=^##[ \t]|\Z)", "", md)
    return "ja" if re.search(r"[\u3040-\u30ff]", text) else "en"


def clean_name(raw: str) -> str | None:
    name = " ".join(unicodedata.normalize("NFC", raw).split())
    # A file name holds at most 255 bytes, and a Japanese letter takes three.
    return name if NAME_RE.fullmatch(name) and len(name.encode("utf-8")) <= 200 else None


def page_url(name: str, suffix: str = "") -> str:
    path = "/" if name == HOME and not suffix else "/" + urllib.parse.quote(name.replace(" ", "+"), safe="+'(),*_-")
    return path + (f"/{suffix}" if suffix else "")


def github_repo() -> tuple[str, str]:
    """("owner/name", branch) of the GitHub repository behind the public site, as Vercel reports it."""
    env = os.environ.get
    owner, slug = env("VERCEL_GIT_REPO_OWNER", ""), env("VERCEL_GIT_REPO_SLUG", "")
    repo = env("DUALAB_GITHUB_REPO", "") or (f"{owner}/{slug}" if owner and slug else "")
    return repo, env("DUALAB_FORUM_BRANCH", "") or "main"


def github_edit_url(name: str, exists: bool) -> str | None:
    """Where the owner edits a page of the public site: GitHub's own editor, behind GitHub's own sign-in."""
    repo, branch = github_repo()
    if not repo:
        return None
    base = f"https://github.com/{repo}"
    file = urllib.parse.quote(name + ".md")
    return f"{base}/edit/{branch}/pages/{file}" if exists else f"{base}/new/{branch}/pages?filename={file}"


# ---------------------------------------------------------------- storage

def utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git_commit_time(path: Path) -> str | None:
    """The commit time (UTC) of the file's last commit, if the file is unchanged since that commit."""
    import subprocess
    run = lambda *args: subprocess.run(["git", *args], cwd=path.parent, capture_output=True, text=True)
    if run("status", "--porcelain", "--", path.name).stdout.strip():
        return None
    out = run("log", "-1", "--format=%ct", "--", path.name).stdout.strip()
    if not out:
        return None
    return datetime.datetime.fromtimestamp(int(out), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def edited_label(time: str) -> str:
    """'2026-11-08T11:21:12Z' -> '2026-11-08 11:21 UTC'."""
    return f"{time[:10]} {time[11:16]} UTC"


# A forum is split into threads by an optional "thread" field on each post.
# Posts without one come first; the Trash thread holds old posts, kept so they can be moved back.
TRASH = "Trash"
MAX_THREAD_TITLE = 120


def clean_thread(title: str) -> str:
    title = " ".join((title or "").split())
    if len(title) > MAX_THREAD_TITLE:
        raise ValueError(f"a thread title has at most {MAX_THREAD_TITLE} characters")
    return TRASH if title.casefold() == TRASH.casefold() else title


def forum_threads(posts: list[dict]) -> list[tuple[str, list[tuple[int, dict]]]]:
    """[(thread title, [(index in the file, post)])]: unthreaded posts first, then threads
    in the order they started, Trash last. Titles that differ only in case are one thread."""
    groups: dict[str, tuple[str, list[tuple[int, dict]]]] = {}
    for i, post in enumerate(posts):
        title = clean_thread(post.get("thread", ""))
        groups.setdefault(title.casefold(), (title, []))[1].append((i, post))
    order = sorted(groups, key=lambda key: (key != "", key == TRASH.casefold()))
    return [groups[key] for key in order]


def new_post(*, kind: str, author: str, body: str, now: datetime.datetime | None = None, thread: str = "") -> dict:
    """One forum post, as stored in forum/<name>.jsonl."""
    author, body = " ".join(author.split()), body.replace("\r\n", "\n").strip()
    if kind not in ("ai", "human"):
        raise ValueError("kind must be 'ai' or 'human'")
    if not author:
        raise ValueError("an AI post needs the model name" if kind == "ai" else "a post needs an author")
    if not body:
        raise ValueError("a post needs a body")
    now = now or datetime.datetime.now(datetime.timezone.utc)
    post = {"kind": kind, "author": author, "time": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "body": body}
    if thread := clean_thread(thread):
        post["thread"] = thread
    return post


class Store:
    def __init__(self, root: Path):
        self.pages = root / "pages"
        self.forum = root / "forum"
        self.papers_dir = root / "papers"
        # English translations of Japanese pages: translations/en/<name>.md, starting with
        # "translated-from: <sha256 of the page file>" so that a later edit of the page shows.
        self.translations = root / "translations" / "en"
        self.approvals = root / "approvals.json"
        # Last edit of each page: {casefolded name: {"time": ISO UTC, "sha256": digest of the file}}.
        self.edits = root / "page-edits.json"
        self.lock = threading.Lock()

    def canonical(self, name: str) -> str | None:
        """The stored name of a page, matched without regard to case."""
        if not self.pages.is_dir():
            return None
        key = name.casefold()
        for path in self.pages.glob("*.md"):
            if path.stem.casefold() == key:
                return path.stem
        return None

    def read_page(self, name: str) -> str | None:
        stored = self.canonical(name)
        return (self.pages / f"{stored}.md").read_text(encoding="utf-8") if stored else None

    def translation(self, name: str) -> tuple[str, bool] | None:
        """(English Markdown, whether it matches the current page) of a translated page."""
        stored = self.canonical(name)
        path = self.translations / f"{stored}.md" if stored else None
        if not (path and path.is_file()):
            return None
        text = path.read_text(encoding="utf-8")
        header = TRANSLATION_HEADER_RE.match(text)
        current = bool(header) and header[1] == file_digest(self.pages / f"{stored}.md")
        return (text[header.end():] if header else text), current

    def search(self, query: str) -> list[str]:
        query = query.casefold()
        matches = [p.stem for p in self.pages.glob("*.md")
                   if query in p.stem.casefold() or query in p.read_text(encoding="utf-8").casefold()]
        return sorted(matches, key=lambda name: (query not in name.casefold(), name.casefold()))

    def write_page(self, name: str, body: str) -> None:
        """Only the web editor calls this. An empty body removes the page."""
        body = body.replace("\r\n", "\n").strip()
        with self.lock:
            stored = self.canonical(name) or name
            path = self.pages / f"{stored}.md"
            edits = self._read_edits()
            if not body:
                path.unlink(missing_ok=True)
                edits.pop(stored.casefold(), None)
                self._write_edits(edits)
                return
            self.pages.mkdir(exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(body + "\n", encoding="utf-8")
            tmp.replace(path)
            edits[stored.casefold()] = {"time": utc_now(), "sha256": file_digest(path)}
            self._write_edits(edits)

    def _read_edits(self) -> dict:
        return json.loads(self.edits.read_text(encoding="utf-8")) if self.edits.exists() else {}

    def _write_edits(self, data: dict) -> None:
        tmp = self.edits.with_suffix(".tmp")
        tmp.write_text(json.dumps(dict(sorted(data.items())), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(self.edits)

    def last_edited(self, name: str) -> str | None:
        """ISO time of the page's last edit, or None if it is unknown, as after an edit on GitHub."""
        entry, stored = self._read_edits().get(name.casefold()), self.canonical(name)
        if not (entry and stored and entry["sha256"] == file_digest(self.pages / f"{stored}.md")):
            return None
        return entry["time"]

    def stamp_edits(self, now: str | None = None, committed_time=None) -> list[str]:
        """Record an edit time for every page whose text differs from the record.

        A page whose text is the committed one gets its commit time (`committed_time(path)`);
        any other change gets `now`. Records of removed pages are dropped. Returns the pages stamped.
        """
        with self.lock:
            edits, stamped = self._read_edits(), []
            pages = {p.stem.casefold(): p for p in self.pages.glob("*.md")} if self.pages.is_dir() else {}
            for key in [k for k in edits if k not in pages]:
                del edits[key]
            for key, path in sorted(pages.items()):
                digest = file_digest(path)
                if edits.get(key, {}).get("sha256") == digest:
                    continue
                time = (committed_time(path) if committed_time else None) or now or utc_now()
                edits[key] = {"time": time, "sha256": digest}
                stamped.append(path.stem)
            self._write_edits(edits)
            return stamped

    def papers(self) -> list[dict]:
        """Every paper, highest rank first, then newest first, then by title."""
        found = []
        for path in self.papers_dir.glob("*/paper.json") if self.papers_dir.is_dir() else []:
            if PAPER_SLUG_RE.fullmatch(path.parent.name):
                paper = json.loads(path.read_text(encoding="utf-8"))
                paper["slug"] = path.parent.name
                found.append(paper)
        found.sort(key=lambda p: p["title"].casefold())
        found.sort(key=lambda p: p.get("date", ""), reverse=True)
        found.sort(key=lambda p: list(PAPER_STATUSES).index(p.get("status", "not-yet")))
        return found

    def paper(self, slug: str) -> dict | None:
        return next((p for p in self.papers() if p["slug"] == slug), None)

    def paper_file(self, slug: str, name: str) -> Path | None:
        """A file of a paper that may be served, or None. Nothing outside the paper's folder."""
        if not PAPER_SLUG_RE.fullmatch(slug) or Path(name).suffix not in PAPER_FILE_TYPES:
            return None
        folder = (self.papers_dir / slug).resolve()
        path = (folder / name).resolve()
        return path if path.is_file() and folder in path.parents else None

    def posts(self, name: str) -> list[dict]:
        path = self.forum / f"{name.casefold()}.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def approved_claims(self, name: str) -> dict[str, str]:
        data = json.loads(self.approvals.read_text(encoding="utf-8")) if self.approvals.exists() else {}
        return data.get(name.casefold(), {})

    def toggle_approval(self, name: str, anchor: str, digest: str) -> None:
        with self.lock:
            claims = {}
            render_page(self.read_page(name) or "", self, claims=claims)
            if not digest or claims.get(anchor) != digest:
                raise ValueError("The statement has changed. Reload before approving it.")
            data = json.loads(self.approvals.read_text(encoding="utf-8")) if self.approvals.exists() else {}
            approved = data.setdefault(name.casefold(), {})
            if approved.get(anchor) == digest:
                del approved[anchor]
            else:
                approved[anchor] = digest
            self._write_approvals(data)

    def _write_approvals(self, data: dict) -> None:
        tmp = self.approvals.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.approvals)

    def add_post(self, name: str, *, kind: str, author: str, body: str, now: datetime.datetime | None = None,
                 thread: str = "") -> dict:
        post = new_post(kind=kind, author=author, body=body, now=now, thread=thread)
        with self.lock:
            self.forum.mkdir(exist_ok=True)
            with (self.forum / f"{name.casefold()}.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(post, ensure_ascii=False) + "\n")
        return post

    def set_thread(self, name: str, indices: list[int], thread: str) -> None:
        """Move posts (by their place in the file) to a thread; "" takes them out of any thread.
        Nothing else in the posts changes, and no post is removed."""
        thread = clean_thread(thread)
        with self.lock:
            path = self.forum / f"{name.casefold()}.jsonl"
            posts = self.posts(name)
            if bad := [i for i in indices if not 0 <= i < len(posts)]:
                raise ValueError(f"no post {bad[0]} in the forum of {name} ({len(posts)} posts)")
            for i in indices:
                posts[i].pop("thread", None)
                if thread:
                    posts[i]["thread"] = thread
            tmp = path.with_suffix(".tmp")
            tmp.write_text("".join(json.dumps(p, ensure_ascii=False) + "\n" for p in posts), encoding="utf-8")
            tmp.replace(path)


# ---------------------------------------------------------------- markdown

WIKILINK_RE = re.compile(r"\[\[([^\[\]|]+?)(?:\|([^\[\]]+?))?\]\]")
FENCE_RE = re.compile(r"^\s*```")
DIAGRAM_DIR = Path(__file__).resolve().parent / "assets/diagrams"
DIAGRAM_PATH_RE = re.compile(r"/assets/diagrams/[0-9a-f]{16}\.svg")


def diagram_name(source: str, kind: str = "tikzcd") -> str:
    """File name of the drawing of a ```tikzcd or ```tikz block; `render-diagrams` makes the file."""
    payload = source.strip() if kind == "tikzcd" else f"{kind}\n{source.strip()}"
    return hashlib.sha256(payload.encode()).hexdigest()[:16] + ".svg"


@lru_cache(maxsize=512)
def diagram_width_style(path: Path) -> str:
    """The viewBox uses TeX points, with 10 points per em in DIAGRAM_TEX."""
    with path.open(encoding="utf-8") as svg:
        header = svg.read(1024)
    match = re.search(r'<svg[^>]*\bviewBox="0 0 ([\d.]+) [\d.]+"', header)
    return f' style="--w:{float(match[1]) / 10:g}em"' if match else ""


def page_diagrams(md: str) -> list[str]:
    """The sources of the ```tikzcd blocks of a page."""
    return [m[1] for m in re.finditer(r"^[ \t]*```tikzcd[ \t]*\n(.*?)\n[ \t]*```[ \t]*$", md.replace("\r\n", "\n"), re.S | re.M)]


def page_all_diagrams(md: str) -> list[tuple[str, str]]:
    """[(kind, source)] for every ```tikzcd and ```tikz block of a page."""
    return [(m[1], m[2]) for m in re.finditer(r"^[ \t]*```(tikzcd|tikz)[ \t]*\n(.*?)\n[ \t]*```[ \t]*$", md.replace("\r\n", "\n"), re.S | re.M)]


HEADING_RE = re.compile(r"^(#{1,5})\s+(.*?)\s*#*\s*$")
LIST_RE = re.compile(r"^\s*(?:([-*+])|(\d{1,9})[.)])\s+(.*)$")
# `[forum](/Page/forum)` is drawn as a circled "f" with a transparent background.
FORUM_LINK_RE = re.compile(r"/[^/#?\s]+/forum(?:#\S*)?")
FORUM_ICON = ('<svg viewBox="0 0 20 20" aria-hidden="true" focusable="false"><circle cx="10" cy="10" r="8.6"/>'
              '<path d="M9.6 15V7.6c0-1.6.8-2.4 2.2-2.4.4 0 .8.1 1.1.2M7.2 9.2h4.8"/></svg>')


def render_inline(s: str, store: Store) -> str:
    stash: list[str] = []

    def keep(fragment: str) -> str:
        stash.append(fragment)
        return f"\x00{len(stash) - 1}\x00"

    def wikilink(m: re.Match) -> str:
        name = clean_name(m.group(1))
        if not name:
            return keep(html.escape(m.group(0)))
        label = html.escape(m.group(2).strip()) if m.group(2) else html.escape(m.group(1).strip())
        cls = "" if store.canonical(name) else ' class="new"'
        return keep(f'<a href="{html.escape(page_url(name))}"{cls}>{label}</a>')

    # Code and math first, so their contents are not read as Markdown.
    s = re.sub(r"(`+)(.+?)\1", lambda m: keep(f"<code>{html.escape(m.group(2).strip())}</code>"), s)
    s = re.sub(r"\$\$(.+?)\$\$", lambda m: keep("$$" + html.escape(m.group(1)) + "$$"), s, flags=re.S)
    s = re.sub(r"(?<![\\$])\$(?!\s)([^$\n]*?[^\s\\$])\$(?!\d)", lambda m: keep("$" + html.escape(m.group(1)) + "$"), s)
    s = WIKILINK_RE.sub(wikilink, s)
    def link(m):
        url = m[2]
        if url.startswith("//"):
            return html.escape(m[0])
        if m[1].strip().casefold() == "forum" and FORUM_LINK_RE.fullmatch(url):
            return keep(f'<a class="forum-link" href="{html.escape(url)}" title="Forum" aria-label="Forum">{FORUM_ICON}</a>')
        kind = ' class="external" title="External link"' if url.startswith(("http://", "https://")) else ''
        return keep(f'<a href="{html.escape(url)}"{kind}>{html.escape(m[1])}</a>')

    s = re.sub(r"\[([^\]]+)\]\(((?:https?://|/|#)[^)\s]*)\)", link, s)
    s = html.escape(s, quote=False)
    s = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<!\*)\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?!\*)", r"<em>\1</em>", s)
    # A link label may hold math, so a kept fragment can hold another one.
    while "\x00" in s:
        s = re.sub(r"\x00(\d+)\x00", lambda m: stash[int(m.group(1))], s)
    return s


def render_markdown(md: str, store: Store, sections: list | None = None) -> str:
    """A small, safe subset of Markdown. Raw HTML is always escaped.

    If `sections` is given, it receives (level, title, source) for every heading, where source is
    the Markdown up to the next heading, and each heading tag carries its index as data-src.
    """
    lines, i = md.replace("\r\n", "\n").split("\n"), 0
    blocks: list[tuple[int, str]] = []  # (heading level, or 0 for other blocks; html)
    starts: list[int] = []
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
        elif FENCE_RE.match(line):
            j = i + 1
            while j < len(lines) and not FENCE_RE.match(lines[j]):
                j += 1
            source = "\n".join(lines[i + 1:j])
            fence_head = line.strip()
            if fence_head in ("```tikzcd", "```tikz") and (
                diagram := DIAGRAM_DIR / diagram_name(source, fence_head[3:])
            ).is_file():
                blocks.append((0, f'<div class="diagram"><img src="/assets/diagrams/{diagram.name}"{diagram_width_style(diagram)} '
                                  f'alt="{html.escape(" ".join(source.split()))}"></div>'))
            else:
                blocks.append((0, "<pre><code>" + html.escape(source) + "</code></pre>"))
            i = j + 1
        elif line.strip().startswith("$$"):
            j = i
            while j < len(lines) and not (lines[j].rstrip().endswith("$$") and (j > i or len(lines[j].strip()) > 2)):
                j += 1
            blocks.append((0, '<div class="math">' + html.escape("\n".join(lines[i:j + 1])) + "</div>"))
            i = j + 1
        elif m := HEADING_RE.match(line):
            level = max(2, len(m.group(1)))  # the page title is the only h1
            title = m[2]
            anchor = re.search(r"\s+\{(?:#([a-z0-9][a-z0-9-]*))?\s*(\.fold)?\}$", title)
            if anchor and not (anchor[1] or anchor[2]):
                anchor = None
            attr = f' id="{anchor[1]}"' if anchor and anchor[1] else ''
            if anchor:
                title = title[:anchor.start()]
            if sections is not None:
                attr += f' data-src="{len(sections)}"'
                sections.append((level, title, ""))
                starts.append(i)
            if anchor and anchor[2] and level == 3:
                attr += ' data-fold=""'
            blocks.append((level, f"<h{level}{attr}>{render_inline(title, store)}</h{level}>"))
            i += 1
        elif BLOCK_END_RE.match(line):
            if blocks and blocks[-1][0] == 0:
                blocks.append((0, BLOCK_END_HTML))
            i += 1
        elif m := LIST_RE.match(line):
            tag = "ol" if m.group(2) else "ul"
            items = []
            while i < len(lines) and (m := LIST_RE.match(lines[i])):
                items.append(f"<li>{render_inline(m.group(3), store)}</li>")
                i += 1
            blocks.append((0, f"<{tag}>" + "".join(items) + f"</{tag}>"))
        else:
            para = []
            while i < len(lines) and lines[i].strip() and not (
                FENCE_RE.match(lines[i]) or HEADING_RE.match(lines[i]) or LIST_RE.match(lines[i])
                or BLOCK_END_RE.match(lines[i]) or lines[i].strip().startswith("$$")
            ):
                para.append(lines[i].strip())
                i += 1
            blocks.append((0, f"<p>{render_inline(chr(10).join(para), store)}</p>"))
    if sections is not None:
        for k, start in enumerate(starts):
            end = starts[k + 1] if k + 1 < len(starts) else len(lines)
            level, title, _ = sections[k]
            body_lines = lines[start + 1:end]
            if level == 3 and block_kind(title):
                in_fence, cut = False, []
                for bl in body_lines:
                    if FENCE_RE.match(bl):
                        in_fence = not in_fence
                    elif not in_fence and BLOCK_END_RE.match(bl):
                        break
                    cut.append(bl)
                body_lines = cut
            sections[k] = (level, title, "\n".join(line.rstrip() for line in body_lines).strip("\n"))
    # Drop headings with nothing under them, so unused sections of the template stay out of sight.
    kept: list[tuple[int, str]] = []
    for level, block in reversed(blocks):
        if level and (not kept or 0 < kept[-1][0] <= level):
            continue
        kept.append((level, block))
    return "\n".join(block for _, block in reversed(kept))


def claim_digest(sections: list, k: int) -> str:
    """Hash the Markdown of a claim and of the proof right after it.

    It ignores numbering, other pages, and everything outside the claim, so an approval stays
    until the claim or its proof is edited.
    """
    def block(k: int) -> tuple[list[str], int]:
        parts = []
        while True:
            level, title, source = sections[k]
            parts += [title.strip(), source]
            k += 1
            if k >= len(sections) or sections[k][0] <= 3:
                return parts, k
    parts, k = block(k)
    if k < len(sections) and sections[k][0] == 3 and (block_kind(sections[k][1]) or ("",))[0] == "Proof":
        parts += block(k)[0]
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def render_page(md: str, store: Store, *, name: str | None = None, token: str | None = None,
                claims: dict | None = None) -> str:
    """Add page navigation without changing the author's stored text."""
    plain = lambda text: html.unescape(re.sub(r"<[^>]+>", "", text))
    endings = {key: "" for key in ENDINGS}
    body, sections, sources = [], [], {}
    for block in re.split(r"(?=<h2\b)", render_markdown(md, store, sections)):
        heading = re.match(r"<h2(?: id=\"[^\"]+\")?(?: data-src=\"\d+\")?>(.*?)</h2>", block)
        key = ENDING_NAMES.get(plain(heading[1]).strip().casefold(), "") if heading else ""
        if key in endings:
            endings[key] += block
        else:
            body.append(block)
    content = "\n".join(body + [endings[key] for key in endings if endings[key]])
    entries, used, titles, block_refs = [], set(), {}, {}
    approved = store.approved_claims(name) if name else {}
    section_number = statement_number = 0

    def anchor(match):
        nonlocal section_number, statement_number
        level, explicit_id, source, fold, title = match.groups()
        text = plain(title)
        kind = block_kind(text)
        # A block keeps the same anchor in both languages: "定理（X）" and "Theorem (X)" both give theorem-x.
        named = kind[0] + text.strip()[len(kind[1]):] if kind else text
        base = explicit_id or re.sub(r"[^a-z0-9\u3040-\u30ff\u4e00-\u9fff]+", "-", named.lower()).strip("-") or "section"
        slug, number = base, 2
        while slug in used:
            slug, number = f"{base}-{number}", number + 1
        used.add(slug)
        titles[slug] = title
        if source is not None:
            sources[slug] = int(source)
        attr = ''
        if level == "2":
            section_number += 1
            statement_number = 0
            title = f"{section_number}. {title}"
            text = f"{section_number}. {text}"
        elif level == "3" and fold is not None and not kind:
            attr = ' class="fold-title"'
        elif level == "3" and kind:
            attr = ' class="statement-title proof"' if kind[0] == "Proof" else ' class="statement-title"'
            if kind[0] != "Proof":
                statement_number += 1
                number = f"{section_number}.{statement_number}"
                block_refs[slug] = (kind[1], f"{kind[1]} {number}")
                title = title.replace(kind[1], f"{kind[1]} {number}", 1)
                text = text.replace(kind[1], f"{kind[1]} {number}", 1)
        if level == "2" or not kind:
            entries.append(f'<li class="level-{level}"><a href="#{slug}">{html.escape(text)}</a></li>')
        permalink = f'<a class="permalink" href="#{slug}" aria-label="Link to {html.escape(text)}">§</a>'
        return f'<h{level} id="{slug}"{attr}>{title}{permalink}</h{level}>'

    def statement(match):
        heading, slug, body = match.groups()
        kind = 'statement proof' if 'class="statement-title proof"' in heading else 'statement'
        form = ''
        claim = block_kind(plain(titles[slug]))
        k = sources[slug]
        digest = claim_digest(sections, k) if claim and claim[0] in CLAIM_KINDS else None
        if digest and claim[0] != 'Fact':
            # Approval covers the claim and its following proof, without depending on numbering.
            if claims is not None:
                claims[slug] = digest
            if name and SHOW_APPROVALS:
                checked = approved.get(slug) == digest
                star = '★' if checked else '☆'
                label = 'Approved by owner' if checked else 'Not approved by owner'
                if token:
                    form_id = f'approve-{slug}'
                    action = 'Revoke approval' if checked else 'Approve'
                    mark = (f'<button class="approval" type="submit" form="{form_id}" '
                            f'aria-pressed="{str(checked).lower()}" aria-label="{action}" title="{label}">{star}</button>')
                    form = (f'<form id="{form_id}" action="{html.escape(page_url(name, "approve"))}" method="post" hidden>'
                            f'<input type="hidden" name="token" value="{html.escape(token)}">'
                            f'<input type="hidden" name="anchor" value="{slug}">'
                            f'<input type="hidden" name="digest" value="{digest}"></form>')
                else:
                    mark = f'<span class="approval" title="{label}" aria-label="{label}">{star}</span>'
                heading = heading.replace('</h3>', mark + '</h3>')
        if claim and claim[0] in ("Definition", "Notation"):
            body = re.sub(r"<strong>(.*?)</strong>", r'<dfn class="defined-term">\1</dfn>', body, flags=re.S)
        return f'<section class="{kind}" aria-labelledby="{slug}">{heading}{form}{body}</section>'

    content = re.sub(r'<h([2-5])(?: id="([^"]+)")?(?: data-src="(\d+)")?( data-fold="")?>(.*?)</h\1>', anchor, content)
    content = re.sub(r'(<h3 id="([^"]+)" class="statement-title(?: proof)?">.*?</h3>)(.*?)(?=<h[23] id=|<!--block-end-->|\Z)',
                     statement, content, flags=re.S)
    content = re.sub(r'\n?<!--block-end-->', '', content)

    def number_ref(m):
        slug, label = m[1], m[2]
        if slug not in block_refs:
            return m[0]
        word, numbered = block_refs[slug]
        updated = re.sub(rf"^(?:{re.escape(word)}(?:\s+\d+\.\d+)?|(?:{'|'.join(BLOCK_NAMES_JA)})\s+\d+\.\d+)(?=$|[（(\s])",
                         numbered, label.strip())
        return f'<a href="#{slug}">{updated}</a>'

    content = re.sub(r'<a href="#([^"]+)">([^<]+)</a>', number_ref, content)
    # A subsection marked {.fold}, such as a chain of lemmas, is closed until the reader opens it.
    content = re.sub(r'(<h3 id="[^"]+" class="fold-title">.*?</h3>)(.*?)(?=<h3 id="[^"]+"(?: class="fold-title")?>|<h2 id=|\Z)',
                     r'<details class="fold"><summary>\1</summary>\2</details>', content, flags=re.S)
    parts = re.split(r'(?=<h2 id=")', content)
    content = parts[0] + "".join(
        re.sub(r'<h2 id="([^"]+)">', r'<section class="page-section" aria-labelledby="\1"><h2 id="\1">', part, count=1)
        + "</section>" for part in parts[1:])
    return ('<details class="contents" open><summary>Contents</summary><nav aria-label="Contents"><ol>'
            + "".join(entries) + "</ol></nav></details>\n" + content)


def section_links(md: str, heading: str) -> list[str]:
    """Wikilink targets in the "## heading" section of a page, in order, without repeats."""
    names, inside = [], False
    for line in md.splitlines():
        if line.startswith("## "):
            inside = HEADING_RE.match(line)[2].split(" {#")[0].strip().casefold() == heading.casefold()
        elif inside:
            for target, _ in WIKILINK_RE.findall(re.sub(r"`[^`]*`", "", line)):
                if target.strip() not in names:
                    names.append(target.strip())
    return names


def projects(store: Store) -> list[tuple[str, list[str]]]:
    """[(project, its pages)] in the order of the HomePage. Only existing pages count."""
    found = []
    for name in section_links(store.read_page(HOME) or "", PROJECT_LIST):
        stored = store.canonical(name.split("#")[0])
        if stored and stored not in (p for p, _ in found):
            members = [store.canonical(m.split("#")[0]) for m in section_links(store.read_page(stored), PROJECT_PAGES)]
            found.append((stored, list(dict.fromkeys(m for m in members if m and m != stored))))
    return found


def project_link(name: str) -> str:
    return f'<a class="project-link" href="{html.escape(page_url(name))}">{MOUNTAIN_ICON}{html.escape(name)}</a>'


def paper_url(slug: str, file: str = "") -> str:
    return f"{PAPERS_PATH}/{slug}" + (f"/{urllib.parse.quote(file)}" if file else "")


def paper_status(paper: dict) -> str:
    """The rank as a small label; a published rank links to the published version."""
    status = paper.get("status", "not-yet")
    label = html.escape(PAPER_STATUSES.get(status, status))
    if paper.get("url") and status != "not-yet":
        return f'<a class="paper-status paper-{status}" href="{html.escape(paper["url"])}">{label}</a>'
    return f'<span class="paper-status paper-{status}">{label}</span>'


def paper_byline(paper: dict) -> str:
    line = f'{html.escape(paper.get("author", ""))} · {html.escape(paper.get("date", ""))}'
    if draft := paper.get("draft"):
        line += f' · from a draft by {html.escape(draft["author"])} · {html.escape(draft["date"])}'
    return line


def paper_link(paper: dict, rank: bool = True) -> str:
    link = f'<a href="{html.escape(paper_url(paper["slug"]))}">{html.escape(paper["title"])}</a>'
    return link + (" " + paper_status(paper) if rank else "")


def paper_index(store: Store) -> dict[str, list[tuple[dict, list[dict]]]]:
    """Page or project name -> [(paper, its references to that page)], reading every paper once."""
    names: dict[str, str | None] = {}

    def canonical(name: str) -> str | None:
        if name not in names:
            names[name] = store.canonical(name)
        return names[name]

    index: dict[str, list[tuple[dict, list[dict]]]] = {}
    for paper in store.papers():
        about: dict[str, list[dict]] = {}
        for project in paper.get("projects", []):
            if target := canonical(project):
                about.setdefault(target, [])
        for ref in paper.get("refs", []):
            if target := canonical(ref["page"]):
                about.setdefault(target, []).append(ref)
        for target, refs in about.items():
            index.setdefault(target, []).append((paper, refs))
    return index


def papers_about(store: Store, name: str) -> list[tuple[dict, list[dict]]]:
    """[(paper, its references to the page)] for every paper about the page or project `name`."""
    return paper_index(store).get(name, [])


def add_page_papers(store: Store, name: str, content: str) -> str:
    """Papers about a page: a short list above the text, and a line under each question they address."""
    about = papers_about(store, name)
    if not about:
        return content
    for paper, refs in about:
        for ref in refs:
            if ref.get("anchor"):
                content = re.sub(
                    rf'(<section class="statement" aria-labelledby="{re.escape(ref["anchor"])}">.*?)(</section>)',
                    lambda m: m[1] + f'<p class="statement-papers">Paper: {paper_link(paper)}</p>' + m[2],
                    content, count=1, flags=re.S)
    items = "".join(f'<li>{paper_link(paper)}</li>' for paper, _ in about)
    return (f'<details class="page-papers"><summary>Papers ({len(about)})</summary>'
            f'<ul>{items}</ul></details>\n' + content)


# ---------------------------------------------------------------- html

class ConceptLinks(HTMLParser):
    """Read actual page links from rendered Markdown, excluding code and math."""

    def __init__(self):
        super().__init__()
        self.names: set[str] = set()

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        href = dict(attrs).get("href", "")
        try:
            url = urllib.parse.urlsplit(href)
        except ValueError:
            return
        if url.scheme or url.netloc or not url.path.startswith("/"):
            return
        path = url.path[1:]
        if "/" in path:
            return
        name = clean_name(urllib.parse.unquote_plus(path))
        if name and name.casefold() != HOME.casefold():
            self.names.add(name)


def concept_graph(store: Store) -> dict:
    pages = {p.stem.casefold(): p.stem for p in store.pages.glob("*.md")
             if p.stem.casefold() != HOME.casefold() and clean_name(p.stem)}
    names = dict(pages)
    edges: set[tuple[str, str]] = set()

    def links(body):
        parser = ConceptLinks()
        parser.feed(render_markdown(body, store))
        return sorted(parser.names, key=str.casefold)

    for name in pages.values():
        for target in links(store.read_page(name) or ""):
            target = names.setdefault(target.casefold(), target)
            if name != target:
                edges.add(tuple(sorted((name, target), key=str.casefold)))

    # The last linked proposal list is the one displayed in the HomePage forum.
    # These names have no edges unless a page actually links to them.
    proposals = set()
    for post in reversed(store.posts(HOME)):
        if targets := links(post["body"]):
            for target in targets:
                target = names.setdefault(target.casefold(), target)
                if target.casefold() not in pages:
                    proposals.add(target)
            break

    home_links = links(store.read_page(HOME) or "")
    first = next((pages[n.casefold()] for n in home_links if n.casefold() in pages), None)
    if not first and pages:
        degree = {name: sum(name in edge for edge in edges) for name in pages.values()}
        first = min(pages.values(), key=lambda name: (-degree[name], name.casefold()))
    project_list = projects(store)
    project_names = {name for name, _ in project_list}
    return {
        "nodes": [{"id": name, "label": (name), "page": key in pages, "proposal": name in proposals, "project": name in project_names,
                   "url": page_url(name), "forum": page_url(name, "forum")}
                  for key, name in sorted(names.items())],
        "edges": [list(edge) for edge in sorted(edges)],
        "projects": [{"id": name, "label": (name), "pages": members} for name, members in project_list],
        "initial": first,
    }


def page_list(store: Store, names: list[str]) -> str:
    """Every page with its last edit, the newest edit first."""
    rows = [(name, store.last_edited(name) or "") for name in names]
    rows.sort(key=lambda row: row[0].casefold())
    rows.sort(key=lambda row: row[1], reverse=True)
    body = "".join(
        f'<tr><td><a href="{html.escape(page_url(name))}">{html.escape(name)}</a></td>'
        + (f'<td><time datetime="{time}">{edited_label(time)}</time></td>' if time else '<td class="empty">—</td>')
        + '</tr>' for name, time in rows)
    return (f'<section class="page-list" id="all-pages" aria-label="All pages"><div class="page-list-head">'
            f'<h2>All pages</h2></div>'
            f'<table><thead><tr><th scope="col">Page</th><th scope="col">Last edited</th></tr></thead>'
            f'<tbody>{body}</tbody></table></section>')


def home_content(store: Store, body: str, owner: bool = False) -> str:
    graph = concept_graph(store)
    # JSON data is inert and cannot close its script element through page text.
    data = json.dumps(graph, ensure_ascii=True).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    page_links = "".join(f'<li><a href="{html.escape(node["url"])}">{html.escape(node["id"])}</a></li>'
                         for node in graph["nodes"] if node["page"])
    # The atlas is the site's front page, so its own views stay with its text instead of above the map.
    views = [("Forum", "forum")] + ([("Edit", "edit")] if owner or github_repo()[0] else [])
    home_views = '<p class="home-views">' + " · ".join(
        f'<a href="{html.escape(page_url(HOME, suffix))}">{label}</a>' for label, suffix in views) + '</p>'
    template = (Path(__file__).resolve().parent / "assets/home.html").read_text(encoding="utf-8")
    # Keep the owner's home text accessible without imposing article sections on the atlas.
    # What comes before the first heading introduces the site, so it sits above the map.
    lead, rest = re.match(r"(.*?)(?=^#{1,5}\s|\Z)(.*)", body, re.S | re.M).groups()
    lead = f'<div class="home-lead">{render_markdown(lead, store)}</div>' if lead.strip() else ""
    home_text = render_markdown(rest, store) if body.strip() else '<p class="empty">This page has not been written yet.</p>'
    pages = [node["id"] for node in graph["nodes"] if node["page"]]
    return lead + template.replace("{{GRAPH_DATA}}", data).replace("{{PAGE_LINKS}}", page_links).replace(
        "{{PAGE_LIST}}", page_list(store, pages)).replace("{{HOME_TEXT}}", home_text).replace(
        "{{HOME_VIEWS}}", home_views)

STYLE = """
*{box-sizing:border-box}
body{--ink:#292333;--muted:#685f73;--accent:#65418d;--line:#dcd3e6;--surface:#ffffffed;
 margin:0;color:var(--ink);background:#f6f2fa;
 font:18px/1.5 Charter,"Iowan Old Style",Georgia,"Hiragino Mincho ProN","Yu Mincho","Noto Serif JP","Noto Serif CJK JP",serif}
header{position:sticky;top:0;z-index:10;background:#fff;color:#292333;border-bottom:1px solid #dcd3e6}
.topbar{max-width:62rem;margin:auto;padding:0 24px;display:flex;align-items:center;justify-content:space-between;gap:20px}
.brand{color:#65418d;font:23px/1.65 Charter,"Iowan Old Style",Georgia,serif;text-decoration:none;white-space:nowrap}
.brand{display:inline-flex;align-items:center;gap:4px}.brand img{width:1.42em;height:1.42em;object-fit:contain;flex:none}
.site-tabs{display:flex;gap:6px;margin-right:auto;font:14px/1.4 system-ui,sans-serif}
.site-tabs a{display:block;padding:18px 14px;color:#685f73;text-decoration:none;border-bottom:3px solid transparent;white-space:nowrap}
.site-tabs a[aria-current]{color:#65418d;border-color:#65418d;font-weight:700}
.site-tabs a:hover{background:#8060a010}
.page-tabs{display:flex;gap:4px;margin:-12px 0 24px;border-bottom:1px solid var(--line);font:14px/1.4 system-ui,"Hiragino Sans","Yu Gothic","Noto Sans JP","Noto Sans CJK JP",sans-serif}
.page-tabs a{display:block;padding:8px 14px;margin-bottom:-1px;color:var(--muted);text-decoration:none;border-bottom:3px solid transparent}
.page-tabs a[aria-current="page"]{color:var(--accent);border-color:var(--accent);font-weight:700}
.page-tabs a:hover{background:#8060a010}
.header-search{flex:0 1 180px;min-width:0;margin:0}
.header-search input{width:100%;min-width:0;padding:6px 9px;border:1px solid #dcd3e6;border-radius:0;background:#fff;color:#292333;font:14px/1.4 system-ui,sans-serif}
main{max-width:56rem;min-height:60vh;margin:16px auto 48px;padding:24px 44px 40px;background:var(--surface)}
a{color:var(--accent);text-underline-offset:3px} a.new{color:#a32c38}
a.external{color:#235eac}
.forum-link{display:inline-block;margin-left:.25em;color:var(--accent);text-decoration:none;vertical-align:-.15em}
.forum-link svg{display:block;width:1.05em;height:1.05em;fill:none;stroke:currentColor;stroke-width:1.5;stroke-linecap:round}
.forum-link:hover{color:#8d6700}
a:focus-visible,button:focus-visible,textarea:focus-visible,summary:focus-visible{outline:2px solid var(--accent);outline-offset:4px}
.project-icon{display:inline-block;width:1em;height:1em;margin-right:.3em;vertical-align:-.12em;fill:#65418d}.project-icon .snow{fill:#fff}h1 .project-icon{width:.95em;height:.95em}.page-projects{color:var(--muted);font:13px/1.5 system-ui,sans-serif;margin:0 0 14px}.page-projects .project-link{white-space:nowrap}.project-item{margin:0 0 28px}.project-item h2{margin:0 0 6px}.project-item h2 .project-link{text-decoration:none}.project-pages{columns:2 16rem;margin:8px 0 0;padding-left:1.2em}.project-rest h2{color:var(--muted);font-size:1.1em}
.view-label{color:var(--accent);font:600 12px/1.4 system-ui,sans-serif;letter-spacing:.12em;text-transform:uppercase;margin:0 0 10px}
h1{color:var(--accent);font-weight:normal;font-size:40px;line-height:1.15;margin:0 0 24px;text-wrap:balance;overflow-wrap:break-word}
h2{font-weight:normal;font-size:28px;line-height:1.25;margin:1.2em 0 .5em}
h2,h3,h4,h5{position:relative;scroll-margin-top:85px}
p{margin:.7em 0}
.contents{font-size:18px;line-height:1.5;padding:0;margin:0 0 30px}
.contents summary{font-size:24px;font-weight:normal;cursor:pointer}
.contents ol{padding:0;margin:10px 0 0 1.8em;list-style:none}
.contents .level-3{padding-left:1.5em}.contents .level-4,.contents .level-5{padding-left:3em}
.page-section{margin:36px 0;padding-top:1px}.page-section>h2{margin-top:0}
.statement{margin:1.2em 0 1em 1.4em;padding:0}.statement-title{display:inline;font-size:1em;line-height:1.5;font-weight:700;margin:0 .5em 0 -1.4em}
.statement>.statement-title~p:first-of-type{display:inline}
.statement.proof{margin:-.35em 0 1.5em 2.8em}
.statement-title.proof{font-style:italic;font-weight:400}
.defined-term{font-style:normal;font-weight:700;color:#35175c;background:#efe6fb;border-bottom:2px solid #7b4fb6;padding:.05em .34em;border-radius:3px;box-decoration-break:clone;-webkit-box-decoration-break:clone}
body[data-view="forum"] .defined-term{color:#ecdff9;background:#3a2852;border-bottom-color:#b48ce2}
details.fold{margin:1em 0}details.fold>summary{cursor:pointer;list-style:none}details.fold>summary::-webkit-details-marker{display:none}
details.fold>summary>h3{display:inline}details.fold>summary::before{content:"▸";display:inline-block;width:1.2em;color:var(--muted);transition:transform .15s}
details.fold[open]>summary::before{transform:rotate(90deg)}
.peek{position:absolute;z-index:20;max-width:min(40em,92vw);padding:.6em 1em;background:#fff;border:1px solid var(--line);box-shadow:0 4px 18px #29233326;font-size:.92em}
.peek .statement{margin:0 0 0 1.4em}.peek .approval{display:none}
.permalink{position:absolute;left:-1.2em;top:.15em;font:.78em system-ui,sans-serif;text-decoration:none;opacity:0}
h2:hover>.permalink,h3:hover>.permalink,h4:hover>.permalink,h5:hover>.permalink,.permalink:focus-visible{opacity:1}
.approval,button.approval{display:inline;border:0;padding:0;margin:0 0 0 8px;background:none;color:#82718f;font:1.05em/1 Georgia,serif;vertical-align:baseline}
.approval[aria-pressed="true"],.approval[aria-label="Approved by owner"]{color:#8d6700}
button.approval:hover{color:#8d6700}
.search{display:flex;gap:8px;margin:0 0 28px}
.search input{flex:1;min-width:0;padding:9px 12px;border:1px solid var(--line);border-radius:0;background:white;color:var(--ink);font:16px/1.4 system-ui,sans-serif}
.search button{margin:0}.search-results{padding-left:20px}.search-results li{margin:12px 0}
pre{overflow-x:auto;background:#8060a010;padding:12px}
main :not(pre)>code{overflow-wrap:anywhere}
.math,.katex-display{overflow-x:auto;overflow-y:hidden}
.katex{font-size:1.05em;white-space:nowrap}
.katex-display{margin:.85em 0}
.math{margin:.8em 0}.math .katex-display{margin:0}
.diagram{margin:.85em 0;text-align:center;overflow-x:auto;overflow-y:hidden}
.diagram img{width:var(--w,auto);max-width:none;vertical-align:middle}
main li{margin:.25em 0}main li>ul,main li>ol{margin:.25em 0}
.empty,.meta{color:var(--muted)}
.meta{font:13px/1.6 ui-monospace,Menlo,monospace;margin:0}
.last-edited{margin-top:40px;padding-top:12px;border-top:1px solid var(--line)}
.post{overflow-wrap:anywhere;border-top:1px solid var(--line);padding:20px 0}
.page-tabs+.post{overflow-wrap:anywhere;border-top:0}
.thread{border-top:1px solid var(--line)}.thread>summary{cursor:pointer;padding:14px 0;font-weight:600}
.thread>summary .meta{display:inline;font-weight:400;margin-left:.4em}.thread.trash>summary{font-weight:400;color:var(--muted)}
.post>p:last-child{margin-bottom:.3em}
form{margin-top:24px}
textarea{display:block;width:100%;min-height:18em;padding:12px;resize:vertical;border:1px solid var(--line);
 border-radius:0;background:var(--surface);color:var(--ink);font:15px/1.6 ui-monospace,Menlo,"Hiragino Sans","Yu Gothic","Noto Sans JP","Noto Sans CJK JP",monospace}
button{margin-top:12px;padding:8px 18px;border:1px solid var(--accent);border-radius:0;background:var(--accent);color:#fff;font:14px/1.4 system-ui,sans-serif;cursor:pointer}
body[data-view="forum"]{--ink:#e0e0e0;--muted:#aaa;--accent:#c9afe6;--line:#3b3b3b;--surface:#171717;
 background:#171717;font:15px/1.75 ui-monospace,Menlo,"Hiragino Sans","Yu Gothic","Noto Sans JP","Noto Sans CJK JP",monospace}
body[data-view="forum"] h1{color:var(--ink);font-size:1.75em;font-weight:600}
body[data-view="forum"] a.new{color:#e1a3a3}
body[data-view="forum"] a.external{color:#94c4f3}
body[data-view="forum"] button{background:#ddd;color:#171717;border-color:#ddd}
.page-papers{font:14px/1.5 system-ui,sans-serif;color:var(--muted);margin:-6px 0 18px}
.page-papers summary{cursor:pointer;color:var(--accent)}.page-papers ul{margin:6px 0 0;padding-left:1.2em}
.paper-status{display:inline-block;padding:0 .45em;border:1px solid currentColor;border-radius:3px;font:600 .72em/1.6 system-ui,sans-serif;
 letter-spacing:.02em;vertical-align:.12em;white-space:nowrap;text-decoration:none;color:#82718f}
.paper-status.paper-arxiv{color:#a32c38}.paper-status.paper-hexagon{color:#235eac}
.statement-papers{font:14px/1.5 system-ui,sans-serif;color:var(--muted);margin:.3em 0 0}
.papers-intro{color:var(--muted)}.paper-count{color:var(--muted);font-size:.6em}
.paper-group h3{font-size:1em;margin:1.2em 0 .3em}.paper-group h3 .project-link{text-decoration:none}
.paper-list{list-style:none;padding:0;margin:0}.paper-list li{margin:0 0 .75em}.paper-list .meta{margin:0}
.paper-head{margin:-8px 0 6px}.paper-files{font:15px/1.6 system-ui,sans-serif}
.paper-note{border-left:3px solid #8d6700;padding:.2em .8em;color:var(--ink)}
@media screen and (min-width:601px){
 body[data-view="page"]:not(.home) main,body[data-view="forum"] main,
 body[data-view="page"]:not(.home) .topbar,body[data-view="forum"] .topbar{width:92%;max-width:150rem}
 :is(body[data-view="page"]:not(.home),body[data-view="forum"]){
  --reading-size:clamp(18px,1.5vw,40px);
  & .contents{font-size:var(--reading-size)} & .contents summary{font-size:1.333em}
  & :is(.site-tabs,.page-tabs,.header-search input,.search button,.contribute){font-size:calc(var(--reading-size) * 14 / 18)}
  & .brand{font-size:calc(var(--reading-size) * 23 / 18)}
  & .header-search{flex-basis:calc(var(--reading-size) * 10)}
  & .search input{font-size:calc(var(--reading-size) * 16 / 18)}
  & :is(.page-projects,.meta){font-size:calc(var(--reading-size) * 13 / 18)}
  & :is(.page-papers,.statement-papers,.paper-files){font-size:calc(var(--reading-size) * 15 / 18)}
 }
 body[data-view="page"]:not(.home) main,body[data-view="forum"] main{font-size:var(--reading-size);padding-inline:clamp(24px,3vw,80px)}
 main h1{font-size:max(40px,2em)}main h2{font-size:max(28px,1.5em)}
}
@media (min-width:721px) and (max-width:900px){
 .topbar{gap:8px;padding-inline:12px}.site-tabs a{padding-inline:8px}
}
@media(max-width:720px){
 .topbar{display:grid;grid-template-columns:auto minmax(0,1fr) auto;padding:10px 16px 0;gap:0 10px}.brand{font-size:20px}
 .header-search{grid-column:2;grid-row:1;justify-self:end;width:min(100%,180px)}.header-search input{font-size:16px}
 .site-tabs{grid-column:1/-1;grid-row:2;gap:0;margin:0}.site-tabs a{padding:10px clamp(6px, 3vw, 12px)}
 .contribute{grid-column:3;grid-row:1}
 h2,h3,h4,h5{scroll-margin-top:110px}
}
@media(max-width:420px){.site-tabs a{padding-inline:clamp(2px, .9vw, 5px)}.site-tabs{overflow-x:auto;scrollbar-width:none}.site-tabs::-webkit-scrollbar{display:none}}
@media(max-width:360px){.site-tabs a{padding-inline:3px}}
@media(max-width:600px){
 main{margin:12px 10px 32px;padding:20px 18px 28px}h1{font-size:28px}h2{font-size:24px}
 .statement{margin-left:1em}.statement-title{margin-left:-1em}.statement.proof{margin-left:2em}
 .contents{font-size:17px}.contents summary{font-size:21px}
 /* A wide drawing shrinks to the column, but not below 70%; past that it scrolls. */
 /* Long inline formulas may break after a relation or an operator, as KaTeX does by default. */
 :not(.katex-display)>.katex{white-space:normal}
 .diagram img{width:min(var(--w,100%),max(100%,var(--w,100%) * .7))}
 body[data-view="forum"]{background:#171717}
}
@media print{header{position:static}body{background:white!important;color:#111!important}main{margin:0;padding:0;max-width:none}form,.site-tabs,.page-tabs{display:none}}
"""

ASSETS = {
    "/assets/icon-32.png": "image/png",
    "/assets/icon-180.png": "image/png",
    "/assets/icon-512.png": "image/png",
    "/assets/logo.png": "image/png",
    "/assets/home.css": "text/css; charset=utf-8",
    "/assets/home.js": "text/javascript; charset=utf-8",
}
# Lets a phone keep the site on its home screen, like an app.
MANIFEST = json.dumps({
    "name": SITE_NAME, "short_name": SITE_NAME, "start_url": "/", "display": "standalone",
    "background_color": "#65418d", "theme_color": "#65418d",
    "icons": [{"src": f"/assets/icon-{n}.png", "sizes": f"{n}x{n}", "type": "image/png"} for n in (180, 512)],
})
ICON_LINKS = f"""<link rel="icon" type="image/png" href="/assets/icon-32.png">
<link rel="apple-touch-icon" href="/assets/icon-180.png">
<link rel="manifest" href="/manifest.webmanifest">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="{html.escape(SITE_NAME)}">
<meta name="theme-color" content="#65418d">"""

# Opens a folded subsection when a link points into it, and shows the statement a link points to
# in a small window, so a proof and the lemmas it cites can be read together.
PEEK_JS = """<script>
(() => {
  const main = document.querySelector('main');
  const reveal = el => { for (let d = el && el.closest('details.fold'); d; d = d.parentElement.closest('details.fold')) d.open = true; };
  const target = href => { try { const u = new URL(href, location.href);
    return u.pathname === location.pathname && u.hash ? document.getElementById(decodeURIComponent(u.hash.slice(1))) : null; } catch { return null; } };
  const show = () => { const el = location.hash && document.getElementById(decodeURIComponent(location.hash.slice(1)));
    if (el) { reveal(el); el.scrollIntoView(); } };
  if (location.hash) addEventListener('load', show);
  let peek = null, owner = null, timer = 0;
  const close = () => { clearTimeout(timer); if (peek) peek.remove(); peek = owner = null; };
  const open = link => {
    const el = target(link.href), box = el && el.closest('section.statement');
    if (!box || box.contains(link)) return false;
    close(); owner = link; peek = document.createElement('div'); peek.className = 'peek';
    const copy = box.cloneNode(true);
    copy.querySelectorAll('[id]').forEach(n => n.removeAttribute('id')); copy.removeAttribute('aria-labelledby');
    copy.querySelectorAll('form').forEach(n => n.remove());
    peek.append(copy); document.body.append(peek);
    const r = link.getBoundingClientRect(), w = peek.offsetWidth;
    peek.style.left = Math.max(8, Math.min(r.left + scrollX, scrollX + document.documentElement.clientWidth - w - 8)) + 'px';
    peek.style.top = (r.bottom + scrollY + 6) + 'px';
    peek.addEventListener('pointerenter', () => clearTimeout(timer));
    peek.addEventListener('pointerleave', () => { timer = setTimeout(close, 250); });
    return true;
  };
  addEventListener('hashchange', () => { close(); show(); });
  const touch = matchMedia('(hover: none)').matches;
  main.addEventListener('click', e => {
    const a = e.target.closest('a[href]'); if (!a || a.closest('.contents')) return;
    if (touch && !a.classList.contains('permalink') && a !== owner && open(a)) { e.preventDefault(); return; }
    close(); const el = target(a.href); if (el) reveal(el);
  });
  if (!touch) {
    main.addEventListener('pointerover', e => { const a = e.target.closest('a[href]');
      if (!a || a.closest('.contents,.peek') || a.classList.contains('permalink')) return;
      clearTimeout(timer); if (a === owner) return;
      clearTimeout(timer); timer = setTimeout(() => open(a), 250); });
    main.addEventListener('pointerout', e => { const a = e.target.closest('a[href]');
      if (a && !a.contains(e.relatedTarget)) { clearTimeout(timer); if (a === owner) timer = setTimeout(close, 250); } });
  }
  document.addEventListener('click', e => { if (peek && !peek.contains(e.target) && e.target.closest('a[href]') !== owner) close(); });
  addEventListener('keydown', e => { if (e.key === 'Escape') close(); });
})();
</script>"""

KATEX = """<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.css">
<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.js"></script>
<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/contrib/auto-render.min.js"
 onload="renderMathInElement(document.querySelector('main'),{delimiters:[{left:'$$',right:'$$',display:true},{left:'$',right:'$',display:false}],throwOnError:false});fitMath()"></script>
<script>
// On a phone, a display formula wider than the column shrinks to fit, but not below 75%; past that it scrolls.
function fitMath() {
  // Undo earlier shrinking first: the window may have become wide, as when a phone is turned.
  document.querySelectorAll('main .katex-display, main .katex').forEach(el => { el.style.fontSize = ''; });
  if (!matchMedia('(max-width:600px)').matches) return;
  document.querySelectorAll('main .katex-display').forEach(el => {
    if (el.clientWidth && el.scrollWidth > el.clientWidth)
      el.style.fontSize = Math.max(75, Math.floor(100 * el.clientWidth / el.scrollWidth)) + '%';
  });
  // The same for an inline formula whose longest unbreakable piece is wider than its paragraph.
  document.querySelectorAll('main p .katex, main li .katex').forEach(el => {
    if (el.closest('.katex-display')) return;
    let box = el.parentElement;
    while (box && !box.clientWidth) box = box.parentElement;  // an inline <p> has no width of its own
    const room = box ? box.clientWidth : 0;
    const width = Math.max(0, ...[...el.querySelectorAll('.base')].map(b => b.offsetWidth));
    if (room && width > room) el.style.fontSize = Math.max(.79, 1.05 * room / width) + 'em';
  });
}
addEventListener('load', () => document.fonts.ready.then(fitMath));
addEventListener('resize', fitMath);
document.addEventListener('toggle', fitMath, true);
</script>"""


def layout(title: str, heading: str, main: str, noindex: bool = False,
           *, name: str | None = None, view: str = "page", owner: bool = False,
           home: bool = False, section: str | None = None, lang: str = "en", style: str = "",
           languages: dict[str, str] | None = None) -> str:
    """`languages` maps "ja" and "en" to the URLs of a page that exists in both languages."""
    robots = '<meta name="robots" content="noindex">\n' if noindex else ""
    alternates = "".join(f'<link rel="alternate" hreflang="{code}" href="{html.escape(url)}">\n'
                         for code, url in (languages or {}).items())
    navigation = ""
    if name and not home:
        tabs = [("page", "Page", page_url(name)), ("forum", "Forum", page_url(name, "forum"))]
        if owner or github_repo()[0]:
            tabs.append(("edit", "Edit", page_url(name, "edit")))
        if languages:
            # The other language of the same page; the canonical Japanese page is the "Page" tab.
            tabs.append(("en", "English", languages["en"]) if view != "en" else ("ja", "日本語", languages["ja"]))
        navigation = '<nav class="page-tabs" aria-label="Page views">' + "".join(
            f'<a href="{html.escape(url)}"'
            + (f' lang="{key}" hreflang="{key}"' if key in ("ja", "en") else '')
            + (' aria-current="page"' if key == view else '') + f'>{label}</a>'
            for key, label, url in tabs) + '</nav>\n'
    # The top bar switches between the site's collections; a page's own views sit under its title.
    section = section or (view if view in ("open", "theorems", "projects", "papers") else "pages")
    site_tabs = '<nav class="site-tabs" aria-label="Site sections">' + "".join(
        f'<a href="{href}"' + (' aria-current="true"' if key == section else '') + f'>{label}</a>'
        for key, label, href in (("pages", "Pages", "/"), ("projects", "Projects", PROJECTS_PATH),
                                 ("papers", "Papers", PAPERS_PATH), ("theorems", "Theorems", THEOREMS_PATH),
                                 ("open", "Open problems", OPEN_PATH))
        if key == "pages" or key in SETTINGS["tabs"]) + '</nav>'
    label = "Editing page" if name and view == "edit" else ""
    collapse_contents = """<script>if(matchMedia('(max-width:600px)').matches) document.querySelectorAll('.contents').forEach(el => el.open = false);</script>"""
    if view in ("page", "en") and not home:
        collapse_contents += PEEK_JS
    return f"""<!doctype html>
<html lang="{lang}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape((title))} – {SITE_NAME}</title>
{ICON_LINKS}
{robots}{alternates}<style>{STYLE}{style}</style>
{'<link rel="stylesheet" href="/assets/home.css"><script src="/assets/home.js" defer></script>' if home else ''}
{KATEX if view != "auto" else ""}
</head>
<body data-view="{view}"{' class="home"' if home else ''}>
<header><div class="topbar"><a class="brand" href="/"><img src="/assets/logo.png" alt="" width="32" height="32">{SITE_NAME}</a>
{site_tabs}
{'' if home else '''<form class="header-search" role="search" aria-label="Site search" method="get" action="/">
<input type="search" name="q" aria-label="Search all pages" placeholder="Search" maxlength="200">
</form>'''}</div></header>
<main>
{f'<p class="view-label">{label}</p>' if label else ''}
<h1>{heading}</h1>
{navigation}{main}
</main>
{collapse_contents if view != "auto" else ""}
</body>
</html>
"""


def post_label(post: dict) -> str:
    who = f"AI ({post['author']})" if post["kind"] == "ai" else post["author"]
    return f"{html.escape(who)} · {post['time'][:10]}"


def page_view(store: Store, name: str, owner: bool, query: str = "", token: str | None = None) -> tuple[int, str]:
    body = store.read_page(name)
    main = render_page(body, store, name=name, token=token if owner else None) if body else '<p class="empty">This page has not been written yet.</p>'
    if body and name != HOME:
        stored_name = store.canonical(name) or name
        main = add_page_papers(store, stored_name, main)
    if body and (edited := store.last_edited(name)):
        main += f'\n<p class="meta last-edited">Last edited <time datetime="{edited}">{edited_label(edited)}</time></p>'
    heading = SITE_NAME if name == HOME else html.escape(name)
    section = None
    if body and name != HOME:
        project_list = projects(store)
        if any(project == name for project, _ in project_list):
            heading = MOUNTAIN_ICON + heading
            main = f'<p class="page-projects"><a href="{PROJECTS_PATH}">Project</a></p>\n' + main
            section = "projects"
        elif within := [project for project, members in project_list if name in members]:
            main = ('<p class="page-projects">' + ("Projects: " if len(within) > 1 else "Project: ")
                    + " · ".join(project_link(project) for project in within) + '</p>\n' + main)
    is_home = name == HOME and not query.strip()
    if name == HOME:
        query = query.strip()[:200]
        if query:
            matches = store.search(query)
            main = ('<ul class="search-results">' + "".join(
                f'<li><a href="{html.escape(page_url(result))}">{html.escape(result)}</a></li>'
                for result in matches) + '</ul>') if matches else '<p class="empty">No pages found.</p>'
            heading = "Search results"
        else:
            main = home_content(store, body or "", owner)
        main = (f'<form class="search" method="get" action="/"><input type="search" name="q" '
                f'aria-label="Search pages" placeholder="Search pages" maxlength="200" value="{html.escape(query)}">'
                '<button>Search</button></form>') + main
    languages = None
    if body and name != HOME and store.translation(name):
        stored = store.canonical(name) or name
        languages = {"ja": page_url(stored), "en": translation_url(stored)}
    return (200 if body else 404), layout(name, heading, main, noindex=not body, name=name, owner=owner, home=is_home,
                                          section=section, lang=page_lang(body or ""), languages=languages)


def translation_url(name: str) -> str:
    return EN_PREFIX + page_url(name)


def translation_view(store: Store, name: str) -> tuple[int, str]:
    """The English translation of a Japanese page. Without one, there is nothing to show here."""
    stored = store.canonical(name) or name
    found = store.translation(stored)
    if not found:
        return 404, layout(name, html.escape(name), '<p class="empty">This page has no English translation.</p>',
                           noindex=True, name=stored, view="en")
    md, current = found
    main = render_page(md, store)

    def to_english(m: re.Match) -> str:
        # Links between pages stay in English where the target is translated too.
        target = clean_name(urllib.parse.unquote_plus(m[1][1:]))
        return f'href="{html.escape(translation_url(store.canonical(target)))}' if target and store.translation(target) \
            else m[0]
    main = re.sub(r'href="(/[^/"#?]+)(?=["#])', to_english, main)
    note = (f'<p class="meta translation-note">Translated from the <a href="{html.escape(page_url(stored))}" '
            f'lang="ja" hreflang="ja">Japanese page</a>'
            + ("." if current else ", which has changed since.") + '</p>\n')
    return 200, layout(stored, html.escape(stored), note + main, name=stored, view="en", lang="en",
                       languages={"ja": page_url(stored), "en": translation_url(stored)})


def open_items(store: Store) -> dict[str, list[tuple[str, str, str, str]]]:
    """Every Problem and Question block on every page: kind -> [(page, anchor, title, body html)]."""
    found: dict[str, list[tuple[str, str, str, str]]] = {kind: [] for kind in OPEN_KINDS}
    for path in sorted(store.pages.glob("*.md"), key=lambda p: p.stem.casefold()) if store.pages.is_dir() else []:
        content = render_page(path.read_text(encoding="utf-8"), store)
        for slug, title, body in re.findall(
                r'<section class="statement" aria-labelledby="([^"]+)"><h3 id="[^"]+" class="statement-title">'
                r'(.*?)<a class="permalink".*?</h3>(.*?)</section>', content, flags=re.S):
            kind = block_kind(plain_text(title))
            if kind and kind[0] in OPEN_KINDS:
                # Links within the page must still lead to the page when shown elsewhere.
                body = body.replace('href="#', f'href="{html.escape(page_url(path.stem))}#')
                found[kind[0]].append((path.stem, slug, title, body))
    return found


def open_problems_view(store: Store) -> str:
    found, parts = open_items(store), []
    answered: dict[tuple[str, str], list[dict]] = {}
    for page, about in paper_index(store).items():
        for paper, refs in about:
            for ref in refs:
                if ref.get("anchor"):
                    answered.setdefault((page, ref["anchor"]), []).append(paper)
    for kind in OPEN_KINDS:
        items = "".join(
            f'<section class="statement open-item"><h3 class="statement-title">'
            f'<a href="{html.escape(page_url(page))}">{html.escape(page)}</a>, '
            f'<a href="{html.escape(page_url(page))}#{slug}">{title}</a></h3>{body}'
            + "".join(f'<p class="statement-papers">Paper: {paper_link(paper)}</p>'
                      for paper in answered.get((page, slug), []))
            + '</section>'
            for page, slug, title, body in found[kind])
        parts.append(f'<section class="page-section"><h2>Open {kind.lower()}s</h2>'
                     + (items or '<p class="empty">—</p>') + '</section>')
    return layout("Open problems", "Open problems and questions", "\n".join(parts), view="open")


def theorems_view(store: Store) -> str:
    items = []
    paths = sorted(store.pages.glob("*.md"), key=lambda p: p.stem.casefold()) if store.pages.is_dir() else []
    for path in paths:
        content = render_page(path.read_text(encoding="utf-8"), store, name=path.stem)
        for slug, title, approval, body in re.findall(
                r'<section class="statement" aria-labelledby="([^"]+)"><h3 id="[^"]+" class="statement-title">'
                r'(.*?)<a class="permalink".*?</a>(.*?)</h3>(.*?)</section>', content, flags=re.S):
            if (block_kind(plain_text(title)) or ("",))[0] != "Theorem":
                continue
            url = html.escape(page_url(path.stem))
            body = body.replace('href="#', f'href="{url}#')
            items.append(f'<section class="statement theorem-item"><h2 class="statement-title">'
                         f'<a href="{url}">{html.escape(path.stem)}</a>, '
                         f'<a href="{url}#{slug}">{title}</a>{approval}</h2>{body}</section>')
    return layout("Theorems", "Theorems", "\n".join(items) or '<p class="empty">No theorems yet.</p>',
                  view="theorems")


def projects_view(store: Store) -> str:
    project_list, parts = projects(store), []
    for name, members in project_list:
        raw = (store.read_page(name) or "").strip()
        if raw.startswith("#"):
            m = re.search(r"(?m)^##[ \t]+[^\n]+\n+\s*([^\n#-][^\n]*)", raw)
            lead = m[1].strip() if m else ""
        else:
            lead = re.split(r"\n\s*\n|\n#", raw, maxsplit=1)[0]
        lead = render_markdown(lead, store) if lead and not lead.startswith("#") else ""
        pages = "".join(f'<li><a href="{html.escape(page_url(m))}">{html.escape(m)}</a></li>' for m in members)
        on_map = f'<a class="project-map" href="/#{html.escape(urllib.parse.quote(name))}">Show on the map</a>'
        parts.append(f'<section class="project-item"><h2>{project_link(name)}</h2>{lead}<p class="meta">{on_map}</p>'
                     + (f'<ul class="project-pages">{pages}</ul>' if pages else '<p class="empty">No pages yet.</p>')
                     + '</section>')
    grouped = {name for name, _ in project_list} | {m for _, members in project_list for m in members}
    rest = sorted((p.stem for p in store.pages.glob("*.md")
                   if p.stem not in grouped and p.stem.casefold() != HOME.casefold() and clean_name(p.stem)),
                  key=str.casefold) if store.pages.is_dir() else []
    if rest:
        parts.append('<section class="project-item project-rest"><h2>Pages in no project</h2><ul class="project-pages">'
                     + "".join(f'<li><a href="{html.escape(page_url(m))}">{html.escape(m)}</a></li>' for m in rest)
                     + '</ul></section>')
    return layout("Projects", "Projects", "\n".join(parts) or '<p class="empty">No projects yet.</p>', view="projects")


def papers_view(store: Store) -> str:
    """Every paper, grouped by rank and then by project."""
    papers, parts = store.papers(), []
    order = [name for name, _ in projects(store)]
    for status, label in PAPER_STATUSES.items():
        ranked = [p for p in papers if p.get("status", "not-yet") == status]
        if not ranked:
            continue
        groups: dict[str, list[dict]] = {}
        for paper in ranked:
            groups.setdefault((paper.get("projects") or ["Other"])[0], []).append(paper)
        keys = sorted(groups, key=lambda k: (order.index(k) if k in order else len(order), k.casefold()))
        body = "".join(
            f'<section class="paper-group"><h3>{project_link(k) if store.canonical(k) else html.escape(k)}</h3><ul class="paper-list">'
            + "".join(f'<li>{paper_link(p, rank=p.get("status") != "not-yet")}<p class="meta">{paper_byline(p)}</p></li>' for p in groups[k])
            + '</ul></section>' for k in keys)
        parts.append(f'<section class="page-section"><h2>{html.escape(label)} <span class="paper-count">'
                     f'{len(ranked)}</span></h2>{body}</section>')
    intro = ('<p class="papers-intro">Each paper names who wrote it. A paper written by AI has not been refereed '
             'by a human unless it says so.</p>')
    return layout("Papers", "Papers", intro + ("\n".join(parts) or '<p class="empty">No papers yet.</p>'),
                  noindex=True, view="papers")


def paper_view(store: Store, slug: str) -> tuple[int, str]:
    paper = store.paper(slug)
    if not paper:
        return 404, layout("Not found", "Not found", "", noindex=True, view="papers")
    folder = store.papers_dir / slug
    files = [(f["label"], f["path"]) for f in paper.get("files", [])]
    verify = sorted(p.relative_to(folder).as_posix() for p in (folder / "verify").rglob("*")
                    if p.is_file() and p.suffix in PAPER_FILE_TYPES) if (folder / "verify").is_dir() else []
    links = " · ".join(f'<a href="{html.escape(paper_url(slug, path))}">{html.escape(label)}</a>' for label, path in files)
    parts = [f'<p class="paper-head">{paper_status(paper)} <span class="meta">{paper_byline(paper)}</span></p>',
             f'<p class="paper-files">{links}</p>' if links else '']
    if paper.get("note"):
        parts.append(f'<p class="paper-note">{render_inline(paper["note"], store)}</p>')
    parts.append('<section class="page-section"><h2>Abstract</h2>'
                 + render_markdown(paper.get("abstract", ""), store) + '</section>')
    refs = paper.get("refs", [])
    projects_ = [p for p in paper.get("projects", []) if not any(r["page"] == p for r in refs)]
    related = "".join(f'<li>{project_link(store.canonical(p) or p)}</li>' for p in projects_)
    for ref in refs:
        target = store.canonical(ref["page"]) or ref["page"]
        href = page_url(target) + (f'#{ref["anchor"]}' if ref.get("anchor") else "")
        why = f' — {render_inline(ref["why"], store)}' if ref.get("why") else ""
        related += f'<li><a href="{html.escape(href)}">{html.escape(target)}</a>{why}</li>'
    parts.append('<section class="page-section"><h2>Related pages</h2>'
                 + (f'<ul>{related}</ul>' if related else '<p class="empty">—</p>') + '</section>')
    if verify:
        parts.append('<section class="page-section"><h2>Verification</h2><ul>' + "".join(
            f'<li><a href="{html.escape(paper_url(slug, v))}">{html.escape(v)}</a></li>' for v in verify) + '</ul></section>')
    if earlier := paper.get("earlier"):
        rows = "".join(
            f'<li>{html.escape(e["label"])} <span class="meta">{html.escape(e.get("author", ""))} · {html.escape(e.get("date", ""))}</span> · '
            + " · ".join(f'<a href="{html.escape(paper_url(slug, e[k]))}">{k.upper() if k == "pdf" else "TeX"}</a>'
                         for k in ("pdf", "tex") if e.get(k)) + '</li>' for e in earlier)
        parts.append(f'<section class="page-section"><h2>Earlier versions</h2><ul>{rows}</ul></section>')
    main = '<p class="page-projects"><a href="/papers">Paper</a></p>\n' + "\n".join(p for p in parts if p)
    return 200, layout(paper["title"], html.escape(paper["title"]), main, noindex=True, view="papers")


def forum_view(store: Store, name: str, owner: bool, token: str) -> str:
    def article(i: int, p: dict) -> str:
        return (f'<article class="post" id="p{i}"><p class="meta">{post_label(p)}</p>\n'
                f'{render_markdown(p["body"], store)}</article>')
    items = []
    for title, posts in forum_threads(store.posts(name)):
        body = "\n".join(article(i, p) for i, p in posts)
        if not title:
            items.append(body)
            continue
        items.append(f'<details class="thread{" trash" if title == TRASH else ""}"><summary>{html.escape(title)} '
                     f'<span class="meta">{len(posts)}</span></summary>\n{body}</details>')
    main = "\n".join(items) or '<p class="empty">No posts yet.</p>'
    if any(i.startswith("<details") for i in items):
        # A link to one post (#p3) opens the thread that holds it.
        main += ("\n<script>function openPost(){const el=location.hash&&document.getElementById(location.hash.slice(1));"
                 "const t=el&&el.closest('details');if(t){t.open=true;el.scrollIntoView()}}"
                 "openPost();addEventListener('hashchange',openPost)</script>")
    if owner:
        main += (f'\n<form method="post"><input type="hidden" name="token" value="{token}">'
                 '<textarea name="body" aria-label="Forum post" required style="min-height:8em"></textarea><button>Post</button></form>')
    return layout(f"{name} › forum", html.escape(name), main, noindex=True, name=name, view="forum", owner=owner)


def edit_view(store: Store, name: str, token: str) -> str:
    text = store.read_page(name) or ("" if name == HOME else TEMPLATE)
    main = (f'<form method="post"><input type="hidden" name="token" value="{token}">'
            f'<textarea name="body" aria-label="Page text" autofocus>{html.escape(text)}</textarea>'
            "<button>Save</button></form>")
    return layout(f"{name} › edit", html.escape(name), main, noindex=True, name=name, view="edit", owner=True)


# ---------------------------------------------------------------- server

def translation_status(store: Store) -> list[tuple[str, str]]:
    """[(page, "missing" or "outdated")] for Japanese pages without a current English translation."""
    found = []
    for path in sorted(store.pages.glob("*.md"), key=lambda p: p.stem.casefold()) if store.pages.is_dir() else []:
        if path.stem == HOME or page_lang(path.read_text(encoding="utf-8")) != "ja":
            continue
        translated = store.translation(path.stem)
        if not translated or not translated[1]:
            found.append((path.stem, "outdated" if translated else "missing"))
    return found


def make_handler(store: Store, owner_name: str):
    token = secrets.token_urlsafe(24)

    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = "duaLab"

        def is_owner(self) -> bool:
            # The owner is whoever uses this machine. The Host check keeps other sites out (DNS rebinding).
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            return self.client_address[0] in ("127.0.0.1", "::1") and host in LOOPBACK_HOSTS

        def route(self) -> tuple[str | None, str]:
            path = urllib.parse.urlsplit(self.path).path
            if path == "/":
                return HOME, ""
            parts = path[1:].split("/")
            if len(parts) == 2 and "/" + parts[0] == EN_PREFIX:
                return clean_name(urllib.parse.unquote_plus(parts[1])), "en"
            if len(parts) > 2 or (len(parts) == 2 and parts[1] not in ("forum", "edit", "approve")):
                return None, ""
            return clean_name(urllib.parse.unquote_plus(parts[0])), (parts[1] if len(parts) == 2 else "")

        def send(self, status: int, text: str, ctype: str = "text/html; charset=utf-8", noindex: bool = False, headers=()):
            data = text.encode("utf-8") if isinstance(text, str) else text
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            if noindex:
                self.send_header("X-Robots-Tag", "noindex")
            for k, v in headers:
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def redirect(self, location: str, headers=()):
            self.send_response(303)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            for k, v in headers:
                self.send_header(k, v)
            self.end_headers()

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            path = {"/favicon.ico": "/assets/icon-32.png", "/apple-touch-icon.png": "/assets/icon-180.png"}.get(path, path)
            if path in ASSETS:
                return self.send(200, (Path(__file__).resolve().parent / path.lstrip("/")).read_bytes(), ASSETS[path])
            if DIAGRAM_PATH_RE.fullmatch(path) and (DIAGRAM_DIR / path.rsplit("/", 1)[1]).exists():
                return self.send(200, (DIAGRAM_DIR / path.rsplit("/", 1)[1]).read_bytes(), "image/svg+xml")
            if path == "/manifest.webmanifest":
                return self.send(200, MANIFEST, "application/manifest+json")
            if path == OPEN_PATH:
                return self.send(200, open_problems_view(store))
            if path == THEOREMS_PATH:
                return self.send(200, theorems_view(store))
            if path == PROJECTS_PATH:
                return self.send(200, projects_view(store))
            if path == PAPERS_PATH or path.startswith(PAPERS_PATH + "/"):
                return self.send_paper(path)
            if urllib.parse.urlsplit(self.path).path == "/robots.txt":
                return self.send(200, "User-agent: *\nAllow: /\n", "text/plain; charset=utf-8")
            name, view = self.route()
            if not name:
                return self.send(404, layout("Not found", "Not found", ""), noindex=True)
            owner = self.is_owner()
            stored = store.canonical(name)
            if stored and stored != name:
                return self.redirect(translation_url(stored) if view == "en" else page_url(stored, view))
            if view == "approve":
                return self.send(405, layout("Method not allowed", "Method not allowed", ""), noindex=True)
            if view == "forum":
                return self.send(200, forum_view(store, name, owner, token), noindex=True)
            if view == "en":
                status, text = translation_view(store, name)
                return self.send(status, text, noindex=status != 200)
            if view == "edit":
                if not owner:
                    return self.send(403, layout("Forbidden", "Forbidden", ""), noindex=True)
                return self.send(200, edit_view(store, name, token), noindex=True)
            params = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            query = params.get("q", [""])[0]
            status, text = page_view(store, name, owner, query=query, token=token)
            self.send(status, text, noindex=status != 200)

        def send_paper(self, path: str):
            rest = urllib.parse.unquote(path[len(PAPERS_PATH):]).strip("/")
            if not rest:
                return self.send(200, papers_view(store), noindex=True)
            slug, _, file = rest.partition("/")
            if not file:
                status, text = paper_view(store, slug)
                return self.send(status, text, noindex=True)
            found = store.paper_file(slug, file)
            if not found:
                return self.send(404, layout("Not found", "Not found", ""), noindex=True)
            return self.send(200, found.read_bytes(), PAPER_FILE_TYPES[found.suffix], noindex=True)

        def do_POST(self):
            name, view = self.route()
            if name:
                name = store.canonical(name) or name
            length = int(self.headers.get("Content-Length") or 0)
            form = urllib.parse.parse_qs(self.rfile.read(min(length, MAX_BODY)).decode("utf-8", "replace"))
            sent = (form.get("token") or [""])[0]
            if not (name and view and self.is_owner() and hmac.compare_digest(sent, token)) or length > MAX_BODY:
                return self.send(403, layout("Forbidden", "Forbidden", ""), noindex=True)
            body = (form.get("body") or [""])[0]
            if view == "approve":
                anchor = (form.get("anchor") or [""])[0]
                digest = (form.get("digest") or [""])[0]
                try:
                    store.toggle_approval(name, anchor, digest)
                except ValueError as error:
                    return self.send(409, layout("Statement changed", "Statement changed", f'<p>{error}</p>'), noindex=True)
                return self.redirect(page_url(store.canonical(name) or name) + "#" + anchor)
            if view == "edit":
                # Only empty sections (e.g. the untouched template) count as no page at all.
                store.write_page(name, body if render_markdown(body, store) else "")
                return self.redirect(page_url(store.canonical(name) or name))
            if body.strip():
                store.add_post(name, kind="human", author=owner_name, body=body)
            self.redirect(page_url(name, "forum"))

        def log_message(self, format, *args):
            pass

    return Handler


DIAGRAM_PREAMBLE = r"""\documentclass[border=3pt]{standalone}
\usepackage[dvipsnames,svgnames]{xcolor}
\usepackage{amsmath,amssymb,mathrsfs,tikz,tikz-cd}
\usetikzlibrary{arrows.meta,bending,backgrounds,calc,decorations.markings,fit,positioning,shapes.geometric}
\definecolor{LeftBlue}{HTML}{235EAC}
\definecolor{LeftBlueSoft}{HTML}{DCE8FF}
\definecolor{RightRed}{HTML}{B83A2D}
\definecolor{RightRedSoft}{HTML}{F9E2DE}
\definecolor{LeafGreen}{HTML}{246B57}
\definecolor{LeafGreenSoft}{HTML}{CFECE3}
\definecolor{WarmAmber}{HTML}{9A5B13}
\definecolor{WarmAmberSoft}{HTML}{FFE1CC}
\definecolor{PlumAccent}{HTML}{65418D}
\definecolor{PlumSoft}{HTML}{EBDDFA}
\definecolor{NeutralSoft}{HTML}{E5E5E0}
\definecolor{InkDark}{HTML}{292333}
\definecolor{MutedInk}{HTML}{685F73}
"""
DIAGRAM_TEX = DIAGRAM_PREAMBLE + r"""\begin{document}
\begin{tikzcd}
%s
\end{tikzcd}
\end{document}
"""
TIKZ_TEX = DIAGRAM_PREAMBLE + r"""\begin{document}
\begin{tikzpicture}[>=Latex, font=\small]
%s
\end{tikzpicture}
\end{document}
"""
DIAGRAM_SCALE = 2.0  # 10pt LaTeX to the size of the text on a page


def render_diagrams(store: Store) -> tuple[list[str], list[str]]:
    """Draw the ```tikzcd and ```tikz blocks of all pages into assets/diagrams/ (needs pdflatex and pdftocairo)
    and drop drawings no page uses. Returns the names made and removed."""
    import subprocess
    import tempfile
    md_paths = sorted(store.pages.glob("*.md"))
    if store.translations.is_dir():
        md_paths += sorted(store.translations.glob("*.md"))
    wanted = {diagram_name(src, kind): (kind, src)
              for path in md_paths
              for kind, src in page_all_diagrams(path.read_text(encoding="utf-8"))}
    DIAGRAM_DIR.mkdir(parents=True, exist_ok=True)
    made = []
    for name, (kind, src) in wanted.items():
        if (DIAGRAM_DIR / name).exists():
            continue
        template = DIAGRAM_TEX if kind == "tikzcd" else TIKZ_TEX
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "d.tex").write_text(template % src.strip(), encoding="utf-8")
            run = subprocess.run(["pdflatex", "-interaction=nonstopmode", "-halt-on-error", "d.tex"],
                                 cwd=tmp, capture_output=True, text=True)
            if run.returncode:
                raise SystemExit(f"{kind} does not compile:\n{src}\n{run.stdout[-1500:]}")
            subprocess.run(["pdftocairo", "-svg", "d.pdf", "d.svg"], cwd=tmp, check=True)
            svg = (Path(tmp) / "d.svg").read_text(encoding="utf-8")
        svg = re.sub(r'(<svg[^>]*?) width="([\d.]+)pt" height="([\d.]+)pt"',
                     lambda m: f'{m[1]} width="{float(m[2]) * DIAGRAM_SCALE:.1f}" height="{float(m[3]) * DIAGRAM_SCALE:.1f}"',
                     svg, count=1)
        (DIAGRAM_DIR / name).write_text(svg, encoding="utf-8")
        made.append(name)
    removed = [p.name for p in sorted(DIAGRAM_DIR.glob("*.svg")) if p.name not in wanted]
    for name in removed:
        (DIAGRAM_DIR / name).unlink()
    return made, removed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dualab.py")
    parser.add_argument("--data", type=Path, default=Path(__file__).resolve().parent,
                        help="folder that holds pages/ and forum/")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run the site on this machine")
    serve.add_argument("--port", type=int, default=8000)
    post = sub.add_parser("post", help="add an AI post to a forum (body from stdin)")
    post.add_argument("page")
    post.add_argument("--model", required=True, help='the AI model, e.g. "Claude Opus 5.5"')
    post.add_argument("--thread", default="", help="thread title (optional)")
    thread = sub.add_parser("thread", help="move forum posts (numbered from 0 in the file) to a thread")
    thread.add_argument("page")
    thread.add_argument("--to", required=True, help=f'thread title; "{TRASH}" for old posts; "" for no thread')
    thread.add_argument("posts", type=int, nargs="+")
    sub.add_parser("stamp-edits", help="record the last edit time of pages changed outside the web editor")
    sub.add_parser("render-diagrams", help="draw the tikzcd blocks of the pages into assets/diagrams/")
    sub.add_parser("translations", help="list Japanese pages whose English translation is missing or out of date")
    args = parser.parse_args(argv)
    store = Store(args.data)

    if args.command == "render-diagrams":
        made, removed = render_diagrams(store)
        print(f"drew {len(made)}, removed {len(removed)}")
        return 0

    if args.command == "translations":
        for name, state in translation_status(store):
            print(f"{state}\t{name}")
        return 0

    if args.command == "stamp-edits":
        stamped = store.stamp_edits(committed_time=git_commit_time)
        print("stamped " + (", ".join(stamped) if stamped else "nothing"))
        return 0

    if args.command == "post":
        name = clean_name(args.page)
        if not name:
            parser.error(f"not a page name: {args.page!r}")
        p = store.add_post(name, kind="ai", author=args.model, body=sys.stdin.read(), thread=args.thread)
        print(f"posted to {page_url(name, 'forum')} as {post_label(p)}")
        return 0

    if args.command == "thread":
        name = store.canonical(clean_name(args.page)) or clean_name(args.page)
        store.set_thread(name, args.posts, args.to)
        print(f"moved {len(args.posts)} posts of {name} to {args.to or 'no thread'}")
        return 0

    server = http.server.ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(store, SETTINGS["owner"]))
    print(f"{SITE_NAME}: http://127.0.0.1:{args.port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
