"""Self-update of runners: a build failing its check stays out, the launcher goes back to the
previous build when a new one crashes before it confirmed"""

import hashlib
import os
import shutil
import subprocess
import sys

from ngapp.runner import update


def fake_build(root, name, script):
    b = root / name / "bin"
    b.mkdir(parents=True)
    (b / "python").write_text("#!/bin/bash\n" + script)
    (b / "python").chmod(0o755)


def test_launcher_rolls_back(tmp_path):
    fake_build(tmp_path, "new", "exit 1")
    fake_build(tmp_path, "old", 'touch "$NGAPP_RUNNER_ROOT/old_ran"; exit 0')
    (tmp_path / "old" / ".ok").touch()
    os.symlink("new", tmp_path / "current")
    os.symlink("old", tmp_path / "previous")
    code = "import ngapp.runner.launcher as l, sys; l.RESTART_DELAY = 0; l.main(sys.argv[1:])"
    subprocess.run([sys.executable, "-c", code, str(tmp_path), "x"], check=True, timeout=60)
    assert os.readlink(tmp_path / "current") == "old" and (tmp_path / "old_ran").exists()
    assert update.bad_builds(tmp_path) == {"new"}


def wheel(tmp_path, version, ok):
    src = tmp_path / f"src{version}"
    (src / "dummyrun").mkdir(parents=True)
    (src / "dummyrun" / "__init__.py").write_text(f"import sys\nsys.exit({0 if ok else 1})\n")
    (src / "pyproject.toml").write_text(
        f'[project]\nname = "dummyrun"\nversion = "{version}"\n'
        '[build-system]\nrequires = ["setuptools"]\nbuild-backend = "setuptools.build_meta"\n'
    )
    out = tmp_path / f"dist{version}"
    subprocess.run(
        [sys.executable, "-m", "pip", "wheel", "-q", "--no-deps", "--no-build-isolation", "-w", out, src],
        check=True,
    )
    whl = next(out.glob("*.whl"))
    sha = hashlib.sha256(whl.read_bytes()).hexdigest()
    return {"dummy": {"filename": whl.name, "sha256": sha, "url": str(whl)}}


def download(url, dest, sha256):
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(url, dest)


def test_install(tmp_path, monkeypatch):
    root = tmp_path / "builds"
    root.mkdir()
    monkeypatch.setenv(update.ROOT_ENV, str(root))
    monkeypatch.setenv(update.BUILD_ENV, "")
    good, broken = wheel(tmp_path, "1.0", True), wheel(tmp_path, "2.0", False)
    assert update.install(good, download, ["dummyrun"], print)
    assert os.readlink(root / "current") == update.build_id(good)
    assert not update.install(broken, download, ["dummyrun"], print)
    assert os.readlink(root / "current") == update.build_id(good)
    assert update.wanted(broken) is None and not (root / update.build_id(broken)).exists()
