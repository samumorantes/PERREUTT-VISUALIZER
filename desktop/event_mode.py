"""Event startup, crash recovery and platform sleep inhibition."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time


def launcher():
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, str(Path(__file__).resolve().parents[1] / "fiesta_desktop.py")]


def watchdog_enabled(data):
    try:
        settings = json.loads((data / "desktop-settings.json").read_text(encoding="utf-8"))["settings"]
        return settings.get("eventMode") is True and settings.get("eventWatchdog") is True
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def supervise(data):
    command = launcher() + ["--event-child", *sys.argv[1:]]
    env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
    attempts = 0
    while True:
        started = time.monotonic()
        code = subprocess.run(command, env=env).returncode
        if code == 0 or not watchdog_enabled(data):
            return code
        if time.monotonic() - started > 60:
            attempts = 0
        attempts += 1
        if attempts > 3:
            return code
        time.sleep(2 ** attempts)


def set_autostart(enabled=None):
    if sys.platform != "win32":
        return False
    import winreg
    command = launcher()
    if Path(command[0]).name.lower() == "python.exe" and not getattr(sys, "frozen", False):
        pythonw = Path(command[0]).with_name("pythonw.exe")
        if pythonw.is_file():
            command[0] = str(pythonw)
    desired = subprocess.list2cmdline(command)
    path = r"Software\Microsoft\Windows\CurrentVersion\Run"
    access = winreg.KEY_QUERY_VALUE | (winreg.KEY_SET_VALUE if enabled is not None else 0)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, access) as key:
        if enabled:
            winreg.SetValueEx(key, "FIESTA Native", 0, winreg.REG_SZ, desired)
            return True
        try:
            value = winreg.QueryValueEx(key, "FIESTA Native")[0]
            if enabled is False:
                winreg.DeleteValue(key, "FIESTA Native")
                return False
            return value == desired
        except FileNotFoundError:
            return False


class EventPower:
    def __init__(self):
        self.process = None

    def set(self, enabled):
        if sys.platform == "win32":
            import ctypes
            flags = 0x80000003 if enabled else 0x80000000
            return bool(ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(flags)))
        if not enabled:
            if self.process and self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
            if self.process and self.process.stdin:
                self.process.stdin.close()
            self.process = None
            return True
        if self.process and self.process.poll() is None:
            return True
        if sys.platform == "darwin":
            command = ["caffeinate", "-di", "-w", str(os.getpid())]
        elif shutil.which("systemd-inhibit"):
            command = ["systemd-inhibit", "--what=idle:sleep", "--mode=block", "--why=FIESTA Native en evento", "cat"]
        else:
            return False
        try:
            self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL)
            return True
        except OSError:
            return False
