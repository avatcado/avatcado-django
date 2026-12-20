"""Verify release authority and stage immutable files. Only the PyPA action uploads."""

import base64
import gzip
import hashlib
import http.client
import io
import json
import os
import re
import signal
import socket
import stat
import sys
import tarfile
import time
import zipfile
from datetime import datetime, timezone
from email.parser import BytesHeaderParser
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit

REPO = "avatcado/avatcado-django"
REPO_ID = 1503272960
OWNER_ID = 295582348
MAIN = "refs/heads/main"
BASE = "e262e1e08cfabc759e619d1c367c7c9bcd8070ec"
BASE_TREE = "d578729ca2701478a62ca78f56bc40b3ae3da70e"
PATCH = "0.1.1"
# The immutable 0.1.0 downloads and the original PyPI provenance responses.
PREVIOUS = {
    "avatcado_django-0.1.0-py3-none-any.whl": (
        "https://files.pythonhosted.org/packages/ca/33/fb1fb8a57f860e190656bd0bfbcfdd75858bd29433ec774523d88303ec5d/"
        "avatcado_django-0.1.0-py3-none-any.whl",
        "4061f6f60fc886161f623ee2d07dc614222e88e79c0820de3d8015e8755f1ec2",
        "02d1edc017313966660605d5d6c37d3b1194fc2e7b647e253b997202cf4004d0",
    ),
    "avatcado_django-0.1.0.tar.gz": (
        "https://files.pythonhosted.org/packages/7b/bc/66c14bf6345ed2e2a2287ad3745cd0925f66e628cf17491888ef38a54dcf/"
        "avatcado_django-0.1.0.tar.gz",
        "ab8205a1aa35d007b2f1c49930f84f11c9eef12cf87d27392b0970593fea89ad",
        "ebc1487cba19dd38fceca84730a7d0d73032027c2cd78481100e2ab2ff021e82",
    ),
}
APPROVAL = "Avatcado release / pypi"
SHA = r"[0-9a-f]{40}"
DIGEST = r"[0-9a-f]{64}"
PART = r"(?:0|[1-9][0-9]{0,7})"
VERSION = rf"{PART}\.{PART}\.{PART}"
KINDS = ("wheel", "sdist")
LIMIT = 25 * 1024 * 1024
READBACK_SECONDS = 480
POLL_INTERVAL = 10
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


class Unconfirmed(Rejected):
    """Public verification could not finish within the read-only window."""


class TemporaryRead(Exception):
    def __init__(self, wait=0):
        self.wait = wait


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
    require(release["version"] == PATCH)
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
    require(pull["user"]["type"] == "User" and pull["user"]["id"] == 26486846)
    require(pull["merged_by"]["type"] == "Bot" and pull["merged_by"]["id"] == 371108637)
    require(pull["commits"] == 1)
    head = pull["head"]["sha"]
    require(re.fullmatch(SHA, head))
    source = pull["head"]["repo"]["id"]
    check_repository(pull["head"]["repo"])

    build = read("actions/runs/" + run)
    check_repository(build["repository"])
    require(build["head_repository"]["id"] == source and build["head_sha"] == head)
    require(build["path"] == ".github/workflows/ci.yml" and build["event"] == "pull_request")
    require(build["workflow_id"] == 460386766)
    require(build["id"] == int(run) and build["run_attempt"] == 1)
    require(build["status"] == "completed" and build["conclusion"] == "success")
    # GitHub can omit the PR association after merge. Always verify its two Git parents below.
    links = build["pull_requests"]
    require(isinstance(links, list))
    if links:
        require(len(links) == 1)
        require(links[0]["number"] == int(pr) and links[0]["head"]["sha"] == head)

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
    # One signed owner commit and its signed squash over the original release.
    previous = read("git/commits/" + BASE)
    source_commit = read("git/commits/" + head)
    require(len({BASE, head, commit, tested}) == 4)
    require(previous["sha"] == BASE and previous["tree"]["sha"] == BASE_TREE)
    require(source_commit["sha"] == head and source_commit["tree"]["sha"] == merge["tree"]["sha"])
    for item in (previous, source_commit, main["commit"]):
        verification = item["verification"]
        require(verification["verified"] is True and verification["reason"] == "valid")
    for item in (main, source_commit):
        require([parent["sha"] for parent in item["parents"]] == [BASE])
    require([parent["sha"] for parent in merge["parents"]] == [BASE, head])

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
    prefix = f"# Changelog\n\n## Unreleased\n\n## {PATCH}\n\n"
    require(release["version"] == PATCH and notes.startswith(prefix))
    body, title, earlier = notes[len(prefix) :].partition("\n\n## 0.1.0\n\n")
    require(
        title
        and sha(("## 0.1.0\n\n" + earlier).encode())
        == "e813f02238646efd4cbe1bb5c74c6ca1a24871f97ee24cb78d629ddf17ddef4a"
    )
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
    require("predicate" in statement and statement["predicate"] is None)
    require(statement["subject"] == [{"name": filename, "digest": {"sha256": digest}}])


def release_state(release, read):
    """Return only exact, independently downloadable and attested files at the newest version."""
    raw = read(SIMPLE)
    require(raw is not None and release["version"] == PATCH)
    index = decode(raw)
    require(index["name"] == "avatcado-django" and index["project-status"]["status"] == "active")
    require(index["meta"]["api-version"].startswith("1."))
    version = release["version"]
    versions = index["versions"]
    require(versions in (["0.1.0"], ["0.1.0", version], [version, "0.1.0"]))
    expected = {name: kind for kind, name in filenames(release).items()}
    downloads = {}
    present = set()
    listed = set()
    for entry in index["files"]:
        filename = entry["filename"]
        match = re.fullmatch(
            rf"avatcado_django-({VERSION})(?:-py3-none-any\.whl|\.tar\.gz)", filename
        )
        require(match and match[1] in versions)
        listed.add(match[1])
        require(filename not in downloads and entry["yanked"] is False)
        if match[1] == "0.1.0":
            require(filename in PREVIOUS)
            location, digest, _ = PREVIOUS[filename]
            require(entry["url"] == location)
        else:
            require(filename in expected)
            kind = expected[filename]
            present.add(kind)
            digest = release[kind + "_digest"]
        require(entry["hashes"]["sha256"] == digest)
        require(type(entry["size"]) is int and 0 < entry["size"] <= LIMIT)
        url = entry["url"]
        require(
            re.fullmatch(
                r"https://files\.pythonhosted\.org/packages/[a-f0-9]{2}/[a-f0-9]{2}/[a-f0-9]{60}/"
                + re.escape(filename),
                url,
            )
        )
        proof = f"https://pypi.org/integrity/avatcado-django/{match[1]}/{filename}/provenance"
        require(entry.get("provenance") == proof)
        downloads[filename] = (url, entry["size"], digest, proof)
    require(listed == set(versions) and PREVIOUS.keys() <= downloads.keys())
    # Check the whole listing for conflicts before any potentially lagging download.
    for filename, (url, size, digest, proof) in downloads.items():
        blob = read(url)
        require(len(blob) == size and sha(blob) == digest)
        evidence = read(proof)
        if filename in PREVIOUS:
            require(sha(evidence) == PREVIOUS[filename][2])
        verify_provenance(evidence, filename, digest)
    return present


def retry_after(headers):
    values = headers.get_all("Retry-After", [])
    if not values:
        return 0
    require(len(values) == 1)
    value = values[0]
    if re.fullmatch(r"[0-9]{1,10}", value):
        return int(value)
    try:
        date = parsedate_to_datetime(value)
        require(format_datetime(date, usegmt=True) == value)
    except (TypeError, ValueError, OverflowError):
        raise Rejected() from None
    return max(0, date.timestamp() - time.time())


def get_bytes(url, token=None, *, remaining=None):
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
    timeout = 15
    if remaining is not None:
        require(token is None and remaining > 0)
        timeout = min(timeout, remaining)
    connection = http.client.HTTPSConnection(target.netloc, timeout=timeout)
    try:
        path = target.path + ("?" + target.query if target.query else "")
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        if remaining is not None and (
            response.status in (404, 408, 429) or 500 <= response.status < 600
        ):
            raise TemporaryRead(retry_after(response.headers))
        if response.status == 404 and token is None and url in (SIMPLE, PROJECT):
            return None
        if response.status in (404, 429) or 500 <= response.status < 600:
            raise OSError("Temporary read failure")
        require(response.status == 200)
        return bounded(response)
    finally:
        connection.close()


def reconcile(release, read, delay, *, clock=time.monotonic):
    """Poll public GETs only. Every successful snapshot must verify both files."""
    end = clock() + READBACK_SECONDS

    def expire(*_):
        raise Unconfirmed()

    def remaining():
        left = end - clock()
        if left <= 0:
            raise Unconfirmed()
        return left

    def fetch(url):
        left = remaining()
        raw = read(url, remaining=left) if read is get_bytes else read(url)
        remaining()
        if raw is None:
            raise TemporaryRead()
        return raw

    # This standalone Linux step needs a wall timer too. Socket timeouts alone
    # cannot bound DNS resolution or a peer that trickles bytes indefinitely.
    require(signal.getitimer(signal.ITIMER_REAL) == (0, 0))
    previous = signal.signal(signal.SIGALRM, expire)
    try:
        signal.setitimer(signal.ITIMER_REAL, READBACK_SECONDS)
        wait = 0
        for _ in range(READBACK_SECONDS // POLL_INTERVAL):
            if wait >= remaining():
                break
            if wait:
                delay(wait)
            wait = POLL_INTERVAL
            try:
                present = release_state(release, fetch)
            except TemporaryRead as error:
                wait = max(wait, error.wait)
            except socket.gaierror as error:
                if error.errno != socket.EAI_AGAIN:
                    raise
            except (TimeoutError, ConnectionError, http.client.IncompleteRead):
                continue
            else:
                remaining()
                if present == set(KINDS):
                    return
        raise Unconfirmed()
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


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
    except Unconfirmed:
        sys.exit(
            "PyPI readback incomplete. Check both downloads and attestations independently. "
            "Do not repeat the upload."
        )
    except Exception:
        sys.exit(
            "Release verification failed. Check the reviewed files, grant and registry state."
        )
    print("Release verification passed.")
