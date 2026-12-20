import sys
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from PySide6.QtCore import QIODevice, QLockFile, QSaveFile

from version import VERSION


_bundle_dir = Path(__file__).resolve().parent
_defaults = _bundle_dir / "default-config.zip"
_portable = sys.platform == "win32" and getattr(sys, "frozen", False) and _defaults.is_file()
CONFIG_DIR = Path(sys.executable).resolve().parent / "config" if _portable else _bundle_dir


def _replace_file(path, contents):
    path.parent.mkdir(parents=True, exist_ok=True)
    output = QSaveFile(str(path))
    if not output.open(QIODevice.OpenModeFlag.WriteOnly):
        raise OSError(f"{path}: {output.errorString()}")
    if output.write(contents) != len(contents):
        output.cancelWriting()
        raise OSError(f"{path}: {output.errorString()}")
    if not output.commit():
        raise OSError(f"{path}: {output.errorString()}")


def prepare_config():
    if not _portable:
        return

    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(CONFIG_DIR / ".update.lock"))
    if not lock.tryLock(10000):
        raise OSError(f"Could not lock the configuration directory: {CONFIG_DIR}")

    try:
        version_file = CONFIG_DIR / ".version"
        if version_file.is_file() and version_file.read_text(encoding="utf-8").strip() == VERSION:
            return

        config_root = CONFIG_DIR.resolve()
        with ZipFile(_defaults) as archive:
            for entry in archive.infolist():
                path = config_root / entry.filename
                if not path.resolve().is_relative_to(config_root):
                    raise OSError(f"Invalid configuration archive path: {entry.filename}")
                _replace_file(path, archive.read(entry))

        # A failed update keeps the old version marker so it can be retried.
        _replace_file(version_file, f"{VERSION}\n".encode("utf-8"))
    except (BadZipFile, UnicodeError) as error:
        raise OSError(f"Could not read the configuration update: {error}") from error
    finally:
        lock.unlock()
