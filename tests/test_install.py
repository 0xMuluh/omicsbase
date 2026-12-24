"""install.sh, run in a throwaway folder with a curl that hands it this repository's files and a docker
that does nothing."""
import os
from pathlib import Path
import stat
import subprocess

ROOT = Path(__file__).resolve().parents[1]
# The setup files come from local/ and the app answers; everything else is optional and missing.
CURL = f"""#!/bin/sh
for last; do :; done
case "$*" in
  *enable-mongo-auth.sh*|*own-engine-files.sh*) exit 22 ;;
  *raw.githubusercontent.com*) cp "{ROOT}/local/$last" "$last" ;;
  *localhost:3080*) ;;
  *) exit 22 ;;
esac
"""


def install(tmp_path):
    tools = tmp_path / "bin"
    tools.mkdir(exist_ok=True)
    for name, text in (("curl", CURL), ("docker", "#!/bin/sh\n")):
        (tools / name).write_text(text)
        (tools / name).chmod(0o755)
    env = {"PATH": f"{tools}:{os.environ['PATH']}", "HOME": str(tmp_path), "OMICSBASE_DIR": str(tmp_path / "omicsbase")}
    subprocess.run(["sh", ROOT / "install.sh"], env=env, check=True, capture_output=True, timeout=60)
    return tmp_path / "omicsbase" / "data"


def rights(path):
    return stat.S_IMODE(path.stat().st_mode)


def test_the_data_is_for_its_owner_only(tmp_path):
    data = install(tmp_path)
    assert rights(data) == 0o700
    # New files in the notes' folders get the folder's group.
    assert rights(data / "projects") == rights(data / "projects/users") == 0o2770


def test_an_update_gives_an_earlier_install_the_same_rights(tmp_path):
    data = install(tmp_path)
    data.chmod(0o755)
    for folder in (data / "projects", data / "projects/users"):
        folder.chmod(0o2775)
    install(tmp_path)
    assert rights(data) == 0o700
    assert rights(data / "projects") == rights(data / "projects/users") == 0o2770
