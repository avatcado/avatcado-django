"""Verify release authority and stage immutable files. Only the PyPA action uploads."""

import base64
import gzip
import hashlib
import http.client
import io
import json
import os
import re
import stat
import sys
import tarfile
import time
import zipfile
from datetime import datetime, timezone
from email.parser import BytesHeaderParser
from pathlib import Path
from urllib.parse import urlsplit

REPO = "avatcado/avatcado-django"
REPO_ID = 1503272960
OWNER_ID = 295582348
MAIN = "refs/heads/main"
APPROVAL = "Avatcado release / pypi"
SHA = r"[0-9a-f]{40}"
DIGEST = r"[0-9a-f]{64}"
PART = r"(?:0|[1-9][0-9]{0,7})"
VERSION = rf"{PART}\.{PART}\.{PART}"
KINDS = ("wheel", "sdist")
LIMIT = 25 * 1024 * 1024
SIMPLE = "https://pypi.org/simple/avatcado-django/"
PROJECT = "https://pypi.org/pypi/avatcado-django/json"
FIELDS = (
    "commit",
    "pr",
    "run",
    "wheel_artifact",
    "wheel_digest",
    "sdist_artifact",
    "sdist_digest",
    "version",
)


class Rejected(Exception):
    """Do not publish if there is conflicting or incomplete evidence."""


def require(condition):
    if not condition:
        raise Rejected()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def decode(raw):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs))
        return obj

    return json.loads(raw, object_pairs_hook=unique)


def identifier(value):
    require(isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,15}", value))
    require(int(value) < 2**53)
    return int(value)


def parse_release(env):
    require(env.get("RELEASE_ENABLED") == "true")
    require(env["GITHUB_REPOSITORY"] == REPO)
    require(identifier(env["GITHUB_REPOSITORY_ID"]) == REPO_ID)
    require(identifier(env["GITHUB_REPOSITORY_OWNER_ID"]) == OWNER_ID)
    require(env["GITHUB_REF"] == MAIN and env["GITHUB_REF_PROTECTED"] == "true")
    require(env["GITHUB_WORKFLOW_REF"] == f"{REPO}/.github/workflows/publish.yml@{MAIN}")
    require(env["GITHUB_EVENT_NAME"] == "workflow_dispatch")
    require(env["GITHUB_RUN_ATTEMPT"] == "1")
    require(identifier(env["GITHUB_ACTOR_ID"]) == identifier(env["RELEASE_ACTOR_ID"]))
    require(identifier(env["RELEASE_APPROVER_ID"]) == 371061741)
    require(identifier(env["RELEASE_ACTOR_ID"]) == 371108637)
    release = decode(env["RELEASE_INPUTS"])
    require(isinstance(release, dict) and release.keys() == set(FIELDS))
    require(all(isinstance(value, str) for value in release.values()))
    require(re.fullmatch(SHA, release["commit"]))
    require(release["commit"] == env["GITHUB_SHA"] == env["GITHUB_WORKFLOW_SHA"])
    require(release["version"] == "0.1.0")
    for key in ("run", "pr", "wheel_artifact", "sdist_artifact"):
        identifier(release[key])
    require(release["wheel_artifact"] != release["sdist_artifact"])
    require(release["wheel_digest"] != release["sdist_digest"])
    for kind in KINDS:
        require(re.fullmatch(DIGEST, release[kind + "_digest"]))
    return release


def grant(release):
    values = ["v1", "pypi", str(REPO_ID), *(release[field] for field in FIELDS)]
    return sha("\n".join(values).encode("ascii"))


def filenames(release):
    prefix = "avatcado_django-" + release["version"]
    return {"wheel": prefix + "-py3-none-any.whl", "sdist": prefix + ".tar.gz"}


def check_repository(repo):
    require(repo["id"] == REPO_ID and repo["owner"]["id"] == OWNER_ID)
    require(repo["full_name"] == REPO)


def authorize(env, read, now=None):
    """Bind both artifact ZIPs to one reviewed tree and a fresh release grant."""
    release = parse_release(env)
    commit, pr, run = release["commit"], release["pr"], release["run"]
    pull = read("pulls/" + pr)
    check_repository(pull["base"]["repo"])
    require(pull["base"]["ref"] == "main" and pull["number"] == int(pr))
    require(pull["merged"] is True and pull["merge_commit_sha"] == commit)
    head = pull["head"]["sha"]
    require(re.fullmatch(SHA, head))
    source = pull["head"]["repo"]["id"]
    check_repository(pull["head"]["repo"])

    build = read("actions/runs/" + run)
    check_repository(build["repository"])
    require(build["head_repository"]["id"] == source and build["head_sha"] == head)
    require(build["path"] == ".github/workflows/ci.yml" and build["event"] == "pull_request")
    require(build["id"] == int(run) and build["run_attempt"] == 1)
    require(build["status"] == "completed" and build["conclusion"] == "success")
    # GitHub can omit the PR association after merge. Always verify its two Git parents below.
    links = build["pull_requests"]
    require(isinstance(links, list))
    if links:
        require(any(link["number"] == int(pr) and link["head"]["sha"] == head for link in links))

    outer = {}
    tested = None
    for kind, filename in filenames(release).items():
        artifact = release[kind + "_artifact"]
        record = read("actions/artifacts/" + artifact)
        require(record["id"] == int(artifact) and record["expired"] is False)
        require(type(record["size_in_bytes"]) is int and 0 < record["size_in_bytes"] <= LIMIT)
        require(re.fullmatch("sha256:" + DIGEST, record["digest"]))
        outer[kind] = record["digest"][7:]
        owner = record["workflow_run"]
        require(owner["id"] == int(run) and owner["head_sha"] == head)
        require(owner["repository_id"] == REPO_ID and owner["head_repository_id"] == source)
        if tested is None:
            tested = record["name"][10:50]
            require(re.fullmatch(SHA, tested))
        digest = release[kind + "_digest"]
        require(record["name"] == f"candidate-{tested}-{digest}-{filename}")

    merge = read("git/commits/" + tested)
    main = read("commits/main")
    require(main["sha"] == commit and merge["sha"] == tested)
    require(re.fullmatch(SHA, merge["tree"]["sha"]))
    require(merge["tree"]["sha"] == main["commit"]["tree"]["sha"])
    base = main["parents"][0]["sha"]
    require(re.fullmatch(SHA, base))
    require([parent["sha"] for parent in main["parents"]] in ([base], [base, head]))
    require([parent["sha"] for parent in merge["parents"]] == [base, head])

    # The GitHub API returns newest first. A newer denial always supersedes an older grant.
    statuses = read(f"commits/{commit}/statuses?per_page=100")
    approval = next((s for s in statuses if s["context"].lower() == APPROVAL.lower()), None)
    require(approval and approval["context"] == APPROVAL and approval["state"] == "success")
    require(approval["creator"]["id"] == identifier(env["RELEASE_APPROVER_ID"]))
    require(approval["description"] == "pypi " + grant(release))
    issued = datetime.strptime(approval["created_at"], "%Y-%m-%dT%H:%M:%SZ")
    age = (now or datetime.now(timezone.utc)) - issued.replace(tzinfo=timezone.utc)
    require(0 <= age.total_seconds() < 3600)
    return outer


def bounded(stream):
    data = stream.read(LIMIT + 1)
    require(len(data) <= LIMIT)
    return data


def safe_member(path, files):
    require(len(files) < 512 and path not in files and len(path) <= 512)
    require(re.fullmatch(r"[a-zA-Z0-9._/-]+", path))
    require(all(part not in ("", ".", "..") for part in path.split("/")))


def zip_contents(data, expected=None):
    """Read plain files in memory. Never extract an archive into the workspace."""
    files = {}
    total = 0
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if expected is not None:
            require(archive.namelist() == [expected])
        for member in archive.infolist():
            safe_member(member.filename, files)
            require(member.orig_filename == member.filename)
            require(stat.S_IFMT(member.external_attr >> 16) in (0, stat.S_IFREG))
            require(member.compress_type in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED))
            total += member.file_size
            require(total <= LIMIT)
            files[member.filename] = archive.read(member)
    return files


def read_artifacts(release, outer, root):
    """Check each GitHub ZIP and each immutable distribution separately."""
    result = {}
    for kind, filename in filenames(release).items():
        folder = root / ("pypi-" + kind)
        require(folder.is_dir() and not folder.is_symlink())
        entries = list(folder.iterdir())
        require(len(entries) == 1)
        file = entries[0]
        info = file.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= LIMIT)
        wrapper = file.read_bytes()
        require(sha(wrapper) == outer[kind])
        content = zip_contents(wrapper, filename)[filename]
        require(content and sha(content) == release[kind + "_digest"])
        result[kind] = content
    return result


def source_contents(data, prefix):
    files = {}
    with gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb") as stream:
        raw = bounded(stream)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        for member in archive:
            require(member.isfile() and member.name.startswith(prefix + "/"))
            name = member.name[len(prefix) + 1 :]
            safe_member(name, files)
            require(0 <= member.size <= LIMIT and member.sparse is None)
            files[name] = bounded(archive.extractfile(member))
    return files


def inspect_packages(release, data):
    """Only the non-publishing job parses the contents of candidate distributions."""
    prefix = "avatcado_django-" + release["version"]
    info = prefix + ".dist-info/"
    wheel = zip_contents(data["wheel"])
    source = source_contents(data["sdist"], prefix)
    modules = {
        path: content
        for path, content in wheel.items()
        if path == "avatcado_django/py.typed"
        or (path.startswith("avatcado_django/") and path.endswith(".py"))
    }
    required = {"avatcado_django/" + name for name in ("py.typed", "__init__.py", "apps.py")}
    require(required <= modules.keys())
    allowed = {info + name for name in ("METADATA", "WHEEL", "RECORD", "licenses/LICENSE")}
    require(wheel.keys() == modules.keys() | allowed)
    require("pyproject.toml" in source and "README.md" in source)
    require(wheel[info + "licenses/LICENSE"] == source["LICENSE"])
    require({k[4:]: v for k, v in source.items() if k.startswith("src/")} == modules)
    raw = wheel[info + "METADATA"]
    require(raw == source["PKG-INFO"] and len(raw) <= 512 * 1024)
    metadata = BytesHeaderParser().parsebytes(raw)
    require(not metadata.defects)
    for name, value in {
        "Name": "avatcado-django",
        "Version": release["version"],
        "License-Expression": "MIT",
        "Requires-Python": ">=3.10",
    }.items():
        require(metadata.get_all(name) == [value])
    repositories = [
        url for url in metadata.get_all("Project-URL", []) if url.lower().startswith("repository,")
    ]
    require(repositories == ["Repository, https://github.com/" + REPO])

    record = info + "RECORD"
    expected = set(wheel)
    for line in wheel[record].decode("ascii").splitlines():
        name, digest, size = line.split(",")
        require(name in expected)
        expected.remove(name)
        if name == record:
            require(digest == size == "")
        else:
            body = wheel[name]
            checksum = base64.urlsafe_b64encode(hashlib.sha256(body).digest()).rstrip(b"=")
            require(size == str(len(body)) and digest == "sha256=" + checksum.decode("ascii"))
    require(not expected)
    required = [d for d in metadata.get_all("Requires-Dist", []) if "; extra == 'dev'" not in d]
    require(
        sorted(required)
        == [
            "avatcado<1,>=0.8.0",
            "django<6.2,>=5.2.8; python_version < '3.15'",
            "django<6.2,>=6.1.3; python_version >= '3.15'",
            "httpx<1,>=0.27",
        ]
    )
    require(raw.partition(b"\n\n")[2] == source["README.md"])
    require(metadata.get_all("Author") == ["Remco de Jongh"])
    notes = source["CHANGELOG.md"].decode("utf-8")
    readme = source["README.md"].decode("utf-8")
    prefix = "# Changelog\n\n## Unreleased\n\n## 0.1.0\n\n"
    require(notes.startswith(prefix))
    body = notes[len(prefix) :]
    require(body.strip() and not re.search(r"^## ", body, re.MULTILINE))
    require(
        not re.search(
            r"unreleased|in preparation|once both distributions|no release is available|"
            r"after publication|not (?:yet )?published|unpublished|candidate|"
            r"(?:release|publication|listing|distribution|package) (?:is |are )?pending",
            readme + "\n" + body,
            re.IGNORECASE,
        )
    )


def verify_provenance(data, filename, digest):
    """Require PyPI's verified publication statement and expected Trusted Publisher identity."""
    document = decode(data)
    require(document["version"] == 1 and len(document["attestation_bundles"]) == 1)
    bundle = document["attestation_bundles"][0]
    require(
        bundle["publisher"]
        == {
            "kind": "GitHub",
            "repository": REPO,
            "workflow": "publish.yml",
            "environment": "pypi",
        }
    )
    require(len(bundle["attestations"]) == 1)
    attestation = bundle["attestations"][0]
    material = attestation["verification_material"]
    require(attestation["version"] == 1 and material["transparency_entries"])
    require(base64.b64decode(material["certificate"], validate=True))
    envelope = attestation["envelope"]
    require(base64.b64decode(envelope["signature"], validate=True))
    statement = decode(base64.b64decode(envelope["statement"], validate=True))
    require(statement["_type"] == "https://in-toto.io/Statement/v1")
    require(statement.get("predicateType") == "https://docs.pypi.org/attestations/publish/v1")
    require(statement["subject"] == [{"name": filename, "digest": {"sha256": digest}}])


def release_state(release, read):
    """Return only exact, independently downloadable and attested files at the newest version."""
    raw = read(SIMPLE)
    if raw is None:
        # Only the two canonical project lookups can report a missing project.
        require(release["version"] == "0.1.0" and read(PROJECT) is None)
        return set()
    index = decode(raw)
    require(index["name"] == "avatcado-django" and index["project-status"]["status"] == "active")
    require(index["meta"]["api-version"].startswith("1."))
    version = release["version"]
    versions = index["versions"]
    require(versions == [version])
    expected = {name: kind for kind, name in filenames(release).items()}
    present = set()
    listed = set()
    for entry in index["files"]:
        filename = entry["filename"]
        match = re.fullmatch(
            rf"avatcado_django-({VERSION})(?:-py3-none-any\.whl|\.tar\.gz)", filename
        )
        require(match and match[1] in versions)
        listed.add(match[1])
        if match[1] != version:
            continue
        kind = expected[filename]
        require(kind not in present and entry["yanked"] is False)
        digest = release[kind + "_digest"]
        require(entry["hashes"]["sha256"] == digest and 0 < entry["size"] <= LIMIT)
        url = entry["url"]
        require(
            re.fullmatch(
                r"https://files\.pythonhosted\.org/packages/[a-f0-9]{2}/[a-f0-9]{2}/[a-f0-9]{60}/"
                + re.escape(filename),
                url,
            )
        )
        blob = read(url)
        require(len(blob) == entry["size"] and sha(blob) == digest)
        proof = f"https://pypi.org/integrity/avatcado-django/{version}/{filename}/provenance"
        require(entry.get("provenance") == proof)
        verify_provenance(read(proof), filename, digest)
        present.add(kind)
    require(listed == set(versions))
    return present


def get_bytes(url, token=None):
    """Fixed HTTPS hosts, no redirects and no ambient credentials or proxy selection."""
    target = urlsplit(url)
    require(target.scheme == "https" and not target.fragment)
    headers = {"User-Agent": "avatcado-django-publisher", "Cache-Control": "no-cache"}
    if token is not None:
        require(token and target.netloc == "api.github.com")
        require(target.path.startswith(f"/repos/{REPO}/"))
        headers.update(
            {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json"}
        )
    else:
        require(target.netloc in ("pypi.org", "files.pythonhosted.org"))
        if url == SIMPLE:
            headers["Accept"] = "application/vnd.pypi.simple.v1+json"
    connection = http.client.HTTPSConnection(target.netloc, timeout=15)
    try:
        path = target.path + ("?" + target.query if target.query else "")
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        if response.status == 404 and token is None and url in (SIMPLE, PROJECT):
            return None
        if response.status in (404, 429) or response.status >= 500:
            raise OSError("Temporary read failure")
        require(response.status == 200)
        return bounded(response)
    finally:
        connection.close()


def reconcile(release, read, delay):
    """Wait for public index propagation, without any further upload attempt."""
    for attempt in range(8):
        if attempt:
            delay(5)
        try:
            if release_state(release, read) == set(KINDS):
                return
        except (OSError, http.client.HTTPException):
            pass
    raise Rejected()


def stage(env, release, present, data):
    pending = set(KINDS) - present
    if pending:
        folder = Path(env["GITHUB_WORKSPACE"]) / "pypi-dist"
        folder.mkdir(mode=0o700)
        for kind in sorted(pending):
            with (folder / filenames(release)[kind]).open("xb") as file:
                file.write(data[kind])
    with Path(env["GITHUB_OUTPUT"]).open("a", encoding="ascii") as output:
        output.write("pending=true\n" if pending else "pending=false\n")


def dispatch(command, env, *, github=None, registry=get_bytes, now=None):
    release = parse_release(env)
    publishing = env["GITHUB_JOB"] == "publish"
    require(publishing or env["GITHUB_JOB"] == "verify")
    require(not any(env.get(k) for k in ("PYPI_API_TOKEN", "PYPI_TOKEN", "GITHUB_TOKEN")))
    require(not any(k.startswith("TWINE_") and value for k, value in env.items()))
    for key in ("ACTIONS_ID_TOKEN_REQUEST_URL", "ACTIONS_ID_TOKEN_REQUEST_TOKEN"):
        require(bool(env.get(key)) == publishing)

    if command == "reconcile":
        require(publishing)
        reconcile(release, registry, time.sleep)
        return

    def read_github(path):
        url = f"https://api.github.com/repos/{REPO}/" + path
        return decode(get_bytes(url, env["GH_TOKEN"]))

    reader = github or read_github
    outer = authorize(env, reader, now)
    if command == "authorize":
        return

    data = read_artifacts(release, outer, Path(env["RUNNER_TEMP"]))
    if command == "inspect":
        require(not publishing)
        inspect_packages(release, data)
        release_state(release, registry)
        return

    require(command == "stage" and publishing)
    present = release_state(release, registry)
    # Check for moved main, revoked or expired approval and changed artifacts after network reads.
    require(authorize(env, reader, now) == outer)
    stage(env, release, present, data)


if __name__ == "__main__":
    try:
        require(len(sys.argv) == 2)
        dispatch(sys.argv[1], os.environ)
    except Exception:
        sys.exit(
            "Release verification failed. Check the reviewed files, grant and registry state."
        )
    print("Release verification passed.")
