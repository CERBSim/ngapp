"""Self-update of runners started by the launcher (ngapp.runner.launcher): the backend
advertises the wheels it ships, a build is the set of their sha256. Every build gets its own
venv in the launcher's root, so the running one stays intact:

    <root>/<build>/          venv + wheels/ of the build, .ok once it worked
    <root>/current           the build the launcher starts (missing: the launcher's own install)
    <root>/previous          the build before, the launcher goes back to it if current fails
    <root>/bad               builds that failed, never installed again

Standard library only, the launcher imports it too."""

import hashlib
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

BUILD_ENV = "NGAPP_RUNNER_BUILD"
ROOT_ENV = "NGAPP_RUNNER_ROOT"
RESTART_CODE = 75  # exit code: the launcher starts current again
RETRY_AFTER = 3600  # seconds after a failed download/install (network) before the next try
CHECK_TIMEOUT = 900

_retry_at: dict[str, float] = {}


def root() -> Path | None:
    r = os.environ.get(ROOT_ENV)
    return Path(r) if r else None


def own_build() -> str:
    return os.environ.get(BUILD_ENV, "")


def build_id(software: dict) -> str:
    digests = "".join(sorted(s["sha256"] for s in software.values()))
    return hashlib.sha256(digests.encode()).hexdigest()[:12]


def build_dir(build: str | None = None) -> Path | None:
    r = root()
    build = own_build() if build is None else build
    return r / build if r and build else None


def bad_builds(r: Path) -> set[str]:
    try:
        return set((r / "bad").read_text().split())
    except OSError:
        return set()


def mark_bad(r: Path, build: str):
    with open(r / "bad", "a") as f:
        f.write(build + "\n")


def confirm():
    """The running build works (called after the first contact with the backend)"""
    d = build_dir()
    if d and d.is_dir() and not (d / ".ok").exists():
        (d / ".ok").touch()


def wanted(software: dict | None) -> str | None:
    """Build to update to, None if the runner is not managed by the launcher or has it"""
    r = root()
    if not r or not software:
        return None
    build = build_id(software)
    if build == own_build() or build in bad_builds(r) or _retry_at.get(build, 0) > time.time():
        return None
    return build


def link(r: Path, name: str, target: str | None):
    path = r / name
    if target is None:
        path.unlink(missing_ok=True)
        return
    tmp = r / (name + ".tmp")
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(target)
    os.replace(tmp, path)


def linked(r: Path, name: str) -> str | None:
    path = r / name
    return os.readlink(path) if path.is_symlink() else None


def install(software: dict, download, check: list[str], log, extras: dict | None = None) -> bool:
    """Installs the build of software (name -> {filename, sha256, url}) into a new venv, runs
    `python -m <check>` with it and makes it current. download(url, dest, sha256) fetches a
    wheel, extras: name -> pip extras ("[runner]"). False: the old build stays."""
    r = root()
    build = build_id(software)
    d = r / build
    log(f"updating runner to build {build}")
    try:
        shutil.rmtree(d, ignore_errors=True)
        python = str(d / "bin" / "python")
        pip = [python, "-m", "pip"]
        try:
            subprocess.run([sys.executable, "-m", "venv", str(d)], check=True, capture_output=True, text=True)
        except subprocess.CalledProcessError:
            # no ensurepip (Debian without python3-venv): install with our own pip
            shutil.rmtree(d, ignore_errors=True)
            subprocess.run(
                [sys.executable, "-m", "venv", "--without-pip", str(d)], check=True, capture_output=True, text=True
            )
            pip = [sys.executable, "-m", "pip", "--python", python]
        specs = []
        for name, s in software.items():
            dest = d / "wheels" / s["filename"]
            download(s["url"], dest, s["sha256"])
            specs.append(f"{dest}{(extras or {}).get(name, '')}")
        subprocess.run(
            [*pip, "install", "-q", "--disable-pip-version-check", *specs],
            check=True, capture_output=True, text=True, timeout=CHECK_TIMEOUT,
        )
    except Exception as e:
        _retry_at[build] = time.time() + RETRY_AFTER
        shutil.rmtree(d, ignore_errors=True)
        log(f"update to build {build} failed, retrying in {RETRY_AFTER} s: {_error(e)}")
        return False
    try:
        subprocess.run(
            [python, "-m", *check], check=True, capture_output=True, text=True,
            timeout=CHECK_TIMEOUT, env={**os.environ, BUILD_ENV: build},
        )
    except Exception as e:
        mark_bad(r, build)
        shutil.rmtree(d, ignore_errors=True)
        log(f"build {build} failed its check, staying on {own_build() or 'the base install'}: {_error(e)}")
        return False
    current = linked(r, "current")
    if current != build:
        link(r, "previous", current)
    link(r, "current", build)
    keep = {build, current}
    for p in r.iterdir():
        if p.is_dir() and not p.is_symlink() and p.name not in keep:
            shutil.rmtree(p, ignore_errors=True)
    log(f"build {build} installed, restarting")
    return True


def _error(e: Exception) -> str:
    out = getattr(e, "stderr", None) or getattr(e, "stdout", None) or ""
    if isinstance(out, bytes):
        out = out.decode(errors="replace")
    return f"{e} {out.strip()[-1000:]}".strip()
