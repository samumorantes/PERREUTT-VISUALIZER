"""PERRE'UTT LAB — mesa de peticiones de la soirée latina de la UTT.

Only the standard library. The audience uses the browser they already have:
no app, no account, no third-party service. The queue is one local JSON file,
so a restart in the middle of the night does not lose the requests.

  python -m perreutt_lab.lab          # phones on the same Wi-Fi
  python -m perreutt_lab.lab --local  # private test on this computer
"""
import argparse
import base64
import io
import json
import os
import re
import secrets
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
WEB = HERE / "web"
DATA = Path(os.environ.get("LAB_DATA") or HERE.parent / "data" / "lab-queue.json")
LIMIT = 80          # pending requests; a full room cannot flood the desk
HISTORY = 10        # played requests kept visible for the host


def tidy(text, length):
    return re.sub(r"\s+", " ", str(text or "")).strip()[:length]


class Queue:
    def __init__(self, path=DATA, limit=LIMIT, now=time.time):
        self.path, self.limit, self.now = Path(path), limit, now
        self.lock = threading.Lock()
        self.items, self.next_id = [], 1
        self._load()

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.items = [i for i in data.get("items", []) if i.get("id") and i.get("song")]
            self.next_id = max([i["id"] for i in self.items] or [0]) + 1
        except (OSError, ValueError, AttributeError, TypeError):
            self.items, self.next_id = [], 1

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps({"items": self.items}, ensure_ascii=False), encoding="utf-8")
        temp.replace(self.path)   # atomic: a crash never leaves half a queue

    def add(self, name, song):
        name, song = tidy(name, 24), tidy(song, 96)
        if not song:
            return None, "Escribe qué canción quieres."
        with self.lock:
            pending = [i for i in self.items if not i["played"]]
            for item in pending:
                if item["song"].casefold() == song.casefold():
                    return item, "Ya está pedida: la mesa la tiene."
            if len(pending) >= self.limit:
                return None, "La mesa está llena. Pídela dentro de un rato."
            item = {"id": self.next_id, "name": name or "Anónimo", "song": song,
                    "at": self.now(), "played": False}
            self.next_id += 1
            self.items.append(item)
            self.items = self.items[-500:]
            self._save()
        return item, "Pedida. La mesa la ve al instante."

    def set_played(self, item_id, played=True):
        with self.lock:
            for item in self.items:
                if item["id"] == item_id and item["played"] != played:
                    item["played"] = played
                    self._save()
                    return item
        return None

    def remove(self, item_id):
        with self.lock:
            found = [i for i in self.items if i["id"] == item_id]
            if found:
                self.items = [i for i in self.items if i["id"] != item_id]
                self._save()
        return found[0] if found else None

    def clear(self):
        with self.lock:
            self.items = [i for i in self.items if i["played"]]
            self._save()

    def snapshot(self):
        with self.lock:
            pending = [dict(i) for i in self.items if not i["played"]]
            played = [dict(i) for i in self.items if i["played"]][-HISTORY:][::-1]
            return {"items": pending, "played": played, "pending": len(pending),
                    "playedCount": len(self.items) - len(pending), "limit": self.limit}


class Gate:
    """One request every two seconds per phone: a double tap is not a request."""
    def __init__(self, every=2.0):
        self.every, self.seen = every, {}

    def allow(self, address):
        now = time.monotonic()
        if now - self.seen.get(address, 0) < self.every:
            return False
        if len(self.seen) > 400:
            self.seen = {k: v for k, v in self.seen.items() if now - v < 60}
        self.seen[address] = now
        return True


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

    def do_GET(self):
        route = self.path.split("?", 1)[0].rstrip("/") or "/"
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
        self._json({"error": "No existe"}, 404)

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        route = self.path.split("?", 1)[0].rstrip("/")
        payload = self._payload()
        if payload is None:
            return self._json({"error": "Petición no válida."}, 400)
        if route == "/api/request":
            if not self.server.gate.allow(self.client_address[0]):
                return self._json({"error": "Espera un segundo y vuelve a pedir."}, 429)
            item, message = self.server.queue.add(payload.get("name"), payload.get("song"))
            answer = self.server.queue.snapshot()
            answer.update(item=item, message=message)
            return self._json(answer, 200 if item else 400)
        if route == "/api/host":
            if not secrets.compare_digest(str(payload.get("pin", "")), self.server.pin):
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
            answer.update(url=self.server.lan_url, qr=qr_data_uri(self.server.lan_url),
                          local=self.server.local_only)
            return self._json(answer)
        self._json({"error": "No existe"}, 404)

    def _payload(self):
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
        self.gate, self.lan_url = Gate(), ""
        self.local_only = (self.server_address[0] or "").startswith(("127.", "::1", "localhost"))


def build(host="0.0.0.0", port=8099, data=DATA, pin=None, verbose=False):
    server = LabServer((host, port), Queue(data), pin or str(secrets.randbelow(9000) + 1000), verbose)
    address = lan_address() if host in ("0.0.0.0", "") else host
    server.lan_url = "http://%s:%d/" % (address, server.server_address[1])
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
    print("  Anfitrión " + base + "mesa?pin=" + server.pin)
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
