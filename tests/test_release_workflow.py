"""The release workflow (.github/workflows/release.yml) and the engine workflow it calls."""
import json
import re
import subprocess
from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
ENGINE = "ghcr.io/0xmuluh/omicsbase-engine:2026.12.13@sha256:" + "a" * 64
LIBRECHAT = "ghcr.io/0xmuluh/omicsbase-librechat:2026.12.13@sha256:" + "b" * 64
REPORTS = "ghcr.io/0xmuluh/omicsbase-reports:2026.12.13@sha256:" + "c" * 64


def load(name):
    return yaml.safe_load((WORKFLOWS / name).read_text())


def triggers(workflow):
    # YAML 1.1 reads the key `on` as True.
    return workflow[True]


def step(job, name):
    return next(s for s in job["steps"] if s.get("name") == name)


def run_step(script, tmp_path, **env):
    """Run a step's script in bash with the workflow expressions it uses filled in."""
    script = script.replace("${{ github.token }}", "token").replace("${{ github.actor }}", "ci")
    return subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, env=env, input="", check=True,
                          capture_output=True, text=True)


def test_release_tags_are_calver():
    # Filter patterns here use only digits, ranges, literal dots and `+`.
    patterns = [re.compile(p.replace(".", r"\.")) for p in triggers(load("release.yml"))["push"]["tags"]]
    for tag in ["2026.12.13", "2026.12.13.2", "2026.12.13.10"]:
        assert any(p.fullmatch(tag) for p in patterns), tag
    for tag in ["reports-v1.53.0-roihu1", "2026.12", "2026.12.13-rc1", "2026.12.13."]:
        assert not any(p.fullmatch(tag) for p in patterns), tag


def test_engine_is_built_once_per_tag():
    engine = load("engine-image.yml")
    assert "push" not in triggers(engine)
    assert triggers(engine)["workflow_call"]["outputs"]["image"]["value"] == "${{ jobs.build.outputs.image }}"
    assert engine["jobs"]["build"]["outputs"]["image"] == "${{ steps.push.outputs.image }}"
    assert load("release.yml")["jobs"]["engine"]["uses"] == "./.github/workflows/engine-image.yml"


def test_reports_builds_on_the_released_engine():
    reports = load("release.yml")["jobs"]["reports"]
    assert reports["needs"] == "engine"
    assert reports["env"]["ENGINE"] == "${{ needs.engine.outputs.image }}"
    assert '--base-image "$ENGINE"' in step(reports, "Build")["run"]


def test_images_json_names_the_three_images(tmp_path):
    release = load("release.yml")["jobs"]["release"]
    assert sorted(release["needs"]) == ["engine", "librechat", "reports"]
    run_step(step(release, "images.json")["run"], tmp_path,
             PATH="/usr/bin:/bin", ENGINE=ENGINE, LIBRECHAT=LIBRECHAT, REPORTS=REPORTS)
    assert json.loads((tmp_path / "images.json").read_text()) == {
        "engine": ENGINE, "librechat": LIBRECHAT, "reports": REPORTS}


def test_latest_moves_to_each_digest(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text('#!/bin/sh\ncat >/dev/null\necho "$@" >> "$CALLS"\n')
    docker.chmod(0o755)
    calls = tmp_path / "calls"
    run_step(step(load("release.yml")["jobs"]["release"], "Move latest")["run"], tmp_path,
             PATH=f"{bin_dir}:/usr/bin:/bin", CALLS=str(calls),
             ENGINE=ENGINE, LIBRECHAT=LIBRECHAT, REPORTS=REPORTS)
    lines = calls.read_text().splitlines()
    assert lines[0] == "login ghcr.io -u ci --password-stdin"
    assert lines[1:] == [
        f"buildx imagetools create --tag ghcr.io/0xmuluh/omicsbase-{name}:latest "
        f"ghcr.io/0xmuluh/omicsbase-{name}@sha256:{digit * 64}"
        for name, digit in [("engine", "a"), ("librechat", "b"), ("reports", "c")]]
