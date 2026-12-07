import platform
import re
import sys

VERSION = "2.7.0"
REPOSITORY = "https://github.com/samumorantes/PERREUTT-VISUALIZER"
LATEST = "https://api.github.com/repos/samumorantes/PERREUTT-VISUALIZER/releases/latest"


def release_update(data, system=None, machine=None):
    if not isinstance(data, dict):
        raise ValueError("No se pudo consultar la última versión.")
    tag = data.get("tag_name", "")
    match = re.fullmatch(r"v(\d{1,4})\.(\d{1,4})\.(\d{1,4})", tag) if isinstance(tag, str) else None
    if not match:
        raise ValueError("GitHub no devolvió una versión reconocida.")
    if tuple(map(int, match.groups())) <= tuple(map(int, VERSION.split("."))):
        return {}
    version = tag[1:]
    system, machine = system or sys.platform, (machine or platform.machine()).lower()
    if system == "win32":
        name = f"FIESTA-Native-Setup-{version}.exe"
    else:
        machine = {"amd64": "x86_64", "aarch64": "arm64" if system == "darwin" else "aarch64"}.get(machine, machine)
        ext = "dmg" if system == "darwin" else "tar.gz"
        name = f"FIESTA-Native-{version}-{system}-{machine}.{ext}"
    page = REPOSITORY + "/releases/tag/" + tag
    available = any(isinstance(asset, dict) and asset.get("name") == name for asset in (data.get("assets") or []))
    return dict(updateVersion=version, updatePage=page,
                updateDownload=REPOSITORY + "/releases/download/" + tag + "/" + name if available else "")
