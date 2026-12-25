import base64
import http.client
import http.server
import io
import json
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest.mock import patch

import dualab_mcp
from dualab_oauth import OAuth
from api.index import make_public_handler
from dualab import Store

KEY = "k" * 32


def serve(handler):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class McpTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        (self.dir / "pages").mkdir()
        (self.dir / "pages" / "Games.md").write_text("## Idea\n\nA game is [[cofree game|this]].\n", encoding="utf-8")
        self.store = Store(self.dir)
        self.posted = []
        self.batches = []
        poster = dualab_mcp.GitHubPoster(
            lambda page, model, body, *thread: self.posted.append((page, model, body, *thread)) or "ok",
            lambda posts: self.batches.append(posts) or "ok",
        )
        self.server = serve(make_public_handler(self.store, poster, KEY))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.dir)

    def http(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection(*self.server.server_address)
        c.request(method, path, body=body, headers={"Content-Type": "application/json", **(headers or {})})
        r = c.getresponse()
        out = r.status, dict(r.getheaders()), r.read()
        c.close()
        return out

    def form(self, path, fields):
        import urllib.parse
        c = http.client.HTTPConnection(*self.server.server_address)
        c.request("POST", path, body=urllib.parse.urlencode(fields), headers={"Content-Type": "application/x-www-form-urlencoded"})
        r = c.getresponse()
        out = r.status, dict(r.getheaders()), r.read()
        c.close()
        return out

    def rpc(self, method, params=None, path="/mcp"):
        token = OAuth(dualab_mcp.SITE_URL, KEY).tokens("test")["access_token"]
        status, _, body = self.http("POST", path, json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}),
                                    {"Authorization": "Bearer " + token})
        self.assertEqual(status, 200)
        return json.loads(body)["result"]

    def test_initialize_names_the_server_and_its_icon(self):
        info = self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
        self.assertEqual(info["protocolVersion"], "2025-06-18")
        self.assertEqual(info["serverInfo"]["title"], dualab_mcp.SITE_NAME)
        self.assertTrue(info["serverInfo"]["icons"][0]["src"].endswith("/assets/icon-512.png"))
        self.assertEqual(self.rpc("initialize", {"protocolVersion": "1999-01-01"})["protocolVersion"], "2025-11-25")

    def test_public_endpoint_only_reads(self):
        names = [t["name"] for t in self.rpc("tools/list")["tools"]]
        self.assertEqual(names, ["read_page"])
        out = self.rpc("tools/call", {"name": "post_to_forum", "arguments": {"page": "Games", "model": "m", "body": "b"}})
        self.assertTrue(out["isError"])
        self.assertEqual(self.posted, [])

    def test_no_tool_writes_pages(self):
        names = [t["name"] for t in self.rpc("tools/list", path="/mcp/w")["tools"]]
        self.assertEqual(names, ["read_page", "post_to_forum", "post_to_forum_batch"])

    def test_batch_validates_every_post_before_writing(self):
        posts = [{"page": "games", "model": "Test model", "body": "First."},
                 {"page": "Another page", "model": "", "body": "Second."}]
        params = {"name": "post_to_forum_batch", "arguments": {"posts": posts}}
        self.assertTrue(self.rpc("tools/call", params, path="/mcp/w")["isError"])
        self.assertEqual(self.batches, [])
        posts[1]["model"] = "Test model"
        self.assertTrue(self.rpc("tools/call", params)["isError"])
        self.assertFalse(self.rpc("tools/call", params, path="/mcp/w")["isError"])
        self.assertEqual(self.batches, [[("Games", "Test model", "First."),
                                         ("Another page", "Test model", "Second.")]])
        self.assertEqual(self.posted, [])

    def test_read_page_groups_threads_and_leaves_out_trash(self):
        self.store.add_post("Games", kind="ai", author="M", body="Kept.", thread="Values")
        self.store.add_post("Games", kind="ai", author="M", body="Superseded.", thread="Trash")
        out = dualab_mcp.read_page(self.store, "Games")
        self.assertIn("### Thread: Values", out)
        self.assertIn("Kept.", out)
        self.assertIn("### Thread: Trash (1 older posts, not shown here)", out)
        self.assertNotIn("Superseded.", out)

    def test_post_can_name_a_thread(self):
        params = {"name": "post_to_forum", "arguments": {"page": "games", "model": "M", "body": "B", "thread": "Values"}}
        self.assertFalse(self.rpc("tools/call", params, path="/mcp/w")["isError"])
        self.assertEqual(self.posted, [("Games", "M", "B", "Values")])

    def test_read_page_and_missing_page(self):
        self.store.add_post("Games", kind="ai", author="Claude Opus 5.5", body="A note.")
        text = self.rpc("tools/call", {"name": "read_page", "arguments": {"name": "games"}})["content"][0]["text"]
        self.assertIn("# Games", text)
        self.assertIn("[[cofree game|this]]", text)
        self.assertIn("AI (Claude Opus 5.5)", text)
        text = self.rpc("tools/call", {"name": "read_page", "arguments": {"name": "Nothing"}})["content"][0]["text"]
        self.assertIn("Existing pages: Games", text)

    def test_post_needs_key_and_model(self):
        # The passphrase never works as part of an address.
        self.assertEqual(self.http("POST", f"/mcp/{KEY}", b"{}")[0], 405)
        out = self.rpc("tools/call", {"name": "post_to_forum", "arguments": {"page": "Games", "model": " ", "body": "b"}}, path="/mcp/w")
        self.assertTrue(out["isError"])
        out = self.rpc("tools/call", {"name": "post_to_forum", "arguments": {"page": "games", "model": "Claude Opus 5.5", "body": "Hi"}}, path="/mcp/w")
        self.assertFalse(out["isError"])
        self.assertEqual(self.posted, [("Games", "Claude Opus 5.5", "Hi")])

    def test_oauth_sign_in_then_post(self):
        import hashlib, urllib.parse
        # Without a token the writing endpoint points the app to OAuth.
        status, headers, _ = self.http("POST", "/mcp/w", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}))
        self.assertEqual(status, 401)
        self.assertIn("/.well-known/oauth-protected-resource", headers["WWW-Authenticate"])
        meta = json.loads(self.http("GET", "/.well-known/oauth-protected-resource/mcp/w")[2])
        self.assertTrue(meta["resource"].endswith("/mcp/w"))
        meta = json.loads(self.http("GET", "/.well-known/oauth-authorization-server")[2])
        self.assertTrue(meta["token_endpoint"].endswith("/token"))
        # Register, approve with the passphrase, exchange the code.
        redirect = "https://chatgpt.com/connector_platform_oauth_redirect"
        status, _, body = self.http("POST", "/register", json.dumps({"redirect_uris": [redirect], "client_name": "ChatGPT"}))
        self.assertEqual(status, 201)
        client = json.loads(body)["client_id"]
        verifier = "v" * 50
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        params = {"response_type": "code", "client_id": client, "redirect_uri": redirect, "state": "s1",
                  "code_challenge": challenge, "code_challenge_method": "S256"}
        status, _, page = self.http("GET", "/authorize?" + urllib.parse.urlencode(params))
        self.assertEqual(status, 200)
        self.assertIn(b"ChatGPT", page)
        status, _, _ = self.form("/authorize", {**params, "passphrase": "wrong"})
        self.assertEqual(status, 401)
        status, headers, _ = self.form("/authorize", {**params, "passphrase": KEY})
        self.assertEqual(status, 302)
        back = urllib.parse.urlsplit(headers["Location"])
        query = dict(urllib.parse.parse_qsl(back.query))
        self.assertEqual((back.netloc, query["state"]), ("chatgpt.com", "s1"))
        status, _, body = self.form("/token", {"grant_type": "authorization_code", "code": query["code"], "client_id": client,
                                               "redirect_uri": redirect, "code_verifier": "wrong" * 10})
        self.assertEqual(status, 400)
        status, _, body = self.form("/token", {"grant_type": "authorization_code", "code": query["code"], "client_id": client,
                                               "redirect_uri": redirect, "code_verifier": verifier})
        self.assertEqual(status, 200)
        tokens = json.loads(body)
        # The token opens the writing endpoint; a forged one does not.
        auth = {"Authorization": "Bearer " + tokens["access_token"]}
        call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "post_to_forum",
                "arguments": {"page": "Games", "model": "GPT-5", "body": "From a phone."}}}
        status, _, body = self.http("POST", "/mcp/w", json.dumps(call), auth)
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(body)["result"]["isError"])
        self.assertEqual(self.posted, [("Games", "GPT-5", "From a phone.")])
        forged = {"Authorization": "Bearer " + tokens["access_token"][:-2] + "xx"}
        self.assertEqual(self.http("POST", "/mcp/w", json.dumps(call), forged)[0], 401)
        # The refresh token gives a new access token.
        status, _, body = self.form("/token", {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]})
        self.assertEqual(status, 200)
        self.assertIn("access_token", json.loads(body))

    def test_oauth_confidential_client_needs_its_secret(self):
        import hashlib, urllib.parse
        redirect = "https://claude.ai/api/mcp/auth_callback"
        reg = json.loads(self.http("POST", "/register", json.dumps({"redirect_uris": [redirect],
                                   "token_endpoint_auth_method": "client_secret_post"}))[2])
        verifier = "w" * 50
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        params = {"response_type": "code", "client_id": reg["client_id"], "redirect_uri": redirect,
                  "code_challenge": challenge, "code_challenge_method": "S256", "passphrase": KEY}
        location = self.form("/authorize", params)[1]["Location"]
        code = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(location).query))["code"]
        exchange = {"grant_type": "authorization_code", "code": code, "client_id": reg["client_id"], "code_verifier": verifier}
        self.assertEqual(self.form("/token", exchange)[0], 401)
        status, _, body = self.form("/token", {**exchange, "client_secret": reg["client_secret"]})
        self.assertEqual(status, 200)
        refresh = {"grant_type": "refresh_token", "refresh_token": json.loads(body)["refresh_token"]}
        self.assertEqual(self.form("/token", refresh)[0], 401)
        self.assertEqual(self.form("/token", {**refresh, "client_id": reg["client_id"], "client_secret": reg["client_secret"]})[0], 200)

    def test_oauth_is_off_without_posting(self):
        server = serve(make_public_handler(self.store, None, KEY))
        try:
            c = http.client.HTTPConnection(*server.server_address)
            c.request("POST", "/mcp/w", body=b"{}")
            r = c.getresponse()
            self.assertEqual(r.status, 503)
            body = r.read().decode()
            self.assertIn("DUALAB_GITHUB_TOKEN is not set", body)
            self.assertNotIn("short\"", body)
        finally:
            server.shutdown()
            server.server_close()

    def test_short_key_disables_posting(self):
        server = serve(make_public_handler(self.store, lambda *a: "ok", "short"))
        try:
            c = http.client.HTTPConnection(*server.server_address)
            c.request("POST", "/mcp/w", body=b"{}")
            r = c.getresponse()
            self.assertEqual(r.status, 503)
            body = r.read().decode()
            self.assertIn("DUALAB_MCP_KEY is too short", body)
            self.assertNotIn("short\"", body)
        finally:
            server.shutdown()
            server.server_close()

    def test_transport_details(self):
        status, _, body = self.http("POST", "/mcp", json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertEqual((status, body), (202, b""))
        self.assertEqual(self.http("GET", "/mcp")[0], 405)
        self.assertEqual(self.http("POST", "/mcp", b"not json")[0], 400)
        status, _, body = self.http("POST", "/mcp", json.dumps({"jsonrpc": "2.0", "id": 2, "method": "nope"}))
        self.assertEqual(json.loads(body)["error"]["code"], -32601)

    def test_bad_argument_types_get_an_error_reply(self):
        for params in ({"name": "read_page", "arguments": {"name": 123}},
                       {"name": "read_page", "arguments": [1]}):
            self.assertTrue(self.rpc("tools/call", params)["isError"])
        status, _, body = self.http("POST", "/mcp", json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": [1]}))
        self.assertEqual((status, json.loads(body)["error"]["code"]), (200, -32602))

    def test_icons_and_manifest_are_served(self):
        for path in ("/favicon.ico", "/apple-touch-icon.png", "/assets/icon-512.png"):
            status, headers, body = self.http("GET", path)
            self.assertEqual((status, headers["Content-Type"]), (200, "image/png"), path)
            self.assertTrue(body.startswith(b"\x89PNG"))
        status, _, body = self.http("GET", "/manifest.webmanifest")
        self.assertEqual(json.loads(body)["name"], dualab_mcp.SITE_NAME)
        self.assertIn(b'rel="apple-touch-icon"', self.http("GET", "/Games")[2])


class FakeGitHub(http.server.BaseHTTPRequestHandler):
    files: dict = {}

    large = False

    def do_GET(self):
        path = self.path.split("?")[0]
        if path not in self.files:
            return self.reply(404, {})
        text, sha = self.files[path]
        if "raw" in self.headers["Accept"]:
            return self.reply(200, text)
        if self.large:  # GitHub sends no content for files over 1 MB
            return self.reply(200, {"content": "", "encoding": "none", "sha": sha, "size": len(text.encode())})
        self.reply(200, {"content": base64.b64encode(text.encode()).decode(), "encoding": "base64",
                         "sha": sha, "size": len(text.encode())})

    def do_PUT(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        path = self.path
        if path in self.files and data.get("sha") != self.files[path][1]:
            return self.reply(409, {})
        self.files[path] = (base64.b64decode(data["content"]).decode(), str(len(self.files) + 1))
        self.reply(200, {})

    def reply(self, status, data):
        body = data.encode() if isinstance(data, str) else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class GitHubPosterTests(unittest.TestCase):
    def test_batch_moves_branch_once_and_reapplies_after_conflict(self):
        head = "original"
        trees = []
        updates = []

        def github(request, timeout):
            nonlocal head
            path = urllib.parse.urlsplit(request.full_url).path.removeprefix("/repos/owner/repo/")
            method = request.get_method()
            if (method, path) == ("GET", "branches/main"):
                data = {"commit": {"sha": head, "commit": {"tree": {"sha": f"tree-{head}"}}}}
            elif method == "GET" and path.startswith("contents/forum/"):
                self.assertEqual(urllib.parse.urlsplit(request.full_url).query, f"ref={head}")
                if path.endswith("other.jsonl"):
                    raise urllib.error.HTTPError(request.full_url, 404, "Missing", {}, None)
                text = json.dumps({"body": head})  # existing line with no trailing newline
                data = {"encoding": "base64", "content": base64.b64encode(text.encode()).decode(),
                        "size": len(text), "sha": "file"}
            elif (method, path) == ("POST", "git/trees"):
                tree = json.loads(request.data)
                self.assertEqual(tree["base_tree"], f"tree-{head}")
                trees.append(tree["tree"])
                data = {"sha": f"new-tree-{head}"}
            elif (method, path) == ("POST", "git/commits"):
                commit = json.loads(request.data)
                self.assertEqual(commit["parents"], [head])
                self.assertEqual(commit["tree"], f"new-tree-{head}")
                data = {"sha": f"batch-{head}"}
            elif (method, path) == ("PATCH", "git/refs/heads/main"):
                self.assertEqual(json.loads(request.data), {"sha": f"batch-{head}", "force": False})
                if head == "original":
                    head = "concurrent-post"
                    raise urllib.error.HTTPError(request.full_url, 422, "Non-fast-forward", {}, None)
                updates.append(json.loads(request.data)["sha"])
                data = {}
            else:
                self.fail(f"Unexpected request: {method} {path}")
            return io.BytesIO(json.dumps(data).encode())

        poster = dualab_mcp.github_poster("dummy-token", "owner/repo")
        with patch("dualab_mcp.urllib.request.urlopen", side_effect=github):
            output = poster.batch([("Games", "Test model", "First."),
                                   ("Other", "Test model", "Second."),
                                   ("Games", "Test model", "Third.")])
        self.assertIn("3 contributions in one commit", output)
        self.assertEqual(updates, ["batch-concurrent-post"])
        self.assertEqual(len(trees), 2)
        files = {f["path"]: [json.loads(line) for line in f["content"].splitlines()] for f in trees[-1]}
        self.assertEqual([p["body"] for p in files["forum/games.jsonl"]],
                         ["concurrent-post", "First.", "Third."])
        self.assertEqual([p["body"] for p in files["forum/other.jsonl"]], ["Second."])

    def test_appends_a_line_per_post(self):
        for large in (False, True):
            with self.subTest(large=large):
                FakeGitHub.large = large
                self.check_appends()

    def check_appends(self):
        FakeGitHub.files = {}
        server = serve(FakeGitHub)
        try:
            api = "http://%s:%d" % server.server_address
            post = dualab_mcp.github_poster("dummy-token", "owner/repo", api=api)
            self.assertIn("AI (Claude Opus 5.5)", post("Game topos", "Claude Opus 5.5", "First."))
            post("Game topos", "Claude Opus 5.5", "Second.")
            text = FakeGitHub.files["/repos/owner/repo/contents/forum/game%20topos.jsonl"][0]
            lines = [json.loads(line) for line in text.splitlines()]
            self.assertEqual([p["body"] for p in lines], ["First.", "Second."])
            self.assertEqual({p["kind"] for p in lines}, {"ai"})
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
