"""Publisher tests use synthetic releases only. Run with python3 -I -S -B."""

import base64
import hashlib
import io
import json
import runpy
import tarfile
import tempfile
import unittest
import zipfile
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
policy = SimpleNamespace(**runpy.run_path(str(HERE / "pypi.py")))
REPO = "avatcado/avatcado-django"
ID = 1503272960
OWNER = 295582348
COMMIT, HEAD, BASE, TESTED, TREE = (digit * 40 for digit in "eabcd")
VERSION = "0.1.0"
PREFIX = "avatcado_django-" + VERSION
FILES = {"wheel": PREFIX + "-py3-none-any.whl", "sdist": PREFIX + ".tar.gz"}
NOW = datetime(2026, 12, 19, 13, 0, tzinfo=timezone.utc)
SIMPLE = "https://pypi.org/simple/avatcado-django/"
STATUS = "commits/" + COMMIT + "/statuses?per_page=100"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def archive(files, tar=False, link=False):
    output = io.BytesIO()
    if tar:
        with tarfile.open(fileobj=output, mode="w:gz") as source:
            for name, data in files.items():
                item = tarfile.TarInfo(name)
                item.size = len(data)
                if link:
                    item.type = tarfile.SYMTYPE
                    item.linkname = "unrelated"
                source.addfile(item, io.BytesIO(data))
    else:
        with zipfile.ZipFile(output, "w") as wheel:
            for name, data in files.items():
                item = zipfile.ZipInfo(name)
                if link:
                    item.external_attr = 0o120777 << 16
                wheel.writestr(item, data)
    return output.getvalue()


def with_record(wheel):
    name = PREFIX + ".dist-info/RECORD"
    lines = []
    for key, blob in wheel.items():
        if key != name:
            digest = base64.urlsafe_b64encode(hashlib.sha256(blob).digest()).rstrip(b"=")
            lines.append(f"{key},sha256={digest.decode()},{len(blob)}")
    wheel[name] = ("\n".join(lines + [name + ",,", ""])).encode()
    return wheel


def packages():
    metadata = (
        "Metadata-Version: 2.5\nName: avatcado-django\nVersion: 0.1.0\n"
        "Author: Remco de Jongh\nRequires-Python: >=3.10\nLicense-Expression: MIT\n"
        "Requires-Dist: avatcado<1,>=0.8.0\n"
        "Requires-Dist: django<6.2,>=5.2.8; python_version < '3.15'\n"
        "Requires-Dist: django<6.2,>=6.1.3; python_version >= '3.15'\n"
        "Requires-Dist: httpx<1,>=0.27\n"
        "Project-URL: Repository, https://github.com/" + REPO + "\n\nExample\n"
    ).encode()
    modules = {
        "avatcado_django/__init__.py": b"raise AssertionError('Do not import the candidate')",
        "avatcado_django/apps.py": b"pass",
        "avatcado_django/py.typed": b"",
    }
    info = PREFIX + ".dist-info/"
    wheel = {
        **modules,
        info + "WHEEL": b"Wheel-Version: 1.0\nTag: py3-none-any\n",
        info + "METADATA": metadata,
        info + "RECORD": b"Example",
        info + "licenses/LICENSE": b"MIT",
    }
    source = {"src/" + path: body for path, body in modules.items()}
    source.update(
        {
            "PKG-INFO": metadata,
            "LICENSE": b"MIT",
            "pyproject.toml": b"[project]",
            "README.md": b"Example\n",
            "CHANGELOG.md": b"# Changelog\n\n## Unreleased\n\n## 0.1.0\n\nRelease\n",
        }
    )
    return with_record(wheel), {PREFIX + "/" + path: body for path, body in source.items()}


def statement(filename, digest):
    return {
        "_type": "https://in-toto.io/Statement/v1",
        "subject": [{"name": filename, "digest": {"sha256": digest}}],
        "predicateType": "https://docs.pypi.org/attestations/publish/v1",
        "predicate": None,
    }


def encode(data):
    return base64.b64encode(json.dumps(data).encode()).decode()


class Fixture(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.output = self.root / "output"
        self.output.touch()
        self.wheel, self.sdist = packages()
        self.data = {"wheel": archive(self.wheel), "sdist": archive(self.sdist, tar=True)}
        self.release = {
            "commit": COMMIT,
            "version": VERSION,
            "pr": "6",
            "run": "37",
            "wheel_artifact": "99",
            "sdist_artifact": "100",
            "wheel_digest": sha(self.data["wheel"]),
            "sdist_digest": sha(self.data["sdist"]),
        }
        self.env = {
            "GITHUB_REPOSITORY": REPO,
            "GITHUB_REPOSITORY_ID": str(ID),
            "GITHUB_REPOSITORY_OWNER_ID": str(OWNER),
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_REF_PROTECTED": "true",
            "GITHUB_SHA": COMMIT,
            "GITHUB_WORKFLOW_SHA": COMMIT,
            "GITHUB_WORKFLOW_REF": REPO + "/.github/workflows/publish.yml@refs/heads/main",
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_ACTOR_ID": "371108637",
            "GITHUB_RUN_ATTEMPT": "1",
            "RELEASE_ACTOR_ID": "371108637",
            "RELEASE_APPROVER_ID": "371061741",
            "RELEASE_ENABLED": "true",
            "RELEASE_INPUTS": json.dumps(self.release),
            "RUNNER_TEMP": str(self.root),
            "GITHUB_WORKSPACE": str(self.root),
            "GITHUB_OUTPUT": str(self.output),
            "GITHUB_JOB": "verify",
        }
        repo = {"id": ID, "owner": {"id": OWNER}, "full_name": REPO}
        self.approval = {
            "state": "success",
            "context": "Avatcado release / pypi",
            "creator": {"id": 371061741},
            "description": "pypi " + policy.grant(self.release),
            "created_at": "2026-12-19T12:59:30Z",
        }
        self.github = {
            "commits/main": {
                "sha": COMMIT,
                "parents": [{"sha": BASE}],
                "commit": {"tree": {"sha": TREE}},
            },
            "pulls/6": {
                "base": {"ref": "main", "repo": repo},
                "head": {"sha": HEAD, "repo": repo},
                "number": 6,
                "merged": True,
                "merge_commit_sha": COMMIT,
            },
            "actions/runs/37": {
                "id": 37,
                "event": "pull_request",
                "run_attempt": 1,
                "head_sha": HEAD,
                "head_repository": repo,
                "repository": repo,
                "pull_requests": [],
                "path": ".github/workflows/ci.yml",
                "status": "completed",
                "conclusion": "success",
            },
            "git/commits/" + TESTED: {
                "sha": TESTED,
                "parents": [{"sha": BASE}, {"sha": HEAD}],
                "tree": {"sha": TREE},
            },
            STATUS: [self.approval],
        }
        self.outer = {}
        for kind, filename in FILES.items():
            artifact = self.release[kind + "_artifact"]
            digest = self.release[kind + "_digest"]
            wrapper = archive({filename: self.data[kind]})
            folder = self.root / ("pypi-" + kind)
            folder.mkdir()
            (folder / "artifact.zip").write_bytes(wrapper)
            self.outer[kind] = sha(wrapper)
            self.github["actions/artifacts/" + artifact] = {
                "id": int(artifact),
                "expired": False,
                "size_in_bytes": len(wrapper),
                "digest": "sha256:" + self.outer[kind],
                "name": f"candidate-{TESTED}-{digest}-{filename}",
                "workflow_run": {
                    "head_sha": HEAD,
                    "id": 37,
                    "repository_id": ID,
                    "head_repository_id": ID,
                },
            }

    def publication(self, *present):
        if not present:
            return {SIMPLE: None, policy.PROJECT: None}
        index = {
            "name": "avatcado-django",
            "versions": [],
            "files": [],
            "project-status": {"status": "active"},
            "meta": {"api-version": "1.4"},
        }
        records = {SIMPLE: index}
        if present:
            index["versions"].append(VERSION)
        for kind in present:
            filename = FILES[kind]
            blob = self.data[kind]
            digest = sha(blob)
            url = "https://files.pythonhosted.org/packages/ab/cd/" + "a" * 60 + "/" + filename
            provenance = (
                f"https://pypi.org/integrity/avatcado-django/{VERSION}/{filename}/provenance"
            )
            index["files"].append(
                {
                    "filename": filename,
                    "url": url,
                    "hashes": {"sha256": digest},
                    "size": len(blob),
                    "provenance": provenance,
                    "yanked": False,
                }
            )
            records[url] = blob
            attestation = {
                "version": 1,
                "verification_material": {
                    "certificate": "YQ==",
                    "transparency_entries": [{"entry": 1}],
                },
                "envelope": {
                    "signature": "YQ==",
                    "statement": encode(statement(filename, digest)),
                },
            }
            records[provenance] = {
                "version": 1,
                "attestation_bundles": [
                    {
                        "publisher": {
                            "kind": "GitHub",
                            "repository": REPO,
                            "workflow": "publish.yml",
                            "environment": "pypi",
                        },
                        "attestations": [attestation],
                    }
                ],
            }
        return records

    @staticmethod
    def registry(records):
        def read(url):
            record = records[url]
            if record is None:
                return None
            return record if isinstance(record, bytes) else json.dumps(record).encode()

        return read

    def authorize(self, github=None):
        return policy.authorize(self.env, (github or self.github).__getitem__, NOW)


class Authorization(Fixture):
    def test_digest_protocol(self):
        release = dict(self.release, wheel_digest="a" * 64, sdist_digest="b" * 64)
        self.assertEqual(
            policy.grant(release),
            "38d50b204e7a57fc74a694ccbc76c534733ad46e691919e11b3c17e66c18d1d9",
        )
        self.assertEqual(self.authorize(), self.outer)
        for key in self.release:
            altered = dict(self.release, **{key: "x"})
            self.assertNotEqual(policy.grant(altered), policy.grant(self.release))

    def test_disabled_wrong_actor_ref_and_rerun_fail_closed(self):
        changes = {
            "RELEASE_ENABLED": "TRUE",
            "GITHUB_REPOSITORY": "avatcado/fork",
            "GITHUB_REPOSITORY_ID": "1",
            "GITHUB_REPOSITORY_OWNER_ID": "1",
            "GITHUB_ACTOR_ID": "502",
            "RELEASE_APPROVER_ID": "",
            "GITHUB_REF": "refs/tags/v0.1.0",
            "GITHUB_REF_PROTECTED": "false",
            "GITHUB_WORKFLOW_REF": "another",
            "GITHUB_WORKFLOW_SHA": HEAD,
            "GITHUB_SHA": HEAD,
            "GITHUB_EVENT_NAME": "push",
            "GITHUB_RUN_ATTEMPT": "2",
        }
        for key, value in changes.items():
            with self.subTest(key=key), self.assertRaises(policy.Rejected):
                policy.parse_release(dict(self.env, **{key: value}))
        self.env.pop("RELEASE_ENABLED")
        with self.assertRaises(policy.Rejected):
            self.authorize()

    def test_strict_dispatch_coordinates_and_distinct_artifacts(self):
        for delta in (
            {"pr": "0"},
            {"run": 5},
            {"run": "9007199254740992"},
            {"wheel_artifact": "100"},
            {"wheel_digest": self.release["sdist_digest"]},
            {"sdist_artifact": "01"},
            {"unknown": "test"},
            {"version": "0.1.0rc1"},
            {"version": "0.1.00"},
            {"commit": "z" * 40},
            {"wheel_digest": "A" * 64},
            {"sdist_digest": "a" * 63},
        ):
            env = dict(self.env, RELEASE_INPUTS=json.dumps({**self.release, **delta}))
            with self.subTest(delta=delta), self.assertRaises(policy.Rejected):
                policy.parse_release(env)

    def test_rejects_wrong_repository_ci_merge_artifact_and_grant(self):
        for endpoint, path, value in (
            ("commits/main", "sha", HEAD),
            ("commits/main", "commit.tree.sha", BASE),
            ("commits/main", "parents", [{"sha": BASE}, {"sha": TESTED}]),
            ("pulls/6", "number", 7),
            ("pulls/6", "merged", False),
            ("pulls/6", "merge_commit_sha", HEAD),
            ("pulls/6", "base.repo.id", 999),
            ("pulls/6", "base.repo.owner.id", 999),
            ("pulls/6", "base.ref", "preview"),
            ("actions/runs/37", "repository.full_name", "fork"),
            ("actions/runs/37", "event", "push"),
            ("actions/runs/37", "path", ".github/workflows/another.yml"),
            ("actions/runs/37", "run_attempt", 2),
            ("actions/runs/37", "head_sha", COMMIT),
            ("actions/runs/37", "pull_requests", [{"number": 7, "head": {"sha": HEAD}}]),
            ("actions/runs/37", "status", "queued"),
            ("actions/runs/37", "conclusion", "failure"),
            ("actions/artifacts/99", "expired", True),
            ("actions/artifacts/99", "size_in_bytes", 30 * 1024 * 1024),
            ("actions/artifacts/99", "size_in_bytes", 0),
            ("actions/artifacts/99", "workflow_run.id", 13),
            ("actions/artifacts/99", "name", "candidate-unreviewed"),
            ("actions/artifacts/100", "digest", "none"),
            ("actions/artifacts/100", "workflow_run.head_sha", BASE),
            ("actions/artifacts/100", "workflow_run.repository_id", 9),
            ("actions/artifacts/100", "workflow_run.head_repository_id", 9),
            ("git/commits/" + TESTED, "parents", [{"sha": HEAD}, {"sha": BASE}]),
            ("git/commits/" + TESTED, "tree.sha", HEAD),
        ):
            github = deepcopy(self.github)
            ref = github[endpoint]
            *parts, field = path.split(".")
            for part in parts:
                ref = ref[part]
            ref[field] = value
            with self.subTest(endpoint=endpoint, path=path), self.assertRaises(policy.Rejected):
                self.authorize(github)
        record = self.github["actions/artifacts/100"]
        record["name"] = record["name"].replace(TESTED, "f" * 40)
        with self.assertRaises(policy.Rejected):
            self.authorize()

    def test_repeated_input_key_is_rejected(self):
        self.env["RELEASE_INPUTS"] = '{"pr":"999",' + self.env["RELEASE_INPUTS"][1:]
        with self.assertRaises(policy.Rejected):
            self.authorize()

    def test_two_parent_main_and_explicit_ci_association(self):
        self.github["commits/main"]["parents"].append({"sha": HEAD})
        self.github["actions/runs/37"]["pull_requests"] = [{"number": 6, "head": {"sha": HEAD}}]
        self.assertEqual(self.authorize(), self.outer)

    def test_latest_grant_pinned_case_revocation_and_hour_boundary(self):
        for change in (
            {"state": "failure"},
            {"creator": {"id": 300}},
            {"context": "avatcado release / pypi"},
            {"description": "pypi wrong"},
            {"created_at": "2026-12-19T12:00:00Z"},
            {"created_at": "2026-12-19T13:00:01Z"},
        ):
            self.github[STATUS] = [{**self.approval, **change}, self.approval]
            with self.subTest(change=change), self.assertRaises(policy.Rejected):
                self.authorize()
        self.github[STATUS] = [{"context": "CI"}, self.approval]
        self.assertEqual(self.authorize(), self.outer)


class Packages(Fixture):
    def files(self):
        return policy.read_artifacts(self.release, self.outer, self.root)

    def test_exact_zip_and_dist_digests_without_importing_the_package(self):
        self.assertEqual(self.files(), self.data)
        policy.inspect_packages(self.release, self.data)
        self.outer["wheel"] = "0" * 64
        with self.assertRaises(policy.Rejected):
            self.files()

    def test_wrong_name_extra_file_link_and_wrong_inner_bytes(self):
        filename = FILES["wheel"]
        blob = self.data["wheel"]
        for wrapped in (
            archive({"../" + filename: blob}),
            archive({filename: blob, "unexpected": b""}),
            archive({filename: blob}, link=True),
            archive({filename: b"replaced"}),
        ):
            (self.root / "pypi-wheel/artifact.zip").write_bytes(wrapped)
            self.outer["wheel"] = sha(wrapped)
            with self.assertRaises(policy.Rejected):
                self.files()

    def test_duplicate_wrapper_and_linked_wrapper_rejected(self):
        original = self.root / "pypi-sdist/artifact.zip"
        extra = original.with_name("alias.zip")
        extra.symlink_to(original)
        with self.assertRaises(policy.Rejected):
            self.files()
        extra.unlink()
        moved = original.rename(self.root / "archive")
        original.symlink_to(moved)
        with self.assertRaises(policy.Rejected):
            self.files()

    def test_packages_must_describe_the_same_release_and_library(self):
        info = PREFIX + ".dist-info/METADATA"
        key = PREFIX + "/PKG-INFO"
        metadata = self.wheel[info]
        for wrong in (
            metadata.replace(b"Name: avatcado-django", b"Name: another"),
            metadata.replace(b"Version: 0.1.0", b"Version: 0.1.1"),
            metadata.replace(b"License-Expression: MIT", b"License-Expression: Other"),
            metadata.replace(b"avatcado-django", b"other-python"),
            b"Name: avatcado-django\n" + metadata,
        ):
            data = {
                "wheel": archive({**self.wheel, info: wrong}),
                "sdist": archive({**self.sdist, key: wrong}, tar=True),
            }
            with self.subTest(wrong=wrong), self.assertRaises(policy.Rejected):
                policy.inspect_packages(self.release, data)
        for data in (
            {"wheel": archive({**self.wheel, "extra.pth": b""})},
            {"wheel": archive({**self.wheel, "avatcado_django/__init__.py": b"stale"})},
            {"sdist": archive({**self.sdist, "../unexpected": b""}, tar=True)},
            {"sdist": archive(self.sdist, tar=True, link=True)},
            {"sdist": archive({**self.sdist, key: metadata + b"different"}, tar=True)},
        ):
            with self.assertRaises(policy.Rejected):
                policy.inspect_packages(self.release, {**self.data, **data})

    def test_first_release_copy_sdk_requirement_and_record_are_checked(self):
        for name, old, new in (
            ("CHANGELOG.md", b"0.1.0", b"Unreleased"),
            ("CHANGELOG.md", b"Unreleased", b"Unreleased\n\n- Pending fix"),
            ("CHANGELOG.md", b"Release\n", b"Candidate for publishing\n"),
            ("CHANGELOG.md", b"Release\n", b"Release pending\n"),
            ("CHANGELOG.md", b"Release", b"No release is available on PyPI yet."),
            ("README.md", b"Example", b"The first PyPI release is in preparation."),
            ("README.md", b"Example", b"Different"),
            ("PKG-INFO", b"avatcado<1,>=0.8.0", b"avatcado<1,>=0.7.0"),
        ):
            key = PREFIX + "/" + name
            original = self.sdist[key]
            self.assertIn(old, original)
            updated = original.replace(old, new)
            data = {**self.data, "sdist": archive({**self.sdist, key: updated}, tar=True)}
            if name == "PKG-INFO":
                wheel = {**self.wheel, PREFIX + ".dist-info/METADATA": updated}
                data["wheel"] = archive(with_record(wheel))
            with self.subTest(name=name), self.assertRaises(policy.Rejected):
                policy.inspect_packages(self.release, data)
        record = PREFIX + ".dist-info/RECORD"
        for value in (
            b"",
            self.wheel[record] * 2,
            self.wheel[record].replace(b"sha256=", b"md5="),
        ):
            data = {**self.data, "wheel": archive({**self.wheel, record: value})}
            with self.assertRaises(policy.Rejected):
                policy.inspect_packages(self.release, data)


class Registry(Fixture):
    def test_only_both_missing_project_endpoints_establish_first_use(self):
        for result in (b"{}", b"null", b""):
            with self.assertRaises((ValueError, KeyError, TypeError, policy.Rejected)):
                self.state({SIMPLE: result, policy.PROJECT: None})
            with self.assertRaises(policy.Rejected):
                self.state({SIMPLE: None, policy.PROJECT: result})
        with self.assertRaises(TimeoutError):
            policy.release_state(self.release, lambda _: (_ for _ in ()).throw(TimeoutError()))
        with patch("http.client.HTTPSConnection") as connector:
            response = connector.return_value.getresponse.return_value
            response.status = 404
            self.assertIsNone(policy.get_bytes(SIMPLE))
            self.assertIsNone(policy.get_bytes(policy.PROJECT))
            with self.assertRaises(OSError):
                policy.get_bytes(SIMPLE + "file")
            response.status = 429
            with self.assertRaises(OSError):
                policy.get_bytes(SIMPLE)

    def test_no_other_project_history_is_accepted(self):
        records = self.publication("wheel")
        records[SIMPLE]["versions"].insert(0, "0.0.1")
        records[SIMPLE]["files"].append({"filename": "avatcado_django-0.0.1.tar.gz"})
        with self.assertRaises(policy.Rejected):
            self.state(records)

    def state(self, records):
        return policy.release_state(self.release, self.registry(records))

    def test_missing_partial_and_complete(self):
        for present in ((), ("wheel",), ("sdist",), ("wheel", "sdist")):
            with self.subTest(present=present):
                self.assertEqual(self.state(self.publication(*present)), set(present))

    def test_yanked_mismatched_redirected_or_additional_files_are_never_skipped(self):
        for change in (
            {"yanked": True},
            {"hashes": {"sha256": "a" * 64}},
            {"url": "https://files.pythonhosted.org.other.invalid/file"},
            {"provenance": "https://other.invalid/proof"},
            {"filename": PREFIX + "-py2-none-any.whl"},
            {"size": 0},
        ):
            records = self.publication("wheel")
            records[SIMPLE]["files"][-1].update(change)
            with self.subTest(change=change), self.assertRaises(policy.Rejected):
                self.state(records)
        records = self.publication("sdist")
        records[records[SIMPLE]["files"][-1]["url"]] = b"changed"
        with self.assertRaises(policy.Rejected):
            self.state(records)
        records = self.publication("wheel")
        records[SIMPLE]["files"].append(deepcopy(records[SIMPLE]["files"][-1]))
        with self.assertRaises(policy.Rejected):
            self.state(records)

    def test_newer_version_suspended_project_or_missing_index_record_blocks(self):
        for change in (
            {"versions": ["0.7.0", "0.9.0"]},
            {"versions": ["0.7.0", VERSION]},
            {"versions": []},
            {"versions": ["0.7.0", "0.7.0"]},
            {"files": []},
            {"name": "other"},
            {"project-status": {"status": "quarantined"}},
        ):
            records = self.publication("wheel")
            records[SIMPLE].update(change)
            with self.subTest(change=change), self.assertRaises(policy.Rejected):
                self.state(records)

    def test_require_provenance_for_the_exact_publisher_file_and_digest(self):
        for change in (
            {"repository": "fork/publisher"},
            {"environment": None},
            {"workflow": "other.yml"},
            {"kind": "GitLab"},
        ):
            records = self.publication("sdist")
            url = records[SIMPLE]["files"][-1]["provenance"]
            records[url]["attestation_bundles"][0]["publisher"].update(change)
            with self.subTest(change=change), self.assertRaises(policy.Rejected):
                self.state(records)
        for wrong in (
            statement(FILES["sdist"], self.release["wheel_digest"]),
            statement(FILES["wheel"], "0" * 64),
            {"_type": "another"},
        ):
            records = self.publication("wheel")
            url = records[SIMPLE]["files"][-1]["provenance"]
            proof = records[url]["attestation_bundles"][0]["attestations"][0]
            proof["envelope"]["statement"] = encode(wrong)
            with self.assertRaises(policy.Rejected):
                self.state(records)


class Dispatch(Fixture):
    def publisher(self):
        return {
            **self.env,
            "GITHUB_JOB": "publish",
            "ACTIONS_ID_TOKEN_REQUEST_URL": "synthetic",
            "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "synthetic",
        }

    def run_step(self, command, records, env=None, read=None):
        policy.dispatch(
            command,
            env or self.publisher(),
            github=self.github.__getitem__,
            registry=read or self.registry(records),
            now=NOW,
        )

    def test_inspection_is_offline_from_the_publisher_and_never_stages(self):
        self.run_step("authorize", {}, self.env)
        self.run_step("inspect", self.publication(), self.env)
        self.assertFalse((self.root / "pypi-dist").exists())
        self.assertFalse(self.output.read_text())

    def test_exact_fresh_pair_can_be_staged(self):
        self.run_step("stage", self.publication())
        self.assertEqual(self.output.read_text(), "pending=true\n")
        expected = {name: self.data[kind] for kind, name in FILES.items()}
        folder = self.root / "pypi-dist"
        self.assertEqual({f.name: f.read_bytes() for f in folder.iterdir()}, expected)

    def test_resume_only_missing_sdist(self):
        self.run_step("stage", self.publication("wheel"))
        self.assertEqual(self.output.read_text(), "pending=true\n")
        files = list((self.root / "pypi-dist").iterdir())
        self.assertEqual([f.name for f in files], [FILES["sdist"]])
        self.assertEqual(files[0].read_bytes(), self.data["sdist"])

    def test_resume_only_missing_wheel(self):
        self.run_step("stage", self.publication("sdist"))
        files = list((self.root / "pypi-dist").iterdir())
        self.assertEqual([f.name for f in files], [FILES["wheel"]])
        self.assertEqual(files[0].read_bytes(), self.data["wheel"])

    def test_matching_completed_release_is_read_only(self):
        self.run_step("stage", self.publication("wheel", "sdist"))
        self.assertEqual(self.output.read_text(), "pending=false\n")
        self.assertFalse((self.root / "pypi-dist").exists())

    def test_missing_oidc_token_fallback_and_wrong_job_cannot_stage(self):
        for delta in (
            {"GITHUB_JOB": "verify"},
            {"ACTIONS_ID_TOKEN_REQUEST_URL": ""},
            {"ACTIONS_ID_TOKEN_REQUEST_TOKEN": ""},
            {"PYPI_TOKEN": "forbidden"},
            {"TWINE_PASSWORD": "forbidden"},
            {"GITHUB_TOKEN": "forbidden"},
        ):
            with self.subTest(delta=delta), self.assertRaises(policy.Rejected):
                self.run_step("stage", self.publication(), {**self.publisher(), **delta})
        self.assertFalse((self.root / "pypi-dist").exists())

    def test_changed_existing_bytes_block_every_new_file(self):
        records = self.publication("wheel")
        records[records[SIMPLE]["files"][-1]["url"]] = b"unexpected"
        with self.assertRaises(policy.Rejected):
            self.run_step("stage", records)
        self.assertFalse((self.root / "pypi-dist").exists())
        self.assertFalse(self.output.read_text())

    def test_preexisting_output_directory_is_never_reused(self):
        folder = self.root / "pypi-dist"
        folder.mkdir()
        (folder / "untrusted").write_bytes(b"do not upload")
        with self.assertRaises((FileExistsError, policy.Rejected)):
            self.run_step("stage", self.publication())
        self.assertFalse(self.output.read_text())

    def test_rechecks_approval_and_immutable_archives_after_lookup(self):
        def revoke(url):
            self.approval["state"] = "failure"
            return self.registry(self.publication())(url)

        def replace(url):
            self.github["actions/artifacts/99"]["digest"] = "sha256:" + "a" * 64
            return self.registry(self.publication())(url)

        for read in (revoke, replace):
            self.approval["state"] = "success"
            with self.subTest(read=read), self.assertRaises(policy.Rejected):
                self.run_step("stage", {}, read=read)
            self.assertFalse((self.root / "pypi-dist").exists())
            self.assertFalse(self.output.read_text())

    def test_reconciliation_retries_public_gets_only(self):
        pending = self.registry(self.publication("wheel"))
        complete = self.registry(self.publication("wheel", "sdist"))
        lookups = []

        def read(url):
            if url == SIMPLE:
                lookups.append(url)
                if len(lookups) == 1:
                    raise TimeoutError()
            return (complete if len(lookups) >= 3 else pending)(url)

        policy.reconcile(self.release, read, lambda seconds: None)
        self.assertEqual(len(lookups), 3)
        with self.assertRaises(policy.Rejected):
            policy.reconcile(self.release, pending, lambda seconds: None)
        self.assertFalse((self.root / "pypi-dist").exists())

    def test_https_get_never_redirects_or_forwards_credentials(self):
        with patch("http.client.HTTPSConnection") as connector:
            connection = connector.return_value
            response = connection.getresponse.return_value
            response.status = 302
            with self.assertRaises(policy.Rejected):
                policy.get_bytes(SIMPLE)
            self.assertEqual(connection.request.call_count, 1)
            args, kwargs = connection.request.call_args
            self.assertEqual(args[:2], ("GET", "/simple/avatcado-django/"))
            self.assertNotIn("authorization", str(kwargs["headers"]).lower())
            with self.assertRaises(policy.Rejected):
                policy.get_bytes(SIMPLE, token="forbidden")
            with self.assertRaises(policy.Rejected):
                policy.get_bytes("https://pypi.org.other.invalid/simple/avatcado-django/")
            self.assertEqual(connection.request.call_count, 1)


class Workflow(unittest.TestCase):
    def test_publisher_permission_is_confined_to_the_protected_job(self):
        text = (HERE.parent / "workflows/publish.yml").read_text()
        self.assertIn("workflow_dispatch:", text)
        self.assertNotRegex(
            text,
            r"(?m)^\s*(push|pull_request|pull_request_target|workflow_call|workflow_run|release):",
        )
        self.assertNotRegex(text, r"(secrets\.|\bpip install|twine upload|continue-on-error)")
        self.assertEqual(text.count("id-token: write"), 1)
        verify, publish = text.split("\n  publish:\n")
        self.assertNotIn("id-token:", verify)
        self.assertIn("needs: verify", publish)
        self.assertIn("environment: pypi", publish)
        self.assertIn("id-token: write", publish)
        self.assertEqual(publish.count("pypa/gh-action-pypi-publish@"), 1)
        self.assertIn("attestations: true", publish)
        self.assertIn("skip-existing: false", publish)
        self.assertIn("packages-dir: pypi-dist/", publish)
        self.assertIn("steps.stage.outputs.pending == 'true'", publish)
        self.assertLess(publish.index("pypi.py stage"), publish.index("pypa/gh-action"))
        self.assertLess(publish.index("pypa/gh-action"), publish.index("pypi.py reconcile"))
        for job in (verify, publish):
            self.assertIn("github.repository_id == '1503272960'", job)
            self.assertIn("github.ref == 'refs/heads/main'", job)
            self.assertIn("github.ref_protected", job)
            self.assertIn("github.run_attempt == 1", job)
            self.assertIn("vars.RELEASE_ENABLED == 'true'", job)
            self.assertIn("github.actor_id == vars.RELEASE_ACTOR_ID", job)
            self.assertIn("persist-credentials: false", job)
            self.assertEqual(job.count("skip-decompress: true"), 2)
            self.assertEqual(job.count("digest-mismatch: error"), 2)
            self.assertLess(job.index("pypi.py authorize"), job.index("actions/download-artifact"))
            for key in ("wheel", "sdist"):
                self.assertIn("artifact-ids: ${{ inputs." + key + "_artifact }}", job)

    def test_policy_workflows_have_pinned_actions_and_complete_sparse_sources(self):
        workflows = HERE.parent / "workflows"
        checks = (workflows / "test-publisher.yml").read_text()
        self.assertIn("pull_request:", checks)
        self.assertIn("policy_checks.py", checks)
        self.assertNotIn("id-token:", checks)
        for text, count in ((checks, 1), ((workflows / "publish.yml").read_text(), 2)):
            for source in ("release/", "workflows/publish.yml", "workflows/test-publisher.yml"):
                self.assertEqual(text.count("/.github/" + source), count)
            for line in text.splitlines():
                if line.strip().startswith(("uses: ", "- uses: ")):
                    self.assertRegex(line, r"@[a-f0-9]{40}\b")


if __name__ == "__main__":
    unittest.main()
