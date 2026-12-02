"""Whole-song translation planning and a persistent, successful-results-only cache."""
import html
import sqlite3
import threading
import time
import urllib.parse

from desktop.local_translation import LocalTranslator, MODELS, cache_namespace


def translation_key(text, source, target):
    # Do not reuse online translations or outputs of a different model revision.
    return "|".join((cache_namespace(source, target), source, target, text))


class TranslationWorker:
    def __init__(self, path, request, publish):
        self.path, self.request, self.publish = path, request, publish
        self.condition = threading.Condition()
        self.plan = []
        self.revision = 0
        self.closed = False
        self.plan_pair = None
        self.local = LocalTranslator(path.parent / "translation-models", self.status)

    def status(self, text):
        self.emit({"kind": "translation_engine", "text": text})

    def submit(self, jobs):
        # Replace obsolete work after a seek, song change or language change.
        with self.condition:
            self.plan = list({job[0]: job for job in jobs}.values())
            self.plan_pair = self.plan[0][2:] if self.plan else None
            self.revision += 1
            self.condition.notify()

    def close(self):
        with self.condition:
            self.closed = True
            self.condition.notify()

    def emit(self, packet):
        with self.condition:
            if not self.closed:
                self.publish(packet)

    def translate(self, text, source, target):
        if source == target or not any(c.isalpha() for c in text):
            return text
        query = urllib.parse.urlencode({"q": text, "langpair": source + "|" + target})
        code, data = self.request("https://api.mymemory.translated.net/get?" + query, timeout=8)
        if (code != 200 or not isinstance(data, dict) or
                str(data.get("responseStatus")) != "200" or data.get("quotaFinished")):
            raise RuntimeError("Servicio de traducción no disponible o cuota agotada")
        result = data.get("responseData", {}).get("translatedText")
        if not isinstance(result, str) or not result.strip():
            raise RuntimeError("Traducción vacía")
        return html.unescape(result)

    def translate_batch(self, jobs):
        source, target = jobs[0][2:]
        texts = [job[1] for job in jobs]
        needed = [i for i, text in enumerate(texts) if source != target and any(c.isalpha() for c in text)]
        if source + "-" + target in MODELS:
            self.local.cancelled = lambda: self.closed or self.plan_pair != (source, target)
            if needed:
                results = self.local.translate([texts[i] for i in needed], source, target)
            else:
                results = []
        else:
            self.local.release()
            self.status("Traducción en línea · " + source.upper() + " → " + target.upper())
            results = [self.translate(texts[i], source, target) for i in needed]
        if len(results) != len(needed) or any(not isinstance(t, str) or not t.strip() for t in results):
            raise RuntimeError("Traducción incompleta; se reintentará")
        for i, result in zip(needed, results):
            texts[i] = result
        return texts

    def run(self):
        db = None
        cache = {}
        retry_at = 0.
        try:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                db = sqlite3.connect(self.path, timeout=1)
                db.execute("CREATE TABLE IF NOT EXISTS translations (key TEXT PRIMARY KEY, text TEXT NOT NULL)")
                cache = dict(reversed(db.execute("SELECT key, text FROM translations ORDER BY rowid DESC LIMIT 10000").fetchall()))
            except (OSError, sqlite3.Error):
                self.emit({"kind": "translation_cache_error"})
                if db:
                    db.close()
                db = None
            while True:
                with self.condition:
                    while not self.closed:
                        if self.plan:
                            # Cached lines must never wait behind a slow network request.
                            i = next((i for i, job in enumerate(self.plan) if job[0] in cache), 0)
                            if self.plan[i][0] in cache or time.monotonic() >= retry_at:
                                jobs = [self.plan.pop(i)]
                                pair = jobs[0][2:]
                                if jobs[0][0] not in cache and "-".join(pair) in MODELS:
                                    while (self.plan and len(jobs) < 8 and self.plan[0][2:] == pair
                                           and self.plan[0][0] not in cache):
                                        jobs.append(self.plan.pop(0))
                                revision = self.revision
                                break
                            self.condition.wait(max(.01, retry_at - time.monotonic()))
                        else:
                            self.condition.wait(30)
                            if not self.plan:
                                self.local.release()
                    if self.closed:
                        return
                try:
                    if jobs[0][0] not in cache:
                        results = self.translate_batch(jobs)
                        for job, result in zip(jobs, results):
                            cache[job[0]] = result
                            if len(cache) > 10000:
                                cache.pop(next(iter(cache)))
                        if db:
                            try:
                                with db:
                                    db.executemany("INSERT OR REPLACE INTO translations VALUES (?, ?)",
                                                   [(job[0], result) for job, result in zip(jobs, results)])
                                    db.execute("DELETE FROM translations WHERE rowid NOT IN (SELECT rowid FROM translations ORDER BY rowid DESC LIMIT 10000)")
                            except sqlite3.Error:
                                self.emit({"kind": "translation_cache_error"})
                                db.close()
                                db = None
                    else:
                        self.status("Traducciones listas · caché local")
                    for job in jobs:
                        self.emit({"kind": "translation", "key": job[0], "text": cache[job[0]]})
                except InterruptedError:
                    continue
                except Exception as exc:
                    # Keep failures out of the cache and back off across the service,
                    # rather than spending its quota retrying every lyric frame.
                    with self.condition:
                        if revision == self.revision:
                            retry_at = time.monotonic() + 60
                            self.plan.extend(jobs)
                    for job in jobs:
                        self.emit({"kind": "translation", "key": job[0], "text": "", "error": str(exc)[:100]})
        finally:
            self.local.release()
            if db:
                db.close()
