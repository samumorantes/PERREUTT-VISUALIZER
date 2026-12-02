import queue
from contextlib import closing
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock

from PySide6.QtCore import QCoreApplication
from desktop.controller import Controller
from desktop.translation import TranslationWorker, translation_key


def job(text, target="fr", source="de"):
    return (translation_key(text, source, target), text, source, target)


def response(text="Danse avec moi"):
    return 200, {"responseStatus": 200, "responseData": {"translatedText": text}}


class TranslationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "translations.sqlite3"
        self.workers = []

    def tearDown(self):
        for worker, thread in self.workers:
            worker.close()
            thread.join(2)
            self.assertFalse(thread.is_alive())
        self.tmp.cleanup()

    def start(self, jobs, request, local=None):
        packets = queue.Queue()
        worker = TranslationWorker(self.path, request,
                                   lambda p: packets.put(p) if p["kind"] != "translation_engine" else None)
        if local is not None:
            worker.local = local
        worker.submit(jobs)
        thread = threading.Thread(target=worker.run, daemon=True)
        self.workers.append((worker, thread))
        thread.start()
        return worker, thread, packets

    def test_repeated_lines_are_translated_once_and_survive_restart(self):
        request = Mock(return_value=response())
        worker, thread, packets = self.start([job("Baila"), job("Baila")], request)
        self.assertEqual(packets.get(timeout=2)["text"], "Danse avec moi")
        worker.close()
        thread.join(2)
        self.assertEqual(request.call_count, 1)
        offline = Mock(side_effect=AssertionError("Must use disk cache"))
        _, _, packets = self.start([job("Baila")], offline)
        self.assertEqual(packets.get(timeout=2)["text"], "Danse avec moi")
        offline.assert_not_called()

    def test_language_pairs_are_separate(self):
        request = Mock(side_effect=[response("Danse"), response("Dance")])
        _, _, packets = self.start([job("Baila"), job("Baila", "en")], request)
        results = [packets.get(timeout=2), packets.get(timeout=2)]
        self.assertEqual([p["text"] for p in results], ["Danse", "Dance"])
        self.assertNotEqual(results[0]["key"], results[1]["key"])

    def test_failure_is_not_persisted_and_service_backs_off(self):
        request = Mock(return_value=(429, {}))
        worker, thread, packets = self.start([job("Baila"), job("Otra")], request)
        self.assertTrue(packets.get(timeout=2)["error"])
        worker.close()
        thread.join(2)
        self.assertEqual(request.call_count, 1)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM translations").fetchone()[0], 0)
        _, _, packets = self.start([job("Baila")], Mock(return_value=response()))
        self.assertTrue(packets.get(timeout=2)["text"])

    def test_cached_lines_are_delivered_before_uncached_lines(self):
        worker, thread, packets = self.start([job("Baila")], Mock(return_value=response()))
        packets.get(timeout=2)
        worker.close()
        thread.join(2)
        _, _, packets = self.start([job("Nueva"), job("Baila")], Mock(return_value=response("Nouveau")))
        self.assertEqual(packets.get(timeout=2)["key"], job("Baila")[0])
        self.assertEqual(packets.get(timeout=2)["key"], job("Nueva")[0])

    def test_new_plan_replaces_obsolete_work_after_inflight_request(self):
        entered, release = threading.Event(), threading.Event()
        def request(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(2))
            return response()
        requester = Mock(side_effect=request)
        worker, _, packets = self.start([job("En curso"), job("Antigua")], requester)
        try:
            self.assertTrue(entered.wait(2))
            worker.submit([job("Nueva")])
        finally:
            release.set()
        results = [packets.get(timeout=2), packets.get(timeout=2)]
        self.assertEqual([p["key"] for p in results], [job("En curso")[0], job("Nueva")[0]])
        self.assertEqual(requester.call_count, 2)

    def test_local_precomputation_is_batched_deduplicated_and_cached(self):
        local = Mock()
        local.translate.side_effect = lambda texts, source, target: ["FR: " + text for text in texts]
        request = Mock(side_effect=AssertionError("Local lyrics must not be uploaded"))
        jobs = [job(f"Línea {i}", source="es") for i in range(20)]
        worker, thread, packets = self.start(jobs + jobs, request, local)
        for _ in range(20):
            self.assertTrue(packets.get(timeout=2)["text"].startswith("FR: "))
        worker.close()
        thread.join(2)
        self.assertEqual([len(c.args[0]) for c in local.translate.call_args_list], [8, 8, 4])
        request.assert_not_called()
        offline = Mock()
        offline.translate.side_effect = AssertionError("Cached lyrics must not load a model")
        _, _, packets = self.start(jobs, request, offline)
        for _ in range(20):
            self.assertTrue(packets.get(timeout=2)["text"])
        offline.translate.assert_not_called()

    def test_incomplete_local_batch_is_not_cached_or_sent_online(self):
        local = Mock()
        local.translate.return_value = ["Un résultat"]
        request = Mock()
        worker, thread, packets = self.start([job("Uno", source="es"), job("Dos", source="es")], request, local)
        self.assertTrue(packets.get(timeout=2)["error"])
        worker.close()
        thread.join(2)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM translations").fetchone()[0], 0)
        request.assert_not_called()

    def test_local_cache_is_distinct_from_legacy_online_cache(self):
        key = translation_key("Baila", "es", "fr")
        self.assertNotEqual(key, "es|fr|Baila")
        self.assertIn("opus-int8-v1-", key)


class TranslationPlanningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def test_entire_song_prepared_without_translation_window_and_reprioritized(self):
        with tempfile.TemporaryDirectory() as tmp:
            controller = Controller(tmp, smoke=True)
            controller.timer.stop()
            try:
                controller.state.update(demo=False, lyrics=[{"t": i * 10, "text": f"Línea {i}"} for i in range(40)])
                controller.clock.update(0, False, "song")
                controller.prepare_translations()
                self.assertFalse(controller.translation_active)
                self.assertEqual(len(controller.translator.plan), 40)
                controller.clock.update(210, False, "song")
                controller.prepare_translations()
                self.assertEqual(controller.translator.plan[0][1], "Línea 21")
                controller.setSetting("toLang", "fr")
                self.assertTrue(all(j[3] == "fr" for j in controller.translator.plan))
                controller.receive({"kind": "translation", "key": "es|en|Línea 21", "text": "Old language"})
                controller.translation_active = True
                controller._lyric.update(text="Línea 21", title=False)
                controller.update_translation()
                self.assertNotEqual(controller.lyric["translated"], "Old language")
                controller.begin_track_transition("next")
                self.assertEqual(controller.translator.plan, [])
            finally:
                controller.shutdown()
                controller.deleteLater()
