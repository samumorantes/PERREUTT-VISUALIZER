import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from perreutt_lab.lab import Gate, Queue, build


class QueueRules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "queue.json"
        self.queue = Queue(self.path, limit=2, now=lambda: 100.0)

    def tearDown(self):
        self.tmp.cleanup()

    def test_tidy_defaults_and_empty_song(self):
        item, message = self.queue.add("  Ana   María ", "  La   vida  es  un carnaval ")
        self.assertEqual((item["name"], item["song"]), ("Ana María", "La vida es un carnaval"))
        self.assertEqual(item["at"], 100.0)
        self.assertFalse(item["played"])
        self.assertEqual(self.queue.add("", ""), (None, "Escribe qué canción quieres."))
        self.assertEqual(self.queue.add("", "   ")[0], None)
        self.assertEqual(self.queue.add(None, None)[0], None)
        self.assertEqual(self.queue.add("Luis", "x" * 200)[0]["song"], "x" * 96)
        anon = Queue(Path(self.tmp.name) / "anon.json", now=lambda: 100.0)
        self.assertEqual(anon.add("", "Otra")[0]["name"], "Anónimo")

    def test_duplicates_are_shared_not_repeated(self):
        first, _ = self.queue.add("Ana", "Baila conmigo")
        again, message = self.queue.add("Luis", "baila CONMIGO")
        self.assertEqual(again["id"], first["id"])
        self.assertIn("Ya está pedida", message)
        self.assertEqual(self.queue.snapshot()["pending"], 1)

    def test_cap_played_and_clear_keep_history(self):
        self.queue.add("Ana", "Uno")
        self.queue.add("Ana", "Dos")
        self.assertIsNone(self.queue.add("Ana", "Tres")[0])
        pending = self.queue.snapshot()["items"]
        self.assertEqual([i["song"] for i in pending], ["Uno", "Dos"])
        self.queue.set_played(pending[0]["id"], True)
        data = self.queue.snapshot()
        self.assertEqual([i["song"] for i in data["items"]], ["Dos"])
        self.assertEqual([i["song"] for i in data["played"]], ["Uno"])
        self.assertEqual(data["playedCount"], 1)
        self.queue.set_played(pending[0]["id"], False)
        self.assertEqual(len(self.queue.snapshot()["items"]), 2)
        self.queue.clear()
        data = self.queue.snapshot()
        self.assertEqual(data["items"], [])
        self.assertEqual(data["playedCount"], 0)
        self.queue.add("Ana", "Cuatro")


class Persistence(unittest.TestCase):
    def test_queue_survives_a_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "nested" / "queue.json"
            first = Queue(path)
            item, _ = first.add("Ana", "La vida es un carnaval")
            first.set_played(item["id"], True)
            first.add("Luis", "Ojos así")
            second = Queue(path)
            data = second.snapshot()
            self.assertEqual([i["song"] for i in data["items"]], ["Ojos así"])
            self.assertEqual([i["song"] for i in data["played"]], ["La vida es un carnaval"])
            self.assertEqual(second.add("Ana", "Ojos así")[0]["id"], data["items"][0]["id"])

    def test_votes_survive_restart_and_matching_requires_the_exact_recording(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "queue.json"
            queue = Queue(path)
            original, _ = queue.add("Ana", "La vida es un carnaval", "Célia Cruz")
            remix, _ = queue.add("Luis", "La vida es un carnaval (Remix)", "Celia Cruz")
            queue.vote(remix["id"], "192.168.1.40")
            queue = Queue(path)
            queue.vote(remix["id"], "192.168.1.40")
            row = queue.snapshot()["items"][0]
            self.assertEqual((row["id"], row["votes"]), (remix["id"], 1))
            self.assertNotIn("voters", row)
            queue.mark_track({"name": "La vida es un carnaval", "artist": "Celia Cruz"})
            self.assertEqual(queue.snapshot()["played"][0]["id"], original["id"])
            self.assertEqual(queue.snapshot()["pending"], 1)


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.server = build("127.0.0.1", 0, Path(cls.tmp.name) / "queue.json", pin="4321")
        cls.base = "http://127.0.0.1:%d" % cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def call(self, path, payload=None, headers=None):
        body = None if payload is None else json.dumps(payload).encode()
        request = urllib.request.Request(self.base + path, data=body,
                                         headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, response.read().decode(), response.headers
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode(), error.headers

    def test_pages_are_served_with_the_same_origin(self):
        for path, needle in (("/", "Pide tu canción"), ("/mesa", "La mesa"), ("/lab.css", "--pink")):
            status, text, headers = self.call(path)
            self.assertEqual(status, 200, path)
            self.assertIn(needle, text)
            self.assertEqual(headers["Cache-Control"], "no-store")
        for path in ("/assets/perreutt.svg", "/fonts/arcade.ttf", "/fonts/grotesk.ttf"):
            with urllib.request.urlopen(self.base + path, timeout=5) as response:
                self.assertEqual(response.status, 200, path)

    def test_request_host_pin_and_guest_limits(self):
        status, text, _ = self.call("/api/request", {"name": "Ana", "song": "  La vida  "})
        self.assertEqual(status, 200, text)
        data = json.loads(text)
        self.assertEqual(data["pending"], 1)
        self.assertEqual(data["items"][0]["song"], "La vida")
        self.assertEqual(self.call("/api/host", {"pin": "0000"})[0], 403)
        self.assertEqual(self.call("/api/host", {"pin": ""})[0], 403)
        status, text, _ = self.call("/api/host", {"pin": "4321"})
        self.assertEqual(status, 200)
        data = json.loads(text)
        self.assertTrue(data["url"].startswith("http://127.0.0.1:"))
        self.assertTrue(data["qr"] in ("",) or data["qr"].startswith("data:image/svg+xml;base64,"))
        item = data["items"][0]
        self.assertEqual(self.call("/api/host", {"pin": "4321", "op": "played", "id": item["id"]})[0], 200)
        status, text, _ = self.call("/api/queue")
        self.assertEqual(json.loads(text)["pending"], 0)
        self.assertEqual(self.call("/api/host", {"pin": "4321", "op": "undo", "id": item["id"]})[0], 200)
        self.assertEqual(json.loads(self.call("/api/queue")[1])["pending"], 1)
        self.call("/api/host", {"pin": "4321", "op": "remove", "id": item["id"]})
        self.assertEqual(json.loads(self.call("/api/queue")[1])["pending"], 0)

    def test_bad_json_and_unknown_routes(self):
        self.assertEqual(self.call("/api/request", ["not", "a", "dict"])[0], 400)
        self.assertEqual(self.call("/api/nada")[0], 404)
        request = urllib.request.Request(self.base + "/api/request", data=b"{{{",
                                         headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(error.exception.code, 400)

    def test_pin_rate_limit_and_browser_origin(self):
        with patch.object(self.server, "pin_gate", Gate(2, 60)):
            self.assertEqual(self.call("/api/host", {"pin": "0"}, {"Origin": "http://example.test"})[0], 403)
            self.assertEqual(self.call("/api/host", {"pin": "0"})[0], 403)
            self.assertEqual(self.call("/api/host", {"pin": "1"})[0], 403)
            self.assertEqual(self.call("/api/host", {"pin": "4321"})[0], 429)


if __name__ == "__main__":
    unittest.main()
