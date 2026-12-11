import argparse
import hashlib
import importlib.metadata
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from engine import ENGINE_NAME
from mirror import SCRCPY_DIR


ROOT = Path(__file__).resolve().parent
EXE_NAME = "JJ-Chess-Tool-win64"
PYTHON_ZIP = "JJ-Chess-Tool-python-win64"
APP_FILES = (
    "app.py", "board.py", "board_stream.py", "automation.py", "engine.py", "mirror.py", "rematch.py", "settings.py",
    "start.cmd", "requirements.txt", "README.md", "THIRD_PARTY_NOTICES.md", "UI.png",
    "assets/rematch-button.png",
)
ENGINE_FILES = (ENGINE_NAME, "pikafish.nnue", "Copying.txt", "NNUE-License.md", "AUTHORS")
SCRCPY_FILES = (
    "scrcpy.exe", "scrcpy-server", "scrcpy.png", "disconnected.png", "LICENSE.txt",
    "adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll", "SDL3.dll", "libusb-1.0.dll",
    "avcodec-63.dll", "avformat-63.dll", "avutil-61.dll", "swresample-7.dll",
)


def copy_files(source: Path, destination: Path, names: tuple[str, ...]):
    destination.mkdir(parents=True, exist_ok=True)
    for name in names:
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / name, target)


def copy_python_notices(destination: Path):
    destination.mkdir()
    base = Path(sys.base_prefix)
    license_file = base / "LICENSE.txt"
    if license_file.is_file():
        shutil.copy2(license_file, destination / "CPython-LICENSE.txt")
    for package in ("Pillow", "PyInstaller"):
        dist = importlib.metadata.distribution(package)
        for file in dist.files or ():
            if ".dist-info/" in file.as_posix() and file.name.lower().startswith(("license", "copying")):
                shutil.copy2(dist.locate_file(file), destination / f"{package}-{file.name}")


def build(pikafish: Path, scrcpy: Path):
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".build-", dir=dist) as temporary:
        work = Path(temporary)
        package = work / "JJ-Chess-Tool"
        copy_files(ROOT, package, APP_FILES)
        copy_files(pikafish, package / "Pikafish", ENGINE_FILES)
        copy_files(scrcpy, package / SCRCPY_DIR.name, SCRCPY_FILES)
        python_zip = Path(shutil.make_archive(str(work / PYTHON_ZIP), "zip", work, package.name))

        notices = work / "licenses"
        copy_python_notices(notices)
        command = [
            sys.executable, "-m", "PyInstaller", "--noconfirm", "--onefile",
            "--windowed", "--noupx", "--name", EXE_NAME, "--distpath", str(work / "output"),
            "--workpath", str(work / "pyinstaller"), "--specpath", str(work / "spec"),
        ]
        for path, destination in (
            (package / "UI.png", "."), (package / "THIRD_PARTY_NOTICES.md", "."),
            (package / "assets" / "rematch-button.png", "assets"),
            (package / "Pikafish", "Pikafish"), (package / SCRCPY_DIR.name, SCRCPY_DIR.name),
            (notices, "licenses"),
        ):
            command.extend(("--add-data", f"{path}:{destination}"))
        subprocess.run([*command, str(package / "app.py")], cwd=package, check=True)

        output = (work / "output" / f"{EXE_NAME}.exe", python_zip)
        hashes = work / "SHA256SUMS.txt"
        with hashes.open("w", encoding="ascii") as checksums:
            for file in output:
                digest = hashlib.sha256()
                with file.open("rb") as release_file:
                    for chunk in iter(lambda: release_file.read(1024 * 1024), b""):
                        digest.update(chunk)
                checksums.write(f"{digest.hexdigest()}  {file.name}\n")
        for file in (*output, hashes):
            os.replace(file, dist / file.name)


def main():
    parser = argparse.ArgumentParser(description="Build both Windows x64 releases.")
    parser.add_argument("--pikafish-dir", type=Path, default=ROOT / "Pikafish")
    parser.add_argument("--scrcpy-dir", type=Path, default=SCRCPY_DIR)
    args = parser.parse_args()
    if sys.platform != "win32" or platform.machine().upper() not in {"AMD64", "X86_64"} or sys.maxsize <= 2**32:
        parser.error("Build these releases with 64-bit Python on Windows x64.")
    build(args.pikafish_dir.resolve(), args.scrcpy_dir.resolve())


if __name__ == "__main__":
    main()
