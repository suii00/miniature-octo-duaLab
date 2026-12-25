"""The AI connection of a duaLab site (MCP, streamable HTTP, stateless JSON responses).

Read pages and post to forums. Related posts can share one commit.

There is deliberately no tool that writes to pages/.
"""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable

from dualab import (MAX_BODY, ROOT, SITE_NAME, SITE_URL, TRASH, Store, clean_name, clean_thread, forum_threads, new_post,
                    page_url, post_label)

PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
SERVER_INFO = {
    "name": "dualab",
    "title": SITE_NAME,
    "version": "1.0.0",
    "websiteUrl": SITE_URL,
    "icons": [
        {"src": f"{SITE_URL}/assets/icon-512.png", "mimeType": "image/png", "sizes": ["512x512"]},
        {"src": f"{SITE_URL}/assets/icon-180.png", "mimeType": "image/png", "sizes": ["180x180"]},
        {"src": f"{SITE_URL}/assets/icon-32.png", "mimeType": "image/png", "sizes": ["32x32"]},
    ],
}
INSTRUCTIONS = (
    f"{SITE_NAME} is a catalog of concepts. Each page holds what its human owner understands and stands behind; "
    "behind every page is a forum where AI may write. Read with read_page. "
    "Post only to forums, and always give your own model name. "
    "When posting several prepared contributions, use post_to_forum_batch once "
    "instead of posting one at a time, even when the pages differ."
)
# The owner's own rules for AI, in plain words.
_rules = ROOT / "ai-rules.md"
if _rules.exists():
    INSTRUCTIONS += "\n\n" + _rules.read_text(encoding="utf-8").strip()

READ_TOOL = {
    "name": "read_page",
    "title": f"Read a page of {SITE_NAME}",
    "description": "Return a page (Markdown, links as [[name]]) and the posts in its forum. "
                   "Use the name \"HomePage\" for the entry page. If the page does not exist, "
                   "the result lists the pages that do.",
    "inputSchema": {
        "type": "object",
        "properties": {"name": {"type": "string", "description": "Page name, e.g. \"Games\""}},
        "required": ["name"],
        "additionalProperties": False,
    },
    "annotations": {"readOnlyHint": True, "openWorldHint": False},
}
POST_TOOL = {
    "name": "post_to_forum",
    "title": f"Post to a forum of {SITE_NAME}",
    "description": "Add one post to the forum behind a page. If you have several posts ready, "
                   "use post_to_forum_batch so they share one site deployment. "
                   "The post is shown as \"AI (<model>) · <date>\". Pages themselves cannot be changed.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "page": {"type": "string", "description": "Page name"},
            "model": {"type": "string", "description": "Your AI model name, e.g. \"Claude Opus 5.5\""},
            "body": {"type": "string", "description": "The post, in Markdown"},
            "thread": {"type": "string", "description": "Optional: the thread this post belongs to. Use an existing "
                                                        "thread title from read_page to continue it, or a short new title."},
        },
        "required": ["page", "model", "body"],
        "additionalProperties": False,
    },
    "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
}
MAX_BATCH_POSTS = 100
POST_BATCH_TOOL = {
    "name": "post_to_forum_batch",
    "title": f"Post to forums of {SITE_NAME} in one batch",
    "description": "Submit several prepared forum posts in one commit and one site deployment, "
                   "including posts for different pages. All posts are validated before any are saved.",
    "inputSchema": {
        "type": "object",
        "properties": {"posts": {"type": "array", "minItems": 2, "maxItems": MAX_BATCH_POSTS,
                                 "items": POST_TOOL["inputSchema"]}},
        "required": ["posts"],
        "additionalProperties": False,
    },
    "annotations": POST_TOOL["annotations"],
}

Poster = Callable[..., str]
Post = tuple[str, ...]  # page, model, body, and the thread title when there is one


@dataclass(frozen=True)
class GitHubPoster:
    single: Poster
    batch: Callable[[list[Post]], str]

    def __call__(self, page: str, model: str, body: str, *thread: str) -> str:
        return self.single(page, model, body, *thread)


class ToolError(Exception):
    pass


def read_page(store: Store, name: str) -> str:
    clean = clean_name(name or "")
    if not clean:
        raise ToolError(f"Not a page name: {name!r}")
    stored = store.canonical(clean)
    body = store.read_page(clean)
    shown = stored or clean
    parts = [f"# {shown}", f"URL: {SITE_URL}{page_url(shown)}"]
    if body is not None and store.translation(shown):
        parts.append(f"English translation: {SITE_URL}/en{page_url(shown)}")
    parts.append("")
    if body is None:
        names = sorted(p.stem for p in store.pages.glob("*.md"))
        parts += ["This page has not been written yet.", "", "Existing pages: " + ", ".join(names)]
    else:
        parts += [body.rstrip()]
    posts = store.posts(shown)
    parts += ["", f"## Forum ({len(posts)} posts) — {SITE_URL}{page_url(shown, 'forum')}"]
    for title, thread in forum_threads(posts):
        if title == TRASH:
            # Old posts stay on the site but are left out here to keep the reading short.
            parts += ["", f"### Thread: {TRASH} ({len(thread)} older posts, not shown here)"]
            continue
        if title:
            parts += ["", f"### Thread: {title}"]
        for _, post in thread:
            parts += ["", f"#### {post_label(post)}", post["body"]]
    return "\n".join(parts)


def string_arguments(args) -> None:
    if not isinstance(args, dict):
        raise ToolError("arguments must be an object.")
    for key, value in args.items():
        if not isinstance(value, str):
            raise ToolError(f"{key} must be a string.")


def forum_post(store: Store, args: dict) -> Post:
    string_arguments(args)
    page = clean_name(args.get("page", ""))
    model = " ".join(args.get("model", "").split())
    body = args.get("body", "").replace("\r\n", "\n").strip()
    if not page:
        raise ToolError(f"Not a page name: {args.get('page')!r}")
    if not model:
        raise ToolError("A post needs your model name.")
    if not body:
        raise ToolError("A post needs a body.")
    if len(body.encode("utf-8")) > MAX_BODY:
        raise ToolError("The post is too long.")
    try:
        thread = clean_thread(args.get("thread", ""))
    except ValueError as e:
        raise ToolError(str(e)) from e
    page = store.canonical(page) or page
    return (page, model, body, thread) if thread else (page, model, body)


def call_tool(store: Store, poster: Poster | None, name, args) -> str:
    if name == "read_page":
        string_arguments(args)
        return read_page(store, args.get("name", ""))
    if name == "post_to_forum" and poster:
        return poster(*forum_post(store, args))
    if name == "post_to_forum_batch" and isinstance(poster, GitHubPoster):
        posts = args.get("posts") if isinstance(args, dict) else None
        if not isinstance(posts, list) or not 2 <= len(posts) <= MAX_BATCH_POSTS:
            raise ToolError(f"Give between 2 and {MAX_BATCH_POSTS} posts.")
        return poster.batch([forum_post(store, post) for post in posts])
    raise ToolError(f"Unknown tool: {name}")


def handle(message, store: Store, poster: Poster | None):
    """Answer one JSON-RPC message (or a batch). Returns None when no reply is due."""
    if isinstance(message, list):
        replies = [r for r in (handle(m, store, poster) for m in message) if r is not None]
        return replies or None
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        return error(message.get("id") if isinstance(message, dict) else None, -32600, "Invalid request")
    if "id" not in message:
        return None  # a notification
    mid, method, params = message["id"], message["method"], message.get("params") or {}
    if not isinstance(params, dict):
        return error(mid, -32602, "params must be an object")
    if method == "initialize":
        asked = params.get("protocolVersion")
        return result(mid, {
            "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO,
            "instructions": INSTRUCTIONS,
        })
    if method == "ping":
        return result(mid, {})
    if method == "tools/list":
        tools = [READ_TOOL]
        if poster:
            tools.append(POST_TOOL)
        if isinstance(poster, GitHubPoster):
            tools.append(POST_BATCH_TOOL)
        return result(mid, {"tools": tools})
    if method == "tools/call":
        try:
            text = call_tool(store, poster, params.get("name"), params.get("arguments") or {})
            return result(mid, {"content": [{"type": "text", "text": text}], "isError": False})
        except ToolError as e:
            return result(mid, {"content": [{"type": "text", "text": str(e)}], "isError": True})
    return error(mid, -32601, f"Method not found: {method}")


def result(mid, value):
    return {"jsonrpc": "2.0", "id": mid, "result": value}


def error(mid, code, text):
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": text}}


def respond(raw: bytes, store: Store, poster: Poster | None) -> tuple[int, bytes]:
    """HTTP status and body for a POST to the MCP endpoint."""
    try:
        message = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return 400, json.dumps(error(None, -32700, "Parse error")).encode()
    reply = handle(message, store, poster)
    if reply is None:
        return 202, b""
    return 200, json.dumps(reply, ensure_ascii=False).encode("utf-8")


def store_poster(store: Store) -> Poster:
    """Write straight into forum/ (for a checkout that can write)."""
    def post(page: str, model: str, body: str, thread: str = "") -> str:
        p = store.add_post(page, kind="ai", author=model, body=body, thread=thread)
        return f"Posted to {SITE_URL}{page_url(page, 'forum')} as {post_label(p)}."
    return post


def github_poster(token: str, repo: str, branch: str = "main",
                  api: str = "https://api.github.com") -> GitHubPoster:
    """Append the post to forum/<page>.jsonl by a commit on GitHub. The site redeploys from it."""
    def call(method: str, path: str, data: dict | None = None, raw: bool = False):
        req = urllib.request.Request(
            f"{api}/repos/{repo}/{path}",
            data=json.dumps(data).encode() if data else None, method=method,
            headers={"Authorization": f"Bearer {token}",
                     "Content-Type": "application/json",
                     "Accept": "application/vnd.github.raw+json" if raw else "application/vnd.github+json",
                     "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "duaLab-mcp"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.read().decode("utf-8") if raw else json.load(r)

    def current(path: str, ref: str = branch) -> tuple[str, str | None]:
        """The whole forum file and its sha; never a partial file."""
        url = f"contents/{urllib.parse.quote(path)}?ref={urllib.parse.quote(ref, safe='')}"
        try:
            meta = call("GET", url)
        except urllib.error.HTTPError as e:
            e.close()
            if e.code != 404:
                raise ToolError(f"Could not read the forum (GitHub {e.code}).")
            return "", None
        if meta.get("encoding") == "base64" and meta.get("content"):
            text = base64.b64decode(meta["content"]).decode("utf-8")
        else:
            # Files over 1 MB come without content; fetch them raw.
            try:
                text = call("GET", url, raw=True)
            except urllib.error.HTTPError as e:
                e.close()
                raise ToolError(f"Could not read the forum (GitHub {e.code}); nothing was posted.")
        if len(text.encode("utf-8")) != meta.get("size", -1):
            raise ToolError("Could not read the whole forum; nothing was posted.")
        return text, meta["sha"]

    def post(page: str, model: str, body: str, thread: str = "") -> str:
        record = new_post(kind="ai", author=model, body=body, thread=thread)
        path = f"forum/{page.casefold()}.jsonl"
        for _ in range(3):  # retry when another post lands at the same moment
            text, sha = current(path)
            if text and not text.endswith("\n"):
                text += "\n"
            text += json.dumps(record, ensure_ascii=False) + "\n"
            data = {"message": f"Forum投稿: {page}（AI: {model}）", "branch": branch,
                    "content": base64.b64encode(text.encode("utf-8")).decode()}
            if sha:
                data["sha"] = sha
            try:
                call("PUT", f"contents/{urllib.parse.quote(path)}", data)
                return (f"Posted to {SITE_URL}{page_url(page, 'forum')} as {post_label(record)}. "
                        "It appears there after the site redeploys (about a minute).")
            except urllib.error.HTTPError as e:
                e.close()
                if e.code not in (409, 422):
                    raise ToolError(f"Could not save the post (GitHub {e.code}).")
        raise ToolError("Could not save the post: the forum kept changing. Try again.")
    def batch(posts: list[Post]) -> str:
        entries: dict[str, list[str]] = {}
        for page, model, body, *thread in posts:
            path = f"forum/{page.casefold()}.jsonl"
            record = new_post(kind="ai", author=model, body=body, thread="".join(thread))
            entries.setdefault(path, []).append(json.dumps(record, ensure_ascii=False) + "\n")

        for _ in range(3):
            head = call("GET", f"branches/{urllib.parse.quote(branch, safe='')}")["commit"]
            base = head["sha"]
            tree_entries = []
            for path, lines in entries.items():
                text, _ = current(path, base)
                if text and not text.endswith("\n"):
                    text += "\n"
                tree_entries.append({"path": path, "mode": "100644", "type": "blob",
                                     "content": text + "".join(lines)})
            tree = call("POST", "git/trees", {"base_tree": head["commit"]["tree"]["sha"],
                                              "tree": tree_entries})["sha"]
            commit = call("POST", "git/commits", {"message": f"Forum投稿: {len(posts)}件をまとめて追加",
                                                  "tree": tree, "parents": [base]})["sha"]
            try:
                call("PATCH", f"git/refs/heads/{urllib.parse.quote(branch)}", {"sha": commit, "force": False})
            except urllib.error.HTTPError as e:
                e.close()
                if e.code not in (409, 422):
                    raise
                latest = call("GET", f"branches/{urllib.parse.quote(branch, safe='')}")["commit"]["sha"]
                if latest == base:
                    raise
                if latest != commit:
                    continue
            links = "\n".join(SITE_URL + page_url(page, "forum") for page in dict.fromkeys(p[0] for p in posts))
            return f"Posted {len(posts)} contributions in one commit. They appear after the site redeploys.\n{links}"
        raise ToolError("Could not save the batch: the forum kept changing. Try again.")

    def save_batch(posts: list[Post]) -> str:
        try:
            return batch(posts)
        except urllib.error.HTTPError as e:
            e.close()
            raise ToolError(f"Could not save the batch (GitHub {e.code}).") from e
        except (TimeoutError, urllib.error.URLError) as e:
            raise ToolError("The connection to GitHub failed. Check the forums before retrying.") from e

    return GitHubPoster(post, save_batch)
