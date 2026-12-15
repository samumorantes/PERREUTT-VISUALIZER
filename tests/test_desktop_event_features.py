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

    def test_guest_uses_lrc_tags_and_restores_saved_track(self):
        lrc = self.path / "pista.lrc"
        lrc.write_text("[ti:Canción guardada]\n[ar:Artista LRC]\n[00:00.00]Primera línea\n[00:02.00]Segunda línea", encoding="utf-8")
        c = self.controller
        c.startGuest("", "", QUrl.fromLocalFile(str(lrc)))
        self.assertEqual(c.view["title"], "Canción guardada")
        self.assertEqual(c.view["artist"], "Artista LRC")
        self.assertEqual(c.settings["guestTitle"], "Canción guardada")
        self.assertEqual(c.settings["guestLrcPath"], str(lrc))
        self.assertEqual(Path(c.view["guestLrcUrl"].toLocalFile()), lrc)
        c.startGuest("Mi DJ", "", QUrl.fromLocalFile(str(lrc)))
        self.assertEqual(c.view["title"], "Mi DJ")
        self.assertEqual(c.view["artist"], "Artista LRC")
        c.smoke = False
        c.save()
        c.smoke = True
        restored = Controller(self.path / "native", smoke=True)
        restored.timer.stop()
        try:
            self.assertTrue(restored.settings["guestMode"])
            self.assertEqual(restored.settings["guestTitle"], "Mi DJ")
            self.assertFalse(restored.restoreGuest())
            self.assertTrue(restored.view["guest"])
            self.assertEqual(restored.view["title"], "Mi DJ")
            self.assertEqual(restored.view["artist"], "Artista LRC")
            self.assertEqual(restored.view["guestLrc"], "pista.lrc")
            self.assertEqual([line["text"] for line in restored.raw_lyrics], ["Primera línea", "Segunda línea"])
        finally:
            restored.shutdown()
            restored.deleteLater()

    def test_guest_restore_falls_back_without_lrc(self):
        lrc = self.path / "temporal.lrc"
        lrc.write_text("[00:00.00]Hola", encoding="utf-8")
        c = self.controller
        c.startGuest("Mi DJ", "Invitado", QUrl.fromLocalFile(str(lrc)))
        c.smoke = False
        c.save()
        c.smoke = True
        lrc.unlink()
        restored = Controller(self.path / "native", smoke=True)
        restored.timer.stop()
        try:
            self.assertTrue(restored.restoreGuest())
            self.assertTrue(restored.view["guest"])
            self.assertEqual(restored.view["title"], "Mi DJ")
            self.assertEqual(restored.view["artist"], "Invitado")
            self.assertEqual(restored.raw_lyrics, [])
            self.assertEqual(restored.settings["guestLrcPath"], "")
            self.assertIn("LRC", restored.view["message"])
        finally:
            restored.shutdown()
            restored.deleteLater()

    def test_guest_settings_round_trip_import(self):
        lrc = self.path / "importada.lrc"
        lrc.write_text("[ti:Título importado]\n[ar:Artista importado]\n[00:00.00]Hola\n[00:02.00]Adiós", encoding="utf-8")
        c = self.controller
        self.assertTrue(c.startGuest("", "", QUrl.fromLocalFile(str(lrc))))
        backup = self.path / "guest-settings.json"
        c.exportSettings(QUrl.fromLocalFile(str(backup)))
        other = Controller(self.path / "otro", smoke=True)
        other.timer.stop()
        try:
            other.importSettings(QUrl.fromLocalFile(str(backup)))
            self.assertTrue(other.view["guest"])
            self.assertTrue(other.settings["guestMode"])
            self.assertEqual(other.view["title"], "Título importado")
            self.assertEqual(other.view["artist"], "Artista importado")
            self.assertEqual(other.view["guestLrc"], "importada.lrc")
            self.assertEqual([line["text"] for line in other.raw_lyrics], ["Hola", "Adiós"])
            self.assertEqual(other.settings["guestLrcPath"], str(lrc))
            self.assertEqual(other.view["message"], "Ajustes, presets y calibraciones importados.")
        finally:
            other.shutdown()
            other.deleteLater()

    def test_guest_import_reports_missing_lrc(self):
        lrc = self.path / "perdida.lrc"
        lrc.write_text("[00:00.00]Hola", encoding="utf-8")
        c = self.controller
        c.startGuest("Sesión", "DJ", QUrl.fromLocalFile(str(lrc)))
        backup = self.path / "guest-missing.json"
        c.exportSettings(QUrl.fromLocalFile(str(backup)))
        lrc.unlink()
        other = Controller(self.path / "otro", smoke=True)
        other.timer.stop()
        try:
            other.importSettings(QUrl.fromLocalFile(str(backup)))
            self.assertTrue(other.view["guest"])
            self.assertEqual(other.view["title"], "Sesión")
            self.assertEqual(other.view["artist"], "DJ")
            self.assertEqual(other.raw_lyrics, [])
            self.assertIn("No se pudo cargar el LRC guardado", other.view["message"])
            self.assertIn("importados", other.view["message"])
        finally:
            other.shutdown()
            other.deleteLater()

    def test_invalid_guest_lrc_keeps_current_track(self):
        good = self.path / "bien.lrc"
        good.write_text("[00:00.00]Hola", encoding="utf-8")
        bad = self.path / "mal.lrc"
        bad.write_text("sin tiempos", encoding="utf-8")
        c = self.controller
        self.assertTrue(c.startGuest("Bien", "DJ", QUrl.fromLocalFile(str(good))))
        self.assertFalse(c.startGuest("Mal", "DJ", QUrl.fromLocalFile(str(bad))))
        self.assertTrue(c.view["guest"])
        self.assertEqual(c.view["title"], "Bien")
        self.assertIn("LRC", c.view["message"])

    def test_guest_nudge_shift_and_clear_keep_state(self):
        lrc = self.path / "ajuste.lrc"
        lrc.write_text("[ti:Título LRC]\n[ar:Artista LRC]\n[00:00.00]Primera\n[00:02.00]Segunda", encoding="utf-8")
        c = self.controller
        c.startGuest("", "", QUrl.fromLocalFile(str(lrc)))
        c.syncGuest(False, 2.1)
        c.tick()
        self.assertEqual(c.lyric["text"], "Segunda")
        c.syncGuest(c.view["playing"], max(0, c.position - .5))
        c.tick()
        self.assertEqual(c.lyric["text"], "Primera")
        self.assertFalse(c.view["playing"])
        c.syncGuest(True, c.position + .5)
        c.tick()
        self.assertTrue(c.view["playing"])
        self.assertEqual(c.lyric["text"], "Segunda")
        c.clearGuestLrc()
        c.tick()
        self.assertTrue(c.view["guest"])
        self.assertEqual(c.view["title"], "Título LRC")
        self.assertEqual(c.view["artist"], "Artista LRC")
        self.assertEqual(c.view["guestLrc"], "")
        self.assertEqual(c.raw_lyrics, [])
        self.assertEqual(c.settings["guestLrcPath"], "")
        self.assertTrue(c.view["playing"])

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
