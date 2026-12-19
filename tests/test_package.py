import hashlib
import io
import tarfile
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from scripts.sdk import read_candidate, source_archive
from scripts.verify import ROOT, inspect_distribution, package_files


class PackageTests(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def wheel(self, version, *, modern=True):
        target = self.root / f"avatcado-{version}-py3-none-any.whl"
        with ZipFile(target, "w") as archive:
            archive.writestr(
                f"avatcado-{version}.dist-info/METADATA", f"Name: avatcado\nVersion: {version}\n"
            )
            archive.writestr("avatcado/__init__.py", "")
            if modern:
                for name in ("testing", "_webhooks", "_events"):
                    archive.writestr(f"avatcado/{name}.py", "")
        return target, hashlib.sha256(target.read_bytes()).hexdigest()

    def test_release_refuses_the_development_version(self):
        path, digest = self.wheel("0.7.0")
        with self.assertRaises(ValueError):
            read_candidate(path, digest)
        self.assertEqual(read_candidate(path, digest, development=True), "0.7.0")

    def test_old_build_cannot_replace_the_candidate(self):
        path, digest = self.wheel("0.7.0", modern=False)
        with self.assertRaises(ValueError):
            read_candidate(path, digest, development=True)

    def test_changed_bytes_fail(self):
        path, digest = self.wheel("0.8.0")
        self.assertEqual(read_candidate(path, digest), "0.8.0")
        path.write_bytes(b"broken")
        with self.assertRaises(ValueError):
            read_candidate(path, digest)

    def test_pins_are_strict_before_any_download(self):
        with patch("scripts.sdk.httpx.get") as get:
            for candidate in ("", "main", "0.8.0", "a" * 39, "a" * 40 + "\n", "z" * 40):
                with self.assertRaises(ValueError):
                    source_archive(candidate)
            get.assert_not_called()

    def test_unexpected_wheel_entries_fail(self):
        path = self.root / "avatcado_django-0.1.0-py3-none-any.whl"
        with ZipFile(path, "w") as archive:
            for name in package_files():
                archive.write(ROOT / "src" / name, name)
            archive.writestr("other.dist-info/unrelated.py", "")
        with self.assertRaises(RuntimeError):
            inspect_distribution(path)

    def test_changed_source_distribution_bytes_fail(self):
        path = self.root / "avatcado_django-0.1.0.tar.gz"
        files = {
            "pyproject.toml",
            ".gitignore",
            "README.md",
            "LICENSE",
            "CHANGELOG.md",
            "CONTRIBUTING.md",
            "SECURITY.md",
            *("src/" + name for name in package_files()),
            *(
                file.relative_to(ROOT).as_posix()
                for directory in ("examples", "scripts", "tests")
                for file in (ROOT / directory).glob("*.py")
            ),
        }
        with tarfile.open(path, "w:gz") as archive:
            for name in sorted(files | {"PKG-INFO"}):
                header = tarfile.TarInfo(f"avatcado_django-0.1.0/{name}")
                content = b"" if name == "PKG-INFO" else (ROOT / name).read_bytes()
                if name == "src/avatcado_django/forms.py":
                    content += b"\n# Changed after review"
                header.size = len(content)
                archive.addfile(header, io.BytesIO(content))
        with self.assertRaises(RuntimeError):
            inspect_distribution(path)
