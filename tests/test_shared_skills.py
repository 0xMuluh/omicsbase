"""The skills every note has (scripts/shared_skills.json), downloaded into the LibreChat image."""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_librechat
import shared_skills


@pytest.fixture
def repository(tmp_path):
    """A skill repository with two skills; returns its folder and commit."""
    folder = tmp_path / "someone" / "skills-repo"
    for name in ["one", "two"]:
        (folder / "skills" / name / "references").mkdir(parents=True)
        (folder / "skills" / name / "SKILL.md").write_text(f"---\nname: {name}\n---\n")
        (folder / "skills" / name / "references" / "more.md").write_text("more\n")
    (folder / "LICENSE").write_text("MIT\n")
    git = ["git", "-C", str(folder), "-c", "user.name=ci", "-c", "user.email=ci@example.org"]
    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "skills"], check=True)
    commit = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    return folder, commit


def fetch(tmp_path, commit, skills):
    sources = tmp_path / "sources.json"
    sources.write_text(json.dumps([{"repository": "someone/skills-repo", "commit": commit, "skills": skills}]))
    return shared_skills.fetch(tmp_path / "skill", sources, host=f"file://{tmp_path}/")


def test_every_source_is_pinned_to_a_commit():
    for source in json.loads(shared_skills.SOURCES.read_text()):
        assert re.fullmatch(r"[0-9a-f]{40}", source["commit"]), source["repository"]


def test_all_skills_of_a_repository(tmp_path, repository):
    assert fetch(tmp_path, repository[1], "all") == ["one", "two"]
    assert (tmp_path / "skill/two/references/more.md").read_text() == "more\n"
    assert (tmp_path / "skill/one/LICENSE").read_text() == "MIT\n"


def test_downloading_again_replaces_the_files(tmp_path, repository):
    fetch(tmp_path, repository[1], "all")
    (tmp_path / "skill/one/SKILL.md").write_text("old\n")
    fetch(tmp_path, repository[1], "all")
    assert "name: one" in (tmp_path / "skill/one/SKILL.md").read_text()


def test_only_the_named_skills(tmp_path, repository):
    assert fetch(tmp_path, repository[1], ["two"]) == ["two"]
    assert not (tmp_path / "skill/one").exists()


def test_a_skill_that_is_missing_stops_the_build(tmp_path, repository):
    with pytest.raises(SystemExit, match="has no skill three"):
        fetch(tmp_path, repository[1], ["three"])


def test_the_released_skills_download(tmp_path):
    names = shared_skills.fetch(tmp_path)
    assert "mia-code-review" in names
    assert len(names) == len(set(names))
    page = (ROOT / "docs/start/skills.qmd").read_text()
    assert f"Every note has {len(names)} skills" in page


def test_the_image_gets_the_skills(monkeypatch, tmp_path, repository):
    source = tmp_path / "librechat"
    repository[0].rename(source)
    (source / "Dockerfile").write_text("FROM scratch\n")
    builds = []
    run = subprocess.run

    def docker(command, **options):
        if command[0] != "docker":
            return run(command, **options)
        folder = Path(command[-1])
        builds.append((folder, command[command.index("-t") + 1], (folder / "Dockerfile").read_text()))

    monkeypatch.setattr(sys, "argv", ["build_librechat.py", "--tag", "app:ci"])
    monkeypatch.setattr(build_librechat, "ROOT", tmp_path)
    monkeypatch.setattr(shared_skills, "fetch", lambda target: ["one"])
    monkeypatch.setattr(subprocess, "run", docker)
    build_librechat.main()
    assert [folder == source for folder, _, _ in builds] == [True, False]
    assert builds[1][1:] == ("app:ci", "FROM app:ci\nCOPY --chown=node:node skill /app/skill\n")
