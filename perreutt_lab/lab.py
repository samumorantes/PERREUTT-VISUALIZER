"""PERRE'UTT LAB — mesa de peticiones de la soirée latina de la UTT.

Only the standard library. The audience uses the browser they already have:
no app, no account, no third-party service. The queue is one local JSON file,
so a restart in the middle of the night does not lose the requests.

  python -m perreutt_lab.lab          # phones on the same Wi-Fi
  python -m perreutt_lab.lab --local  # private test on this computer
"""
import argparse
import base64
from collections import deque
import hashlib
import io
import json
import os
import re
import secrets
import socket
import sys
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
WEB = HERE / "web"
DATA = Path(os.environ.get("LAB_DATA") or HERE.parent / "data" / "lab-queue.json")
LIMIT = 80          # pending requests; a full room cannot flood the desk
HISTORY = 10        # played requests kept visible for the host


def tidy(text, length):
    return re.sub(r"\s+", " ", text).strip()[:length].encode("utf-8", "ignore").decode() if isinstance(text, str) else ""


def song_artist(song, artist):
    if artist:
        return song, artist
    fields = re.split(r"\s+[—–-]\s+", song, maxsplit=1)
    return tuple(fields) if len(fields) == 2 else (song, "")


def normalized(text):
    stripped = unicodedata.normalize("NFKD", text.casefold())
    return " ".join(re.findall(r"[^\W_]+", "".join(c for c in stripped if not unicodedata.combining(c))))


class Queue:
    def __init__(self, path=DATA, limit=LIMIT, now=time.time):
        self.path, self.limit, self.now = Path(path), limit, now
        self.lock = threading.Lock()
        self.items, self.next_id = [], 1
        self.vote_key = secrets.token_hex(16)
        self._load()

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.items = [i for i in data.get("items", []) if isinstance(i, dict) and type(i.get("id")) is int
                          and isinstance(i.get("song"), str) and type(i.get("played")) is bool]
            self.next_id = max([i["id"] for i in self.items] or [0]) + 1
            key = data.get("voteKey")
            if isinstance(key, str) and re.fullmatch(r"[a-f0-9]{32}", key):
                self.vote_key = key
        except (OSError, ValueError, AttributeError, TypeError):
            self.items, self.next_id = [], 1

    def _save(self, items):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps({"items": items, "voteKey": self.vote_key}, ensure_ascii=False), encoding="utf-8")
        temp.replace(self.path)   # atomic: a crash never leaves half a queue
        self.items = items

    def add(self, name, song, artist=""):
        name, song = tidy(name, 24), tidy(song, 96)
        artist = tidy(artist, 96)
        song, artist = song_artist(song, artist)
        if not song:
            return None, "Escribe qué canción quieres."
        with self.lock:
            pending = [i for i in self.items if not i["played"]]
            for item in pending:
                previous = song_artist(item["song"], item.get("artist", ""))
                if tuple(map(normalized, previous)) == (normalized(song), normalized(artist)):
                    return item, "Ya está pedida: la mesa la tiene."
            if len(pending) >= self.limit:
                return None, "La mesa está llena. Pídela dentro de un rato."
            item = {"id": self.next_id, "name": name or "Anónimo", "song": song,
                    "artist": artist, "at": self.now(), "played": False}
            old_played = [i for i in self.items if i["played"]][-(500-self.limit):]
            keep = {i["id"] for i in old_played + pending}
            self._save([i for i in self.items if i["id"] in keep] + [item])
            self.next_id += 1
        return item, "Pedida. La mesa la ve al instante."

    def set_played(self, item_id, played=True):
        with self.lock:
            for index, item in enumerate(self.items):
                if item["id"] == item_id and item["played"] != played:
                    if not played and sum(not row["played"] for row in self.items) >= self.limit:
                        return None
                    updated = dict(item, played=played)
                    self._save(self.items[:index] + [updated] + self.items[index+1:])
                    return updated
        return None

    def mark_track(self, track):
        title = normalized(track.get("name", ""))
        artists = {normalized(track.get(key, "")) for key in ("artist", "primary_artist")} - {""}
        if not title or not artists:
            return
        with self.lock:
            for index, item in enumerate(self.items):
                song, artist = song_artist(item["song"], item.get("artist", ""))
                if not item["played"] and normalized(song) == title and normalized(artist) in artists:
                    self._save(self.items[:index] + [dict(item, played=True)] + self.items[index+1:])
                    return

    def vote(self, item_id, address):
        voter = hashlib.blake2b(address.encode(), key=self.vote_key.encode(), digest_size=12).hexdigest()
        with self.lock:
            for index, item in enumerate(self.items):
                if not item["played"] and item["id"] == item_id:
                    voters = item.get("voters") or []
                    if voter not in voters and len(voters) < 500:
                        self._save(self.items[:index] + [dict(item, voters=voters + [voter])] + self.items[index+1:])
                    return True
        return False

    def remove(self, item_id):
        with self.lock:
            found = [i for i in self.items if i["id"] == item_id]
            if found:
                self._save([i for i in self.items if i["id"] != item_id])
        return found[0] if found else None

    def clear(self):
        with self.lock:
            self._save([i for i in self.items if i["played"]])

    def snapshot(self):
        def display(item):
            return dict({key: value for key, value in item.items() if key != "voters"},
                        votes=len(item.get("voters") or []))
        with self.lock:
            pending = sorted((display(i) for i in self.items if not i["played"]), key=lambda item: -item["votes"])
            played = [display(i) for i in self.items if i["played"]][-HISTORY:][::-1]
            return {"items": pending, "played": played, "pending": len(pending),
                    "playedCount": len(self.items) - len(pending), "limit": self.limit}


class Gate:
    def __init__(self, limit, period, every=0):
        self.limit, self.period, self.every = limit, period, every
        self.seen = {}
        self.lock = threading.Lock()

    def allow(self, address, *, charge=True):
        now = time.monotonic()
        with self.lock:
            if len(self.seen) >= 512:
                self.seen = {k: v for k, v in self.seen.items() if now - v[-1] < self.period}
                if len(self.seen) >= 512 and address not in self.seen:
                    return False
            events = self.seen.get(address, deque())
            while events and now - events[0] >= self.period:
                events.popleft()
            if len(events) >= self.limit or (events and now - events[-1] < self.every):
                return False
            if charge:
                events.append(now)
                self.seen[address] = events
            elif not events:
                self.seen.pop(address, None)
            return True


def search_tracks(query):
    params = urllib.parse.urlencode({"term": query, "entity": "song", "limit": 6})
    with urllib.request.urlopen("https://itunes.apple.com/search?" + params, timeout=4) as response:
        body = json.loads(response.read(256_001))
    if not isinstance(body, dict) or not isinstance(body.get("results"), list):
        raise ValueError("Respuesta de catálogo no válida")
    return [{"song": tidy(row.get("trackName"), 96), "artist": tidy(row.get("artistName"), 96)}
            for row in body["results"][:6] if isinstance(row, dict) and row.get("trackName") and row.get("artistName")]


def lan_address():
    for probe in ("1.1.1.1", "192.168.1.1"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe_socket:
                probe_socket.connect((probe, 9))   # UDP connect sends no packet
                address = probe_socket.getsockname()[0]
            if not address.startswith("127."):
                return address
        except OSError:
            continue
    try:
        return socket.gethostbyname(socket.gethostname())
    except OSError:
        return "127.0.0.1"


def qr_data_uri(text):
    """QR is optional: the queue works with the printed URL alone."""
    try:
        import qrcode
        import qrcode.image.svg
    except ImportError:
        return ""
    buffer = io.BytesIO()
    qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=1).save(buffer)
    return "data:image/svg+xml;base64," + base64.b64encode(buffer.getvalue()).decode()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 8

    def do_GET(self):
        if not self._allow_origin():
            return self._json({"error": "Origen no permitido."}, 403)
        url = urllib.parse.urlsplit(self.path)
        route = url.path.rstrip("/") or "/"
        pages = {"/": ("audience.html", "text/html; charset=utf-8", "no-store"),
                 "/mesa": ("host.html", "text/html; charset=utf-8", "no-store"),
                 "/lab.css": ("lab.css", "text/css; charset=utf-8", "no-store"),
                 "/assets/perreutt.svg": ("assets/perreutt.svg", "image/svg+xml", "public, max-age=86400"),
                 "/fonts/arcade.ttf": ("fonts/arcade.ttf", "font/ttf", "public, max-age=86400"),
                 "/fonts/grotesk.ttf": ("fonts/grotesk.ttf", "font/ttf", "public, max-age=86400")}
        if route in pages:
            name, kind, cache = pages[route]
            try:
                return self._send((WEB / name).read_bytes(), kind, cache=cache)
            except OSError:
                return self._json({"error": "Falta " + name}, 500)
        if route == "/api/queue":
            return self._json(self.server.queue.snapshot())
        if route == "/api/search":
            query = tidy(urllib.parse.parse_qs(url.query).get("q", [""])[0], 96)
            if len(query) < 2:
                return self._json({"results": []})
            if not self.server.search_gate.allow(self.client_address[0]):
                return self._json({"error": "Espera antes de volver a buscar."}, 429)
            try:
                return self._json({"results": search_tracks(query)})
            except (OSError, ValueError):
                return self._json({"error": "Catálogo no disponible. Puedes pedir la canción manualmente."}, 503)
        self._json({"error": "No existe"}, 404)

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        if not self._allow_origin():
            self.close_connection = True
            return self._json({"error": "Origen no permitido."}, 403)
        try:
            self._post()
        except OSError:
            self._json({"error": "No se pudo guardar la cola."}, 503)

    def _post(self):
        route = self.path.split("?", 1)[0].rstrip("/")
        payload = self._payload()
        if payload is None:
            self.close_connection = True
            return self._json({"error": "Petición no válida."}, 400)
        if route == "/api/request":
            if not self.server.gate.allow(self.client_address[0]):
                return self._json({"error": "Espera un segundo y vuelve a pedir."}, 429)
            item, message = self.server.queue.add(payload.get("name"), payload.get("song"), payload.get("artist"))
            answer = self.server.queue.snapshot()
            answer.update(item={"id": item["id"]} if item else None, message=message)
            return self._json(answer, 200 if item else 400)
        if route == "/api/vote":
            if not self.server.vote_gate.allow(self.client_address[0]):
                return self._json({"error": "Espera antes de votar de nuevo."}, 429)
            if type(payload.get("id")) is not int or not self.server.queue.vote(payload["id"], self.client_address[0]):
                return self._json({"error": "La petición ya no está en la cola."}, 404)
            return self._json(self.server.queue.snapshot())
        if route == "/api/host":
            pin = payload.get("pin")
            correct = isinstance(pin, str) and pin.isascii() and secrets.compare_digest(pin, self.server.pin)
            if not self.server.pin_gate.allow(self.client_address[0], charge=not correct):
                return self._json({"error": "Demasiados intentos. Espera un minuto."}, 429)
            if not correct:
                return self._json({"error": "PIN incorrecto."}, 403)
            op, item_id = payload.get("op", ""), payload.get("id")
            if op == "played":
                self.server.queue.set_played(item_id, True)
            elif op == "undo":
                self.server.queue.set_played(item_id, False)
            elif op == "remove":
                self.server.queue.remove(item_id)
            elif op == "clear":
                self.server.queue.clear()
            answer = self.server.queue.snapshot()
            answer.update(url=self.server.lan_url, qr=self.server.qr,
                          local=self.server.local_only)
            return self._json(answer)
        self._json({"error": "No existe"}, 404)

    def _allow_origin(self):
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        return host in self.server.hosts and (origin is None or origin == "http://" + host)

    def _payload(self):
        if self.headers.get_content_type() != "application/json":
            return None
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            return None
        if not 0 < length <= 4096:
            return None
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def _json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(body, "application/json; charset=utf-8", status)

    def _send(self, body, kind, status=200, cache="no-store"):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def log_message(self, fmt, *args):
        if self.server.verbose:
            super().log_message(fmt, *args)


class LabServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, queue, pin, verbose=False):
        super().__init__(address, Handler)
        self.queue, self.pin, self.verbose = queue, str(pin), verbose
        self.gate = Gate(5, 300, 2)
        self.search_gate = Gate(10, 60, 1)
        self.vote_gate = Gate(20, 60)
        self.pin_gate = Gate(5, 60)
        self.local_only = (self.server_address[0] or "").startswith(("127.", "::1", "localhost"))


def build(host="0.0.0.0", port=8099, data=DATA, pin=None, verbose=False):
    server = LabServer((host, port), Queue(data), pin or f"{secrets.randbelow(1_000_000):06d}", verbose)
    address = lan_address() if host in ("0.0.0.0", "") else host
    port = server.server_address[1]
    server.lan_url = f"http://{address}:{port}/"
    server.hosts = {f"{name}:{port}" for name in (address, "127.0.0.1", "localhost")}
    server.qr = qr_data_uri(server.lan_url)
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description="PERRE'UTT LAB — mesa de peticiones de la soirée")
    parser.add_argument("--local", action="store_true", help="solo este equipo, sin abrir la red")
    parser.add_argument("--host", default="0.0.0.0", help="interfaz de escucha")
    parser.add_argument("--port", type=int, default=8099)
    parser.add_argument("--data", default=str(DATA))
    parser.add_argument("--pin", default="", help="PIN fijo para la mesa (por defecto, uno al azar)")
    parser.add_argument("--verbose", action="store_true", help="registrar cada petición")
    args = parser.parse_args(argv)

    try:
        server = build("127.0.0.1" if args.local else args.host, args.port, args.data,
                       args.pin, args.verbose)
    except OSError as error:
        print("No se pudo abrir el puerto %d: %s" % (args.port, error))
        return 1
    base = server.lan_url
    print("\n  PERRE'UTT LAB · mesa de peticiones")
    print("  Público   " + base)
    print("  Anfitrión " + base + "mesa")
    print("  PIN de la mesa " + server.pin)
    if server.local_only:
        print("  Solo este equipo. Para que entren los móviles, quita --local.")
    else:
        print("  Si Windows pregunta por el firewall, permite solo redes privadas.")
    print("  Ctrl+C para cerrar. La cola se guarda en " + str(Path(args.data)) + "\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n  Hasta la próxima soirée.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
