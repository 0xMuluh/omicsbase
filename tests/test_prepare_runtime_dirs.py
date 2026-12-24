"""scripts/prepare_runtime_dirs.sh, run in a throwaway folder with a sudo that only runs its command."""
import os
from pathlib import Path
import shutil
import stat
import subprocess

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "prepare_runtime_dirs.sh"


def test_projects_are_for_their_owner_and_group_only(tmp_path):
    (tmp_path / "root" / "scripts").mkdir(parents=True)
    script = shutil.copy(SCRIPT, tmp_path / "root" / "scripts")
    sudo = tmp_path / "bin" / "sudo"
    sudo.parent.mkdir()
    sudo.write_text('#!/bin/sh\nexec "$@"\n')
    sudo.chmod(0o755)
    runs = tmp_path / "root" / "projects" / "note" / "runs"
    runs.mkdir(parents=True)
    (runs / "console.txt").write_text("text")
    (runs / "console.txt").chmod(0o666)
    keys = tmp_path / "home" / ".openhands" / "keys.json"
    keys.parent.mkdir(parents=True)
    keys.write_text("{}")
    keys.chmod(0o600)

    env = {"PATH": f"{sudo.parent}:{os.environ['PATH']}", "HOME": str(tmp_path / "home")}
    subprocess.run(["bash", script], env=env, check=True, capture_output=True)

    def rights(path):
        return stat.S_IMODE(path.stat().st_mode)

    for folder in (runs, runs.parent, runs.parent.parent):
        # New files in it get the folder's group.
        assert rights(folder) == 0o2770
    assert rights(runs / "console.txt") == 0o660
    assert rights(keys) == 0o600
