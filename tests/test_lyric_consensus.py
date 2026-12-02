import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication

import server
from desktop.controller import Controller
from lyric_consensus import Candidate, recording_match, select_timeline


PHRASES = ("Una noche despierta", "Las luces tienen ritmo", "Ahora cambia el ritmo", "Baila hasta la mañana")


def candidate(name, origin, offset=0, timed=True):
    return Candidate(name, origin, [{"t": i * 3 + offset, "text": text}
                                    for i, text in enumerate(PHRASES)], timed)


class LyricConsensusTests(unittest.TestCase):
    def test_agreement_beats_a_shifted_source_and_preserves_word_times(self):
        shifted = candidate("Spicy Lyrics", "spicy", offset=4)
        lrclib = candidate("LRCLIB", "lrclib", offset=.1)
        netease = candidate("NetEase", "netease", offset=.2)
        netease.lines[0]["words"] = [{"t": .2, "end": .4, "text": "Una"}]
        netease.lines[1:2] = [dict(t=3.2, text="Las luces"), dict(t=4.8, text="tienen ritmo")]
        lines, source = select_timeline([shifted, lrclib, netease], 30)
        self.assertEqual(lines, netease.lines)
        self.assertEqual(source, "NetEase · 2 fuentes coinciden")

    def test_same_upstream_and_text_only_do_not_corroborate_times(self):
        spicy = server._catalog_candidate("Spicy Lyrics", "spicy", [dict(line, src="Spotify")
                                           for line in candidate("", "").lines])
        spotify = candidate("Spotify", "spotify")
        plain = candidate("lyrics.ovh", "ovh", timed=False)
        self.assertIn("1 fuente", select_timeline([spicy, spotify, plain], 30)[1])
        self.assertEqual(select_timeline([plain], 30)[0], [])

    def test_metadata_excludes_original_and_mismatched_remix_duration(self):
        track = dict(name="La Fiesta (DJ Remix)", artist="Artista", album="Singles", duration_ms=216200)
        original = dict(trackName="La Fiesta", artistName="Artista", albumName="Singles", duration=216)
        remix = dict(original, trackName="La Fiesta - DJ Remix")
        self.assertIsNone(recording_match(track, original))
        self.assertIsNone(recording_match(track, dict(remix, duration=214 - 1)))
        self.assertIsNotNone(recording_match(track, remix))
        album_only = dict(track, name="La Fiesta", album="DJ Remix")
        self.assertIsNone(recording_match(album_only, original))

    def test_lrclib_search_rejects_an_original_with_corrections(self):
        track = dict(name="La Fiesta (Remix)", artist="Artista", album="Mixes", duration_ms=220000)
        original = dict(trackName="La Fiesta", artistName="Artista", albumName="Mixes",
                        duration=220, syncedLyrics="[00:02.00] La original (Coro)")
        valid = dict(original, trackName="La Fiesta (Remix)", syncedLyrics="[00:04.00] Otra entrada")
        with patch.object(server, "request", side_effect=[(404, {}), (200, [original, valid])]):
            self.assertEqual(server._lrclib_candidate(track).lines[0]["t"], 4)

    def test_local_lrc_is_bound_to_id_and_used_without_network(self):
        track_id = "R" * 22
        with tempfile.TemporaryDirectory() as temp, patch.object(server, "BASE", temp):
            folder = Path(temp) / "lyrics"
            folder.mkdir()
            (folder / f"{track_id}.lrc").write_text("[offset:+250]\n[00:01.00] Entrada nueva", encoding="utf-8")
            with patch.object(server, "request") as request:
                lines, source = server.fetch_native_lyrics(dict(id=track_id, duration_ms=30000), None)
                self.assertEqual(lines[0]["t"], 1.25)
                self.assertEqual(source, "LRC local")
                request.assert_not_called()

    def test_native_state_uses_new_sources_and_lyrics_begin_before_seven_seconds(self):
        app = QCoreApplication.instance() or QCoreApplication([])
        track = dict(id="example", name="Canción", duration_ms=30000)
        player = dict(item=track, progress_ms=1500, is_playing=False)
        rhythm = dict(tempo=120, beats=[], sections=[], bars=[], rhythm_source="estimated")
        line = dict(t=1., text="Esta es una frase larga con su tiempo exacto")
        with (patch.object(server, "CLIENT_ID", "client"), patch.object(server, "load_tokens", return_value=True),
              patch.object(server, "access_token", return_value="token"), patch.object(server, "api_allow", return_value=True),
              patch.object(server, "fetch_player", return_value=player), patch.object(server, "enrich", return_value=rhythm),
              patch.object(server, "_native_player_cache", {}),
              patch.object(server, "fetch_native_lyrics", return_value=([line], "LRCLIB · 1 fuente de tiempos")),
              patch.object(server, "fetch_lyrics") as legacy):
            state = server.build_state(force=True, native=True)
            legacy.assert_not_called()
        with tempfile.TemporaryDirectory() as temp:
            controller = Controller(temp, smoke=True)
            controller.timer.stop()
            try:
                controller.receive(dict(kind="state", data=state, received_at=time.monotonic()))
                controller.tick()
                self.assertEqual([x["text"] for x in controller.state["lyrics"]],
                                 ["Esta es una frase", "larga con su tiempo", "exacto"])
                self.assertEqual(controller.raw_lyrics, [line])
                self.assertEqual(controller.lyric["text"], "Esta es una frase")
                self.assertFalse(controller.lyric["title"])
            finally:
                controller.shutdown()
                controller.deleteLater()
