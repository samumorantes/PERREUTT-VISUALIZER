"""Fail when a release folder has missing, mismatched or truncated assets."""
import hashlib
import sys
from pathlib import Path


def digest(path):
    value = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1 << 20), b""):
            value.update(chunk)
    return value.hexdigest()


def expected():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from desktop.version import VERSION
    return {
        f"FIESTA-Native-Setup-{VERSION}.exe",
        f"FIESTA-Native-{VERSION}-linux-x86_64.tar.gz",
        f"FIESTA-Native-{VERSION}-darwin-arm64.dmg",
        f"FIESTA-Native-{VERSION}-darwin-x86_64.dmg",
    }


def problems(folder, complete=False):
    names = {path.name for path in folder.iterdir() if path.is_file()}
    if not names:
        yield "no hay assets para publicar"
        return
    if complete:
        for name in sorted(expected() - names):
            yield f"falta {name}"
    checked = set()
    for checksum in folder.glob("*.sha256"):
        parts = checksum.read_text(encoding="utf-8").split()
        if len(parts) != 2:
            yield f"{checksum.name}: formato de checksum no válido"
            continue
        name = parts[1].lstrip("*")
        if name not in names:
            yield f"{checksum.name}: falta {name}"
            continue
        checked.add(name)
        if digest(folder / name) != parts[0].lower():
            yield f"{name}: el SHA-256 no coincide"
    for name in sorted(names - checked):
        if not name.endswith(".sha256"):
            yield f"{name}: falta su SHA-256"
    # The Inno setup header sits at the very end; a cut file loses it.
    for path in folder.glob("*.exe"):
        with path.open("rb") as file:
            file.seek(max(0, path.stat().st_size - 10_000_000))
            tail = file.read()
        if b"Inno Setup Setup Data" not in tail:
            yield f"{path.name}: el instalador está incompleto"


def main(folder, complete=False):
    errors = list(problems(Path(folder), complete))
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print("Assets verificados.")
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    folder = next((arg for arg in args if not arg.startswith("--")), ".")
    sys.exit(main(folder, "--complete" in args))
