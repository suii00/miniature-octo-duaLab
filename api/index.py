"""Read-only public entry point. Local editing remains in dualab.py.

The AI connection (MCP) lives at /mcp:
  /mcp          read_page only, for anyone
  /mcp/w        also forum posting tools, for AI apps signed in by OAuth (dualab_oauth.py)
The last one needs DUALAB_MCP_KEY and DUALAB_GITHUB_TOKEN. Pages are never written from here.
"""
from pathlib import Path
import base64
import json
import os
import sys
import urllib.parse
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dualab import SITE_URL, Store, THEOREMS_PATH, github_edit_url, github_repo, make_handler, page_url
import dualab_mcp
from dualab_oauth import OAuth

MAX_MCP_REQUEST = 400_000


def setup_problem(poster, key):
    """Why /mcp/w is closed, in words for the owner; "" when it is open. Never shows a value."""
    if not poster:
        return "DUALAB_GITHUB_TOKEN is not set for Production. Add it and redeploy (SETUP.md, step 3)."
    if not key:
        return "DUALAB_MCP_KEY is not set for Production. Add it and redeploy (SETUP.md, step 3)."
    if len(key) < 20:
        return "DUALAB_MCP_KEY is too short. Use 20 characters or more and redeploy (SETUP.md, step 3)."
    return ""


def make_public_handler(store, poster=None, key=""):
    key = key.strip()
    closed = setup_problem(poster, key)
    oauth = None if closed else OAuth(SITE_URL, key)

    class Handler(make_handler(store, "Owner")):
        def is_owner(self):
            # Never trust loopback/proxy headers as public authentication.
            return False

        def end_headers(self):
            # The commit this site was built from.
            commit = os.environ.get("VERCEL_GIT_COMMIT_SHA", "")
            if commit:
                self.send_header("X-Dualab-Commit", commit)
            super().end_headers()

        def mcp_poster(self, path):
            """None if the path is not the MCP endpoint; otherwise (True, poster or None)."""
            if path == "/mcp":
                return True, None
            if path == "/mcp/w":
                return (True, poster) if oauth else None
            return None

        def body(self):
            length = int(self.headers.get("Content-Length") or 0)
            return None if length > MAX_MCP_REQUEST else self.rfile.read(length)

        def form(self, raw):
            if "json" in (self.headers.get("Content-Type") or ""):
                try:
                    data = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    return {}
                return {k: v for k, v in data.items() if isinstance(v, str)} if isinstance(data, dict) else {}
            return {k: v[0] for k, v in urllib.parse.parse_qs(raw.decode("utf-8", "replace")).items()}

        def send_json(self, status, value, headers=()):
            data = json.dumps(value, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            for k, v in headers:
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def oauth_post(self, path, raw):
            if path == "/register":
                try:
                    body = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    body = {}
                return self.send_json(*oauth.register(body))
            if path == "/token":
                basic = None
                auth = self.headers.get("Authorization") or ""
                if auth[:6].lower() == "basic ":
                    try:
                        user, _, secret = base64.b64decode(auth[6:].strip()).decode("utf-8").partition(":")
                        basic = (urllib.parse.unquote(user), urllib.parse.unquote(secret))
                    except (ValueError, UnicodeDecodeError):
                        return self.send_json(401, {"error": "invalid_client"})
                return self.send_json(*oauth.token(self.form(raw), basic))
            status, page, location = oauth.approve(self.form(raw))
            if location:
                self.send_response(302)
                self.send_header("Location", location)
                self.send_header("Content-Length", "0")
                return self.end_headers()
            return self.send(status, page, noindex=True)

        def do_POST(self):
            path = urllib.parse.urlsplit(self.path).path
            if oauth and path in ("/register", "/token", "/authorize"):
                raw = self.body()
                if raw is None:
                    return self.send(413, "Too large", "text/plain; charset=utf-8", noindex=True)
                return self.oauth_post(path, raw)
            if closed and path == "/mcp/w":
                return self.send_json(503, {"error": "not_configured", "error_description": closed})
            endpoint = self.mcp_poster(path)
            if not endpoint:
                return self.send(405, "Read-only site", "text/plain; charset=utf-8", noindex=True)
            if path == "/mcp/w" and not oauth.bearer(self.headers.get("Authorization")):
                return self.send_json(401, {"error": "unauthorized", "error_description": "Sign in by OAuth."},
                                      [("WWW-Authenticate", oauth.www_authenticate())])
            raw = self.body()
            if raw is None:
                return self.send(413, "Too large", "text/plain; charset=utf-8", noindex=True)
            status, body = dualab_mcp.respond(raw, store, endpoint[1])
            if status == 202:
                self.send_response(202)
                self.send_header("Content-Length", "0")
                return self.end_headers()
            self.send(status, body, "application/json", noindex=True)

        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            if oauth and path.startswith("/.well-known/oauth-authorization-server"):
                return self.send_json(200, oauth.as_metadata())
            if oauth and path.startswith("/.well-known/oauth-protected-resource"):
                return self.send_json(200, oauth.resource_metadata())
            if oauth and path == "/authorize":
                params = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).items()}
                problem = oauth.problem(params)
                return self.send(400 if problem else 200, oauth.approval_page(params, problem or ""), noindex=True)
            if closed and path == "/mcp/w":
                return self.send(503, closed, "text/plain; charset=utf-8", noindex=True)
            if self.mcp_poster(path):
                # Stateless server: no event stream to open.
                self.send_response(405)
                self.send_header("Allow", "POST")
                self.send_header("Content-Length", "0")
                return self.end_headers()
            if path == "/sitemap.xml":
                urls = sorted([THEOREMS_PATH] + [page_url(p.stem) for p in store.pages.glob("*.md")]
                              + ["/en" + page_url(p.stem) for p in store.pages.glob("*.md") if store.translation(p.stem)])
                body = '<?xml version="1.0" encoding="UTF-8"?>\n'
                body += '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                body += ''.join('<url><loc>' + escape(SITE_URL + u) + '</loc></url>' for u in urls)
                return self.send(200, body + '</urlset>', "application/xml; charset=utf-8")
            if path == "/robots.txt":
                return self.send(200, f"User-agent: *\nDisallow: /mcp\nDisallow: /authorize\nAllow: /\nSitemap: {SITE_URL}/sitemap.xml\n",
                                 "text/plain; charset=utf-8")
            name, view = self.route()
            if name and view == "edit":
                stored = store.canonical(name)
                if target := github_edit_url(stored or name, bool(stored)):
                    return self.redirect(target)
            return super().do_GET()

    return Handler


def poster_from_env():
    token, (repo, branch) = os.environ.get("DUALAB_GITHUB_TOKEN", "").strip(), github_repo()
    if not (token and repo):
        return None
    return dualab_mcp.github_poster(token, repo, branch)


# Vercel finds the entry point only as a top-level `class handler`.
class handler(make_public_handler(Store(ROOT), poster_from_env(), os.environ.get("DUALAB_MCP_KEY", ""))):
    pass
