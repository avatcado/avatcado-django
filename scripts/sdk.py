"""Pin one reviewed Python SDK artifact and verify the installed module bytes."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import importlib.util
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

import httpx

MODULES = {
    "avatcado/__init__.py",
    "avatcado/testing.py",
    "avatcado/_webhooks.py",
    "avatcado/_events.py",
}


def read_candidate(path: Path, digest: str, *, development: bool = False) -> str:
    if (
        not re.fullmatch(r"[a-f0-9]{64}", digest)
        or hashlib.sha256(path.read_bytes()).hexdigest() != digest
    ):
        raise ValueError("The reviewed SDK digest does not match the wheel")
    with ZipFile(path) as wheel:
        names = wheel.namelist()
        if (
            len(set(names)) != len(names)
            or not MODULES.issubset(names)
            or wheel.testzip() is not None
        ):
            raise ValueError("Invalid SDK package or missing required SDK features")
        metadata = [item for item in names if item.endswith(".dist-info/METADATA")]
        if len(metadata) != 1:
            raise ValueError("Expected one SDK distribution")
        message = BytesParser().parsebytes(wheel.read(metadata[0]))
        version = str(message["Version"])
        if message["Name"] != "avatcado" or path.name != f"avatcado-{version}-py3-none-any.whl":
            raise ValueError("Wrong SDK distribution")
        if not re.fullmatch(r"0\.(?:[89]|[1-9][0-9]+)\.[0-9]+", version) and not (
            development and version == "0.7.0"
        ):
            raise ValueError("Release checks require the compatible Python SDK")
    return version


def source_archive(revision: str) -> bytes:
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("Supply the exact public Python SDK commit")
    response = httpx.get(
        f"https://codeload.github.com/avatcado/avatcado-python/zip/{revision}",
        follow_redirects=False,
        trust_env=False,
        timeout=60,
    )
    response.raise_for_status()
    return response.content


def build_source(blob: bytes, revision: str, destination: Path) -> Path:
    prefix = f"avatcado-python-{revision}/"
    with tempfile.TemporaryDirectory() as work, ZipFile(io.BytesIO(blob)) as archive:
        if archive.comment != revision.encode("ascii"):
            raise ValueError("Unexpected SDK source revision")
        root = Path(work)
        for name in archive.namelist():
            if not name.startswith(prefix) or "\\" in name or ".." in PurePosixPath(name).parts:
                raise ValueError("Unexpected source entry")
            entry = name.removeprefix(prefix)
            if entry in {"README.md", "LICENSE", "pyproject.toml"} or re.fullmatch(
                r"src/avatcado/(?:[A-Za-z0-9_]+/)*(?:[A-Za-z0-9_]+\.py|py\.typed)", entry
            ):
                target = root / entry
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as output:
                    output.write(archive.read(name))
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                "build",
                "--no-isolation",
                "--wheel",
                "-o",
                str(destination),
                work,
            ],
            check=True,
        )
    (wheel,) = destination.glob("avatcado-*.whl")
    return wheel


def prepare(destination: Path, *, development: bool) -> tuple[Path, str]:
    revision = os.getenv("AVATCADO_PYTHON_REVISION", "")
    filename = os.getenv("AVATCADO_PYTHON_WHEEL", "")
    digest = os.getenv("AVATCADO_PYTHON_SHA256", "")
    destination.mkdir(parents=True, exist_ok=False)
    if revision:
        if filename or digest:
            raise ValueError("Choose either a reviewed wheel or a pinned SDK source")
        wheel = build_source(source_archive(revision), revision, destination)
        digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    else:
        if not filename or not digest:
            raise ValueError("The SDK wheel and its SHA-256 are both required")
        original = Path(filename)
        read_candidate(original, digest, development=development)
        wheel = destination / original.name
        shutil.copyfile(original, wheel)
    read_candidate(wheel, digest, development=development)
    return wheel.resolve(), digest


def verify_installed(path: Path, digest: str, *, development: bool = False) -> None:
    version = read_candidate(path, digest, development=development)
    spec = importlib.util.find_spec("avatcado")
    if spec is None or spec.origin is None or importlib.metadata.version("avatcado") != version:
        raise RuntimeError("The reviewed SDK is missing")
    package = Path(spec.origin).resolve().parent
    if not package.is_relative_to(Path(sys.prefix).resolve()):
        raise RuntimeError("The SDK came from outside this consumer")
    with ZipFile(path) as wheel:
        expected = {name for name in wheel.namelist() if name.startswith("avatcado/")}
        actual = {
            file.relative_to(package.parent).as_posix()
            for file in package.rglob("*")
            if file.is_file() and "__pycache__" not in file.parts
        }
        if actual != expected or any(
            (package.parent / name).read_bytes() != wheel.read(name) for name in expected
        ):
            raise RuntimeError("Installed SDK bytes differ from the approved artifact")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("sha256")
    parser.add_argument("--development", action="store_true")
    args = parser.parse_args()
    verify_installed(args.wheel, args.sha256, development=args.development)
