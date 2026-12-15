import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from PySide6.QtCore import QCoreApplication

import server
from desktop.controller import Controller


class SpotifyAuth(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.tokens = self.folder / "token.json"
        self.config = self.folder / "config.json"
        self.saved_pkce = dict(server._pkce)
        self.saved_tokens_cache = dict(server._tokens_cache)
        self.saved_client_id = server.CLIENT_ID
        server._pkce.clear()
        server._tokens_cache.update({"data": None, "mtime": 0.0})
        self.patches = [
            patch.object(server, "TOKENS", str(self.tokens)),
            patch.object(server, "CONFIG", str(self.config)),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        server._pkce.clear()
        server._pkce.update(self.saved_pkce)
        server._tokens_cache.clear()
        server._tokens_cache.update(self.saved_tokens_cache)
        server.CLIENT_ID = self.saved_client_id
        self.tmp.cleanup()

    def get(self, port, path):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read().decode("utf-8", "replace")
        finally:
            connection.close()

    def start(self):
        srv = server.auth_server(server.Handler)
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv

    def login(self, port):
        status, headers, _ = self.get(port, "/login")
        self.assertEqual(status, 302)
        query = parse_qs(urlparse(headers["Location"]).query)
        return query

    def test_client_id_defaults_to_public_app_and_respects_config(self):
        self.assertEqual(server.load_client_id(), server.DEFAULT_CLIENT_ID)
        self.assertEqual(server.saved_client_id(), "")
        own = "a" * 32
        self.config.write_text(json.dumps({"client_id": own}), encoding="utf-8")
        self.assertEqual(server.load_client_id(), own)
        self.config.write_text("{no es json", encoding="utf-8")
        self.assertEqual(server.load_client_id(), server.DEFAULT_CLIENT_ID)
        self.config.write_text(json.dumps({"client_id": server.DEFAULT_CLIENT_ID}), encoding="utf-8")
        self.assertEqual(server.saved_client_id(), server.DEFAULT_CLIENT_ID)

    def test_pending_login_is_not_consumed_by_peek(self):
        server._pkce_store("state-1", "verifier-1", "client-a")
        self.assertEqual(server._pkce_peek("state-1"), ("verifier-1", "client-a"))
        self.assertEqual(server._pkce_peek("state-1"), ("verifier-1", "client-a"))
        server._pkce_drop("state-1")
        self.assertIsNone(server._pkce_peek("state-1"))

    def test_expired_pending_login_is_ignored(self):
        with patch.object(server, "PKCE_TTL", -1):
            server._pkce_store("old", "verifier", "client")
        self.assertIsNone(server._pkce_peek("old"))

    def test_auth_server_uses_a_system_assigned_port(self):
        srv = server.auth_server(server.Handler)
        try:
            port = srv.server_address[1]
            self.assertNotEqual(port, server.PORT)
            self.assertEqual(srv.redirect_uri, f"http://127.0.0.1:{port}/callback")
        finally:
            srv.server_close()

    def test_callback_keeps_state_after_failure_and_uses_login_client_id(self):
        own = "a" * 32
        server.CLIENT_ID = own
        srv = self.start()
        port = srv.server_address[1]
        query = self.login(port)
        self.assertEqual(query["client_id"], [own])
        self.assertEqual(query["redirect_uri"], [srv.redirect_uri])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        callback = f"/callback?code=code-1&state={query['state'][0]}"

        server.CLIENT_ID = "b" * 32
        with patch.object(server, "token_exchange", return_value=(0, "network")) as exchange, \
                patch.object(server.time, "sleep"):
            status, _, body = self.get(port, callback)
        self.assertEqual(status, 502)
        self.assertIn("Reintentar", body)
        self.assertEqual(exchange.call_count, 2)
        self.assertEqual(exchange.call_args.args[0]["client_id"], own)
        self.assertEqual(exchange.call_args.args[0]["redirect_uri"], srv.redirect_uri)

        success = {"access_token": "at", "refresh_token": "rt", "expires_in": 3600, "scope": "s"}
        with patch.object(server, "token_exchange", return_value=(200, success)) as exchange:
            status, headers, _ = self.get(port, callback)
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], "/")
        self.assertEqual(exchange.call_args.args[0]["client_id"], own)
        saved = json.loads(self.tokens.read_text(encoding="utf-8"))
        self.assertEqual((saved["access_token"], saved["refresh_token"], saved["client_id"]),
                         ("at", "rt", own))

        status, _, body = self.get(port, callback)
        self.assertEqual(status, 400)
        self.assertIn("caducado", body)

    def test_callback_retries_a_transient_error_and_succeeds(self):
        srv = self.start()
        port = srv.server_address[1]
        query = self.login(port)
        callback = f"/callback?code=code-2&state={query['state'][0]}"
        success = {"access_token": "at", "refresh_token": "rt", "expires_in": 3600, "scope": "s"}
        with patch.object(server, "token_exchange", side_effect=[(429, {"error": "rate_limit"}), (200, success)]) as exchange, \
                patch.object(server.time, "sleep"):
            status, headers, _ = self.get(port, callback)
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], "/")
        self.assertEqual(exchange.call_count, 2)
        self.assertTrue(self.tokens.exists())
        self.assertIsNone(server._pkce_peek(query["state"][0]))

    def test_refresh_uses_saved_client_id(self):
        self.tokens.write_text(json.dumps({
            "access_token": "old", "refresh_token": "rt", "expires_at": 0, "client_id": "own",
        }), encoding="utf-8")
        server.CLIENT_ID = "global"
        reply = (200, {"access_token": "new", "expires_in": 3600})
        with patch.object(server, "token_exchange", return_value=reply) as exchange:
            self.assertEqual(server.access_token(), "new")
        self.assertEqual(exchange.call_args.args[0]["client_id"], "own")
        saved = json.loads(self.tokens.read_text(encoding="utf-8"))
        self.assertEqual((saved["access_token"], saved["client_id"]), ("new", "own"))


class SpotifySettings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def test_connect_with_public_app_uses_system_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            config = folder / "config.json"
            saved = server.CLIENT_ID
            saved_pkce = dict(server._pkce)
            saved_cache = dict(server._tokens_cache)
            server._pkce.clear()
            server._tokens_cache.update({"data": None, "mtime": 0.0})
            try:
                with patch.object(server, "CONFIG", str(config)), \
                        patch.object(server, "TOKENS", str(folder / "token.json")), \
                        patch("desktop.controller.QDesktopServices.openUrl", return_value=True) as open_url:
                    server.CLIENT_ID = server.DEFAULT_CLIENT_ID
                    legacy_busy = server.port_in_use(server.PORT)
                    controller = Controller(folder / "native", smoke=True)
                    controller.timer.stop()
                    try:
                        controller.connectSpotify("")
                        self.assertEqual(controller.view["message"],
                                         "Se abrió el navegador. Acepta el acceso y vuelve a FIESTA.")
                        url = open_url.call_args.args[0].toString()
                        port = urlparse(url).port
                        self.assertNotEqual(port, server.PORT)
                        self.assertEqual(server.port_in_use(server.PORT), legacy_busy)
                        self.assertEqual(url, f"http://127.0.0.1:{port}/login")
                        self.assertFalse(config.exists())
                        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                        try:
                            connection.request("GET", "/login")
                            response = connection.getresponse()
                            location = response.getheader("Location")
                            response.read()
                        finally:
                            connection.close()
                        query = parse_qs(urlparse(location).query)
                        self.assertEqual(query["client_id"], [server.DEFAULT_CLIENT_ID])
                        self.assertEqual(query["redirect_uri"], [f"http://127.0.0.1:{port}/callback"])
                    finally:
                        controller.shutdown()
                        controller.deleteLater()
            finally:
                server.CLIENT_ID = saved
                server._pkce.clear()
                server._pkce.update(saved_pkce)
                server._tokens_cache.clear()
                server._tokens_cache.update(saved_cache)

    def test_reset_returns_to_public_app_and_preserves_old_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            config = folder / "config.json"
            tokens = folder / "token.json"
            own = "a" * 32
            config.write_text(json.dumps({"client_id": own}), encoding="utf-8")
            tokens.write_text(json.dumps({"access_token": "old", "refresh_token": "rt",
                                          "expires_at": 0}), encoding="utf-8")
            saved = server.CLIENT_ID
            saved_cache = dict(server._tokens_cache)
            server.CLIENT_ID = own
            server._tokens_cache.update({"data": None, "mtime": 0.0})
            try:
                with patch.object(server, "CONFIG", str(config)), \
                        patch.object(server, "TOKENS", str(tokens)):
                    controller = Controller(folder / "native", smoke=True)
                    controller.timer.stop()
                    try:
                        controller.set_view(clientConfigured=True)
                        controller.resetSpotifyClient()
                        self.assertEqual(json.loads(config.read_text(encoding="utf-8"))["client_id"],
                                         server.DEFAULT_CLIENT_ID)
                        self.assertFalse(controller.view["clientConfigured"])
                        self.assertEqual(server.CLIENT_ID, server.DEFAULT_CLIENT_ID)
                        self.assertEqual(json.loads(tokens.read_text(encoding="utf-8"))["client_id"], own)
                    finally:
                        controller.shutdown()
                        controller.deleteLater()
            finally:
                server.CLIENT_ID = saved
                server._tokens_cache.clear()
                server._tokens_cache.update(saved_cache)


if __name__ == "__main__":
    unittest.main()
