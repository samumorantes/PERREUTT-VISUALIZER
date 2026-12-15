"""Native UI bridge. All network/audio work stays outside the GUI thread."""
import bisect
import base64
from collections import Counter
import copy
import hashlib
import json
import math
from pathlib import Path
import queue
import re
import random
import threading
import tempfile
import time
import urllib.parse
import sys

from PySide6.QtCore import QObject, Property, QTimer, Signal, Slot, QUrl, QBuffer, QIODevice
from PySide6.QtGui import QDesktopServices, QImage, QColor, QGuiApplication

import server as backend
from percussion import classify_genres, LoopbackService
from desktop.timing import PlaybackClock, PulseScheduler, PALETTE, PROFILES, active_line, word_groups
from desktop.translation import TranslationWorker, translation_key
from desktop.local_translation import MODELS
from desktop.playback import LyricCache, follow_spotify, prepare_track, upcoming, read_guest_lyrics
from desktop.event_mode import set_autostart
from desktop.version import LATEST, VERSION, release_update
from perreutt_lab import lab


from desktop.preferences import (DEFAULTS, RANGES, ENUMS, THEMES, PALETTES, DARK_DEEP, GENRE_VISUAL_PRESETS,
                                 PRESET_KEYS, clean_setting, clean_calibration, read_preferences, validate,
                                 preset_keys, find_preset, is_special, egg_kind, random_palette)


# Separate from the web server's full-band detector.
loopback = LoopbackService(active_bands=(0, 2))


class Controller(QObject):
    viewChanged = Signal()
    lyricChanged = Signal()
    settingsChanged = Signal()
    positionChanged = Signal()
    pulse = Signal(float, float, str, bool)
    clearPulse = Signal()
    openSecond = Signal()
    transitionRequested = Signal(str)
    dropRequested = Signal()
    presetsChanged = Signal()
    incoming = Signal(object)

    def __init__(self, data_dir, smoke=False, imported=False):
        super().__init__()
        self.smoke = smoke
        self.path = Path(data_dir) / "desktop-settings.json"
        self._settings = copy.deepcopy(DEFAULTS)
        self.track_settings = {}
        self.presets_store = {}
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                saved = {key: value for key, value in saved.items() if isinstance(value, dict)}
            settings, self.track_settings, self.presets_store = read_preferences(saved)
            self._settings.update(settings)
        except (OSError, ValueError):
            pass
        self.base_settings = copy.deepcopy(self._settings)
        self.active_preset = ""
        self.cover_palette = list(DEFAULTS["customPalCols"])
        self.special_track = False
        self.raw_lyrics = []
        self.color_cursor = 0
        self.section_cursor = -1
        self.loaded_track = None
        self.loading_track = False
        self.render_displays = set()
        self.covered_displays = set()
        self.painted_displays = set()
        self.pending_state = None
        self.transition_target = None
        self.transition_started = 0.
        self.pending_since = 0.
        self.applying_transition = False
        self.signed_out = False
        self.playback_revision = 0
        self.lyric_cache = LyricCache(self.path.with_name("lyrics.sqlite3"))
        self.next_lyrics = []
        self.next_track_id = ""
        self.lab_server = None
        self.lab_track = None
        self.logout_pending = False
        saved_client = backend.saved_client_id()
        saved_guest_lrc = self._settings.get("guestLrcPath") or ""
        guest_lrc_url = QUrl.fromLocalFile(saved_guest_lrc) if saved_guest_lrc and Path(saved_guest_lrc).is_file() else QUrl()
        self._view = dict(title="FIESTA", artist="Aplicación nativa · GPU", cover="", playing=False,
                          status="Conectando con Spotify…", genre="Sin clasificar", genreKey="auto",
                          genreOrigin="", audio="Esperando reproducción", duration=0.0, chill=False,
                          queue="", offset=0.0, bpm=0.0, demo=False, message="", loggedIn=False,
                          palette=self.cover_palette, preset="", qrImage="", qrUrl="", qualityScale=1.0,
                          nextCover="", guest=False, guestLrc="", guestLrcUrl=guest_lrc_url, labUrl="", labQr="", labQueue=[],
                          clientConfigured=bool(saved_client) and saved_client != backend.DEFAULT_CLIENT_ID and not smoke,
                          credentialsImported=imported,
                          version=VERSION, updateVersion="", updatePage="", updateDownload="", updateStatus="",
                          screens=[], windowsHost=sys.platform == "win32", autostart=False, eventStatus="",
                          performance="", lyricSource="", special=False, thresholdStatus="",
                          transitionPhase="", transitionSerial=0, transitionKind="none", pendingCover="",
                          translationEngine="Local ES → FR / EN · otras combinaciones en línea")
        self._lyric = dict(text="FIESTA", back="", groups=[], translated="", translationStatus="", title=True, egg="", start=0.0)
        self._position = 0.0
        self.clock = PlaybackClock()
        self.scheduler = PulseScheduler()
        self.state = {}
        self.line_index = -99
        self.line_key = None
        self.grid_cursor = -1
        self.last_position_emit = 0
        self.taps = []
        self.translation_active = False
        self.translation_cache = {}
        self.evidence = {"genre": "unknown", "source": "unknown"}
        self.stop = threading.Event()
        self.want_audio = threading.Event()
        self.jobs = queue.Queue(maxsize=16)
        self.preload_jobs = queue.Queue(maxsize=1)
        self.windows_active = True
        self.incoming.connect(self.receive)
        self.translator = TranslationWorker(Path(data_dir) / "translations.sqlite3", backend.request, self.incoming.emit)
        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.timeout.connect(self.save)
        self.timer = QTimer(self)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self.tick)
        self.timer.start()
        self.lab_timer = QTimer(self)
        self.lab_timer.setInterval(1200)
        self.lab_timer.timeout.connect(self.refresh_lab)
        if smoke:
            self._settings.update(mood="chill", source="grid")
            self.base_settings.update(mood="chill", source="grid")
            self.receive({"kind": "state", "data": self.smoke_state(), "received_at": time.monotonic()})
        else:
            if self._settings["guestMode"]:
                self.restoreGuest()
            for target in (self.playback_worker, self.audio_worker, self.job_worker, self.preload_worker, self.translator.run):
                threading.Thread(target=target, daemon=True).start()
            QTimer.singleShot(20000, self, self.checkUpdate)

    clean_setting = staticmethod(clean_setting)

    def set_render_displays(self, displays):
        self.render_displays = set(displays)
        self.advance_transition()

    def begin_track_transition(self, target):
        self.transition_target = target
        self.pending_state = None
        self.covered_displays.clear()
        self.painted_displays.clear()
        self.loading_track = True
        self.translator.submit([])
        self.transition_started = time.monotonic()
        self.clock.update(self.clock.read(), False, self.clock.track)
        self.scheduler.reset(self.transition_started)
        self.want_audio.clear()
        self.clearPulse.emit()
        self.set_view(playing=False, transitionPhase="covering", pendingCover="",
                      transitionSerial=self._view["transitionSerial"]+1,
                      transitionKind="none" if self._settings["reducedMotion"] else self._settings["transition"])

    @Slot(str, int, str)
    def transitionFrame(self, display, serial, phase):
        # Acknowledge actual rendered frames, not a timer guessing GPU progress.
        if serial != self._view["transitionSerial"] or phase != self._view["transitionPhase"]:
            return
        if phase == "covering":
            self.covered_displays.add(display)
        elif phase == "painted":
            self.painted_displays.add(display)
        self.advance_transition()

    def advance_transition(self):
        phase = self._view["transitionPhase"]
        if phase == "covering" and self.pending_state and self.render_displays <= self.covered_displays:
            packet, self.pending_state = self.pending_state, None
            self.applying_transition = True
            try:
                self.receive(packet)
                self.tick()  # Update lyrics/clock while every display is covered.
            finally:
                self.applying_transition = False
            self.painted_displays.clear()
            self.set_view(transitionPhase="painted")
            if not self.render_displays:
                self.advance_transition()
        elif phase == "painted" and self.render_displays <= self.painted_displays:
            self.transition_target = None
            self.set_view(transitionPhase="", pendingCover="")

    def cancel_track_transition(self):
        self.pending_state = None
        self.transition_target = None
        self.loading_track = False
        self.set_view(transitionPhase="", pendingCover="")

    @Property("QVariantMap", notify=viewChanged)
    def view(self):
        return self._view

    @Property("QVariantMap", notify=lyricChanged)
    def lyric(self):
        return self._lyric

    @Property("QVariantMap", notify=settingsChanged)
    def settings(self):
        return self._settings

    @Property("QVariantList", notify=presetsChanged)
    def presets(self):
        return [{"key": k, "label": k, "active": k == self.active_preset}
                for k in sorted(self.presets_store)]

    @Property(str, notify=presetsChanged)
    def presetSummary(self):
        return json.dumps(self.presets_store, ensure_ascii=False, indent=2)

    @Property("QVariantList", notify=settingsChanged)
    def genreStyles(self):
        return [dict(key=key, name=recipe["name"], description=recipe["description"],
                     colors=recipe["settings"]["customPalCols"] if recipe["settings"]["mood"] == "chill"
                     else PALETTES[recipe["settings"]["palette"]][:5],
                     active=all(self._settings.get(k) == v for k,v in recipe["settings"].items()))
                for key,recipe in GENRE_VISUAL_PRESETS.items()]

    @Slot(str)
    def applyGenreStyle(self, key):
        recipe = GENRE_VISUAL_PRESETS.get(key)
        if recipe is None:
            return
        values = copy.deepcopy(recipe["settings"])
        self.base_settings.update(values)
        self._settings.update(copy.deepcopy(values))
        self.active_preset = ""
        self.special_track = False
        self.clearPulse.emit()
        self.settingsChanged.emit()
        self.presetsChanged.emit()
        self.refresh_profile()
        self.set_view(message="Estilo aplicado: " + recipe["name"])
        self.save_timer.start(300)

    @Property(float, notify=positionChanged)
    def position(self):
        return self._position

    def set_view(self, **values):
        if any(self._view.get(k) != v for k, v in values.items()):
            self._view.update(values)
            self.viewChanged.emit()

    def calibration(self):
        return clean_calibration(self.track_settings.get(self.clock.track))

    def genre(self):
        chosen = self.calibration().get("genre", "auto")
        return chosen if chosen in PROFILES and chosen != "auto" else self.evidence.get("genre", "unknown")

    @Slot(str, "QVariant")
    def setSetting(self, key, value):
        if key in ("genre", "offset"):
            if not self.clock.track:
                return
            c = dict(self.calibration())
            if key == "genre":
                if value not in PROFILES:
                    return
                c[key] = value
            else:
                try:
                    c[key] = max(-500, min(500, float(value)))
                except (TypeError, ValueError):
                    return
            self.track_settings[self.clock.track] = c
        else:
            value = self.clean_setting(key, value)
            if value is None:
                return
            if key == "guestMode":
                return
            self._settings[key] = value
            self.base_settings[key] = copy.deepcopy(value)
            if key == "theme":
                self._settings.update(THEMES[value])
                self.base_settings.update(THEMES[value])
            if key == "globalLock":
                self.apply_music_preset()
        self.settingsChanged.emit()
        self.scheduler.reset(time.monotonic(), reset_adaptation=key in ("source","genre","bassGain","trebleGain"))
        self.grid_cursor = -1
        self.clearPulse.emit()
        self.refresh_profile()
        if key in ("fromLang", "toLang", "upper", "easterEggs", "phrase"):
            self.line_key = None
        if key in ("fromLang", "toLang"):
            self.prepare_translations()
        if key == "phrase":
            self.rephrase()
        if key == "qrEnabled" and value:
            self.prepareQR()
        self.save_timer.start(300)

    def refresh_profile(self):
        c = self.calibration()
        manual = c.get("genre", "auto") != "auto"
        label = PROFILES.get(self.genre(), PROFILES["unknown"])[0]
        s = self._settings
        palette = s["customPalCols"] if s["customPal"] else DARK_DEEP if self.special_track else self.cover_palette
        self.set_view(genre=label, genreKey=c.get("genre", "auto"), offset=c.get("offset", 0),
                      genreOrigin="Elegido por ti" if manual else "Sugerencia por artista" if self.evidence.get("source") == "artist_tags" else "Sin etiquetas suficientes",
                      palette=list(palette), preset=self.active_preset, special=self.special_track,
                      chill=s["palette"] != "byn" and (s["mood"] == "chill" or
                      s["mood"] == "auto" and (self.special_track or s["autoMood"] and self.state.get("mood") == "chill")))
        self.update_threshold_status()

    def update_threshold_status(self):
        base = self._settings["threshold"]
        if (self._settings["source"] != "loopback" and not self.state.get("guest")) or self.state.get("demo"):
            message = "La adaptación actúa sobre la percusión del PC, no sobre el mapa."
        elif not self._settings["autoThreshold"]:
            message = f"Umbral fijo: {base:.2f}"
        else:
            gate = self.scheduler.adaptation.threshold(base)
            state = "aprendiendo el fondo" if self.scheduler.adaptation.learning else "adaptado al fondo"
            message = f"Umbral efectivo: {gate:.2f} · base {base:.2f} · {state}"
        self.set_view(thresholdStatus=message)

    @Slot()
    def save(self):
        if self.smoke:
            return
        try:
            self.write_preferences(self.path, self.base_settings, self.track_settings, self.presets_store)
        except OSError:
            self.set_view(message="No se pudieron guardar los ajustes.")

    @staticmethod
    def write_preferences(path, settings, tracks, presets):
        path.parent.mkdir(parents=True, exist_ok=True)
        tracks = dict(list(tracks.items())[-200:])
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            temp = Path(file.name)
            try:
                json.dump({"settings": settings, "tracks": tracks, "presets": presets}, file, ensure_ascii=False)
                file.close()
                temp.replace(path)
            finally:
                file.close()
                temp.unlink(missing_ok=True)

    @Slot(QUrl)
    def exportSettings(self, url):
        if not url.isLocalFile():
            return
        path = Path(url.toLocalFile())
        try:
            if path.suffix.lower() != ".json" or path.resolve().parent == self.path.parent.resolve():
                raise OSError()
            self.write_preferences(path, self.base_settings, self.track_settings, self.presets_store)
            self.set_view(message="Ajustes, presets y calibraciones exportados.")
        except OSError:
            self.set_view(message="Elige un archivo JSON fuera de la carpeta de datos de FIESTA.")

    @Slot(QUrl)
    def importSettings(self, url):
        if not url.isLocalFile():
            return
        try:
            with Path(url.toLocalFile()).open(encoding="utf-8-sig") as file:
                content = file.read(2_000_001)
            if len(content) > 2_000_000:
                raise ValueError()
            settings, tracks, presets = read_preferences(json.loads(content))
            settings = dict(copy.deepcopy(DEFAULTS), **settings)
            self.write_preferences(self.path, settings, tracks, presets)
        except (OSError, ValueError):
            self.set_view(message="No se pudo importar la configuración. Los ajustes actuales siguen guardados.")
            return
        self.base_settings, self.track_settings, self.presets_store = settings, tracks, presets
        self._settings = copy.deepcopy(settings)
        missing_lrc = False
        if settings["guestMode"]:
            missing_lrc = self.restoreGuest()
        else:
            if self.state.get("guest"):
                self.returnSpotify()
            lrc = settings.get("guestLrcPath") or ""
            self.set_view(guestLrcUrl=QUrl.fromLocalFile(lrc) if lrc and Path(lrc).is_file() else QUrl())
        self.apply_music_preset()
        self.scheduler.reset(time.monotonic(), reset_adaptation=True)
        self.grid_cursor = -1
        self.clearPulse.emit()
        self.set_view(message="Ajustes, presets y calibraciones importados." +
                      (" No se pudo cargar el LRC guardado; carga otro archivo." if missing_lrc else ""))

    def rephrase(self):
        duration = self._view.get("duration", 0)
        # Line-level sources (LRCLIB, plain LRC) still need splitting; word-level
        # sources keep their real timings because split_phrases uses their tokens.
        self.state["lyrics"] = backend.split_phrases(copy.deepcopy(self.raw_lyrics), duration,
                                                     int(self._settings["phrase"]))
        self.line_key = None
        self.prepare_translations()

    def apply_music_preset(self):
        track = self.state.get("track") or {}
        self._settings = copy.deepcopy(self.base_settings)
        self.active_preset = ""
        self.special_track = False
        if not self.base_settings["globalLock"]:
            if is_special(track):
                self._settings.update(THEMES["vaporwave"], theme="vaporwave")
                self.special_track = True
            found = find_preset(self.presets_store, track)
            if found:
                self.active_preset, preset = found
                self._settings.update({k:v for k,v in preset.items() if k in PRESET_KEYS})
        self.settingsChanged.emit()
        self.presetsChanged.emit()
        self.rephrase()
        self.refresh_profile()
        if self._settings['qrEnabled']:
            self.prepareQR()

    @Slot(str)
    def savePreset(self, kind):
        track = self.state.get("track") or {}
        key = preset_keys(track).get(kind)
        if not key or kind == "album" and not track.get("album"):
            self.set_view(message="No hay datos de esa canción, artista o álbum todavía.")
            return
        self.presets_store[key] = {k:copy.deepcopy(v) for k,v in self._settings.items() if k in PRESET_KEYS}
        self.set_view(message="Preset guardado: " + kind)
        self.apply_music_preset()
        self.save_timer.start(300)

    @Slot(str)
    def deletePreset(self, key):
        self.presets_store.pop(key, None)
        self.apply_music_preset()
        self.save_timer.start(300)

    @Slot()
    def clearPresets(self):
        self.presets_store.clear()
        self.apply_music_preset()
        self.set_view(message="Presets borrados; configuración habitual restaurada.")
        self.save_timer.start(300)

    @Slot()
    def copyPresets(self):
        QGuiApplication.clipboard().setText(self.presetSummary)
        self.set_view(message="Presets copiados al portapapeles.")

    @Slot(str)
    def importPresets(self, text):
        try:
            if len(text) > 2_000_000:
                raise ValueError()
            store = json.loads(text)
            if not isinstance(store, dict) or len(store) > 1000:
                raise ValueError()
            parsed = {}
            for key,value in store.items():
                if not isinstance(key,str) or not key.startswith(("song:","artist:","album:")) or not isinstance(value,dict):
                    raise ValueError()
                parsed[key] = {k:v for k,v in validate(value,web=True).items() if k in PRESET_KEYS}
            self.presets_store.update(parsed)
            self.apply_music_preset()
            self.save_timer.start(300)
            self.set_view(message=f"Importados {len(parsed)} presets.")
        except (ValueError, TypeError):
            self.set_view(message="JSON de presets no válido. No se ha importado nada.")

    @Slot()
    def resetSettings(self):
        if self._settings["guestMode"]:
            self.returnSpotify()
        self.base_settings = copy.deepcopy(DEFAULTS)
        self._settings = copy.deepcopy(DEFAULTS)
        self.active_preset = ""
        self.special_track = False
        self.settingsChanged.emit()
        self.presetsChanged.emit()
        self.rephrase()
        self.refresh_profile()
        self.clearPulse.emit()
        self.set_view(message="Configuración restablecida. Tus presets se conservan.", guestLrcUrl=QUrl())
        self.save_timer.start(300)

    @Slot()
    def toggleCrt(self):
        keys = ("scanOn","flicker","tilt","refresh","fish")
        target = not all(self._settings[k] for k in keys)
        for key in keys:
            self._settings[key] = self.base_settings[key] = target
        for key in ("scan","mask","vignette","grain"):
            self._settings[key] = self.base_settings[key] = (self._settings[key] or 60) if target else 0
        self.settingsChanged.emit()
        self.save_timer.start(300)

    @Slot(int, str)
    def setPaletteColor(self, index, color):
        colors = list(self._settings["customPalCols"])
        if not 0 <= index < len(colors) or not re.fullmatch(r"#[0-9a-fA-F]{6}",color):
            self.set_view(message="Escribe un color hexadecimal como #5a2a91.")
            return
        colors[index] = color
        self.setSetting("customPalCols",colors)

    @Slot()
    def randomPalette(self):
        self.setSetting("customPalCols",random_palette(random))

    @Slot()
    def testTransition(self):
        if not self._settings["reducedMotion"]:
            self.transitionRequested.emit(self._settings["transition"])

    @Slot()
    def testDrop(self):
        if not self._settings["reducedMotion"] and self._settings["dropFx"]:
            self.dropRequested.emit()

    @Slot(float)
    def reportFps(self, fps):
        # Called once a second by the primary visible window, never per frame.
        if not self._settings["autoQuality"]:
            self.bad_frames = self.good_frames = 0
            self.set_view(qualityScale=1.0, performance=f"{fps:.0f} FPS · calidad manual")
            return
        self.bad_frames = getattr(self,"bad_frames",0)+1 if fps < 45 else 0
        self.good_frames = getattr(self,"good_frames",0)+1 if fps > 55 else 0
        scale = self._view["qualityScale"]
        if self.bad_frames >= 2:
            scale = max(.55,scale-.15); self.bad_frames = 0
        if self.good_frames >= 10:
            scale = min(1.,scale+.15); self.good_frames = 0
        self.set_view(qualityScale=scale,performance=f"{fps:.0f} FPS · efectos {round(scale*100)}%")

    @Slot()
    def prepareQR(self):
        tid = (self.state.get("track") or {}).get("id", "")
        url = "https://open.spotify.com/track/"+tid if re.fullmatch(r"[A-Za-z0-9]{22}",tid) else "https://open.spotify.com/"
        self.set_view(qrImage=self.qr_image(url), qrUrl=url)

    @staticmethod
    def qr_image(url):
        import qrcode
        qr = qrcode.QRCode(border=4, error_correction=qrcode.constants.ERROR_CORRECT_M)
        qr.add_data(url); qr.make(fit=True)
        matrix = qr.get_matrix(); n = len(matrix)
        img = QImage(n,n,QImage.Format.Format_RGB32)
        for y,row in enumerate(matrix):
            for x,black in enumerate(row):
                img.setPixelColor(x,y,QColor("black" if black else "white"))
        buffer = QBuffer(); buffer.open(QIODevice.OpenModeFlag.WriteOnly); img.save(buffer,"PNG")
        return "data:image/png;base64,"+base64.b64encode(bytes(buffer.data())).decode()

    @Slot(bool)
    def setLab(self, enabled):
        if enabled and self.lab_server is None:
            try:
                server = lab.build(data=self.path.with_name("lab-queue.json"))
            except OSError:
                self.set_view(message="No se pudo abrir LAB en el puerto 8099. Cierra la otra mesa y vuelve a intentar.")
                return
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .1}, daemon=True).start()
            self.lab_server = server
            self.lab_track = None
            self.set_view(labUrl=server.lan_url, labQr=self.qr_image(server.lan_url),
                          message="LAB abierto para los móviles de la misma red Wi-Fi.")
            self.refresh_lab()
            self.lab_timer.start()
        elif not enabled and self.lab_server:
            self.lab_timer.stop()
            self.lab_server.shutdown()
            self.lab_server.server_close()
            self.lab_server = None
            self.set_view(labUrl="", labQr="", labQueue=[])

    def refresh_lab(self):
        if not self.lab_server:
            return
        track = self.state.get("track") or {}
        if self.clock.playing and track and not self.state.get("demo") and track["id"] != self.lab_track:
            try:
                self.lab_server.queue.mark_track(track)
                self.lab_track = track["id"]
            except OSError:
                self.set_view(message="LAB no pudo actualizar la cola en disco.")
        pending = self.lab_server.queue.snapshot()["items"]
        self.set_view(labQueue=[item["song"] + (" — " + item["artist"] if item.get("artist") else "") for item in pending])

    @Slot()
    def openLabDesk(self):
        if self.lab_server:
            port = self.lab_server.server_address[1]
            QDesktopServices.openUrl(QUrl(f"http://127.0.0.1:{port}/mesa"))

    @Slot()
    def copyLabPin(self):
        if self.lab_server:
            QGuiApplication.clipboard().setText(self.lab_server.pin)
            self.set_view(message="PIN de la mesa copiado.")

    @Slot(str, str, QUrl, result=bool)
    def startGuest(self, title, artist, url):
        path = None
        lines, meta = [], {}
        if not url.isEmpty():
            path = Path(url.toLocalFile()) if url.isLocalFile() else None
            try:
                if path is None or path.suffix.lower() != ".lrc":
                    raise ValueError("Elige un archivo LRC local.")
                lines, meta = read_guest_lyrics(path)
            except (OSError, UnicodeError, ValueError) as exc:
                self.set_view(message=str(exc) if isinstance(exc, ValueError) and not isinstance(exc, UnicodeError)
                              else "No se pudo leer el archivo LRC. Usa texto UTF-8.")
                return False
        self._apply_guest(title, artist, path, lines, meta)
        return True

    def _apply_guest(self, title, artist, path, lines, meta):
        title = lab.tidy(title, 96) or lab.tidy(meta.get("title"), 96) or (path.stem[:96] if path else "Modo invitado")
        artist = lab.tidy(artist, 96) or lab.tidy(meta.get("artist"), 96)
        track_id = "guest:" + hashlib.sha256(f"{title}\0{artist}\0{path or ''}".encode()).hexdigest()[:24]
        guest = dict(guestTitle="" if title == "Modo invitado" else title, guestArtist=artist,
                     guestLrcPath=str(path) if path else "")
        self.base_settings.update(guest)
        self.base_settings["guestMode"] = self._settings["guestMode"] = True
        self._settings.update(guest)
        self.playback_revision += 1
        self.cancel_track_transition()
        self.loaded_track = None
        self.next_lyrics = []
        duration = max(lines[-1].get("end", lines[-1]["t"]), lines[-1]["t"]) + 5 if lines else 0
        data = dict(guest=True, track=dict(id=track_id, name=title, artist=artist, duration_ms=duration*1000),
                    is_playing=not lines, lyrics=lines, lyrics_status="LRC local" if lines else "", progress_ms=0)
        self.set_view(guestLrc=path.name if path else "", guestLrcUrl=QUrl.fromLocalFile(str(path)) if path else QUrl(),
                      nextCover="", queue="", qrImage="", message="")
        self.receive(dict(kind="state", data=data, received_at=time.monotonic()))
        self.settingsChanged.emit()
        self.save_timer.start(300)

    def restoreGuest(self):
        title, artist = self._settings.get("guestTitle", ""), self._settings.get("guestArtist", "")
        saved = self._settings.get("guestLrcPath", "")
        path = Path(saved) if saved else None
        if path:
            try:
                if path.suffix.lower() != ".lrc":
                    raise ValueError()
                lines, meta = read_guest_lyrics(path)
                self._apply_guest(title, artist, path, lines, meta)
                return False
            except (OSError, UnicodeError, ValueError):
                pass
        self._apply_guest(title, artist, None, [], {})
        if path:
            self.set_view(message="No se pudo cargar el LRC guardado; carga otro archivo.")
            return True
        return False

    @Slot()
    def clearGuestLrc(self):
        if self.state.get("guest"):
            playing, position = self.clock.playing, self.clock.read()
            self.startGuest(self._settings.get("guestTitle", ""), self._settings.get("guestArtist", ""), QUrl())
            if self.state.get("guest"):
                self.syncGuest(playing, max(0, position))
        else:
            self.base_settings["guestLrcPath"] = self._settings["guestLrcPath"] = ""
            self.set_view(guestLrc="", guestLrcUrl=QUrl(), message="LRC quitado.")
            self.settingsChanged.emit()
            self.save_timer.start(300)

    @Slot(bool, float)
    def syncGuest(self, playing, position):
        if not self.state.get("guest") or not math.isfinite(position) or not 0 <= position <= 86400:
            return
        self.receive(dict(kind="clock", data=dict(track_id=self.clock.track, is_playing=playing, progress_ms=position*1000),
                          received_at=time.monotonic()))

    @Slot()
    def returnSpotify(self):
        self.base_settings["guestMode"] = self._settings["guestMode"] = False
        self.playback_revision += 1
        self.cancel_track_transition()
        self.clock.update(self.clock.read(), False, self.clock.track)
        self.set_view(guest=False, guestLrc="", playing=False, status="Conectando con Spotify…")
        self.settingsChanged.emit()
        self.save_timer.start(300)

    @Slot(bool)
    def setAutostart(self, enabled):
        try:
            self.set_view(autostart=set_autostart(enabled))
        except OSError:
            self.set_view(message="Windows no pudo actualizar el inicio automático.")

    @Slot()
    def openFocusSettings(self):
        if sys.platform == "win32":
            QDesktopServices.openUrl(QUrl("ms-settings:notifications"))

    @Slot()
    def spotifyDashboard(self):
        QDesktopServices.openUrl(QUrl("https://developer.spotify.com/dashboard"))

    @Slot()
    def copySpotifyCallback(self):
        QGuiApplication.clipboard().setText(backend.REDIRECT_URI)
        self.set_view(message="Dirección de redirección copiada.")

    @Slot()
    def checkUpdate(self):
        if self.smoke or self._view["updateStatus"] == "Buscando actualizaciones…":
            return
        self.set_view(updateStatus="Buscando actualizaciones…")
        self.enqueue(("update",))

    @Slot(bool)
    def openUpdate(self, download):
        url = self._view["updateDownload" if download else "updatePage"]
        if url:
            QDesktopServices.openUrl(QUrl(url))

    @Slot()
    def disconnectSpotify(self):
        self.signed_out = True
        if not self._settings["guestMode"]:
            self.translator.submit([])
        self.cancel_track_transition()
        self.logout_pending = True
        self.playback_revision += 1
        backend.CLIENT_ID = backend.load_client_id()
        def clear_credentials():
            try:
                # Wait outside the GUI thread for any in-flight token refresh.
                with backend._refresh_lock:
                    Path(backend.TOKENS).unlink(missing_ok=True)
                    with backend._tokens_lock:
                        backend._tokens_cache["data"] = None
                self.incoming.emit({"kind":"logout_done"})
            except OSError:
                self.incoming.emit({"kind":"logout_done", "error":True})
        threading.Thread(target=clear_credentials,daemon=True).start()
        if self._settings["guestMode"]:
            self.set_view(loggedIn=False, message="Sesión local desconectada.")
            return
        self.state = {}; self.raw_lyrics = []; self.loaded_track = None
        self.clock.update(0,False,None); self.want_audio.clear(); self.clearPulse.emit()
        self.line_key = None
        self.apply_music_preset()
        self.set_view(loggedIn=False,playing=False,title="Conecta Spotify",artist="FIESTA",cover="",queue="",status="DESCONECTADO",message="Sesión local desconectada.")

    @Slot()
    def tapBeat(self):
        if not self.clock.playing:
            return
        now = time.monotonic()
        if self.taps and now-self.taps[-1][0] > 2:
            self.taps = []
        self.taps = (self.taps + [(now, self.clock.read())])[-8:]
        if len(self.taps) >= 4:
            n = len(self.taps)
            center = (n-1)/2
            period = sum((i-center)*tap[0] for i, tap in enumerate(self.taps)) / sum((i-center)**2 for i in range(n))
            if .25 <= period <= 1.5:
                c = dict(self.calibration())
                c.update(bpm=60/period, anchor=sum(p-i*period for i, (_, p) in enumerate(self.taps))/n)
                self.track_settings[self.clock.track] = c
                self.save_timer.start(300)
                self.set_view(message=f"Calibrado: {60/period:.1f} BPM. Selecciona Mapa / calibración para usarlo.")
        else:
            self.set_view(message=f"Marcando: {len(self.taps)}/4 golpes")

    @Slot()
    def resetRhythm(self):
        self.track_settings.pop(self.clock.track, None)
        self.taps = []
        self.refresh_profile()
        self.scheduler.reset(time.monotonic())
        self.grid_cursor = -1
        self.save_timer.start(300)

    @Slot()
    def openTranslation(self):
        self.translation_active = True
        self.line_key = None
        self.openSecond.emit()

    @Slot()
    def translationClosed(self):
        self.translation_active = False

    @Slot(str)
    def connectSpotify(self, client_id):
        if self.logout_pending:
            self.set_view(message="Terminando la desconexión; espera un momento.")
            return
        custom = client_id.strip()
        if custom and not re.fullmatch(r"[A-Fa-f0-9]{32}", custom):
            self.set_view(message="El Client ID de Spotify debe tener 32 caracteres hexadecimales.")
            return
        client_id = custom or backend.CLIENT_ID or backend.load_client_id()
        if not client_id:
            self.set_view(message="Introduce tu Client ID de Spotify para conectar.")
            return
        # Only authorization opens a browser, never the visualizer/rendering.
        try:
            if not getattr(self, "auth_server", None):
                # A dedicated OAuth-only handler does not serve the web visualizer.
                class AuthHandler(backend.Handler):
                    def do_GET(self):
                        u = urllib.parse.urlparse(self.path)
                        if u.path == "/login":
                            self._login(u)
                        elif u.path == "/callback":
                            self._callback(u)
                        elif u.path == "/":
                            self._html(backend.oauth_page("Spotify conectado",
                                                          "Ya puedes cerrar esta pestaña y volver a FIESTA."))
                        else:
                            self._send(404, "Not found", "text/plain")
                auth = backend.auth_server(AuthHandler)
                threading.Thread(target=auth.serve_forever, kwargs={"poll_interval": .1}, daemon=True).start()
                self.auth_server = auth
        except OSError:
            self.set_view(message="No se pudo abrir un puerto local libre para autorizar Spotify. Cierra la app que lo esté usando y reintenta.")
            return
        if custom:
            try:
                Path(backend.CONFIG).write_text(json.dumps({"client_id": custom}), encoding="utf-8")
            except OSError:
                self.set_view(message="No se pudo guardar el Client ID.")
                return
            backend.CLIENT_ID = custom
            self.set_view(clientConfigured=custom != backend.DEFAULT_CLIENT_ID)
        else:
            backend.CLIENT_ID = client_id
        port = self.auth_server.server_address[1]
        if QDesktopServices.openUrl(QUrl(f"http://127.0.0.1:{port}/login")):
            self.signed_out = False
            self.playback_revision += 1
            if self._settings["guestMode"]:
                self.returnSpotify()
            self.set_view(message="Se abrió el navegador. Acepta el acceso y vuelve a FIESTA.")
        else:
            self.set_view(message="No se pudo abrir el navegador de autorización.")

    @Slot()
    def resetSpotifyClient(self):
        tokens = backend.load_tokens()
        if tokens and not tokens.get("client_id") and backend.CLIENT_ID:
            tokens["client_id"] = backend.CLIENT_ID
            try:
                backend.save_tokens(tokens)
            except OSError:
                pass
        try:
            Path(backend.CONFIG).write_text(json.dumps({"client_id": backend.DEFAULT_CLIENT_ID}), encoding="utf-8")
        except OSError:
            self.set_view(message="No se pudo guardar la app de FIESTA.")
            return
        backend.CLIENT_ID = backend.DEFAULT_CLIENT_ID
        self.set_view(clientConfigured=False, message="Se usará la app de Spotify de FIESTA en la próxima conexión.")

    @Slot()
    def shutdown(self):
        self.stop.set()
        self.setLab(False)
        auth = getattr(self, "auth_server", None)
        if auth:
            auth.shutdown()
            auth.server_close()
        self.translator.close()
        self.want_audio.clear()
        self.timer.stop()
        self.save()

    def enqueue(self, job):
        try:
            self.jobs.put_nowait(job)
        except queue.Full:
            pass

    def playback_worker(self):
        follow_spotify(self.stop, self.spotify_session, self.lyric_cache, self.incoming.emit, self.enqueue)

    def spotify_session(self):
        return self.playback_revision, not self.signed_out and not self.base_settings["guestMode"]

    def preload_worker(self):
        prepared = {}
        while not self.stop.is_set():
            try:
                revision, track, next_track, token = self.preload_jobs.get(timeout=.25)
            except queue.Empty:
                continue
            if self.spotify_session() != (revision, True):
                continue
            try:
                tid = next_track["id"]
                if tid not in prepared:
                    details = prepare_track(next_track, token, self.lyric_cache)
                    if details["lyrics"]:
                        prepared[tid] = details["lyrics"]
                        if len(prepared) > 2:
                            prepared.pop(next(iter(prepared)))
                if tid in prepared and not self.stop.is_set():
                    self.incoming.emit(dict(kind="preloaded", revision=revision, track=track, next_id=tid, lyrics=prepared[tid]))
            except Exception as exc:
                backend.log("[preload]", str(exc)[:100])

    def audio_worker(self):
        sequence = None
        try:
            while not self.stop.is_set():
                if not self.want_audio.wait(.2):
                    if sequence is not None:
                        loopback.unsubscribe()
                        sequence = None
                    continue
                if sequence is None:
                    sequence = loopback.subscribe()
                next_sequence, packet = loopback.wait(sequence, .2)
                if next_sequence != sequence:
                    sequence = next_sequence
                    packet["received_at"] = time.monotonic()
                    self.incoming.emit({"kind": "audio", "data": packet})
        finally:
            if sequence is not None:
                loopback.unsubscribe()

    def job_worker(self):
        artist_cache = {}
        cover_cache = {}
        while not self.stop.is_set():
            try:
                job = self.jobs.get(timeout=.25)
            except queue.Empty:
                continue
            try:
                if job[0] == "update":
                    code, data = backend.request(LATEST, headers={"Accept": "application/vnd.github+json"}, timeout=5)
                    try:
                        update = release_update(data if code == 200 else None)
                        status = "Actualización disponible" if update else "Tienes la versión más reciente."
                    except (ValueError, TypeError):
                        update, status = {}, "No se pudo consultar GitHub. Prueba de nuevo."
                    self.incoming.emit(dict(kind="update", status=status, data=update))
                    continue
                if not self.spotify_session()[1]:
                    continue
                if job[0] == "cover":
                    track, url = job[1:]
                    if url not in cover_cache:
                        code, data = backend.request(url, timeout=5)
                        img = QImage.fromData(data) if code == 200 and isinstance(data,bytes) else QImage()
                        colors = []
                        if not img.isNull():
                            img = img.scaled(24,24)
                            buckets = Counter((img.pixelColor(x,y).red()//32,img.pixelColor(x,y).green()//32,img.pixelColor(x,y).blue()//32)
                                              for y in range(24) for x in range(24))
                            colors = ["#%02x%02x%02x" % tuple(c*32+16 for c in rgb) for rgb,_ in buckets.most_common(5)]
                        cover_cache[url] = (colors*5)[:5] if colors else list(DEFAULTS["customPalCols"])
                        if len(cover_cache)>100:
                            cover_cache.pop(next(iter(cover_cache)))
                    self.incoming.emit({"kind":"cover", "track":track, "colors":cover_cache[url]})
                elif job[0] == "genre":
                    track, ids = job[1:]
                    tags = []
                    for artist in ids[:3]:
                        if artist not in artist_cache and backend.api_allow():
                            token = backend.access_token()
                            if not token:
                                continue
                            code, data = backend.request("https://api.spotify.com/v1/artists/"+urllib.parse.quote(artist),
                                                         headers={"Authorization": "Bearer "+token}, timeout=3)
                            artist_cache[artist] = (data or {}).get("genres", []) if code == 200 else []
                            if len(artist_cache) > 400:
                                artist_cache.pop(next(iter(artist_cache)))
                        tags.extend(artist_cache.get(artist, []))
                    self.incoming.emit({"kind": "genre", "track": track, "data": classify_genres(tags)})
                elif job[0] == "queue":
                    revision, current = job[1:]
                    if self.spotify_session() != (revision, True):
                        continue
                    token = backend.access_token()
                    items = upcoming(token)
                    if items is None:
                        continue
                    next_track = next((item for item in items if item["id"] != current), None)
                    self.incoming.emit(dict(kind="queue", revision=revision, track=current, next_track=next_track))
                    if next_track:
                        try:
                            self.preload_jobs.put_nowait((revision, current, next_track, token))
                        except queue.Full:
                            pass
            except Exception:
                pass

    @Slot(object)
    def receive(self, packet):
        if self.stop.is_set():
            return
        kind, now = packet["kind"], time.monotonic()
        if "revision" in packet and self.spotify_session() != (packet["revision"], True):
            return
        if self.signed_out and kind in ("genre", "cover"):
            return
        if kind == "logout_done":
            self.logout_pending = False
            if packet.get("error"):
                self.set_view(message="No se pudo borrar la credencial local; revisa los permisos de la carpeta de datos.")
        elif kind == "loading":
            self.begin_track_transition(packet.get("track"))
            self.next_lyrics = []
            self.next_track_id = ""
            self.set_view(queue="")
        elif kind == "playback_health":
            error = packet["error"]
            status = {"paused": "SPOTIFY · EN PAUSA", "reconnect": "Spotify · reconectando la sesión",
                      "premium": "Spotify no permite leer la reproducción",
                      "ratelimit": "Spotify · esperando el límite de consultas",
                      "budget": "Spotify · sincronización en espera"}.get(error, "Spotify · conexión temporalmente perdida")
            if self.loading_track:
                self.cancel_track_transition()
            if error == "paused":
                self.clock.update(self.clock.read(), False, self.clock.track)
                self.set_view(playing=False, status=status, loggedIn=True)
            else:
                self.set_view(status=status)
        elif kind in ("state", "clock"):
            data = packet["data"]
            track = (data.get("track") or {}).get("id") if kind == "state" else data.get("track_id")
            if not self.applying_transition:
                if kind == "clock" and self.loading_track:
                    if self.pending_state and track == self.transition_target:
                        self.pending_state["data"].update({k:data[k] for k in ("progress_ms","is_playing","position_at") if k in data})
                        self.pending_state["received_at"] = packet["received_at"]
                    return
                if kind == "state" and (self.loading_track or
                        (self.loaded_track and track != self.loaded_track and self.render_displays)):
                    if not self.loading_track or track != self.transition_target:
                        self.begin_track_transition(track)
                    self.pending_state = copy.deepcopy(packet)
                    self.pending_since = now
                    # Discard prefetch acknowledgements for the previous URL.
                    self.covered_displays.clear()
                    self.set_view(pendingCover=(data.get("track") or {}).get("cover") or "")
                    self.advance_transition()
                    return
            playing = bool(data.get("is_playing"))
            position = data.get("progress_ms", 0)/1000
            if playing:
                position += max(0, now-data.get("position_at", packet["received_at"]))
            changed = self.clock.track != track
            reset = self.clock.update(position, playing, track)
            if reset:
                self.scheduler.reset(now)
                self.grid_cursor = -1
                self.section_cursor = -1
                self.clearPulse.emit()
            if kind == "state":
                lyrics_changed = self.raw_lyrics != data.get("lyrics", [])
                previous_lines = self.state.get("lyrics", [])
                self.state = data
                t = data.get("track") or {}
                self.raw_lyrics = copy.deepcopy(data.get("lyrics", []))
                self.set_view(title=t.get("name", "Reproduce una canción"), artist=t.get("artist", "Spotify"),
                              cover=t.get("cover") or "", duration=t.get("duration_ms", 0)/1000, guest=bool(data.get("guest")),
                              demo=bool(data.get("demo")), loggedIn=bool(data.get("logged_in")) or (bool(data.get("guest")) and self._view["loggedIn"]),
                              lyricSource=data.get("lyrics_status", (data.get("lyrics") or [{}])[0].get("source", "")),
                              status="INVITADO · AUDIO DEL SISTEMA" if data.get("guest") else "DEMO · conecta Spotify"
                              if data.get("demo") else "SPOTIFY · SINCRONIZADO" if t else "ESPERANDO SPOTIFY")
                if (data.get("logged_in") and not data.get("guest")
                        and self._view["message"] == "Se abrió el navegador. Acepta el acceso y vuelve a FIESTA."):
                    self.set_view(message="")
                if data.get("error"):
                    self.set_view(status={"premium":"Spotify requiere Premium", "reconnect":"Sesión expirada · reconecta Spotify", "ratelimit":"Spotify limita las consultas · esperando"}.get(data["error"],"Spotify no disponible"))
                if changed:
                    self.evidence = {"genre": "unknown"}
                    self.taps = []
                    if t.get("artist_ids"):
                        self.enqueue(("genre", track, t["artist_ids"]))
                    self.line_key = None
                if self.loaded_track != track:
                    self.loaded_track = track
                    self.cover_palette = list(DEFAULTS["customPalCols"])
                    self.apply_music_preset()
                    if t.get("cover"):
                        self.enqueue(("cover",track,t["cover"]))
                    if self._settings["qrEnabled"]:
                        self.prepareQR()
                elif lyrics_changed:
                    self.rephrase()
                else:
                    self.state["lyrics"] = previous_lines
                self.loading_track = False
                self.refresh_profile()
                self.prepare_translations()
            elif "revision" in packet:
                self.set_view(status="SPOTIFY · SINCRONIZADO" if playing else "SPOTIFY · EN PAUSA", loggedIn=True)
            self.set_view(playing=playing)
            self.update_threshold_status()
        elif kind == "audio":
            data = packet["data"]
            if not self.want_audio.is_set():
                return
            if data.get("state") == "listening":
                bpm = data.get("bpm") if now-self.scheduler.context_at >= 8 else None
                self.set_view(audio=(data.get("device", "Salida del sistema") + (" · audio" if data.get("level", 0) > .001 else " · silencio")), bpm=bpm or 0)
                self.scheduler.ingest(data, now, self.genre(), self._settings["threshold"],
                                      self.calibration().get("offset", 0), self._settings["timing"],
                                      adaptive=self._settings["autoThreshold"],
                                      bass_gain=self._settings["bassGain"]/100,
                                      treble_gain=self._settings["trebleGain"]/100)
                self.update_threshold_status()
                pulse = self.scheduler.due(now)
                if pulse:
                    self.emit_pulse(pulse)
            else:
                self.scheduler.reset(now)
                self.update_threshold_status()
                self.set_view(audio=data.get("reason", "Preparando captura de salida…"), bpm=0)
        elif kind == "genre" and packet["track"] == self.clock.track:
            previous_genre = self.genre()
            self.evidence = packet["data"]
            if previous_genre != self.genre():
                self.scheduler.reset(now)
            self.refresh_profile()
        elif kind == "cover" and packet["track"] == self.clock.track:
            self.cover_palette = packet["colors"]
            self.refresh_profile()
        elif kind == "translation":
            self.translation_cache[packet["key"]] = (packet["text"], packet.get("error", ""))
            if len(self.translation_cache) > 10000:
                self.translation_cache.pop(next(iter(self.translation_cache)))
            self.update_translation()
        elif kind == "translation_cache_error":
            self.set_view(message="No se pudo guardar el caché de traducciones; se conservan durante esta sesión.")
        elif kind == "translation_engine":
            self.set_view(translationEngine=packet["text"])
        elif kind == "queue":
            if packet["track"] not in (self.clock.track, self.transition_target):
                return
            next_track = packet["next_track"] or {}
            next_id = next_track.get("id", "")
            if next_id != self.next_track_id:
                self.next_track_id = next_id
                self.next_lyrics = []
                self.prepare_translations()
            self.set_view(queue=next_track["name"] + " — " + next_track["artist"] if next_id else "",
                          nextCover=next_track.get("cover") or "")
        elif kind == "preloaded" and packet["next_id"] == self.next_track_id:
            if self.next_lyrics != packet["lyrics"]:
                self.next_lyrics = packet["lyrics"]
                self.prepare_translations()
        elif kind == "update":
            self.set_view(**(dict(updateVersion="", updatePage="", updateDownload="", updateStatus=packet["status"]) | packet["data"]))
        elif kind == "error":
            if self.loading_track:
                self.cancel_track_transition()
                self.set_view(message=packet["text"])
            else:
                self.set_view(status=packet["text"])

    def emit_pulse(self, pulse):
        if not self._settings["reducedMotion"] and self.clock.playing and self.windows_active:
            palette = PALETTES[self._settings["palette"]]
            color = "#ffffff" if self._settings["pulseWhite"] else palette[self.color_cursor % len(palette)]
            self.color_cursor += 1
            self.pulse.emit(pulse["age"], pulse["duration"], color, pulse.get("drop", False))

    def translation_key(self, text):
        return translation_key(text, self._settings["fromLang"], self._settings["toLang"])

    def prepare_translations(self):
        if (self.signed_out and not self.state.get("guest")) or self.loading_track or self.state.get("demo"):
            self.translator.submit([])
            return
        lines = self.state.get("lyrics", [])
        index = max(0, active_line(lines, self.clock.read()))
        # Prepare the entire song, starting at the audible passage after a seek.
        ordered = lines[index:] + lines[:index]
        source, target = self._settings["fromLang"], self._settings["toLang"]
        if source + "-" + target in MODELS:
            next_lines = backend.split_phrases(copy.deepcopy(self.next_lyrics), 0, self._settings["phrase"])
            ordered += next_lines
        jobs = []
        for line in ordered:
            text = line.get("text", "")
            key = self.translation_key(text)
            if text.strip() and not self.translation_cache.get(key, ("", ""))[0]:
                jobs.append((key, text, source, target))
        self.translator.submit(jobs)

    def update_translation(self):
        if not self.translation_active:
            return
        if self._lyric["title"]:
            self._lyric.update(translated=self._lyric["text"], translationStatus="")
            self.lyricChanged.emit()
            return
        text = self._lyric["text"]
        key = self.translation_key(text)
        translated, error = self.translation_cache.get(key, ("", ""))
        self._lyric.update(translated=translated or ("Traducción no disponible" if error else "Traduciendo…"), translationStatus=error)
        self.lyricChanged.emit()

    @Slot()
    def tick(self):
        now = time.monotonic()
        if self.loading_track:
            self.want_audio.clear()
            # A failed cover download must not trap the user behind the curtain.
            if self.pending_state and now-self.pending_since > 2.5 and self._view["pendingCover"]:
                self.pending_state["data"]["track"]["cover"] = ""
                self.set_view(pendingCover="")
            if now-self.transition_started > 30:
                self.cancel_track_transition()
                self.set_view(message="Spotify tarda en responder. Reintentando en segundo plano.")
            return
        live = bool(self.state.get("guest")) or (self._settings["source"] == "loopback" and not self.state.get("demo"))
        active = self.clock.playing and self.windows_active and not self._settings["reducedMotion"]
        if live and active:
            self.want_audio.set()
        else:
            self.want_audio.clear()
        if not active:
            self.scheduler.queue.clear()
        if now-self.last_position_emit >= .05:
            self.last_position_emit = now
            self._position = self.clock.read()
            self.positionChanged.emit()
        position = self.clock.read()
        lines = self.state.get("lyrics", [])
        index = active_line(lines, position)
        title = index < 0 or ("lyrics_status" not in self.state and position < 7)
        key = (self.clock.track, index, title, self._settings["fromLang"], self._settings["toLang"])
        if key != self.line_key:
            self.line_key = key
            self.line_index = index
            line = lines[index] if index >= 0 and not title else {}
            text = line.get("text", self._view["title"])
            self._lyric = dict(text=text, back=line.get("back") or "",
                               groups=word_groups(line.get("words")), title=title,
                               egg=egg_kind(text) if not title and self._settings["easterEggs"] else "", start=line.get("t",position),
                               translated="", translationStatus="")
            self.lyricChanged.emit()
            self.update_translation()
            self.prepare_translations()
        if not active:
            return
        if live:
            pulse = self.scheduler.due(now)
            if pulse:
                self.emit_pulse(pulse)
        else:
            c = self.calibration()
            bpm = c.get("bpm") or self.state.get("tempo", 120)
            position += c.get("offset", 0)/1000
            if c.get("bpm"):
                step = 60/bpm * (4 if self._settings["timing"] == "bars" else 1)
                i = int((position-c.get("anchor", 0)) // step)
                at = c.get("anchor", 0) + i*step
                if self._settings["timing"] == "sections":
                    return
            else:
                times = self.state.get(self._settings["timing"], [])
                if self._settings["timing"] == "sections" and not (self.state.get("demo") or self.state.get("rhythm_source") == "spotify"):
                    times = []
                i = bisect.bisect_right(times, position)-1
                at = times[i] if i >= 0 else -100
            if i != self.grid_cursor:
                self.grid_cursor = i
                if 0 <= position-at <= .08:
                    self.emit_pulse(dict(age=position-at, duration=.94*60/bpm, color=PALETTE[i % len(PALETTE)]))
            self.set_view(audio="Mapa calibrado" if c.get("bpm") else "Análisis Spotify" if self.state.get("rhythm_source") == "spotify" else "Ritmo estimado · no es percusión detectada", bpm=bpm)
            sections = self.state.get("sections", []) if self.state.get("demo") or self.state.get("rhythm_source") == "spotify" else []
            section = bisect.bisect_right(sections,position)-1
            if section != self.section_cursor:
                self.section_cursor = section
                if section >= 0 and 0 <= position-sections[section] <= .08 and self._settings["dropFx"]:
                    self.dropRequested.emit()

    @staticmethod
    def smoke_state():
        return dict(demo=True, is_playing=True, progress_ms=8500, tempo=120, mood="party",
                    track=dict(id="native-smoke", name="FIESTA NATIVO", artist="GPU · sin navegador", duration_ms=120000),
                    lyrics=[dict(t=0, text="FIESTA NATIVO"), dict(t=7, text="Siente el ritmo", words=[
                        dict(text="Siente", t=8, end=10), dict(text="el", t=10, end=11), dict(text="ritmo", t=11, end=13)])],
                    beats=[i*.5 for i in range(240)], bars=list(range(0,120,2)), sections=[])
