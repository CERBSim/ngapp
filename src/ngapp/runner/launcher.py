"""Starts a runner from the build in ROOT/current (see update.py) and keeps it running:

    python -m ngapp.runner.launcher ROOT MODULE [ARGS...]

e.g. ROOT ngapp.runner --host ... or ROOT ai_runner --backend .... Without a current build it
starts MODULE of its own Python. A build that exits with an error or does not confirm within
CONFIRM_TIMEOUT before it confirmed (.ok) is marked bad and the launcher goes back to the
previous build (or its own install). Exit code 0 ends the launcher (shutdown requested), the
restart code starts current again. Never updated itself, keep it small."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from .update import BUILD_ENV, RESTART_CODE, ROOT_ENV, link, linked, mark_bad

CONFIRM_TIMEOUT = 1800
RESTART_DELAY = 10


def log(message: str):
    print(time.strftime("%H:%M:%S"), "launcher:", message, flush=True)


def rollback(root: Path, build: str):
    mark_bad(root, build)
    previous = linked(root, "previous")
    if previous and previous != build and (root / previous / "bin" / "python").exists():
        link(root, "current", previous)
    else:
        link(root, "current", None)
    link(root, "previous", None)
    log(f"build {build} failed, back to {linked(root, 'current') or 'the base install'}")


def main(argv: list[str]):
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        sys.exit(2)
    root = Path(argv[0]).resolve()
    module, args = argv[1], argv[2:]
    root.mkdir(parents=True, exist_ok=True)
    stopping = False
    proc: subprocess.Popen | None = None

    def forward(sig, _frame):
        nonlocal stopping
        stopping = True
        if proc is not None and proc.poll() is None:
            proc.send_signal(sig)

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, forward)

    while True:
        build = linked(root, "current") or ""
        python = root / build / "bin" / "python" if build else Path(sys.executable)
        if build and not python.exists():
            rollback(root, build)
            continue
        log(f"starting {module} from {build or 'the base install'}")
        env = {**os.environ, BUILD_ENV: build, ROOT_ENV: str(root)}
        proc = subprocess.Popen([str(python), "-m", module, *args], env=env)
        started = time.monotonic()
        while True:
            try:
                code = proc.wait(10)
                break
            except subprocess.TimeoutExpired:
                unconfirmed = build and not (root / build / ".ok").exists()
                if unconfirmed and time.monotonic() - started > CONFIRM_TIMEOUT and not stopping:
                    log(f"build {build} did not confirm within {CONFIRM_TIMEOUT} s, stopping it")
                    proc.terminate()
                    try:
                        proc.wait(60)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    code = proc.wait()
                    break
        if stopping:
            sys.exit(code if code > 0 else 0)
        if code == 0:
            log("runner ended")
            sys.exit(0)
        if code == RESTART_CODE:
            continue
        if build and not (root / build / ".ok").exists():
            rollback(root, build)
            continue
        log(f"runner exited with code {code}, restarting in {RESTART_DELAY} s")
        time.sleep(RESTART_DELAY)


if __name__ == "__main__":
    main(sys.argv[1:])
