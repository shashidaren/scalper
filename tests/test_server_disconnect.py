"""Regression tests for harmless client disconnects during HTTP responses."""
import sys

from gold_bot.server import Handler, QuietThreadingHTTPServer


class _DisconnectingWriter:
    def write(self, _data):
        raise BrokenPipeError("client disconnected")


class _FakeHandler:
    def __init__(self):
        self.wfile = _DisconnectingWriter()
        self.headers_written = []

    def send_response(self, status):
        self.status = status

    def send_header(self, name, value):
        self.headers_written.append((name, value))

    def end_headers(self):
        pass


class TestResponseWriter:
    def test_json_swallows_client_disconnect(self):
        handler = _FakeHandler()
        Handler._json(handler, {"ok": True})

    def test_text_swallows_client_disconnect(self):
        handler = _FakeHandler()
        Handler._text(handler, "ok")


def test_server_suppresses_only_disconnect_errors(monkeypatch):
    server = object.__new__(QuietThreadingHTTPServer)
    monkeypatch.setattr(sys, "exc_info", lambda: (Exception, BrokenPipeError(), None))
    server.handle_error(None, None)

    called = []
    monkeypatch.setattr(sys, "exc_info", lambda: (Exception, ValueError("bad"), None))
    monkeypatch.setattr(QuietThreadingHTTPServer.__mro__[1], "handle_error",
                        lambda self, request, address: called.append(True))
    server.handle_error(None, None)
    assert called == [True]
