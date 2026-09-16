# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Who holds the port when a bind fails, and surviving a reload (server/mcp_server.py).

A bind that fails has more than one cause, and they need opposite advice. A foreign MCP server on
27182 is a real collision the user fixes in Preferences. Our OWN listener from the run half a second
ago is a reload artifact: the port frees itself, and a dialog about a Fusion preference points the
user at a setting that has nothing to do with it. So the failure path identifies the holder before
it says anything, and the bind itself retries first.

The reload case is also pinned end to end: a client connection outliving a stop must not stop the
next start from binding the same port.
"""

import errno
import json
import os
import socket
import urllib.request

import pytest

from conftest import load_mcp_server


@pytest.fixture
def mcp():
    return load_mcp_server()


def _free_port():
    """An ephemeral port nothing is listening on, so a test never touches the real 27182."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]
    finally:
        probe.close()


# -- classify_holder: the decision that picks the message ----------------------------------------

class TestClassifyHolder:
    def test_our_server_in_our_process_is_our_own_leftover(self, mcp):
        health = {"server": mcp.SERVER_NAME, "pid": 4242}

        assert mcp.classify_holder(health, our_pid=4242) == mcp.HOLDER_SELF_PROCESS

    def test_our_server_in_another_process_is_a_second_fusion(self, mcp):
        health = {"server": mcp.SERVER_NAME, "pid": 4242}

        assert mcp.classify_holder(health, our_pid=99) == mcp.HOLDER_OTHER_FUSION

    def test_our_server_with_no_pid_is_not_claimed_as_ours(self, mcp):
        # A build of the add-in whose /health predates the pid field: "another process" is the
        # honest read - claiming it as our own would suppress a warning we cannot justify.
        assert mcp.classify_holder({"server": mcp.SERVER_NAME}, our_pid=4242) == mcp.HOLDER_OTHER_FUSION

    def test_a_different_server_name_is_foreign(self, mcp):
        # What Fusion's built-in server reports - the one case that earns the Preferences dialog.
        health = {"server": "MCP HTTP Server", "pid": 4242}

        assert mcp.classify_holder(health, our_pid=4242) == mcp.HOLDER_FOREIGN

    @pytest.mark.parametrize("health", [None, "", [], {"nope": 1}])
    def test_no_usable_health_body_is_silent_not_foreign(self, mcp, health):
        # Nothing answered: sockets still winding down, or a non-HTTP listener. Calling that
        # "foreign" is what produced advice about a preference the user had already turned off.
        expected = mcp.HOLDER_FOREIGN if health == {"nope": 1} else mcp.HOLDER_SILENT
        assert mcp.classify_holder(health, our_pid=4242) == expected

    def test_identify_reports_silent_when_nothing_listens(self, mcp):
        assert mcp.identify_port_holder('127.0.0.1', _free_port(), timeout=0.5) == mcp.HOLDER_SILENT


# -- the bind path -------------------------------------------------------------------------------

class TestStartServerBindFailure:
    def test_retries_before_concluding_the_port_is_taken(self, mcp, monkeypatch):
        attempts = []

        def _always_in_use(*args, **kwargs):
            attempts.append(1)
            raise OSError(errno.EADDRINUSE, 'Address already in use')

        monkeypatch.setattr(mcp, 'ThreadedHTTPServer', _always_in_use)
        monkeypatch.setattr(mcp, 'BIND_RETRY_DELAY_S', 0)
        monkeypatch.setattr(mcp, 'identify_port_holder', lambda *a, **k: mcp.HOLDER_SELF_PROCESS)

        result = mcp.start_server('127.0.0.1', 27182)

        assert len(attempts) == mcp.BIND_RETRIES
        assert result["status"] == mcp.START_PORT_IN_USE
        assert result["holder"] == mcp.HOLDER_SELF_PROCESS

    def test_a_retry_that_succeeds_is_a_normal_start(self, mcp, monkeypatch):
        # The reload race: the first bind lands while the previous listener is still closing.
        real_server = mcp.ThreadedHTTPServer
        calls = []

        def _fails_once(address, handler_cls):
            calls.append(address)
            if len(calls) == 1:
                raise OSError(errno.EADDRINUSE, 'Address already in use')
            return real_server(address, handler_cls)

        monkeypatch.setattr(mcp, 'ThreadedHTTPServer', _fails_once)
        monkeypatch.setattr(mcp, 'BIND_RETRY_DELAY_S', 0)

        result = mcp.start_server('127.0.0.1', 0)
        try:
            assert result["status"] == mcp.START_OK
            assert len(calls) == 2
        finally:
            mcp.stop_server(result.get("http_server"), result.get("thread"))

    def test_a_non_bind_oserror_is_not_reported_as_a_port_conflict(self, mcp, monkeypatch):
        def _broken(*args, **kwargs):
            raise OSError(errno.EPERM, 'nope')

        monkeypatch.setattr(mcp, 'ThreadedHTTPServer', _broken)

        assert mcp.start_server('127.0.0.1', 27182)["status"] == mcp.START_ERROR


# -- reload: the port must come back ---------------------------------------------------------------

class TestPortReleasedOnStop:
    def test_reuse_address_is_on_everywhere_except_windows(self, mcp):
        # On POSIX the flag only clears TIME_WAIT; on Windows it would let a second socket take a
        # port another process is actively listening on, so it stays off there.
        assert mcp.ThreadedHTTPServer.allow_reuse_address == (os.name != 'nt')

    def test_the_same_port_rebinds_after_a_client_connection_outlives_the_stop(self, mcp):
        port = _free_port()
        first = mcp.start_server('127.0.0.1', port)
        assert first["status"] == mcp.START_OK

        # A live client connection is what leaves a socket winding down past the stop - the exact
        # shape of a reload while an MCP client is attached.
        client = socket.create_connection(('127.0.0.1', port), timeout=2)
        try:
            client.sendall(b'GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n')
            client.recv(1024)
            mcp.stop_server(first["http_server"], first["thread"])

            second = mcp.start_server('127.0.0.1', port)
            try:
                assert second["status"] == mcp.START_OK, second
            finally:
                mcp.stop_server(second.get("http_server"), second.get("thread"))
        finally:
            client.close()

    def test_port_is_free_tracks_the_listener(self, mcp):
        port = _free_port()
        assert mcp.port_is_free('127.0.0.1', port) is True

        result = mcp.start_server('127.0.0.1', port)
        try:
            assert mcp.port_is_free('127.0.0.1', port) is False
        finally:
            mcp.stop_server(result.get("http_server"), result.get("thread"))

        assert mcp.port_is_free('127.0.0.1', port) is True


# -- /health carries the identity the classification reads ------------------------------------------

class TestHealthIdentity:
    def test_health_reports_our_name_and_this_process(self, mcp):
        result = mcp.start_server('127.0.0.1', 0)
        assert result["status"] == mcp.START_OK
        port = result["http_server"].server_address[1]
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=2) as resp:
                body = json.loads(resp.read().decode('utf-8'))

            assert body["server"] == mcp.SERVER_NAME
            assert body["pid"] == os.getpid()
            # ...and that is exactly what makes a live self-probe read as our own instance.
            assert mcp.identify_port_holder('127.0.0.1', port) == mcp.HOLDER_SELF_PROCESS
            assert mcp.verify_ownership('127.0.0.1', port) == 'ours'
        finally:
            mcp.stop_server(result.get("http_server"), result.get("thread"))

    def test_ownership_is_unreachable_when_nothing_answers(self, mcp):
        assert mcp.verify_ownership('127.0.0.1', _free_port(), timeout=0.5) == 'unreachable'
