import subprocess
import sys
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ReleaseAssets(unittest.TestCase):
    def check(self, folder, *args):
        result = subprocess.run([sys.executable, str(ROOT / "scripts" / "check_release.py"), str(folder), *args],
                                capture_output=True, text=True)
        return result.returncode, result.stderr

    def write(self, folder, name, data=b"x"):
        path = folder / name
        path.write_bytes(data)
        import hashlib
        (folder / (name + ".sha256")).write_text(
            hashlib.sha256(data).hexdigest() + "  " + name + "\n", encoding="utf-8")

    def test_accepts_complete_inno_installer(self):
        with tempfile.TemporaryDirectory() as folder:
            self.write(Path(folder), "FIESTA-Native-Setup-1.0.0.exe",
                       b"MZ" + b"x" * 100 + b"Inno Setup Setup Data (6.7.0)" + b"\0" * 20)
            code, error = self.check(folder)
            self.assertEqual((code, error.strip()), (0, ""))

    def test_rejects_truncated_installer(self):
        with tempfile.TemporaryDirectory() as folder:
            self.write(Path(folder), "FIESTA-Native-Setup-2.6.1.exe", b"MZ" + b"x" * 500)
            code, error = self.check(folder)
            self.assertEqual(code, 1)
            self.assertIn("incompleto", error)

    def test_complete_mode_requires_every_platform(self):
        from desktop.version import VERSION
        names = [f"FIESTA-Native-Setup-{VERSION}.exe",
                 f"FIESTA-Native-{VERSION}-linux-x86_64.tar.gz",
                 f"FIESTA-Native-{VERSION}-darwin-arm64.dmg",
                 f"FIESTA-Native-{VERSION}-darwin-x86_64.dmg"]
        with tempfile.TemporaryDirectory() as folder:
            for name in names:
                self.write(Path(folder), name,
                           b"MZ" + b"Inno Setup Setup Data" if name.endswith(".exe") else b"x")
            code, error = self.check(folder, "--complete")
            self.assertEqual((code, error.strip()), (0, ""))
            (Path(folder) / names[0]).unlink()
            (Path(folder) / (names[0] + ".sha256")).unlink()
            code, error = self.check(folder, "--complete")
            self.assertEqual(code, 1)
            self.assertIn("falta", error)

    def test_rejects_empty_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            code, error = self.check(folder)
            self.assertEqual(code, 1)
            self.assertIn("no hay assets", error)

    def test_rejects_missing_or_mismatched_checksum(self):
        with tempfile.TemporaryDirectory() as folder:
            self.write(Path(folder), "FIESTA-Native-Setup-1.0.0.exe",
                       b"MZ" + b"Inno Setup Setup Data" + b"\0" * 20)
            (Path(folder) / "FIESTA-Native-Setup-1.0.0.exe.sha256").write_text("0" * 64 + "  FIESTA-Native-Setup-1.0.0.exe\n")
            code, error = self.check(folder)
            self.assertEqual(code, 1)
            self.assertIn("no coincide", error)
            (Path(folder) / "FIESTA-Native-Setup-1.0.0.exe.sha256").unlink()
            code, error = self.check(folder)
            self.assertEqual(code, 1)
            self.assertIn("falta su SHA-256", error)
