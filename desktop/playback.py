"""Native playback, persistent lyric cache and preload planning."""
import json
from contextlib import closing
import re
import sqlite3
import time

import server as backend
from lyric_consensus import valid_timeline


class LyricCache:
    def __init__(self, path):
        self.path = path

    def read(self, track, duration):
        if not self.path.is_file():
            return None
        try:
            with closing(sqlite3.connect(self.path, timeout=.2)) as db:
                row = db.execute("SELECT lyrics, source FROM timelines WHERE track = ?", (track,)).fetchone()
            if row:
                lines = json.loads(row[0])
                if valid_timeline(lines, duration):
                    return lines, row[1] + " · caché local"
        except (sqlite3.Error, ValueError, TypeError, AttributeError):
            pass
        return None

    def write(self, track, lines, source):
        payload = json.dumps(lines, ensure_ascii=False)
        if len(payload.encode("utf-8")) > 256_000:
            return
        try:
            with closing(sqlite3.connect(self.path, timeout=.2)) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS timelines (track TEXT PRIMARY KEY, lyrics TEXT, source TEXT)")
                db.execute("INSERT OR REPLACE INTO timelines VALUES (?, ?, ?)", (track, payload, source))
                db.execute("DELETE FROM timelines WHERE rowid NOT IN (SELECT rowid FROM timelines ORDER BY rowid DESC LIMIT 300)")
        except sqlite3.Error:
            pass


def read_guest_lyrics(path):
    with path.open(encoding="utf-8-sig") as file:
        text = file.read(256_001)
    if len(text) > 256_000:
        raise ValueError("El archivo LRC supera el límite de tamaño.")
    lines = backend.parse_local_lrc(text)
    if not valid_timeline(lines, 0) or lines[-1]["t"] > 86400:
        raise ValueError("El archivo no contiene una letra LRC con tiempos válidos.")
    meta = {}
    for key, name in (("ti", "title"), ("ar", "artist")):
        tag = re.search(rf"^\[{key}:[ \t]*([^\]\r\n]{{1,160}}?)[ \t]*\]", text, re.MULTILINE | re.IGNORECASE)
        if tag:
            meta[name] = tag.group(1)
    return lines, meta


def prepare_track(track, token, cache):
    if track.get("type") != "track":
        return dict(lyrics=[], lyrics_status="", tempo=120, beats=[], bars=[], sections=[],
                    rhythm_source="estimated", mood="party")
    lines, source = backend.fetch_native_lyrics(track, token, disk_cache=cache)
    rhythm = backend.enrich(track, token, include_lyrics=False)
    return dict(lyrics=lines, lyrics_status=source, tempo=rhythm["tempo"],
                beats=rhythm["beats"], bars=rhythm["bars"], sections=rhythm["sections"],
                rhythm_source=rhythm["rhythm_source"], mood=backend.detect_mood(track, rhythm["tempo"], lines))


def follow_spotify(stop, session, cache, publish, request_queue):
    generation = None
    track = None
    had_track = demo = False
    failures = 0
    retry_lyrics = next_queue = 0
    while not stop.is_set():
        revision, enabled = session()
        if revision != generation:
            generation = revision
            track = None
            had_track = demo = False
            failures = retry_lyrics = next_queue = 0
        if not enabled:
            stop.wait(.25)
            continue

        def emit(kind, **values):
            if session() == (revision, True):
                publish(dict(kind=kind, revision=revision, received_at=time.monotonic(), **values))

        delay = backend.MIN_FETCH
        try:
            credentials = backend.CLIENT_ID and backend.load_tokens()
            if not credentials and not had_track:
                emit("state", data=backend.demo_state())
                demo = True
                stop.wait(1)
                continue
            token = backend.access_token() if credentials else None
            player = backend.fetch_player(token, native=True) if token else {"error": "reconnect"}
            error = player.get("error")
            if error or not player:
                failures += 1
                delay = max(player.get("retry_after", 0), min(30, 2 ** min(failures, 5)))
                emit("playback_health", error=error or "budget")
            else:
                now = time.monotonic()
                item = player.get("item")
                if item:
                    info = backend.track_info(item)
                    tid = info["id"]
                    if tid != track or now >= retry_lyrics or failures:
                        if tid != track:
                            emit("loading", track=tid)
                        details = prepare_track(info, token, cache)
                        if session() != (revision, True):
                            continue
                        emit("state", data=dict(details, track=info, logged_in=True,
                                                is_playing=player["is_playing"], progress_ms=player["progress_ms"],
                                                position_at=player.get("position_at", now)))
                        retry_lyrics = now + 60 if not details["lyrics"] else float("inf")
                        if tid != track:
                            next_queue = 0
                        track, had_track = tid, True
                    else:
                        emit("clock", data=dict(track_id=track, is_playing=player["is_playing"],
                                                progress_ms=player["progress_ms"], position_at=player.get("position_at", now)))
                    if now >= next_queue:
                        request_queue(("queue", revision, track))
                        next_queue = now + 30
                elif track:
                    emit("playback_health", error="paused")
                elif demo or failures or retry_lyrics == 0:
                    emit("state", data=backend._empty_state())
                    retry_lyrics = float("inf")
                demo, failures = False, 0
        except Exception as exc:
            failures += 1
            delay = min(30, 2 ** min(failures, 5))
            emit("error", text="Spotify: " + str(exc)[:180])
        deadline = time.monotonic() + delay
        while session() == (revision, True) and time.monotonic() < deadline:
            if stop.wait(min(.25, max(0, deadline - time.monotonic()))):
                return


def upcoming(token):
    if not token or not backend.api_allow():
        return None
    code, data = backend.request("https://api.spotify.com/v1/me/player/queue",
                                 headers={"Authorization": "Bearer " + token}, timeout=3)
    if code != 200 or not isinstance(data, dict):
        return None
    return [backend.track_info(item) for item in (data.get("queue") or [])[:3]
            if isinstance(item, dict) and item.get("type") == "track"
            and re.fullmatch(r"[a-zA-Z0-9]{22}", item.get("id") or "")]
