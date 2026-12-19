"""Run a pinned SDK against a supported Django release and clean package consumers."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import venv
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

from scripts.sdk import prepare, read_candidate

ROOT = Path(__file__).resolve().parents[1]
DEMO = """200 registered
422 unregistered
422 format
422 unsupported
503 pending
409 review
"""
MATRIX = {
    "5.2": range(10, 15),
    "6.0": range(12, 15),
    "6.1": range(12, 16),
}


def run(args: list[str], cwd: Path, *, source: bool = False, capture: bool = False) -> str:
    env = os.environ.copy()
    for name in (
        "AVATCADO_API_KEY",
        "AVATCADO_BASE_URL",
        "AVATCADO_WEBHOOK_SECRET",
        "PYTHONPATH",
        "DJANGO_SETTINGS_MODULE",
    ):
        env.pop(name, None)
    if source:
        env["PYTHONPATH"] = str(ROOT / "src")
    env.update(
        PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1", PIP_DISABLE_PIP_VERSION_CHECK="1"
    )
    return (
        subprocess.run(
            args,
            check=True,
            cwd=cwd,
            env=env,
            text=True,
            stdout=subprocess.PIPE if capture else None,
        ).stdout
        or ""
    )


def package_files() -> set[str]:
    return {
        item.relative_to(ROOT / "src").as_posix()
        for item in (ROOT / "src/avatcado_django").glob("*")
        if item.suffix == ".py" or item.name == "py.typed"
    }


def inspect_distribution(path: Path) -> None:
    expected = package_files()
    if path.suffix == ".whl":
        with ZipFile(path) as wheel:
            wheel_files = wheel.namelist()
            if len(set(wheel_files)) != len(wheel_files) or wheel.testzip() is not None:
                raise RuntimeError("Damaged wheel")
            tag = path.name.removesuffix("-py3-none-any.whl")
            if not re.fullmatch(r"avatcado_django-[0-9]+\.[0-9]+\.[0-9]+", tag):
                raise RuntimeError("Unexpected wheel name")
            metadata = {
                f"{tag}.dist-info/{file}"
                for file in ("METADATA", "WHEEL", "RECORD", "licenses/LICENSE")
            }
            if set(wheel_files) != expected | metadata or any(
                wheel.read(name) != (ROOT / "src" / name).read_bytes() for name in expected
            ):
                raise RuntimeError("Wheel does not contain the reviewed integration")
            if wheel.read(f"{tag}.dist-info/licenses/LICENSE") != (ROOT / "LICENSE").read_bytes():
                raise RuntimeError("Wheel license differs from the reviewed license")
    else:
        tag = path.name.removesuffix(".tar.gz")
        if not re.fullmatch(r"avatcado_django-[0-9]+\.[0-9]+\.[0-9]+", tag):
            raise RuntimeError("Unexpected source archive name")
        with tarfile.open(path, "r:gz") as archive:
            members = archive.getmembers()
            if not all(member.isfile() for member in members):
                raise RuntimeError("Unexpected source archive member")
            files = set()
            for item in members:
                name = PurePosixPath(item.name)
                if (
                    not item.name.startswith(tag + "/")
                    or ".." in name.parts
                    or "\\" in item.name
                    or name.as_posix() != item.name
                ):
                    raise RuntimeError("Unsafe source archive path")
                relative = PurePosixPath(*name.parts[1:]).as_posix()
                if relative in files:
                    raise RuntimeError("Duplicate source entry")
                files.add(relative)
            source = {"src/" + name for name in expected}
            documents = {
                "pyproject.toml",
                ".gitignore",
                "README.md",
                "LICENSE",
                "CHANGELOG.md",
                "CONTRIBUTING.md",
                "SECURITY.md",
            }
            checks = {
                file.relative_to(ROOT).as_posix()
                for folder in ("tests", "examples", "scripts")
                for file in (ROOT / folder).glob("*.py")
            }
            if files != source | documents | checks | {"PKG-INFO"}:
                raise RuntimeError("Unexpected source distribution contents")
            for entry in source | documents | checks:
                stream = archive.extractfile(f"{tag}/{entry}")
                if stream is None or stream.read() != (ROOT / entry).read_bytes():
                    raise RuntimeError("Archive differs from the reviewed source")


def distributions(folder: Path) -> list[Path]:
    run([sys.executable, "-I", "-m", "build", "--no-isolation", "--outdir", str(folder)], ROOT)
    (wheel,) = folder.glob("avatcado_django-*.whl")
    (source,) = folder.glob("avatcado_django-*.tar.gz")
    for item in (wheel, source):
        inspect_distribution(item)
    broken = folder.parent / "broken" / wheel.name
    broken.parent.mkdir()
    with ZipFile(wheel) as good, ZipFile(broken, "w") as bad:
        for name in good.namelist():
            if name != "avatcado_django/forms.py":
                bad.writestr(name, good.read(name))
    try:
        inspect_distribution(broken)
    except RuntimeError:
        pass
    else:
        raise RuntimeError("An incomplete wheel passed verification")
    return [wheel, source]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--django", choices=MATRIX, required=True)
    parser.add_argument("--development", action="store_true", help="Run source tests only")
    parser.add_argument("--wheelhouse", type=Path, action="append", default=[])
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if sys.version_info.major != 3 or sys.version_info.minor not in MATRIX[args.django]:
        raise SystemExit("Unsupported Python and Django combination")
    if args.development and args.output:
        raise SystemExit("Development checks cannot produce release artifacts")

    with tempfile.TemporaryDirectory(prefix="avatcado-django-") as directory:
        work = Path(directory)
        sdk, digest = prepare(work / "sdk", development=args.development)
        read_candidate(sdk, digest, development=args.development)
        requirements = [f"Django=={args.django}.*", "httpx>=0.27,<1", "hatchling>=1.27"]
        links = [location.resolve() for location in args.wheelhouse]
        if not links:
            links = [work / "dependencies"]
            run(
                [
                    sys.executable,
                    "-I",
                    "-m",
                    "pip",
                    "download",
                    "--only-binary=:all:",
                    "--dest",
                    str(links[0]),
                    *requirements,
                ],
                work,
            )
        find = [item for folder in links for item in ("--find-links", str(folder))]
        checks: list[Path | None] = (
            [None] if args.development else list(distributions(work / "dist"))
        )
        for index, distribution in enumerate(checks):
            consumer = work / f"consumer-{index}"
            venv.EnvBuilder(with_pip=False, symlinks=os.name == "posix").create(consumer)
            executable = consumer / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            pip = [sys.executable, "-I", "-m", "pip", "--python", str(executable)]
            install = [*pip, "install", "--no-index", "--no-cache-dir", *find]
            run([*install, *requirements, str(sdk)], consumer)
            if distribution is not None:
                run([*install, "--no-build-isolation", str(distribution), str(sdk)], consumer)
            run([*pip, "check"], consumer)
            run(
                [
                    str(executable),
                    "-I",
                    str(ROOT / "scripts/sdk.py"),
                    str(sdk),
                    digest,
                    *(["--development"] if args.development else []),
                ],
                consumer,
            )
            run(
                [str(executable), "-m", "django", "test", "tests", "--settings=tests.settings"],
                ROOT,
                source=args.development,
            )
            if distribution is not None:
                run([str(executable), "-I", str(ROOT / "scripts/consumer.py")], consumer)
                demo = run(
                    [str(executable), "-I", str(ROOT / "examples/checkout.py")],
                    consumer,
                    capture=True,
                )
                if demo != DEMO:
                    raise RuntimeError("Unexpected checkout behavior")

        if args.output:
            shutil.copytree(work / "dist", args.output)
        if args.development:
            print("Source checks passed. No release artifact was verified.")
        else:
            print("Verified both installed distributions and rejected a damaged wheel.")


if __name__ == "__main__":
    main()
