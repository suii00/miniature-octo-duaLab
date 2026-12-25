"""OAuth 2.1 for the AI connection's writing endpoint /mcp/w.

AI apps such as ChatGPT and claude.ai cannot send a fixed header, so they sign in by OAuth:
dynamic client registration, PKCE, and an approval page that asks for the owner's passphrase
(DUALAB_MCP_KEY). Nothing is stored: clients, codes and tokens are HMAC-signed with the passphrase,
so changing the passphrase signs every app out.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import secrets
import time
import urllib.parse

from dualab import SITE_NAME

ACCESS_SECONDS = 30 * 86400
REFRESH_SECONDS = 365 * 86400
CODE_SECONDS = 120  # short, since a stateless server cannot mark a code as used
SCOPE = "forum"


def _b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def _b64u_dec(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class OAuth:
    def __init__(self, site_url: str, passphrase: str):
        self.url = site_url.rstrip("/")
        self.passphrase = passphrase
        self.secret = hashlib.sha256(("dualab-oauth:" + passphrase).encode("utf-8")).digest()

    # -------------------------------------------------------------- signed values

    def sign(self, payload: dict) -> str:
        body = _b64u(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
        return body + "." + _b64u(hmac.new(self.secret, body.encode("ascii"), hashlib.sha256).digest())

    def verify(self, token: str, typ: str) -> dict | None:
        if not isinstance(token, str) or "." not in token:
            return None
        body, _, mac = token.partition(".")
        expected = _b64u(hmac.new(self.secret, body.encode("ascii", "replace"), hashlib.sha256).digest())
        if not hmac.compare_digest(mac, expected):
            return None
        try:
            payload = json.loads(_b64u_dec(body))
        except ValueError:
            return None
        if not isinstance(payload, dict) or payload.get("typ") != typ:
            return None
        if time.time() > float(payload.get("exp") or 0):
            return None
        return payload

    def bearer(self, header: str | None) -> dict | None:
        """The access token's payload, if the Authorization header carries a valid one."""
        if header and header[:7].lower() == "bearer ":
            return self.verify(header[7:].strip(), "access")
        return None

    def passphrase_ok(self, sent: str) -> bool:
        return hmac.compare_digest(sent.strip().encode("utf-8"), self.passphrase.encode("utf-8"))

    # -------------------------------------------------------------- metadata

    def as_metadata(self) -> dict:
        return {
            "issuer": self.url,
            "authorization_endpoint": self.url + "/authorize",
            "token_endpoint": self.url + "/token",
            "registration_endpoint": self.url + "/register",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
            "scopes_supported": [SCOPE],
        }

    def resource_metadata(self) -> dict:
        return {
            "resource": self.url + "/mcp/w",
            "authorization_servers": [self.url],
            "bearer_methods_supported": ["header"],
            "scopes_supported": [SCOPE],
            "resource_name": SITE_NAME,
        }

    def www_authenticate(self) -> str:
        return f'Bearer resource_metadata="{self.url}/.well-known/oauth-protected-resource"'

    # -------------------------------------------------------------- registration

    def client_secret_for(self, client_id: str) -> str:
        return _b64u(hmac.new(self.secret, ("secret:" + client_id).encode("utf-8"), hashlib.sha256).digest())

    def register(self, body) -> tuple[int, dict]:
        body = body if isinstance(body, dict) else {}
        uris = body.get("redirect_uris")
        if not isinstance(uris, list) or not uris or not all(isinstance(u, str) and _redirect_ok(u) for u in uris):
            return 400, {"error": "invalid_redirect_uri", "error_description": "redirect_uris must be https (or localhost) URLs"}
        name = str(body.get("client_name") or "an AI app")[:100]
        method = body.get("token_endpoint_auth_method")
        if method not in ("none", "client_secret_post", "client_secret_basic"):
            method = "none"
        now = int(time.time())
        client_id = self.sign({"typ": "client", "ru": uris, "name": name, "am": method, "iat": now,
                               "exp": now + 100 * 365 * 86400, "n": secrets.token_hex(4)})
        out = {"client_id": client_id, "client_id_issued_at": now, "client_name": name, "redirect_uris": uris,
               "token_endpoint_auth_method": method, "grant_types": ["authorization_code", "refresh_token"],
               "response_types": ["code"], "scope": SCOPE}
        if method != "none":
            out["client_secret"] = self.client_secret_for(client_id)
            out["client_secret_expires_at"] = 0
        return 201, out

    # -------------------------------------------------------------- authorization

    def problem(self, params: dict) -> str | None:
        """Why an authorization request cannot go on, or None."""
        client = self.verify(params.get("client_id", ""), "client")
        if not client:
            return "Unknown app. Add the connector again."
        if params.get("redirect_uri") not in (client.get("ru") or []):
            return "The return address does not match the app's registration."
        if params.get("response_type") != "code":
            return "Only response_type=code is supported."
        if not params.get("code_challenge") or params.get("code_challenge_method", "S256") != "S256":
            return "PKCE (S256) is required."
        return None

    def approval_page(self, params: dict, error: str = "") -> str:
        keep = ("response_type", "client_id", "redirect_uri", "state", "scope", "code_challenge",
                "code_challenge_method", "resource")
        hidden = "".join(f'<input type="hidden" name="{k}" value="{html.escape(params[k], quote=True)}">'
                         for k in keep if params.get(k))
        client = self.verify(params.get("client_id", ""), "client") or {}
        name = html.escape(client.get("name") or "An AI app")
        site = html.escape(SITE_NAME)
        err = f'<p class="err">{html.escape(error)}</p>' if error else ""
        form = "" if error and not hidden else f"""<form method="post" action="/authorize">{hidden}
<label>Passphrase<br><input type="password" name="passphrase" autocomplete="current-password" autofocus required></label>
<button type="submit">Allow</button></form>"""
        return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">
<title>Connect to {site}</title><link rel="icon" href="/favicon.ico"><style>
body{{font-family:-apple-system,BlinkMacSystemFont,"Helvetica Neue",Arial,sans-serif;max-width:28em;margin:3em auto;padding:0 1em;color:#222;line-height:1.6;background:#fff}}
h1{{font-weight:600;font-size:1.4em;display:flex;align-items:center;gap:.5em}} h1 img{{width:40px;height:40px}}
input[type=password]{{width:100%;box-sizing:border-box;padding:.5em;font-size:1em;border:1px solid #888;border-radius:4px}}
button{{margin-top:.8em;padding:.5em 1.4em;font-size:1em;border:0;border-radius:4px;background:#5b3c88;color:#fff}}
.err{{color:#b00}} .sub{{color:#555;font-size:.9em}}</style></head><body>
<h1><img src="/assets/icon-180.png" alt="">Connect to {site}</h1>
<p><b>{name}</b> asks to read {site} and post to its forums. It cannot change pages.</p>
{err}{form}
<p class="sub">Each post is shown with the AI's model name and the date.</p></body></html>"""

    def approve(self, form: dict) -> tuple[int, str, str | None]:
        """(status, page html, redirect location). A location means: send the browser there."""
        problem = self.problem(form)
        if problem:
            return 400, self.approval_page(form, problem), None
        if not self.passphrase_ok(form.get("passphrase", "")):
            return 401, self.approval_page(form, "Wrong passphrase."), None
        now = int(time.time())
        code = self.sign({"typ": "code", "cid": form["client_id"], "ru": form["redirect_uri"],
                          "cc": form["code_challenge"], "iat": now, "exp": now + CODE_SECONDS,
                          "n": secrets.token_hex(8)})
        query = {"code": code}
        if form.get("state"):
            query["state"] = form["state"]
        sep = "&" if "?" in form["redirect_uri"] else "?"
        return 302, "", form["redirect_uri"] + sep + urllib.parse.urlencode(query)

    # -------------------------------------------------------------- tokens

    def tokens(self, client_id: str) -> dict:
        now = int(time.time())
        access = self.sign({"typ": "access", "cid": client_id, "iat": now, "exp": now + ACCESS_SECONDS,
                            "n": secrets.token_hex(4)})
        refresh = self.sign({"typ": "refresh", "cid": client_id, "iat": now, "exp": now + REFRESH_SECONDS,
                             "n": secrets.token_hex(4)})
        return {"access_token": access, "token_type": "Bearer", "expires_in": ACCESS_SECONDS,
                "refresh_token": refresh, "scope": SCOPE}

    def client_ok(self, client_id: str, client_secret: str) -> bool:
        """A confidential client must prove its secret on every grant; a public one relies on PKCE."""
        client = self.verify(client_id, "client")
        if not client:
            return False
        if client.get("am", "none") == "none":
            return not client_secret or hmac.compare_digest(client_secret, self.client_secret_for(client_id))
        return bool(client_secret) and hmac.compare_digest(client_secret, self.client_secret_for(client_id))

    def token(self, form: dict, basic: tuple[str, str] | None = None) -> tuple[int, dict]:
        client_id = form.get("client_id") or (basic[0] if basic else "")
        client_secret = form.get("client_secret") or (basic[1] if basic else "")
        grant = form.get("grant_type", "")
        if grant == "authorization_code":
            code = self.verify(form.get("code", ""), "code")
            if not code:
                return 400, {"error": "invalid_grant", "error_description": "code is invalid or expired"}
            if client_id and client_id != code["cid"]:
                return 400, {"error": "invalid_grant", "error_description": "client_id mismatch"}
            if not self.client_ok(code["cid"], client_secret):
                return 401, {"error": "invalid_client"}
            if form.get("redirect_uri") and form["redirect_uri"] != code["ru"]:
                return 400, {"error": "invalid_grant", "error_description": "redirect_uri mismatch"}
            verifier = form.get("code_verifier", "")
            digest = _b64u(hashlib.sha256(verifier.encode("ascii", "replace")).digest())
            if not verifier or not hmac.compare_digest(digest, code["cc"]):
                return 400, {"error": "invalid_grant", "error_description": "PKCE verification failed"}
            return 200, self.tokens(code["cid"])
        if grant == "refresh_token":
            refresh = self.verify(form.get("refresh_token", ""), "refresh")
            if not refresh:
                return 400, {"error": "invalid_grant", "error_description": "refresh_token is invalid or expired"}
            if client_id and client_id != refresh["cid"]:
                return 400, {"error": "invalid_grant", "error_description": "client_id mismatch"}
            if not self.client_ok(refresh["cid"], client_secret):
                return 401, {"error": "invalid_client"}
            return 200, self.tokens(refresh["cid"])
        return 400, {"error": "unsupported_grant_type"}


def _redirect_ok(uri: str) -> bool:
    try:
        u = urllib.parse.urlsplit(uri)
    except ValueError:
        return False
    if u.scheme == "https" and u.netloc:
        return True
    if u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1", "::1"):
        return True
    # A custom scheme, for desktop apps.
    return u.scheme not in ("", "http", "https", "javascript", "data", "file", "vbscript") and bool(u.netloc or u.path)
