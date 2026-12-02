"""ADR-015 stage 15.7: requirements.txt must not silently drift from
requirements.in - a lock that no longer describes its own source is worse
than no lock, because CI keeps installing something nobody declared.

Lock currency is deliberately a pure text comparison, not a `pip-compile` shell-out. The
first version of this test did shell out, and CI proved that approach
unusable within one run: pip-tools imports a PRIVATE pip internal
(`pip._internal.utils.compat.stdlib_pkgs`) that newer pip removed, so
`pip-compile` died with an ImportError on the runner while every other
test passed. Any check that depends on pip-tools-vs-pip version skew is a
check that will keep breaking on someone else's schedule, so this
compares the two files directly instead - no subprocess, no network, no
third-party import, nothing to skew.

What this DOES catch (the dominant real decay mode): a package added to
or removed from requirements.in without regenerating requirements.txt.
pip-compile annotates every directly-requested package with a
`# via -r requirements.in` comment, so the set of those annotations in
the lock must equal the set of requirement names in the source.

A separate guard preserves the known Windows runtime dependency closure.
A Linux dependency update can otherwise remove pythonnet and its bridge
dependencies while still passing a clean Linux installation.

The provider startup regression is separate: it imports the real SDK in
a fresh Python process with proxy variables set, without making requests.

What this does NOT catch, stated honestly rather than implied: a changed
VERSION CONSTRAINT on an already-present package (`openai>=1.0.0` ->
`openai>=2.0.0`) whose recompile was skipped, and general transitive-dependency
drift. Catching those genuinely does require running the resolver. The
`build-check` job already installs the locked set from scratch, which is
the real backstop for "the lock doesn't actually resolve"; this test is
the cheap, deterministic guard for the far more common "someone edited
the .in and forgot to recompile."
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# "openai>=1.0.0" -> "openai"; 'tomli; python_version < "3.11"' -> "tomli".
_REQUIREMENT_NAME_RE = re.compile(r"^\s*([A-Za-z0-9._-]+)")

# pip-compile's own annotation for a package requirements.in asked for
# directly, in both its one-line ("# via -r requirements.in") and
# multi-line ("# via\n#   -r requirements.in\n#   other-pkg") forms.
_DIRECT_ANNOTATION = "-r requirements.in"


def _normalize(name: str) -> str:
    """PEP 503 name normalization - requirements.in says `Pillow` and
    `python-docx`, the lock says `pillow` and `python_docx`-adjacent
    spellings depending on the package; comparing raw strings would
    report drift that isn't real."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _declared_in_requirements_in() -> set[str]:
    names = set()
    for raw_line in (REPO_ROOT / "requirements.in").read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = _REQUIREMENT_NAME_RE.match(line)
        if match:
            names.add(_normalize(match.group(1)))
    return names


def _direct_packages_in_lock() -> set[str]:
    """Every package in requirements.txt whose `# via` block names
    requirements.in as a direct source. Walks the file linearly because a
    package's annotation block follows its own pinned-version line."""
    names: set[str] = set()
    current: str | None = None
    for raw_line in (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        stripped = raw_line.strip()
        if not stripped.startswith("#") and "==" in stripped:
            current = _normalize(stripped.split("==", 1)[0].split("[", 1)[0])
        elif current and stripped.startswith("#") and _DIRECT_ANNOTATION in stripped:
            names.add(current)
    return names


def test_requirements_txt_covers_exactly_requirements_in():
    declared = _declared_in_requirements_in()
    locked = _direct_packages_in_lock()

    missing = sorted(declared - locked)
    extra = sorted(locked - declared)
    assert not missing and not extra, (
        "requirements.txt is stale relative to requirements.in.\n"
        f"  in requirements.in but not locked: {missing}\n"
        f"  locked as direct but no longer in requirements.in: {extra}\n"
        "Regenerate with (using this repo's pinned Python 3.12):\n"
        "  pip-compile --generate-hashes --output-file=requirements.txt requirements.in"
    )


def test_every_locked_package_is_hash_pinned():
    """The lock's whole security value is --generate-hashes: an unhashed
    entry silently opts that one package out of pip's hash verification.
    Cheap to check here, and it can only regress by someone regenerating
    the lock WITHOUT --generate-hashes."""
    lines = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
    unhashed = [
        line.split("==", 1)[0].strip()
        for i, line in enumerate(lines)
        if "==" in line and not line.strip().startswith("#")
        # A hash-pinned entry always continues onto a --hash line, either
        # via a trailing backslash or on the immediately following line.
        and not (line.rstrip().endswith("\\") or (i + 1 < len(lines) and "--hash" in lines[i + 1]))
    ]
    assert not unhashed, (
        f"requirements.txt entries with no --hash pin: {unhashed}. "
        "Regenerate the lock WITH --generate-hashes."
    )


def test_windows_runtime_dependency_closure_remains_hash_locked():
    """A Linux resolver must not drop dependencies needed by Windows.

    pywebview requires pythonnet on Windows; its CLR bridge needs cffi and
    pycparser. Click also requires colorama on Windows. Without these pins,
    pip's implicit --require-hashes mode rejects a clean Windows install
    before the native test suite can start, even when Linux installs pass.
    Keep this guard version-independent: package upgrades are welcome, but
    the complete known Windows dependency chain must stay hash-locked.
    """
    text = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8")
    blocks = re.split(r"(?=^[A-Za-z0-9._-]+==)", text, flags=re.MULTILINE)
    locked = {
        _normalize(block.split("==", 1)[0]): block
        for block in blocks
        if re.match(r"^[A-Za-z0-9._-]+==", block)
    }
    required_by = {
        "pythonnet": "pywebview",
        "clr-loader": "pythonnet",
        "cffi": "clr-loader",
        "pycparser": "cffi",
        "colorama": "click",
    }
    missing = [
        f"{dependency} (required by {parent})"
        for dependency, parent in required_by.items()
        if parent in locked
        and not re.search(r"--hash=sha256:[0-9a-f]{64}(?:\s|$)", locked.get(dependency, ""))
    ]
    assert not missing, (
        "requirements.txt lost hash-locked Windows runtime dependencies: "
        f"{missing}. Preserve the Windows dependency closure when regenerating "
        "the Python 3.12 lock, then validate a clean Windows installation."
    )


def test_provider_sdk_starts_with_socks_proxy_environment():
    """A dependency refresh must not make the app fail before it opens.

    Ollama creates HTTPX clients at import time. This only constructs and
    closes clients; the unusable local proxy and audit hook forbid network
    access, while still exercising HTTPX's real optional-dependency path.
    """
    env = os.environ.copy()
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env[key] = "socks5h://127.0.0.1:1"
    env["NO_PROXY"] = env["no_proxy"] = ""
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys\n"
            "def deny_connect(event, args):\n"
            "    if event == 'socket.connect':\n"
            "        raise AssertionError('provider startup must not connect')\n"
            "sys.addaudithook(deny_connect)\n"
            "import ollama\n"
            "client = ollama.Client()\n"
            "client._client.close()\n",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
