import hashlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from desktop.local_translation import download_model, valid_file


class ModelDownloadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.payload = b"verified model data"
        self.spec = {"size": len(self.payload), "sha256": hashlib.sha256(self.payload).hexdigest()}
        self.model = {"repository": "example/model", "revision": "a" * 40, "files": {"model.bin": self.spec}}
        self.manifest = patch("desktop.local_translation.MODELS", {"es-fr": self.model})
        self.manifest.start()

    def tearDown(self):
        self.manifest.stop()
        self.tmp.cleanup()

    def test_verified_download_is_reused_offline_and_tampering_detected(self):
        with patch("urllib.request.urlopen", return_value=io.BytesIO(self.payload)) as fetch:
            folder = download_model(self.root, "es-fr", Mock(), lambda: False)
            self.assertIn("a" * 40, fetch.call_args.args[0])
        with patch("urllib.request.urlopen", side_effect=AssertionError("Must remain offline")):
            self.assertEqual(download_model(self.root, "es-fr", Mock(), lambda: False), folder)
        (folder / "model.bin").write_bytes(b"x" * len(self.payload))
        self.assertFalse(valid_file(folder / "model.bin", self.spec))

    def test_corrupt_download_is_not_installed_and_partial_file_removed(self):
        with patch("urllib.request.urlopen", return_value=io.BytesIO(b"x" * len(self.payload))):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                download_model(self.root, "es-fr", Mock(), lambda: False)
        self.assertEqual(list(self.root.rglob("*.part")), [])
        self.assertEqual(list(self.root.rglob("model.bin")), [])

    def test_cancellation_does_not_start_download(self):
        with patch("urllib.request.urlopen") as fetch:
            with self.assertRaises(InterruptedError):
                download_model(self.root, "es-fr", Mock(), lambda: True)
            fetch.assert_not_called()
