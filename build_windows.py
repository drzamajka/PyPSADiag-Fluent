import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def main():
    root = Path(__file__).resolve().parent
    build_dir = root / "build"
    build_dir.mkdir(exist_ok=True)
    destination = root / "dist" / "PyPSADiag"

    # PyInstaller can delete its output on rebuild. Keep the installation outside its staging area.
    with TemporaryDirectory(prefix="windows-package-", dir=build_dir) as temporary_dir:
        staging = Path(temporary_dir)
        subprocess.run(
            [sys.executable, "-m", "PyInstaller", "--workpath", str(staging / "work"),
             "--distpath", str(staging / "dist"), "main.spec", "--", "--windows-onedir"],
            cwd=root,
            check=True,
        )

        package = staging / "dist" / "PyPSADiag"
        shutil.copytree(package / "_internal", destination / "_internal", dirs_exist_ok=True)
        shutil.copy2(package / "PyPSADiag-windows.exe", destination)

    print(f"Windows package: {destination}")


if __name__ == "__main__":
    main()
