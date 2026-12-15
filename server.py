# -*- coding: utf-8 -*-
"""
FIESTA VISUALIZER — servidor local (stdlib; dependencias opcionales para audio).

Qué hace:
  - OAuth Spotify (PKCE, sin client secret) para leer lo que estás escuchando.
  - Letra EXACTA sincronizada en tiempo real: Spicy Lyrics (TTML comunitario,
    tiempos por sílaba) -> Spotify -> LRCLIB -> lyrics.ovh.
  - Ritmo real de la canción desde Spotify Audio Analysis (lista de beats).
  - El frontend pinta la letra en grande y cambia el fondo a un color
    RGB aleatorio en cada beat.

Uso:
  python server.py   ->  http://localhost:8888
"""

import base64
from concurrent.futures import ThreadPoolExecutor, wait
import hashlib
import html
import http.server
import json
import os
from pathlib import Path
import re
import secrets
import socketserver
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from percussion import classify_genres, loopback
from lyric_consensus import Candidate, recording_match, select_timeline, valid_timeline

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(BASE, "config.json")
TOKENS = os.path.join(BASE, "token.json")
PORT = int(os.environ.get("FIESTA_PORT", "8888"))
REDIRECT_URI = "http://127.0.0.1:%d/callback" % PORT
SCOPE = "user-read-playback-state user-read-currently-playing"
UA = "FiestaVisualizer/1.0 (proyecto local, Windows)"
LRCLIB = "https://lrclib.net/api"
SPICY = "https://api.spicylyrics.org/v1/lyrics/"
# Client ID público de la app de FIESTA (PKCE, sin secreto). config.json puede
# sustituirlo por una app propia; si no existe, conectar es un solo clic.
DEFAULT_CLIENT_ID = "c23b9c49536f4f568ba91a7da51bef01"


def saved_client_id():
    try:
        with open(CONFIG, encoding="utf-8") as f:
            return (json.load(f).get("client_id") or "").strip()
    except Exception:
        return ""


def load_client_id():
    return saved_client_id() or DEFAULT_CLIENT_ID


CLIENT_ID = load_client_id()


def _load_spicy_key():
    """Clave de la API de Spicy Lyrics (solo server-side).
    Prioridad: variable de entorno SPICYLYRICS_KEY > spicy_key.txt (gitignored)."""
    key = (os.environ.get("SPICYLYRICS_KEY") or "").strip()
    if key:
        return key
    try:
        with open(os.path.join(BASE, "spicy_key.txt"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


SPICY_KEY = _load_spicy_key()

_pkce = {}          # state -> (code_verifier, expira_ts, client_id) entre /login y /callback
_track_cache = {}   # "track_id|max_words" -> {"lyrics": [...], "beats": [...], ...}
_cache_lock = threading.Lock()
_static_cache = {}
DEBUG = os.environ.get("FIESTA_DEBUG") == "1"
PKCE_TTL = 3600     # la página de Spotify puede quedar abierta antes de aceptar


def log(*args):
    """Log opcional (FIESTA_DEBUG=1): el server corre sin consola en segundo plano."""
    if DEBUG:
        print(*args)


def _bounded_cache_set(d, k, v, max_size=400):
    """Inserta con desalojo FIFO para que las cachés no crezcan sin límite."""
    with _cache_lock:
        if k not in d and len(d) >= max_size:
            d.pop(next(iter(d)), None)
        d[k] = v


def _pkce_store(state, verifier, client_id=None):
    """Guarda el verifier del login y limpia los states caducados."""
    now = time.time()
    with _cache_lock:
        for k in [k for k, v in _pkce.items() if v[1] < now]:
            _pkce.pop(k, None)
        _pkce[state] = (verifier, now + PKCE_TTL, client_id or CLIENT_ID)


def _pkce_peek(state):
    """Devuelve (verifier, client_id) sin consumir el state, para poder reintentar."""
    now = time.time()
    with _cache_lock:
        item = _pkce.get(state)
        if item and item[1] < now:
            _pkce.pop(state, None)
            item = None
    return (item[0], item[2]) if item else None


def _pkce_drop(state):
    """Consume el state cuando la sesión ya quedó guardada."""
    with _cache_lock:
        _pkce.pop(state, None)


# ---------------------------------------------------------------- helpers HTTP
_lyrics_permanent = {}     # track_id -> letras; la letra NUNCA cambia → caché permanente


def _remember_lyrics(tid, lines):
    """Caché acotada: la letra de una canción no cambia, pero la RAM sí es finita."""
    if tid:
        _bounded_cache_set(_lyrics_permanent, tid, lines, max_size=300)
    return lines

# Abridor SIN proxy: el proceso en background puede heredar proxies del sistema
# que corrompen los POST (error GFE "malformed request"); forzamos conexión directa.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def request(url, headers=None, method="GET", form=None, timeout=8, *, response_headers=None):
    h = {"User-Agent": UA, "Accept": "application/json"}
    h.update(headers or {})
    data = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        h.setdefault("Content-Type", "application/x-www-form-urlencoded")
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with _opener.open(req, timeout=timeout) as r:
            raw = r.read()
            try:
                return r.status, json.loads(raw) if raw else None
            except Exception:
                return r.status, raw
    except urllib.error.HTTPError as e:
        if response_headers is not None:
            response_headers.update(e.headers)
        try:
            raw = e.read()
        except Exception:
            raw = b""
        try:
            return e.code, json.loads(raw.decode("utf-8", "replace")) if raw else None
        except Exception:
            return e.code, None
    except Exception as e:
        return 0, str(e)


def token_exchange(form):
    """Intercambio del código por token.
    http.client como stack principal (100% fiable en este equipo); urllib como respaldo
    (a veces el WAF de Google responde 400 'malformed request' a las peticiones urllib)."""
    body = urllib.parse.urlencode(form).encode()
    try:
        import http.client
        conn = http.client.HTTPSConnection("accounts.spotify.com", timeout=10)
        conn.request("POST", "/api/token", body=body, headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": UA, "Accept": "application/json",
            "Content-Length": str(len(body)),
        })
        r = conn.getresponse()
        raw = r.read()
        try:
            parsed = json.loads(raw.decode("utf-8", "replace")) if raw else None
        except Exception:
            parsed = None
        log("[oauth] http.client -> HTTP %s" % r.status)
        return r.status, parsed
    except Exception as e:
        log("[oauth] http.client falló (%r) -> respaldo urllib" % e)
        return request("https://accounts.spotify.com/api/token", form=form)


# ---------------------------------------------------------------- tokens
_tokens_cache = {"data": None, "mtime": 0.0}
_tokens_lock = threading.Lock()
_refresh_lock = threading.Lock()


def load_tokens():
    """Lee token.json (cacheado en memoria: se consulta varias veces por segundo)."""
    try:
        mtime = os.path.getmtime(TOKENS)
    except OSError:
        return None
    with _tokens_lock:
        if _tokens_cache["data"] is not None and _tokens_cache["mtime"] == mtime:
            return _tokens_cache["data"]
    try:
        with open(TOKENS, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return None
    with _tokens_lock:
        _tokens_cache["data"], _tokens_cache["mtime"] = data, mtime
    return data


def save_tokens(t):
    """Escritura atómica: nunca deja token.json a medias si el proceso muere."""
    tmp = TOKENS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(t, f, indent=2)
    os.replace(tmp, TOKENS)
    with _tokens_lock:
        _tokens_cache["data"] = t
        try:
            _tokens_cache["mtime"] = os.path.getmtime(TOKENS)
        except OSError:
            _tokens_cache["mtime"] = 0.0


def access_token(*, rejected=None):
    """Devuelve un access token válido, refrescándolo si hace falta."""
    t = load_tokens()
    if not t:
        return None
    if t.get("expires_at", 0) > time.time() + 60 and t.get("access_token") != rejected:
        return t.get("access_token")
    with _refresh_lock:                      # un solo refresh aunque haya varios hilos
        t = load_tokens()                    # otro hilo puede haberlo refrescado ya
        if not t:
            return None
        if t.get("expires_at", 0) > time.time() + 60 and t.get("access_token") != rejected:
            return t.get("access_token")
        client_id = t.get("client_id") or CLIENT_ID
        st, data = token_exchange({
            "grant_type": "refresh_token",
            "refresh_token": t.get("refresh_token", ""),
            "client_id": client_id,
        })
        if st != 200 or not isinstance(data, dict) or not data.get("access_token"):
            log("[oauth] refresh del token falló (HTTP %s)" % st)
            return None
        t["access_token"] = data["access_token"]
        t["expires_at"] = time.time() + data.get("expires_in", 3600)
        t["client_id"] = client_id
        if data.get("refresh_token"):
            t["refresh_token"] = data["refresh_token"]
        save_tokens(t)
        return t["access_token"]


# ---------------------------------------------------------------- Spotify
_api_budget = {"count": 0, "window_start": 0.0}   # presupuesto de llamadas/30s

_api_lock = threading.Lock()   # el presupuesto lo tocan varios hilos a la vez


def api_allow(n=1):
    """Presupuesto global de llamadas a la API de Spotify: máx 60 por 30s
    (Spotify corta en ~180/30s; margen x3 para no volver a 429)."""
    now = time.time()
    with _api_lock:
        if now - _api_budget["window_start"] >= 30:
            _api_budget["window_start"] = now
            _api_budget["count"] = 0
        if _api_budget["count"] + n > 60:
            return False      # presupuesto agotado: NO llamar, usar caché
        _api_budget["count"] += n
        return True


def fetch_player(token, *, native=False):
    """Estado actual del reproductor: {is_playing, progress_ms, item}.
    Con presupuesto agotado devuelve {} (sin llamar) para no gastar cuota."""
    h = {"Authorization": "Bearer " + token}
    if not api_allow():
        return {}

    started = time.monotonic()
    headers = {}
    options = {"timeout": 4, "response_headers": headers} if native else {}
    st, data = request("https://api.spotify.com/v1/me/player/currently-playing", headers=h, **options)
    if st == 204:  # nada sonando -> probar /player (pausado sin pista activa)
        started = time.monotonic()
        st, data = request("https://api.spotify.com/v1/me/player", headers=h, **options)
        if st == 200 and data:
            data = {"item": data.get("item"), "progress_ms": data.get("progress_ms"),
                    "is_playing": bool(data.get("is_playing"))}
        else:
            data = None
    elif st == 401 or (st == 429 and not native):
        token2 = access_token(rejected=token) if native else access_token()
        if token2:
            h = {"Authorization": "Bearer " + token2}
            started = time.monotonic()
            st, data = request("https://api.spotify.com/v1/me/player/currently-playing", headers=h, **options)
            if st == 204:
                st, data = 200, None

    if st == 403:
        return {"error": "premium"}
    if st == 401:
        return {"error": "reconnect"}
    if st == 429:
        if native:
            retry = next((value for key, value in headers.items() if key.lower() == "retry-after"), "")
            return {"error": "ratelimit", "retry_after": int(retry) if retry.isdecimal() and len(retry) < 10 else 30}
        return {"error": "ratelimit"}
    if native and (st not in (200, 204) or (data is not None and not isinstance(data, dict))):
        return {"error": "offline"}
    if not data or not data.get("item"):
        return {"is_playing": False, "progress_ms": 0, "item": None}
    return {"is_playing": bool(data.get("is_playing")),
            "progress_ms": data.get("progress_ms") or 0,
            "position_at": (started + time.monotonic()) / 2,
            "item": data["item"]}


def track_info(item):
    imgs = (item.get("album") or {}).get("images") or []
    artists = item.get("artists") or []
    return {
        "id": item.get("id") or item.get("uri", ""),
        "name": item.get("name", "?"),
        "artist": ", ".join(a.get("name", "") for a in item.get("artists", [])),
        "primary_artist": artists[0].get("name", "") if artists else "",
        "artist_ids": [a["id"] for a in item.get("artists", []) if a.get("id")],
        "album": (item.get("album") or {}).get("name", ""),
        "duration_ms": item.get("duration_ms", 0),
        "cover": imgs[0]["url"] if imgs else None,
        "type": item.get("type", "track"),
    }


def _extract_back_into(item):
    """Extrae (contenido) del text y lo guarda en item['back']. Sin paréntesis = sin back."""
    txt = item.get("text", "")
    if "(" not in txt or ")" not in txt:
        return
    main_parts, back_parts = [], []
    for part in re.split(r"(\([^)]*\))", txt):
        p = part.strip()
        if not p:
            continue
        if p.startswith("(") and p.endswith(")"):
            back_parts.append(p[1:-1])
        else:
            main_parts.append(p)
    new_text = " ".join(main_parts)
    if new_text:
        item["text"] = new_text
    if back_parts:
        item["back"] = " ".join(back_parts)


# ---------------------------------------------------------------- letras (LRCLIB)
_WORD_TAG = re.compile(r"<(\d+):(\d+)(?:[.:](\d+))?>")


def _stamp(mm, ss, frac):
    """mm:ss[.cc] -> segundos (acepta 1, 2 o 3 dígitos de fracción)."""
    denom = 10 ** len(frac) if frac else 1
    return int(mm) * 60 + int(ss) + int(frac or 0) / float(denom)


def _tokens_text(tokens):
    """Une sílabas/palabras respetando `part` (sin espacio dentro de la palabra)."""
    text = ""
    for tok in tokens:
        if not text:
            text = tok["text"]
        else:
            text += ("" if tok.get("part") else " ") + tok["text"]
    return text


def _tokens_fix_end(tokens, line_end=None):
    """Rellena EndTime vacíos con el inicio del token siguiente (o el fin de línea)."""
    for i, tok in enumerate(tokens):
        if not tok.get("end") or tok["end"] <= tok.get("t", 0):
            nxt = tokens[i + 1]["t"] if i + 1 < len(tokens) else (line_end or tok["t"] + 0.35)
            tok["end"] = round(max(tok["t"] + 0.05, nxt), 3)


def _split_parentheses(txt):
    """Devuelve (texto principal, coros entre paréntesis)."""
    main_parts, back_parts = [], []
    for part in re.split(r"(\([^)]*\))", txt or ""):
        p = part.strip()
        if not p:
            continue
        if p.startswith("(") and p.endswith(")"):
            back_parts.append(p[1:-1])
        else:
            main_parts.append(p)
    return " ".join(main_parts), " ".join(back_parts)


def parse_lrc(text):
    """Convierte LRC ('[mm:ss.xx] línea') en [{t, text, back?, end?, words?}].

    Soporta LRC mejorado (etiquetas <mm:ss.xx> por palabra): esas canciones
    conservan el tiempo REAL de cada palabra en `words` y se pintan en karaoke.
    Los paréntesis (así) NO son línea separada — se devuelven en `back`."""
    out = []
    if not text:
        return out
    for m in re.finditer(r"\[(\d+):(\d+)(?:[.:](\d+))?\]([^\[\r\n]*)", text):
        line_t = _stamp(m.group(1), m.group(2), m.group(3))
        raw = m.group(4).strip()
        if not raw:
            continue
        words = []
        tags = list(_WORD_TAG.finditer(raw))
        if tags:
            prev_space = True
            for i, wm in enumerate(tags):
                wt = _stamp(wm.group(1), wm.group(2), wm.group(3))
                end = tags[i + 1].start() if i + 1 < len(tags) else len(raw)
                seg = raw[wm.end():end]
                if not seg.strip():
                    continue
                words.append({
                    "text": seg.strip(),
                    "t": round(wt, 3),
                    "end": 0.0,
                    # sin espacio antes del tag = sílaba de la misma palabra
                    "part": bool(words) and not prev_space and not seg[:1].isspace(),
                })
                prev_space = seg[-1:].isspace()
            pre = raw[:tags[0].start()].strip()
            if pre and words:
                words[0]["text"] = pre + " " + words[0]["text"]
            raw = _tokens_text(words) if words else _WORD_TAG.sub("", raw)
        main_text, back = _split_parentheses(raw)
        if not main_text:
            continue
        item = {"t": round(line_t, 3), "text": main_text}
        if back:
            item["back"] = back
        if words and not back:
            _tokens_fix_end(words)
            item["text"] = _tokens_text(words)
            item["words"] = words
            item["end"] = round(max(w["end"] for w in words), 3)
            item["kind"] = "word"
        out.append(item)
    # En LRC mejorado el último token no trae EndTime: sin esto se rellenaba en
    # 0.35 s y se quedaba "muerto" durante el resto de la frase. Usar el inicio
    # de la línea siguiente (con tope) mantiene el karaoke vivo hasta el cambio.
    for i, item in enumerate(out):
        words = item.get("words")
        if not words:
            continue
        nxt = out[i + 1]["t"] if i + 1 < len(out) else None
        last_t = words[-1]["t"]
        if nxt is not None and nxt > last_t:
            words[-1]["end"] = round(min(nxt, last_t + 2.5), 3)
            item["end"] = round(max(w["end"] for w in words), 3)
    return out


def _word_groups(tokens):
    """Agrupa sílabas en palabras: `part` significa que continúa la anterior."""
    groups, cur = [], []
    for tok in tokens:
        if tok.get("part") and cur:
            cur.append(tok)
        else:
            if cur:
                groups.append(cur)
            cur = [tok]
    if cur:
        groups.append(cur)
    return groups


def _join_groups(groups):
    toks = [t for g in groups for t in g]
    if toks:                      # la primera sílaba de la frase no arrastra `part`
        toks[0] = dict(toks[0], part=False)
    return toks


def split_phrases(lines, duration, max_words=4, *, exact=False):
    """Convierte líneas largas en FRASES CORTAS (máx. max_words palabras).

    Si la fuente trae tiempos por palabra/sílaba (Spicy Lyrics o LRC mejorado),
    cada frase empieza en el instante REAL de su primera palabra y la última
    hereda el fin de línea: nada de repartos uniformes que desincronizan."""
    MAX_W = max(1, min(int(max_words), 8))
    out = []
    for i, ln in enumerate(lines):
        start = ln["t"]
        end = ln.get("end") or (lines[i + 1]["t"] if i + 1 < len(lines)
                                else min(start + 6.0, (duration or start + 6.0)))
        span = max(end - start, 1.2)
        back = ln.get("back")
        toks = ln.get("words") or []
        if toks:
            groups = _word_groups(toks)
            if len(groups) <= MAX_W:
                item = {"t": round(start, 3), "text": ln["text"], "words": toks}
                if ln.get("end"):
                    item["end"] = round(float(ln["end"]), 3)
                if back:
                    item["back"] = back
                out.append(item)
                continue
            # cortar en puntuación y, como mucho, cada MAX_W palabras
            chunks, cur = [], []
            for g in groups:
                if cur and (len(cur) >= MAX_W or
                            re.search(r"[,;:.!?…—–]$", _tokens_text([t for x in cur for t in x]))):
                    chunks.append(cur)
                    cur = []
                cur.append(g)
            if cur:
                chunks.append(cur)
            for j, chunk in enumerate(chunks):
                ctoks = _join_groups(chunk)
                ct = start if j == 0 else ctoks[0]["t"]
                item = {"t": round(float(ct), 3), "text": _tokens_text(ctoks),
                        "words": ctoks,
                        "end": round(max(t["end"] for t in ctoks), 3)}
                if j == 0 and back:
                    item["back"] = back
                out.append(item)
            continue
        words = ln["text"].split()
        if exact or len(words) <= MAX_W:
            item = {"t": round(start, 3), "text": ln["text"]}
            if back:
                item["back"] = back
            out.append(item)
            continue
        # sin tiempos por palabra: cortar por signos y repartir el tiempo
        parts = [p.strip() for p in re.split(r"[,;:—–]\s*|\s*\.\s*|\s+-\s+", ln["text"]) if p.strip()]
        chunks = []
        for p in parts:
            ws = p.split()
            while ws:
                chunks.append(" ".join(ws[:MAX_W]))
                ws = ws[MAX_W:]
        n = len(chunks)
        for j, c in enumerate(chunks):
            item = {"t": round(start + span * j / n, 3), "text": c}
            if j == 0 and back:
                item["back"] = back
            out.append(item)
    return out


# ---------------------------------------------------------------- letras (Spicy Lyrics)
def _spicy_tokens(syls):
    """Syllables de la API -> tokens con tiempo real y bandera `part`.
    `IsPartOfWord` en una sílaba significa que la SIGUIENTE no lleva espacio."""
    out = []
    prev_join = False
    for s in (syls or []):
        if not isinstance(s, dict):
            continue
        txt = s.get("Text") or ""
        if not txt:
            continue
        try:
            t = float(s.get("StartTime") or 0)
        except (TypeError, ValueError):
            t = 0.0
        try:
            end = float(s.get("EndTime") or 0)
        except (TypeError, ValueError):
            end = 0.0
        out.append({"text": txt, "t": round(t, 3), "end": round(end, 3),
                    "part": bool(prev_join and out)})
        prev_join = bool(s.get("IsPartOfWord"))
    return out


def _parse_spicy(body):
    """Convierte la respuesta de /v1/lyrics (Type Syllable|Line|Static) en líneas.
    Syllable conserva el tiempo de cada sílaba y los coros (Background) aparte."""
    if not isinstance(body, dict):
        return []
    typ = str(body.get("Type") or "").strip().lower()
    content = body.get("Content")
    if content is None:
        content = body.get("Lines") or []
    out = []
    if typ == "syllable":
        for item in content or []:
            if not isinstance(item, dict):
                continue
            lead = item.get("Lead") or {}
            toks = _spicy_tokens(lead.get("Syllables"))
            if not toks:
                continue
            _tokens_fix_end(toks, lead.get("EndTime"))
            text = _tokens_text(toks).strip()
            if not text:
                continue
            try:
                st = float(lead.get("StartTime"))
            except (TypeError, ValueError):
                st = toks[0]["t"]
            try:
                en = float(lead.get("EndTime"))
            except (TypeError, ValueError):
                en = toks[-1]["end"]
            line = {"t": round(st, 3), "end": round(en, 3), "text": text,
                    "words": toks, "kind": "syllable", "src": "spicy"}
            backs = []
            for bg in (item.get("Background") or []):
                if not isinstance(bg, dict):
                    continue
                bt = _spicy_tokens(bg.get("Syllables"))
                if bt:
                    _tokens_fix_end(bt, bg.get("EndTime"))
                    backs.extend(bt)
            if backs:
                line["back"] = _tokens_text(backs).strip()
                line["back_words"] = backs
            out.append(line)
    elif typ == "line":
        for item in content or []:
            if not isinstance(item, dict):
                continue
            txt = (item.get("Text") or "").strip()
            if not txt:
                continue
            try:
                t = float(item.get("StartTime") or 0)
            except (TypeError, ValueError):
                t = 0.0
            try:
                en = float(item.get("EndTime") or 0)
            except (TypeError, ValueError):
                en = 0.0
            it = {"t": round(t, 3), "text": txt, "kind": "line", "src": "spicy"}
            if en > t:
                it["end"] = round(en, 3)
            main_text, back = _split_parentheses(txt)
            if main_text:
                it["text"] = main_text
            if back:
                it["back"] = back
            out.append(it)
    else:  # Static: sin tiempos; se reparten por la duración
        for item in content or []:
            txt = item.get("Text") if isinstance(item, dict) else str(item)
            txt = (txt or "").strip()
            if txt:
                out.append({"text": txt, "kind": "static", "src": "spicy"})
    return out


def fetch_lyrics_spicy(track, key, timeout=10):
    """API oficial de Spicy Lyrics: mismo catálogo TTML que la extensión.
    Jerarquía del servidor: sync comunitario -> Apple Music -> Spotify."""
    tid = track.get("id") or ""
    if not key or not tid:
        return []
    try:
        st, data = request(SPICY + urllib.parse.quote(tid),
                           headers={"Authorization": "Bearer " + key,
                                    "Accept": "application/json"}, timeout=timeout)
        if st != 200 or not isinstance(data, dict):
            if st not in (200, 404):
                log("[lyrics] spicy HTTP %s" % st)
            return []
        body = data.get("Body") if isinstance(data.get("Body"), dict) else data
        lines = _parse_spicy(body)
        if lines and all("t" not in l for l in lines):
            dur = (track.get("duration_ms") or 0) / 1000.0 or 180.0
            step = min(dur / len(lines), 9.0)
            lines = [dict(l, t=round(1.0 + i * step, 3)) for i, l in enumerate(lines)]
        src = str(body.get("source") or "spicy")
        for l in lines:
            l["src"] = src
        return lines
    except Exception as e:
        log("[lyrics] spicy:", e)
        return []


def fetch_lyrics_spotify(track, token, timeout=8):
    """Plan B: endpoint interno de letras de Spotify (usa tu token).
    LINE_SYNCED -> tiempos reales; UNSYNCED -> repartidas por la duración."""
    try:
        url = ("https://spclient.wg.spotify.com/lyrics/v1/track/%s?format=json"
               % urllib.parse.quote(track["id"]))
        st, data = request(url, headers={"Authorization": "Bearer " + token,
                                         "app-platform": "WebPlayer",
                                         "Accept": "application/json"}, timeout=timeout)
        if st == 200 and isinstance(data, dict) and data.get("lyrics"):
            ly = data["lyrics"]
            raw_lines = ly.get("lines") or []
            if ly.get("syncType") == "LINE_SYNCED":
                out = []
                for l in raw_lines:
                    w = (l.get("words") or "").strip()
                    if w:
                        try:
                            start = int(l.get("startTimeMs")) / 1000.0
                        except (TypeError, ValueError):
                            continue
                        item = {"t": start, "text": w}
                        _extract_back_into(item)
                        out.append(item)
                if out:
                    return out
            else:
                ws = [l.get("words", "").strip() for l in raw_lines if (l.get("words") or "").strip()]
                if ws:
                    dur = track.get("duration_ms", 0) / 1000.0 or 180.0
                    step = min(dur / len(ws), 9.0) if dur else 5.0
                    return [{"t": round(1.0 + i * step, 3), "text": w, "kind": "static"}
                            for i, w in enumerate(ws)]
    except Exception as e:
        print("[lyrics] spclient:", e)
    return []


def fetch_lyrics_plain(track, timeout=8):
    """Plan C: letras sin sincronizar (lyrics.ovh) repartidas por la duración."""
    try:
        url = "https://api.lyrics.ovh/v1/%s/%s" % (
            urllib.parse.quote(track.get("primary_artist") or track["artist"].split(",")[0].strip(), safe=""),
            urllib.parse.quote(track["name"], safe=""))
        st, data = request(url, timeout=timeout)
        if st == 200 and isinstance(data, dict) and data.get("lyrics"):
            raw = data["lyrics"]
            lines = []
            for l in raw.splitlines():
                l = l.strip()
                if not l or re.match(r"^\[.*\]$", l):  # saltar [Verso 1], [Coro]...
                    continue
                lines.append(l)
            if lines:
                dur = track.get("duration_ms", 0) / 1000.0 or 180.0
                step = min(dur / len(lines), 9.0) if dur else 5.0
                out = []
                for i, l in enumerate(lines):
                    item = {"t": round(1.0 + i * step, 3), "text": l}
                    _extract_back_into(item)
                    out.append(item)
                return out
    except Exception:
        pass
    return []


def _merge_alternating_voices(lines):
    """Detecta líneas con voces alternadas (Perreo -> Tra-tra, Mami -> baby -> Ey...)
    y las une como principal+back automáticamente cuando NO hay paréntesis."""
    if not lines:
        return lines
    out = []
    i = 0
    n = len(lines)
    while i < n:
        cur = lines[i]
        # Si ya tiene back, no tocar
        if cur.get("back"):
            out.append(cur)
            i += 1
            continue
        # Buscar siguientes líneas que sean MUY CORTAS (<=25 chars) y gap pequeño
        backs = []
        j = i + 1
        gap_threshold = 2.8   # gap máximo entre líneas para ser "alternada"
        while j < n:
            nxt = lines[j]
            gap = nxt["t"] - (lines[j-1]["t"] if j > 0 else cur["t"])
            # Solo agrupar si la siguiente línea es muy corta y gap pequeño
            if nxt.get("back") or len(nxt["text"]) > 25 or gap > gap_threshold:
                break
            # Stop si ya tenemos 4 backs
            if len(backs) >= 4:
                break
            backs.append(nxt)
            j += 1
        if backs and len(backs) <= 4:
            # Concatenar las siguientes líneas como back (voz alternada)
            back_text = " ".join(b["text"] for b in backs)
            new_item = {"t": cur["t"], "text": cur["text"], "back": back_text}
            out.append(new_item)
            i = j
            continue
        out.append(cur)
        i += 1
    return out


def fetch_lyrics(track, token=None):
    """Cadena de fuentes para que TODAS las canciones tengan letra con backs:
    1) Spotify interno (si tiene token y devuelve líneas) — TIENE paréntesis
    2) LRCLIB exacto
    3) LRCLIB búsqueda
    4) lyrics.ovh (sin sync)
    5) Respaldo sintético con el título — NUNCA devuelve vacío.

    Tras obtenerlas: si NO hay paréntesis, detectar voces alternadas
    (Perreo/Tra-tra/Mami/baby/ey...) y crear `back` automáticamente.

    CACHÉ PERMANENTE por track_id: la letra de una canción no cambia nunca;
    solo se busca una vez por reinicio del servidor (0 llamadas al repetir)."""
    tid = track.get("id") or ""
    if tid and tid in _lyrics_permanent:
        return _lyrics_permanent[tid]
    # 0) Spicy Lyrics: mismo catálogo comunitario que usa la extensión y, si
    #    existe, tiempos por sílaba/palabra (la máxima fidelidad disponible).
    if SPICY_KEY:
        spicy_found = fetch_lyrics_spicy(track, SPICY_KEY)
        if spicy_found:
            return _remember_lyrics(tid, spicy_found)
    dur = round(track["duration_ms"] / 1000) if track.get("duration_ms") else None

    # 1) Spotify interno primero — usa paréntesis reales para los backs
    spotify_no_backs = None
    if token:
        found = fetch_lyrics_spotify(track, token)
        if found:
            if _has_backs(found):
                return _remember_lyrics(tid, found)
            spotify_no_backs = found   # guardar por si LRCLIB tampoco tiene

    # 2) LRCLIB exacto
    params = {"artist_name": track["artist"], "track_name": track["name"],
              "album_name": track["album"]}
    if dur:
        params["duration"] = dur
    st, data = request(LRCLIB + "/get?" + urllib.parse.urlencode(params))
    if st == 200 and data and data.get("syncedLyrics"):
        lines = parse_lrc(data["syncedLyrics"])
        if _has_backs(lines):
            return _remember_lyrics(tid, lines)
        # LRCLIB sin paréntesis → detectar voces alternadas
        merged = _merge_alternating_voices(lines)
        if _has_backs(merged):
            return _remember_lyrics(tid, merged)

    # 3) LRCLIB búsqueda — PREFERIR la versión con paréntesis (backs reales)
    st, data = request(LRCLIB + "/search?" + urllib.parse.urlencode(
        {"track_name": track["name"], "artist_name": track["artist"]}))
    if st == 200 and isinstance(data, list) and data:
        # Primero intentar las versiones CON paréntesis
        for x in data:
            synced = x.get("syncedLyrics") or ""
            if not synced:
                continue
            # Solo versiones que tengan paréntesis con texto (backs reales)
            if re.search(r"\([^\d)][^)]*\)", synced):
                lines = parse_lrc(synced)
                if _has_backs(lines):
                    return _remember_lyrics(tid, lines)
        # Si ninguna tenía paréntesis, mejor coincidencia por duración
        best, best_diff = None, None
        for x in data:
            if not x.get("syncedLyrics"):
                continue
            d = abs((x.get("duration") or 0) - dur) if dur else 0
            if best is None or d < best_diff:
                best, best_diff = x, d
        if best:
            lines = parse_lrc(best["syncedLyrics"])
            if _has_backs(lines):
                return _remember_lyrics(tid, lines)
            merged = _merge_alternating_voices(lines)
            if _has_backs(merged):
                return _remember_lyrics(tid, merged)

    # 4) Spotify interno sin backs + detección de voces alternadas
    if spotify_no_backs:
        merged = _merge_alternating_voices(spotify_no_backs)
        if _has_backs(merged):
            return _remember_lyrics(tid, merged)
        return _remember_lyrics(tid, spotify_no_backs)

    # 5) lyrics.ovh y, como último recurso, letra sintética (nunca vacío)
    plain = fetch_lyrics_plain(track)
    if plain:
        merged = _merge_alternating_voices(plain)
        return _remember_lyrics(tid, merged if _has_backs(merged) else plain)
    return _remember_lyrics(tid, _fallback_lines(track))


def _fallback_lines(track):
    """Última instancia: línea mínima con el título para que JAMÁS diga NO LYRICS."""
    name = (track.get("name") or "♪").strip()
    artist = (track.get("artist") or "").strip()
    out = [{"t": 4.0, "text": "♪ %s ♪" % name}]
    if artist:
        out.append({"t": 12.0, "text": artist})
    return out


def _has_backs(lines):
    """True si al menos una línea tiene campo `back`."""
    return any("back" in l for l in lines)


# All adapters return candidates; only validated timelines can supply clock times.
_native_lyrics_cache = {}
_lyric_queries = ThreadPoolExecutor(max_workers=8, thread_name_prefix="fiesta-lyrics")


def _lrclib_candidate(track):
    params = {"artist_name": track.get("primary_artist") or track["artist"],
              "track_name": track["name"]}
    signature = dict(params, album_name=track["album"], duration=round(track["duration_ms"] / 1000))
    status, data = request(LRCLIB + "/get-cached?" + urllib.parse.urlencode(signature), timeout=1.8)
    if status == 200 and isinstance(data, dict) and recording_match(track, data) is not None:
        lrc = data.get("syncedLyrics")
        lines = parse_lrc(lrc) if isinstance(lrc, str) else []
        if valid_timeline(lines, track["duration_ms"] / 1000):
            return Candidate("LRCLIB", "lrclib", lines)
    status, data = request(LRCLIB + "/search?" + urllib.parse.urlencode(params), timeout=1.8)
    if status != 200 or not isinstance(data, list):
        return None
    found = []
    for item in data:
        if not isinstance(item, dict) or (match := recording_match(track, item)) is None:
            continue
        lrc = item.get("syncedLyrics")
        lines = parse_lrc(lrc) if isinstance(lrc, str) else []
        if valid_timeline(lines, track["duration_ms"] / 1000):
            found.append((match, lines))
    if found:
        return Candidate("LRCLIB", "lrclib", min(found, key=lambda item: item[0])[1])
    return None


def _netease_candidate(track):
    base = "https://music.163.com/api/"
    query = {"s": track["name"] + " " + (track.get("primary_artist") or track["artist"]),
             "type": 1, "limit": 10}
    status, data = request(base + "search/get?" + urllib.parse.urlencode(query), timeout=1.8)
    if status != 200 or not isinstance(data, dict) or data.get("code") != 200:
        return None
    matches = []
    for song in (data.get("result") or {}).get("songs", []):
        if not isinstance(song, dict) or not isinstance(song.get("id"), int):
            continue
        artists = [artist.get("name", "") for artist in song.get("artists", []) if isinstance(artist, dict)]
        duration = song.get("duration")
        if not artists or not isinstance(duration, (int, float)):
            continue
        metadata = {"trackName": song.get("name"), "artistName": artists[0],
                    "albumName": (song.get("album") or {}).get("name"), "duration": duration / 1000}
        match = recording_match(track, metadata)
        if match is not None:
            matches.append((match, song["id"]))
    if not matches:
        return None
    _, song_id = min(matches)
    status, data = request(base + "song/lyric?" + urllib.parse.urlencode({"id": song_id, "lv": -1}), timeout=1.8)
    if status != 200 or not isinstance(data, dict) or data.get("code") != 200:
        return None
    lrc = (data.get("lrc") or {}).get("lyric")
    if not isinstance(lrc, str):
        return None
    lines = [line for line in parse_lrc(lrc) if not re.match(r"^(作词|作曲|编曲|制作人)\s*[:：]", line["text"])]
    return Candidate("NetEase", "netease", lines)


def _catalog_candidate(name, origin, lines):
    if not lines:
        return None
    if origin == "spicy":
        reported = str(lines[0].get("src", "")).casefold()
        for source in ("spotify", "musixmatch", "lrclib", "netease"):
            if source in reported:
                origin = "spotify" if source in ("spotify", "musixmatch") else source
                break
    return Candidate(name, origin, lines, timed=origin != "ovh" and lines[0].get("kind") != "static")


def _local_candidate(track_id):
    if not re.fullmatch(r"[a-zA-Z0-9]{22}", track_id):
        return None
    path = Path(BASE) / "lyrics" / (track_id + ".lrc")
    try:
        with path.open(encoding="utf-8-sig") as stream:
            text = stream.read(256_001)
    except (OSError, UnicodeError):
        return None
    if len(text) > 256_000:
        return None
    return Candidate("LRC local", "local", parse_local_lrc(text))


def parse_local_lrc(text):
    lines = parse_lrc(text)
    offset = re.search(r"\[offset:\s*([+-]?\d{1,7})\s*\]", text, re.IGNORECASE)
    if offset:
        seconds = int(offset[1]) / 1000
        for line in lines:
            for item in [line, *line.get("words", [])]:
                for key in ("t", "end"):
                    if key in item:
                        item[key] = round(max(0, item[key] + seconds), 3)
    return lines


def fetch_native_lyrics(track, token, *, disk_cache=None):
    tid = track["id"]
    duration = track["duration_ms"] / 1000
    local = _local_candidate(tid)
    if local and valid_timeline(local.lines, duration):
        return local.lines, local.name
    cached = _native_lyrics_cache.get(tid)
    if cached and time.monotonic() < cached[0]:
        return cached[1]
    saved = disk_cache.read(tid, duration) if disk_cache and tid else None
    if saved:
        _bounded_cache_set(_native_lyrics_cache, tid, (time.monotonic() + 6 * 3600, saved), max_size=300)
        return saved
    jobs = []
    if SPICY_KEY:
        jobs.append(lambda: _catalog_candidate("Spicy Lyrics", "spicy", fetch_lyrics_spicy(track, SPICY_KEY, timeout=2.5)))
    if token:
        jobs.append(lambda: _catalog_candidate("Spotify", "spotify", fetch_lyrics_spotify(track, token, timeout=2.5)))
    jobs.extend((lambda: _lrclib_candidate(track), lambda: _netease_candidate(track),
                 lambda: _catalog_candidate("lyrics.ovh", "ovh", fetch_lyrics_plain(track, timeout=2))))
    futures = [_lyric_queries.submit(job) for job in jobs]
    done, pending = wait(futures, timeout=4)
    for future in pending:
        future.cancel()
    candidates = []
    for future in futures:
        if future in done:
            try:
                candidate = future.result()
                if candidate:
                    candidates.append(candidate)
            except (TypeError, ValueError, AttributeError, OSError) as exc:
                log("[lyrics] provider:", exc)
    result = select_timeline(candidates, duration)
    if tid:
        # Retry outages and misses sooner than a confirmed catalog result.
        ttl = 6 * 3600 if result[0] else 60
        _bounded_cache_set(_native_lyrics_cache, tid, (time.monotonic() + ttl, result), max_size=300)
        if disk_cache and result[0]:
            disk_cache.write(tid, *result)
    return result


# ---------------------------------------------------------------- ritmo (audio analysis)
def synth_beats(tempo, duration):
    """Beats sintéticos uniformes cuando Spotify no da análisis (o en demo)."""
    if not tempo or tempo <= 0:
        tempo = 120.0
    interval = 60.0 / tempo
    return [round(i * interval, 3) for i in range(int(duration / interval) + 1)]


def lyric_energy(lyrics):
    """Densidad de sílabas por segundo de la letra sincronizada.
    Proxy de energía SIN audio real (Spotify cerró audio-analysis):
    reggaetón/perreo ≈ 3.5-4.5 syl/s, baladas ≈ 1.2-1.6 syl/s. Umbral: 2.5."""
    if not lyrics or len(lyrics) < 5:
        return None
    syl_total = 0
    dur_total = 0
    for i, ln in enumerate(lyrics[:-1]):
        gap = lyrics[i + 1]["t"] - ln["t"]
        if gap <= 0 or gap > 15:
            continue
        text = (ln.get("text") or "") + " " + (ln.get("back") or "")
        syls = len(re.findall(r"[aeiouáéíóúü]+", text.lower()))
        syl_total += syls
        dur_total += gap
    if dur_total < 30:
        return None
    return syl_total / dur_total


def detect_mood(track, tempo, lyrics=None):
    """Detecta si la canción es 'chill' (balada → fluido portada) o 'party' (flashes por beat).

    Capas de detección (Spotify cerró audio-analysis, 403 desde nov 2024):
      1) BPM real < 100 (si algún día vuelve el análisis)
      2) Energía de la letra: sílabas/segundo < 2.5 → balada
      3) Palabras clave balada/acoustic/chill en título, artista o álbum
      4) Default: party
    """
    if tempo and tempo != 120.0 and tempo < 100:
        return "chill"
    energy = lyric_energy(lyrics or [])
    if energy is not None and energy < 2.5:
        return "chill"
    text = " ".join([track.get("name", ""), track.get("artist", ""), track.get("album", "")])
    if re.search(r"\b(balada|baladas|acoustic|acústico|unplugged|ballad|sad|lento|lenta|slow|"
                 r"chill|lofi|lo-fi|piano|stripped|versi[oó]n ac[uú]stica|solo voz)\b", text, re.I):
        return "chill"
    return "party"


def fetch_rhythm(track, token):
    """Ritmo real desde Spotify Audio Analysis:
    beats (pulsos), bars (compases) y sections (cambios estructurales, no necesariamente drops)."""
    try:
        st, data = request(
            "https://api.spotify.com/v1/audio-analysis/%s" % urllib.parse.quote(track["id"]),
            headers={"Authorization": "Bearer " + token})
        if st == 200 and data:
            def times(k):
                return [round(x["start"], 3) for x in (data.get(k) or [])]
            beats, bars, sections = times("beats"), times("bars"), times("sections")
            tempo = float((data.get("track") or data.get("tracks") or {}).get("tempo") or 120.0)
            if beats:
                return {"beats": beats, "bars": bars, "sections": sections, "tempo": tempo, "source": "spotify"}
    except Exception:
        pass
    tempo = 120.0
    beats = synth_beats(tempo, track["duration_ms"] / 1000)
    return {"beats": beats, "bars": beats[::4], "sections": [], "tempo": tempo, "source": "estimated"}


def enrich(track, token, max_words=4, force=False, *, include_lyrics=True):
    """Letras + ritmo con caché por canción y por tamaño de frase (6 h).

    force=True vuelve a analizar sin leer la caché (API ?force=1)."""
    tid = "%s|%s" % (track["id"], max_words if include_lyrics else "rhythm")
    cached = None if force else _track_cache.get(tid)
    if cached and time.time() - cached["at"] < 6 * 3600:
        return cached
    lyrics, beats, bars, sections, tempo = [], [], [], [], 120.0
    rhythm_source = "estimated"
    if track.get("type") == "track" and tid and not tid.startswith("spotify:local"):
        dur = track.get("duration_ms", 0) / 1000.0 or 240.0
        if include_lyrics:
            lyrics = split_phrases(fetch_lyrics(track, token), dur, max_words)
        rhythm = fetch_rhythm(track, token)
        rhythm_source = rhythm["source"]
        beats, bars, sections, tempo = (rhythm["beats"], rhythm["bars"],
                                        rhythm["sections"], rhythm["tempo"])
    res = {"lyrics": lyrics, "beats": beats, "bars": bars, "sections": sections,
           "tempo": tempo, "rhythm_source": rhythm_source, "at": time.time()}
    _bounded_cache_set(_track_cache, tid, res)
    return res


# ---------------------------------------------------------------- estado / demo
_player_cache = {"data": None, "at": 0.0, "mw": 4}
_native_player_cache = {"data": None, "at": 0.0, "mw": 4}
_ratelimited_until = 0.0   # timestamp hasta el que Spotify nos castigó (429 QUOTA_EXCEEDED)
_queue_cache = {"items": None, "at": 0.0}      # cola: 1 llamada/min máx
_cover_cache = {}          # track_id -> URL de portada (permanente)
_genre_cache = {}          # artist_id -> (fetched_at, tags); optional evidence only
_demo_start = time.time()
# cache del sync: guarda progress_ms + ts + track_id para poder servir todos los polls
# sin martillar Spotify. track_id se rellena siempre para que el cliente no recargue state.
_sync_cache = {
    "prog": 0, "is_playing": False, "track_id": "", "lyrics": [],
    "pos_at": 0.0,       # instante del reloj local al que corresponde prog
    "fetched_at": 0.0,   # último GET real a Spotify; NO usar para extrapolar progreso
}
_sync_lock = threading.Lock()   # un solo refresco a la vez aunque haya varias pestañas
MIN_FETCH = 1.5                 # segundos mínimos entre GET reales a Spotify


def _current_lyric(lyrics, pos_sec):
    """Devuelve la línea de letra activa según pos_sec (segundos), o None."""
    if not lyrics:
        return None
    idx = -1
    for i, l in enumerate(lyrics):
        if l["t"] <= pos_sec:
            idx = i
        else:
            break
    if idx < 0:
        return None
    cur = lyrics[idx]
    nxt = lyrics[idx + 1] if idx + 1 < len(lyrics) else None
    return {
        "text": cur["text"],
        "back": cur.get("back"),
        "t": cur["t"],
        "end": cur.get("end"),
        "words": cur.get("words"),
        "back_words": cur.get("back_words"),
        "kind": cur.get("kind"),
        "src": cur.get("src"),
        "next_t": nxt["t"] if nxt else None,
        "idx": idx,
    }


def _track_brief(item):
    """Datos mínimos de la pista (los que necesita la búsqueda de letras)."""
    artists = item.get("artists") or []
    return {
        "artist": artists[0].get("name", "") if artists else "",
        "name": item.get("name", ""),
        "album": (item.get("album") or {}).get("name", ""),
        "duration_ms": item.get("duration_ms", 0),
        "id": item.get("id", ""),
    }


def _refresh_sync(tok, now, include_lyrics):
    """Un GET a Spotify: actualiza posición, pista y letra del cache de sync."""
    global _ratelimited_until
    player = fetch_player(tok)
    if not player:
        return                              # presupuesto agotado: seguimos extrapolando
    _sync_cache["fetched_at"] = time.time()
    if player.get("error"):
        if player["error"] == "ratelimit":
            _ratelimited_until = now + 1200  # 20 min sin tocar la API
        return
    _sync_cache["is_playing"] = bool(player.get("is_playing"))
    _sync_cache["prog"] = player.get("progress_ms") or 0
    _sync_cache["pos_at"] = player.get("position_at", time.monotonic())
    tid = (player.get("item") or {}).get("id", "")
    if tid != _sync_cache["track_id"]:
        _sync_cache["lyrics"] = []
        _sync_cache.pop("lyrics_track", None)
    _sync_cache["track_id"] = tid
    if tid and include_lyrics and _sync_cache.get("lyrics_track") != tid:
        _sync_cache["lyrics"] = fetch_lyrics(_track_brief(player["item"]), tok)
        _sync_cache["lyrics_track"] = tid


def sync_state(*, include_lyrics=True):
    """Posición extrapolada + letra activa. Como mucho 1 GET a Spotify cada MIN_FETCH.
    Si otro hilo ya está refrescando, este solo extrapola (nunca bloquea)."""
    now = time.time()
    if not (CLIENT_ID and load_tokens()):
        elapsed = max(0.0, now - _demo_start)
        return {"progress_ms": int((elapsed % 180.0) * 1000),
                "is_playing": True, "track_id": "demo", "ts": now}
    if (now >= _ratelimited_until and now - _sync_cache["fetched_at"] >= MIN_FETCH
            and _sync_lock.acquire(blocking=False)):
        try:
            tok = access_token()
            if tok:
                _refresh_sync(tok, now, include_lyrics)
        finally:
            _sync_lock.release()
    now = time.time()  # refresh may have waited on Spotify and lyric providers
    prog = _sync_cache["prog"]
    if _sync_cache["is_playing"]:
        prog += int(max(0.0, time.monotonic() - _sync_cache["pos_at"]) * 1000)
    out = {"progress_ms": prog, "is_playing": _sync_cache["is_playing"],
           "track_id": _sync_cache["track_id"], "ts": now,
           "health": "synced" if _sync_cache["track_id"] else "waiting"}
    cur = _current_lyric(_sync_cache["lyrics"], prog / 1000.0) if include_lyrics else None
    if cur:
        out["lyric"] = cur
    return out


def demo_state():
    DUR = 40.0
    lines = [
        (0.0, "🎉 MODO DEMO 🎉"),
        (3.0, "Conecta tu Spotify"),
        (6.5, "para ver tu letra"),
        (10.0, "exacta en tiempo real"),
        (13.5, "mientras el fondo"),
        (17.0, "cambia de color"),
        (20.5, "al ritmo de la música"),
        (24.0, "— pon tu Client ID —"),
        (27.5, "en config.json"),
        (31.0, "y dale al play 🎧"),
    ]
    tempo = 124.0
    beats = synth_beats(tempo, DUR)
    return {
        "logged_in": False, "demo": True, "is_playing": True,
        "progress_ms": (time.time() * 1000) % (DUR * 1000),
        "track": {"id": "demo", "name": "Modo Demo", "artist": "Fiesta Visualizer",
                  "album": "", "duration_ms": int(DUR * 1000), "cover": None, "type": "track"},
        "lyrics": [{"t": t, "text": s} for t, s in lines],
        "beats": beats,
        "bars": beats[::4],
        "sections": beats[::32],
        "tempo": tempo,
        "mood": "party",
        "cover": None,
    }


def _empty_state():
    """Estado sin canción: pausa, cuota agotada o sesión inválida."""
    return {"logged_in": True, "demo": False, "is_playing": False, "progress_ms": 0,
            "track": None, "lyrics": [], "beats": [], "bars": [], "sections": [],
            "tempo": 120.0, "mood": "party", "cover": None}


def build_state(max_words=4, force=False, *, native=False):
    global _ratelimited_until
    player_cache = _native_player_cache if native else _player_cache
    if not CLIENT_ID or not load_tokens():
        return demo_state()
    token = access_token()
    if not token:
        return demo_state()
    now = time.time()
    # cuota de Spotify agotada: no machacar la API, servir cache hasta que pase el castigo
    if _ratelimited_until > now:
        if player_cache["data"]:
            return player_cache["data"]
        return _empty_state()
    if not force and player_cache["data"] and player_cache["mw"] == max_words and now - player_cache["at"] < 2.0:
        return player_cache["data"]
    if not api_allow():
        # presupuesto agotado: servir el último estado sin gastar cuota
        if player_cache["data"]:
            return player_cache["data"]
        return _empty_state()
    player = fetch_player(token)
    out = _empty_state()
    if player.get("error"):
        if player["error"] == "ratelimit" and player_cache["data"]:
            return player_cache["data"]  # rate-limit transitorio: sirve el último estado
        if player["error"] == "ratelimit":
            # cuota agotada (429 con Retry-After largo): estado vacío pero SIN error
            # para que el LED muestre WAIT y no OFFLINE/reconnect. Además marcar el
            # castigo global para dejar de llamar a la API hasta que expire.
            _ratelimited_until = time.time() + 1200   # 20 min de pausa prudente
            out["ratelimited"] = True
            return out
        out["error"] = player["error"]
        return out
    if not player.get("item"):
        player_cache["data"] = out
        player_cache["at"] = now
        player_cache["mw"] = max_words
        return out
    track = track_info(player["item"])
    out["is_playing"] = player["is_playing"]
    out["progress_ms"] = player["progress_ms"]
    out["position_at"] = player.get("position_at", time.monotonic())
    out["track"] = track
    enr = enrich(track, token, max_words, force and not native, include_lyrics=not native)
    if native:
        raw_lyrics, out["lyrics_status"] = fetch_native_lyrics(track, token)
        out["lyrics"] = raw_lyrics
    else:
        raw_lyrics = fetch_lyrics(track, token)
        out["lyrics"] = enr["lyrics"]
    out["beats"], out["bars"], out["sections"] = enr["beats"], enr["bars"], enr["sections"]
    out["tempo"] = enr["tempo"]
    out["rhythm_source"] = enr["rhythm_source"]
    # mood con letra SIN dividir (energía real), no las frases recortadas del enrich
    out["mood"] = detect_mood(track, enr["tempo"], raw_lyrics)
    out["cover"] = track.get("cover")
    player_cache["data"] = out
    player_cache["at"] = time.time()
    player_cache["mw"] = max_words
    return out


def oauth_page(title, message, *, links=(), detail=""):
    """Página local de resultado OAuth, legible también al volver al navegador."""
    buttons = "".join('<p><a href="%s">%s</a></p>'
                      % (html.escape(href, quote=True), html.escape(label)) for href, label in links)
    extra = '<p class="detail">%s</p>' % html.escape(detail) if detail else ""
    return ('<!doctype html><meta charset="utf-8"><title>FIESTA · %s</title>'
            '<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#101820;'
            'color:#f0f2fb;font:16px/1.5 system-ui,sans-serif}main{max-width:560px;padding:32px}'
            'h1{font-size:24px}p{margin:12px 0}a{color:#9ce9d1}'
            '.detail{color:#b9c6dc;font-size:13px}</style>'
            '<main><h1>%s</h1><p>%s</p>%s%s</main>'
            % (html.escape(title), html.escape(title), html.escape(message), extra, buttons))


# ---------------------------------------------------------------- HTTP server
class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype, cache="no-store"):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        # Defensa básica: este servidor local puede exponerse por un túnel.
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        try:
            self.wfile.write(data)
        except Exception:
            pass

    def _redirect(self, url):
        self.send_response(302)
        self.send_header("Location", url)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False),
                   "application/json; charset=utf-8")

    def _html(self, body, code=200):
        self._send(code, body, "text/html; charset=utf-8")

    def _query(self, u):
        return urllib.parse.parse_qs(u.query)

    # ---------- OAuth ----------
    def _oauth_redirect(self):
        # El servidor nativo usa un puerto libre; Spotify PKCE admite cualquier
        # puerto loopback mientras coincida la ruta registrada (/callback).
        return getattr(self.server, "redirect_uri", None) or REDIRECT_URI

    def _login(self, u):
        if not CLIENT_ID:
            self._html(oauth_page("Falta el Client ID",
                                  "Abre config.json y pega tu Client ID de Spotify, o usa la app de FIESTA."),
                       code=400)
            return
        verifier = secrets.token_urlsafe(64)[:100]
        state = secrets.token_urlsafe(16)
        _pkce_store(state, verifier)
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        q = urllib.parse.urlencode({
            "client_id": CLIENT_ID, "response_type": "code",
            "redirect_uri": self._oauth_redirect(), "scope": SCOPE,
            "state": state, "code_challenge": challenge,
            "code_challenge_method": "S256",
        })
        self._redirect("https://accounts.spotify.com/authorize?" + q)

    def _callback(self, u):
        q = self._query(u)
        state = q.get("state", [""])[0]
        if q.get("error"):
            reason = q["error"][0]
            log("[oauth] autorización rechazada: %s" % reason[:80])
            message = ("Cancelaste el acceso en Spotify. Vuelve a FIESTA y pulsa Conectar con Spotify cuando quieras."
                       if reason == "access_denied" else
                       "Spotify no autorizó el acceso (%s). Vuelve a FIESTA y pulsa Conectar con Spotify." % reason)
            self._html(oauth_page("Autorización cancelada", message,
                                  links=[("/login", "Reintentar autorización")]))
            return
        code = q.get("code", [""])[0]
        pending = _pkce_peek(state)
        log("[oauth] callback: code=%d bytes, verifier=%s" % (len(code), bool(pending)))
        if not code or not pending:
            self._html(oauth_page(
                "Enlace de autorización caducado",
                "Este enlace ya no es válido: puede haber caducado o ya se usó. "
                "Vuelve a FIESTA y pulsa Conectar con Spotify.",
                links=[("/login", "Reintentar autorización")]), code=400)
            return
        verifier, client_id = pending
        form = {
            "grant_type": "authorization_code", "code": code,
            "redirect_uri": self._oauth_redirect(), "client_id": client_id,
            "code_verifier": verifier,
        }
        st, data = 0, None
        for attempt in range(2):
            st, data = token_exchange(form)
            if st == 0 or st == 429 or st >= 500:
                log("[oauth] fallo transitorio (HTTP %s); reintento %d" % (st, attempt + 1))
                if attempt == 0:
                    time.sleep(.8)
                    continue
            break
        if st == 200 and isinstance(data, dict) and data.get("access_token"):
            try:
                save_tokens({
                    "access_token": data["access_token"],
                    "refresh_token": data.get("refresh_token", ""),
                    "expires_at": time.time() + data.get("expires_in", 3600),
                    "scope": data.get("scope", ""),
                    "client_id": client_id,
                })
            except OSError as exc:
                _pkce_drop(state)
                log("[oauth] no se pudo guardar token.json: %r" % exc)
                self._html(oauth_page(
                    "No se pudo guardar la sesión",
                    "Spotify autorizó el acceso, pero FIESTA no pudo guardar la sesión en la carpeta de datos. "
                    "Revisa que la carpeta sea escribible y vuelve a intentarlo.",
                    links=[("/login", "Reintentar autorización")]), code=500)
                return
            _pkce_drop(state)
            self._redirect("/")
            return
        error = data.get("error", "") if isinstance(data, dict) else ""
        detail = ("HTTP %s" % st) + (" · " + error if error else "")
        log("[oauth] intercambio de token -> %s" % detail)
        retry_here = st == 0 or st == 429 or st >= 500
        if retry_here:
            message = ("Spotify no pudo completar la conexión ahora mismo (red o límite temporal). "
                       "Comprueba la conexión a Internet y pulsa Reintentar.")
            links = [(self.path, "Reintentar"), ("/login", "Empezar de nuevo")]
        elif error == "invalid_client":
            message = ("El Client ID no coincide con la app que autorizaste. Vuelve a FIESTA y pulsa "
                       "Conectar con Spotify; si usas tu propia app, revisa el Client ID.")
            links = [("/login", "Volver a intentar")]
        else:
            message = ("Spotify rechazó el código de autorización. Suele pasar si el enlace se abrió dos veces, "
                       "caducó o la app no tiene registrada la dirección http://127.0.0.1:8888/callback. "
                       "Vuelve a FIESTA y pulsa Conectar con Spotify.")
            links = [("/login", "Volver a intentar")]
        self._html(oauth_page("No se pudo conectar Spotify", message, links=links, detail=detail),
                   code=502 if retry_here else 400)

    def _logout(self, u):
        try:
            os.remove(TOKENS)
        except OSError:
            pass
        with _tokens_lock:
            _tokens_cache["data"] = None
        with _sync_lock:
            _sync_cache.update({"prog": 0, "is_playing": False,
                                "track_id": "", "lyrics": []})
        self._redirect("/")

    # ---------- estáticos ----------
    def _page(self, u):
        try:
            with open(os.path.join(BASE, "index.html"), "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        except OSError:
            self._send(500, "index.html no encontrado", "text/plain")

    def _icon(self, u):
        if "ico" not in _static_cache:
            try:
                with open(os.path.join(BASE, "fiesta.ico"), "rb") as f:
                    _static_cache["ico"] = f.read()
            except OSError:
                _static_cache["ico"] = None
        if _static_cache["ico"]:
            self._send(200, _static_cache["ico"], "image/x-icon",
                       cache="public, max-age=86400")
        else:
            self._send(404, "no icon", "text/plain")

    def _font(self, p):
        """Sirve fuentes de fonts/ sin permitir rutas fuera de esa carpeta."""
        fn = os.path.basename(p)
        ext = fn.rsplit(".", 1)[-1].lower() if "." in fn else ""
        ctype = {"woff2": "font/woff2", "woff": "font/woff", "ttf": "font/ttf",
                 "otf": "font/otf"}.get(ext)
        fp = os.path.join(BASE, "fonts", fn)
        if not ctype or not os.path.isfile(fp):
            self._send(404, "no", "text/plain")
            return
        if fp not in _static_cache:
            try:
                with open(fp, "rb") as f:
                    _static_cache[fp] = f.read()
            except OSError:
                self._send(404, "no", "text/plain")
                return
        self._send(200, _static_cache[fp], ctype, cache="public, max-age=86400")

    def _tvframe(self, u):
        """Mueble de TV vintage del LAB (PNG estático cacheado en memoria)."""
        if "tvframe" not in _static_cache:
            try:
                with open(os.path.join(BASE, "tv-frame-clean.png"), "rb") as f:
                    _static_cache["tvframe"] = f.read()
            except OSError:
                _static_cache["tvframe"] = None
        if _static_cache["tvframe"]:
            self._send(200, _static_cache["tvframe"], "image/png",
                       cache="public, max-age=86400")
        else:
            self._send(404, "no frame", "text/plain")

    def _healthz(self, u):
        """Latido barato: no llama a Spotify (lo usa el lanzador para esperar al server)."""
        self._json({"ok": True, "logged_in": bool(load_tokens()),
                    "spicy": bool(SPICY_KEY)})

    # ---------- API ----------
    def _api_state(self, u):
        started = time.monotonic()
        try:
            mw = int(self._query(u).get("mw", ["4"])[0])
        except (TypeError, ValueError):
            mw = 4
        mw = max(1, min(mw, 8))
        force = "force" in self._query(u)
        try:
            out = dict(build_state(mw, force=force))
            position_at = out.pop("position_at", time.monotonic())
            if out.get("is_playing"):
                out["progress_ms"] += int(max(0.0, time.monotonic() - position_at) * 1000)
            out["server_processing_ms"] = (time.monotonic() - started) * 1000
            self._json(out)
        except Exception as e:
            self._json({"error": str(e)}, code=500)

    def _api_sync(self, u):
        started = time.monotonic()
        try:
            out = sync_state()
            out["server_processing_ms"] = (time.monotonic() - started) * 1000
            self._json(out)
        except Exception as e:
            self._json({"error": str(e)}, code=500)

    def _api_cover(self, u):
        """Portada de una pista por id (transición de vinilo: ver ya la entrante)."""
        try:
            tid = self._query(u).get("id", [""])[0]
            cover = _cover_cache.get(tid)
            if cover is None and tid and api_allow():
                tok = access_token()
                if tok:
                    st, data = request(
                        "https://api.spotify.com/v1/tracks/%s" % urllib.parse.quote(tid),
                        headers={"Authorization": "Bearer " + tok})
                    if st == 200 and isinstance(data, dict):
                        imgs = (data.get("album") or {}).get("images") or []
                        cover = imgs[-1]["url"] if imgs else None
                        _bounded_cache_set(_cover_cache, tid, cover or "")
            self._json({"cover": cover or None})
        except Exception as e:
            self._json({"cover": None, "error": str(e)})

    def _api_queue(self, u):
        """Próximas canciones (ticker inferior). 1 llamada por minuto como mucho."""
        try:
            now = time.time()
            if now - _queue_cache["at"] < 60 and _queue_cache["items"] is not None:
                self._json({"queue": _queue_cache["items"]})
                return
            tok = access_token()
            if not tok or not api_allow():
                self._json({"queue": _queue_cache["items"] or []})
                return
            st, data = request("https://api.spotify.com/v1/me/player/queue",
                               headers={"Authorization": "Bearer " + tok})
            items = []
            if st == 200 and isinstance(data, dict):
                for it in (data.get("queue") or [])[:5]:
                    artists = ", ".join(a.get("name", "") for a in it.get("artists", []))
                    imgs = (it.get("album") or {}).get("images") or []
                    items.append({
                        "name": it.get("name", "?"),
                        "artist": artists,
                        "cover": imgs[-1]["url"] if imgs else None,
                    })
            _queue_cache["items"] = items
            _queue_cache["at"] = now
            self._json({"queue": items})
        except Exception as e:
            self._json({"queue": [], "error": str(e)})

    def _api_genre(self, u):
        """Cache artist evidence separately: genre lookups must not delay sync."""
        ids = self._query(u).get("artists", [""])[0].split(",")[:3]
        tags = []
        token = None
        for artist_id in ids:
            if not re.fullmatch(r"[A-Za-z0-9]{22}", artist_id):
                continue
            cached = _genre_cache.get(artist_id)
            if not cached or time.time() - cached[0] > 3600:
                artist_tags = []
                if time.time() >= _ratelimited_until and api_allow():
                    token = token or access_token()
                    if token:
                        status, data = request("https://api.spotify.com/v1/artists/" + artist_id,
                                               headers={"Authorization": "Bearer " + token}, timeout=3)
                        if status == 200 and isinstance(data, dict):
                            artist_tags = [x for x in data.get("genres", []) if isinstance(x, str)]
                cached = (time.time(), artist_tags)
                _bounded_cache_set(_genre_cache, artist_id, cached)
            tags.extend(cached[1])
        self._json({**classify_genres(tags), "tags": sorted(set(tags))})

    def _api_percussion(self, u):
        """SSE carries derived events only; never audio samples."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.connection.settimeout(3)
        sequence = loopback.subscribe()
        try:
            while True:
                next_sequence, packet = loopback.wait(sequence)
                if next_sequence == sequence:
                    self.wfile.write(b": heartbeat\n\n")
                else:
                    self.wfile.write(("data: " + json.dumps(packet) + "\n\n").encode("utf-8"))
                self.wfile.flush()
                sequence = next_sequence
                if packet.get("state") == "unavailable" and (loopback.thread is None or not loopback.thread.is_alive()):
                    break
        except (OSError, ConnectionError):
            pass
        finally:
            loopback.unsubscribe()

    # ---------- router ----------
    def _shader_bundle(self, u):
        """Serve only the public, prebuilt effects bundle; never arbitrary paths."""
        try:
            with open(os.path.join(BASE, "assets", "fiesta-shaders.js"), "rb") as f:
                self._send(200, f.read(), "text/javascript; charset=utf-8")
        except OSError:
            self._send(404, "effects bundle missing", "text/plain")

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        route = _ROUTES.get(u.path)
        if route:
            route(self, u)
        elif u.path.startswith("/fonts/"):
            self._font(u.path)
        else:
            self._send(404, "no encontrado", "text/plain")


_ROUTES = {
    "/api/percussion": Handler._api_percussion,
    "/api/genre": Handler._api_genre,
    "/assets/fiesta-shaders.js": Handler._shader_bundle,
    "/": Handler._page,
    "/index.html": Handler._page,
    "/healthz": Handler._healthz,
    "/tv-frame-clean.png": Handler._tvframe,
    "/api/state": Handler._api_state,
    "/api/sync": Handler._api_sync,
    "/api/track-cover": Handler._api_cover,
    "/api/queue": Handler._api_queue,
    "/login": Handler._login,
    "/callback": Handler._callback,
    "/logout": Handler._logout,
    "/favicon.ico": Handler._icon,
    "/fiesta.ico": Handler._icon,
}


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def port_in_use(port):
    """True si ya hay un servidor escuchando en el puerto (evita duplicados)."""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
        return False
    except OSError:
        return True
    finally:
        s.close()


def auth_server(handler):
    """Servidor local solo para OAuth, siempre en un puerto libre asignado por
    el sistema. Spotify PKCE acepta cualquier puerto loopback mientras coincida
    la ruta /callback registrada; así no choca con la edición web en 8888."""
    srv = Server(("127.0.0.1", 0), handler)
    srv.redirect_uri = "http://127.0.0.1:%d/callback" % srv.server_address[1]
    return srv


if __name__ == "__main__":
    if port_in_use(PORT):
        print("Ya hay un Fiesta Visualizer en el puerto %d — saliendo." % PORT)
        raise SystemExit(0)
    print("=" * 52)
    print("  FIESTA VISUALIZER  ->  http://localhost:%d" % PORT)
    print("  proxies visibles por este proceso:", urllib.request.getproxies() or "ninguno")
    if not CLIENT_ID:
        print("  AVISO: config.json sin client_id -> MODO DEMO")
        print("  (sigue el README.md para conectar tu Spotify)")
    print("  Ctrl+C para salir")
    print("=" * 52)
    Server(("127.0.0.1", PORT), Handler).serve_forever()
