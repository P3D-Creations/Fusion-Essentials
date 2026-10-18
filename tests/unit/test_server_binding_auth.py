# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Bind selection, the Origin gate, and optional bearer-token auth (server/mcp_server.py).

The server ships loopback-only and unauthenticated. Two independent opt-ins widen that - binding
every interface, and requiring a bearer token - and every guarantee they make is here:

  * only the boolean True widens the bind, so no odd settings value exposes the port by accident;
  * the Origin check (upstream's parsed scheme+host gate) does not relax when the bind widens
    (a remote MCP client sends no Origin; a remote browser page must still be refused);
  * with a token configured, every endpoint except /health answers 401 and leaks no tool surface,
    and the comparison is constant-time.

The HTTP class drives the real request handler (do_GET/do_POST) in memory - unit tests may not open
sockets - because the thing worth pinning is what a client gets back - a status code and a body -
not that a predicate returned False.

entry.py hosts the settings themselves and cannot be imported here (it needs the live Fusion add-in
host), so its contract is checked by parsing its source, the same way test_family_gating.py does.
"""

import io
import json
import os
import re
import types

import pytest

from conftest import load_mcp_server


@pytest.fixture
def mcp():
    """The real server module (mcp_server.py)."""
    return load_mcp_server()


# ── bind selection ──────────────────────────────────────────────────────────────────────────────

class TestSelectBindHost:
    def test_setting_off_binds_loopback(self, mcp):
        assert mcp.select_bind_host(False) == "127.0.0.1"

    def test_setting_on_binds_every_interface(self, mcp):
        assert mcp.select_bind_host(True) == "0.0.0.0"

    def test_missing_setting_value_binds_loopback(self, mcp):
        # a settings read that yields nothing must never widen the bind.
        assert mcp.select_bind_host(None) == mcp.HOST_LOOPBACK

    def test_truthy_non_boolean_does_not_widen_the_bind(self, mcp):
        # a hand-edited settings file can hold "false"/"true"/1; only a real True opens the port,
        # so the failure mode of a mangled value is the SAFE direction.
        for value in ("true", "false", 1, [1], {"default": True}):
            assert mcp.select_bind_host(value) == mcp.HOST_LOOPBACK, value


# ── the Origin gate (DNS-rebinding defense) ─────────────────────────────────────────────────────

def _fake_request(headers, auth_token=None):
    """The minimum of an MCPHandler instance the gate predicates read, so they can be called
    unbound without standing up a socket."""
    return types.SimpleNamespace(headers=headers, auth_token=auth_token)


class TestOriginGateDoesNotRelaxWithTheBind:
    def test_absent_origin_is_allowed(self, mcp):
        # CLI and remote MCP clients send no Origin at all - this is the case that must keep
        # working when the server binds every interface.
        assert mcp.MCPHandler._origin_ok(_fake_request({})) is True

    def test_remote_browser_origin_is_refused(self, mcp):
        assert mcp.MCPHandler._origin_ok(
            _fake_request({"Origin": "http://192.168.1.50:27182"})) is False

    @pytest.mark.parametrize("origin", [
        "http://127.0.0.1:37182", "http://localhost:3000", "http://[::1]:37182"])
    def test_same_machine_browser_origin_is_allowed(self, mcp, origin):
        assert mcp.MCPHandler._origin_ok(_fake_request({"Origin": origin})) is True

    @pytest.mark.parametrize("origin", [
        "http://127.0.0.1.example.com",     # LOOKALIKE: contains 127.0.0.1, resolves elsewhere
        "http://localhost.example.com",     # LOOKALIKE: contains localhost, resolves elsewhere
        "null",                             # a sandboxed iframe's origin - refused
        "https://evil.example.com",
    ])
    def test_lookalike_and_opaque_origins_are_refused_whatever_the_bind(self, mcp, origin):
        assert mcp.MCPHandler._origin_ok(_fake_request({"Origin": origin})) is False


# ── bearer token: the comparison ────────────────────────────────────────────────────────────────

class TestTokenMatches:
    def test_correct_bearer_token_matches(self, mcp):
        assert mcp.token_matches("s3cret", "Bearer s3cret") is True

    def test_scheme_is_case_insensitive(self, mcp):
        assert mcp.token_matches("s3cret", "bearer s3cret") is True
        assert mcp.token_matches("s3cret", "BEARER s3cret") is True

    def test_wrong_token_does_not_match(self, mcp):
        assert mcp.token_matches("s3cret", "Bearer s3cres") is False

    def test_token_without_the_bearer_scheme_does_not_match(self, mcp):
        assert mcp.token_matches("s3cret", "s3cret") is False
        assert mcp.token_matches("s3cret", "Basic s3cret") is False

    def test_absent_header_does_not_match(self, mcp):
        assert mcp.token_matches("s3cret", None) is False
        assert mcp.token_matches("s3cret", "") is False

    def test_empty_expected_token_is_never_a_wildcard(self, mcp):
        # reaching the comparison with no configured token means auth is misconfigured; refuse
        # rather than wave every caller through.
        assert mcp.token_matches("", "Bearer anything") is False
        assert mcp.token_matches(None, "Bearer anything") is False

    def test_comparison_is_constant_time(self, mcp, monkeypatch):
        # a byte-at-a-time == leaks the token one character at a time to a LAN attacker timing the
        # reply; the compare MUST go through hmac.compare_digest.
        seen = []

        def spy(a, b):
            seen.append((a, b))
            return a == b

        monkeypatch.setattr(mcp.hmac, "compare_digest", spy)
        assert mcp.token_matches("s3cret", "Bearer s3cret") is True
        assert seen == [("s3cret", "s3cret")]


class TestGenerateToken:
    def test_token_is_long_and_url_safe(self, mcp):
        token = mcp.generate_token()
        # secrets.token_urlsafe(32) renders 43 characters of the URL-safe base64 alphabet - long
        # enough to paste into a config, far too long to guess.
        assert len(token) >= 43
        assert re.fullmatch(r"[A-Za-z0-9_-]+", token), token

    def test_two_tokens_differ(self, mcp):
        assert mcp.generate_token() != mcp.generate_token()

    def test_fingerprint_identifies_without_revealing(self, mcp):
        token = mcp.generate_token()
        fingerprint = mcp.token_fingerprint(token)
        assert fingerprint.startswith(token[:4])
        assert token not in fingerprint
        assert str(len(token)) in fingerprint

    def test_fingerprint_of_no_token_is_none(self, mcp):
        assert mcp.token_fingerprint("") == "none"


# ── bearer token: what a real HTTP client gets ──────────────────────────────────────────────────

TOKEN = "test-token-value"


def _tool_item(name="probe_get"):
    """A synthetic read tool, so a served tools/list has something a leak test can look for."""
    from mcpServer.mcp_primitives.item import Item
    from mcpServer.mcp_primitives.tool import Tool

    tool = Tool.create_simple(name=name, description="synthetic test tool").strict_schema()
    return Item.create_tool_item(
        tool=tool, handler=lambda **kw: {"content": [{"type": "text", "text": "ok"}],
                                         "isError": False})


class _Exchange:
    """One HTTP exchange driven through the REAL MCPHandler methods, in memory.

    Unit tests may not open sockets (conftest's transport guard), so the handler's do_GET/do_POST
    run unbound against this object: it carries the request (path, headers, body) and records the
    response (status, headers, body) exactly as BaseHTTPRequestHandler would have sent them.
    """

    def __init__(self, server, auth_token, path, method, token):
        self.mcp_server, self.auth_token, self.path = server, auth_token, path
        body = b""
        if method == "POST":
            body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()
        self.headers = {"Content-Length": str(len(body)), "Content-Type": "application/json"}
        if token is not None:
            self.headers["Authorization"] = token
        self.rfile, self.wfile = io.BytesIO(body), io.BytesIO()
        self.status, self.sent_headers = None, {}

    def send_response(self, code, message=None):
        self.status = code

    def send_error(self, code, message=None):
        self.status = code

    def send_header(self, name, value):
        self.sent_headers[name] = value

    def end_headers(self):
        pass

    def _origin_ok(self):
        return True

    def _send_json(self, data, status=200):
        return MCP_HANDLER._send_json(self, data, status)


MCP_HANDLER = None


@pytest.fixture
def serve(mcp):
    """A factory for a real SimpleMCPServer (one read tool) with or without a bearer token."""
    global MCP_HANDLER
    MCP_HANDLER = mcp.MCPHandler

    def _start(auth_token=None):
        server = mcp.SimpleMCPServer()
        server.register(_tool_item())
        return server, auth_token

    return _start


def _request(served, path="/mcp", token=None, method="POST"):
    """(status, body_text) for one exchange through the real handler."""
    server, auth_token = served
    exchange = _Exchange(server, auth_token, path, method, token)
    (MCP_HANDLER.do_POST if method == "POST" else MCP_HANDLER.do_GET)(exchange)
    return exchange.status, exchange.wfile.getvalue().decode()


class TestBearerAuthOverHttp:
    def test_no_token_configured_serves_every_caller(self, serve):
        status, body = _request(serve())
        assert status == 200
        assert "probe_get" in body

    def test_missing_header_is_401(self, serve):
        status, _ = _request(serve(auth_token=TOKEN))
        assert status == 401

    def test_wrong_token_is_401(self, serve):
        status, _ = _request(serve(auth_token=TOKEN), token="Bearer wrong-token-value")
        assert status == 401

    def test_correct_token_is_served(self, serve):
        status, body = _request(serve(auth_token=TOKEN), token=f"Bearer {TOKEN}")
        assert status == 200
        assert "probe_get" in body

    def test_401_body_is_a_json_rpc_error_that_leaks_no_tool_surface(self, serve):
        status, body = _request(serve(auth_token=TOKEN))
        assert status == 401
        payload = json.loads(body)
        assert payload["error"]["code"] == -32001
        assert "Bearer" in payload["error"]["message"]
        # nothing about what this server can do reaches an unauthenticated caller.
        assert "probe_get" not in body
        assert "Fusion" not in body

    def test_tools_listing_endpoint_is_also_gated(self, serve):
        served = serve(auth_token=TOKEN)
        status, body = _request(served, path="/tools", method="GET")
        assert status == 401
        assert "probe_get" not in body
        status, body = _request(served, path="/tools", method="GET", token=f"Bearer {TOKEN}")
        assert status == 200
        assert "probe_get" in body

    def test_health_stays_reachable_without_a_token_but_is_lean(self, serve):
        # Liveness for pollers - but nothing that addresses a session reaches an unauthenticated
        # caller.
        status, body = _request(serve(auth_token=TOKEN), path="/health", method="GET")
        assert status == 200
        payload = json.loads(body)
        assert payload["status"] == "healthy"
        assert "session_id" not in payload and "attestation" not in payload
        assert "fusion" in payload

    def test_health_with_the_token_is_the_full_row(self, serve):
        status, body = _request(serve(auth_token=TOKEN), path="/health", method="GET",
                                token=f"Bearer {TOKEN}")
        assert status == 200
        assert "session_id" in json.loads(body)


# ── entry.py's settings contract (source-parsed; entry.py cannot be imported here) ──────────────

_ENTRY_SRC = os.path.join("commands", "mcpServer", "entry.py")


def _entry_source():
    with open(_ENTRY_SRC, encoding="utf-8") as f:
        return f.read()


class TestEntrySettingsContract:
    @pytest.mark.parametrize("key", ["_BIND_ALL_KEY", "_REQUIRE_TOKEN_KEY"])
    def test_network_settings_default_to_off(self, key):
        m = re.search(r'%s:\s*\{[^}]*"default"\s*:\s*(True|False)' % key, _entry_source())
        assert m, f"{key} block not found in entry.py"
        assert m.group(1) == "False", f"{key} must ship OFF - the safe posture is loopback, no auth"

    def test_no_token_value_is_committed(self):
        m = re.search(r'_TOKEN_KEY:\s*\{[^}]*"default"\s*:\s*"([^"]*)"', _entry_source())
        assert m, "_TOKEN_KEY block not found in entry.py"
        assert m.group(1) == "", "a real bearer token must never be committed - ship it empty"

    def test_bind_selection_goes_through_the_tested_helper(self):
        src = _entry_source()
        assert "mcp_server.select_bind_host(_setting(_BIND_ALL_KEY, False) is True)" in src, (
            "entry.py must select its bind address through mcp_server.select_bind_host, not a "
            "hand-rolled conditional this suite cannot reach")
        assert "mcp_server.start_server(bind_host, port" in src, (
            "entry.py must serve on the SELECTED host, not the loopback constant")

    def test_listener_probe_targets_loopback_and_carries_the_token(self):
        # a 0.0.0.0 bind accepts loopback connections; 0.0.0.0 is not an address to connect TO, so
        # probing the bind address would break the self-check exactly when it matters. With auth
        # on, the probe must present the token or its own server answers 401.
        assert "mcp_server.identify_listener(HOST, port, auth_token=auth_token)" in _entry_source()
        assert "HOST = endpoint.HOST" in _entry_source()

    def test_token_is_generated_by_the_server_module_and_persisted(self):
        src = _entry_source()
        assert "mcp_server.generate_token()" in src, (
            "entry.py must mint tokens with mcp_server.generate_token (secrets-backed), never a "
            "hand-rolled or user-invented string")
        assert "shared_state.save_settings(SETTINGS_ID, settings)" in src, (
            "a generated token must be saved, or the next reload mints a different one and every "
            "configured client breaks")

    def test_refuses_to_start_unauthenticated_when_a_token_was_required(self):
        src = _entry_source()
        assert "refusing to start the server unauthenticated" in src, (
            "when the token setting is on but no token exists, entry.start must refuse - serving "
            "anyway is a silent downgrade to no authentication")

    def test_non_loopback_bind_warns_through_text_commands(self):
        src = _entry_source()
        assert "status_log.network_exposed(bind_host, port, len(items), bool(auth_token))" in src


# ── the warning lines themselves ────────────────────────────────────────────────────────────────

@pytest.fixture
def captured_lines(mcp, monkeypatch):
    """status_log with its Text Commands writer replaced by a list."""
    lines = []
    monkeypatch.setattr(mcp.status_log, "_write", lines.append)
    return lines


class TestNetworkExposureWarning:
    def test_unauthenticated_bind_names_the_risk_and_the_fix(self, mcp, captured_lines):
        mcp.status_log.network_exposed("0.0.0.0", 27182, 140, False)
        text = "\n".join(captured_lines)
        assert "0.0.0.0:27182" in text
        assert "NO AUTHENTICATION" in text
        assert "140" in text                       # the blast radius, in tools
        assert "firewall" in text
        assert "Require bearer token" in text      # the remedy, named exactly as the setting

    def test_authenticated_bind_still_recommends_a_firewall(self, mcp, captured_lines):
        mcp.status_log.network_exposed("0.0.0.0", 27182, 140, True)
        text = "\n".join(captured_lines)
        assert "NO AUTHENTICATION" not in text
        assert "firewall" in text

    def test_a_generated_token_is_printed_once_in_full(self, mcp, captured_lines):
        mcp.status_log.auth_token_generated("abc123")
        assert any("abc123" in line for line in captured_lines)

    def test_a_loaded_token_is_reported_only_by_fingerprint(self, mcp, captured_lines):
        token = mcp.generate_token()
        mcp.status_log.auth_required(mcp.token_fingerprint(token))
        text = "\n".join(captured_lines)
        assert token not in text
        assert "Authorization: Bearer" in text

    def test_every_status_line_is_pure_ascii(self, mcp, captured_lines):
        # these lines cross into Fusion's Text Commands palette; a smart dash renders as mojibake.
        mcp.status_log.network_exposed("0.0.0.0", 27182, 140, False)
        mcp.status_log.network_exposed("0.0.0.0", 27182, 140, True)
        mcp.status_log.auth_required("abcd... (43 chars)")
        mcp.status_log.auth_token_generated("abc123")
        assert captured_lines, "the calls above must each write a Text Commands line"
        for line in captured_lines:
            assert line.isascii(), line
