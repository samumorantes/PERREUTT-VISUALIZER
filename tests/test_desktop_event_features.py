import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QUrl

from desktop.controller import Controller
from desktop.event_mode import supervise, watchdog_enabled
from desktop.playback import LyricCache, follow_spotify
from desktop.version import release_update


class EventFeatures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name)
        self.controller = Controller(self.path / "native", smoke=True)
        self.controller.timer.stop()

    def tearDown(self):
        self.controller.shutdown()
        self.controller.deleteLater()
        self.tmp.cleanup()

    def test_guest_lrc_with_offset_stays_active_after_stale_spotify_result(self):
        lrc = self.path / "Fiesta.lrc"
        lrc.write_text("[offset:+250]\n[00:00.00]Primera línea\n[00:01.00]Segunda línea", encoding="utf-8")
        c = self.controller
        c.startGuest("Mi DJ", "Invitado", QUrl.fromLocalFile(str(lrc)))
        self.assertTrue(c.view["guest"])
        self.assertFalse(c.view["playing"])
        self.assertEqual([line["t"] for line in c.raw_lyrics], [.25, 1.25])
        c.receive(dict(kind="state", data=c.smoke_state(), revision=0, received_at=time.monotonic()))
        self.assertEqual(c.view["title"], "Mi DJ")
        c.syncGuest(True, 1.4)
        c.tick()
        self.assertEqual(c.lyric["text"], "Segunda línea")
        self.assertTrue(c.want_audio.is_set())
        c.returnSpotify()
        self.assertEqual(c.spotify_session(), (2, True))

    def test_settings_transfer_preserves_presets_and_calibration(self):
        c = self.controller
        c.setSetting("eventScreen", "Proyector")
        c.setSetting("offset", -125)
        c.savePreset("song")
        backup = self.path / "settings.json"
        url = QUrl.fromLocalFile(str(backup))
        c.exportSettings(url)
        before = json.loads(backup.read_text(encoding="utf-8"))
        self.assertEqual(set(before), {"settings", "tracks", "presets"})
        c.resetSettings()
        c.importSettings(url)
        self.assertEqual(c.settings["eventScreen"], "Proyector")
        self.assertEqual(c.calibration()["offset"], -125)
        self.assertIn("song:native-smoke", c.presets_store)
        backup.write_text('{"settings": []}', encoding="utf-8")
        c.importSettings(url)
        self.assertEqual(c.settings["eventScreen"], "Proyector")

    def test_lyric_cache_survives_restart_and_checks_duration(self):
        path = self.path / "lyrics.sqlite3"
        lines = [{"t": 5, "text": "Baila", "words": [{"t": 5, "end": 6, "text": "Baila"}]}]
        LyricCache(path).write("track1", lines, "Fuente A")
        cache = LyricCache(path)
        self.assertEqual(cache.read("track1", 6), (lines, "Fuente A · caché local"))
        self.assertIsNone(cache.read("track1", 1))

    def test_playback_retains_track_across_error_then_recovers(self):
        published = []
        requests = []
        player = {"is_playing": True, "progress_ms": 1500,
                  "item": {"id": "hello", "type": "track", "name": "Hola"}}

        class FakeStop:
            def is_set(self):
                return len(published) >= 4

            def wait(self, _):
                return self.is_set()

        tick = iter(range(1000))
        with (patch("desktop.playback.time.monotonic", side_effect=lambda: next(tick)),
              patch("desktop.playback.backend.CLIENT_ID", "client"),
              patch("desktop.playback.backend.load_tokens", return_value={"access_token": "token"}),
              patch("desktop.playback.backend.access_token", return_value="token"),
              patch("desktop.playback.backend.fetch_player", side_effect=[player, {"error": "offline"}, player]),
              patch("desktop.playback.prepare_track", return_value={"lyrics": [{"t": 1, "text": "Hola"}]})):
            follow_spotify(FakeStop(), lambda: (1, True), None, published.append, requests.append)
        self.assertEqual([packet["kind"] for packet in published],
                         ["loading", "state", "playback_health", "state"])
        self.assertEqual(published[-1]["data"]["track"]["id"], "hello")
        self.assertEqual(requests[0], ("queue", 1, "hello"))

    def test_watchdog_restarts_an_error_and_honors_a_clean_exit(self):
        (self.path / "desktop-settings.json").write_text(
            '{"settings": {"eventMode": true, "eventWatchdog": true}}', encoding="utf-8")
        self.assertTrue(watchdog_enabled(self.path))
        with (patch("desktop.event_mode.sys.argv", ["fiesta_desktop.py"]),
              patch("desktop.event_mode.subprocess.run") as launch,
              patch("desktop.event_mode.time.sleep") as wait):
            launch.side_effect = [type("Process", (), {"returncode": code})() for code in (1, 0)]
            self.assertEqual(supervise(self.path), 0)
            self.assertEqual(launch.call_count, 2)
            self.assertIn("--event-child", launch.call_args.args[0])
            wait.assert_called_once_with(2)

    def test_update_link_is_built_from_known_repo_and_matching_asset(self):
        asset = {"name": "FIESTA-Native-Setup-2.10.0.exe", "browser_download_url": "https://example.com/"}
        update = release_update({"tag_name": "v2.10.0", "assets": [asset]}, "win32", "AMD64")
        self.assertEqual(update["updateVersion"], "2.10.0")
        self.assertTrue(update["updateDownload"].startswith("https://github.com/samumorantes/"))
        self.assertEqual(release_update({"tag_name": "v2.6.1"}), {})
