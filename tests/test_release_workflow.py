"""The release workflow (.github/workflows/release.yml) and the engine workflow it calls."""
import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
LIFE = "ghcr.io/0xmuluh/omicsbase-life:2026.12.13@sha256:" + "e" * 64
ENGINE = "ghcr.io/0xmuluh/omicsbase-engine:2026.12.13@sha256:" + "a" * 64
LIBRECHAT = "ghcr.io/0xmuluh/omicsbase-librechat:2026.12.13@sha256:" + "b" * 64
REPORTS = "ghcr.io/0xmuluh/omicsbase-reports:2026.12.13@sha256:" + "c" * 64
REPORTS_ROIHU = "ghcr.io/0xmuluh/omicsbase-reports:2026.12.13-roihu@sha256:" + "f" * 64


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


def fake(tmp_path, name, script):
    """A command on PATH that runs `script` in sh; returns the PATH to use."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    command = bin_dir / name
    command.write_text("#!/bin/sh\n" + script)
    command.chmod(0o755)
    return f"{bin_dir}:/usr/bin:/bin"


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
    assert engine["jobs"]["build"]["outputs"]["image"] == "${{ steps.push.outputs.engine }}"
    assert triggers(engine)["workflow_call"]["outputs"]["life"]["value"] == "${{ jobs.build.outputs.life }}"
    assert engine["jobs"]["build"]["outputs"]["life"] == "${{ steps.push.outputs.life }}"
    assert load("release.yml")["jobs"]["engine"]["uses"] == "./.github/workflows/engine-image.yml"


def test_reports_builds_on_the_released_engine():
    reports = load("release.yml")["jobs"]["reports"]
    assert reports["needs"] == "engine"
    assert reports["env"]["ENGINE"] == "${{ needs.engine.outputs.image }}"
    assert '--base-image "$ENGINE"' in step(reports, "Build")["run"]
    roihu = step(reports, "Build the Roihu layer")["run"]
    assert '--build-arg BASE_IMAGE="$REGISTRY_IMAGE:$VERSION"' in roihu
    assert 'check_image.sh "$REGISTRY_IMAGE:$VERSION-roihu" "$ENGINE"' in roihu


def test_reports_push_outputs_both_images(tmp_path):
    reports = load("release.yml")["jobs"]["reports"]
    path = fake(tmp_path, "docker", 'cat >/dev/null\necho "$@" >> "$CALLS"\n'
                                    'if [ "$1 $2 $3" = "buildx imagetools inspect" ]; then echo "sha256:' + "d" * 64 + '"; fi\n')
    calls, output = tmp_path / "calls", tmp_path / "output"
    run_step(step(reports, "Push")["run"], tmp_path, PATH=path, CALLS=str(calls), GITHUB_OUTPUT=str(output),
             VERSION="2026.12.13", REGISTRY_IMAGE=reports["env"]["REGISTRY_IMAGE"])
    image = "ghcr.io/0xmuluh/omicsbase-reports"
    assert output.read_text().splitlines() == [
        f"image={image}:2026.12.13@sha256:{'d' * 64}", f"roihu={image}:2026.12.13-roihu@sha256:{'d' * 64}"]
    assert f"push {image}:2026.12.13-roihu" in calls.read_text().splitlines()


def test_images_json_names_every_image(tmp_path):
    release = load("release.yml")["jobs"]["release"]
    assert sorted(release["needs"]) == ["engine", "librechat", "reports"]
    run_step(step(release, "images.json")["run"], tmp_path,
             PATH="/usr/bin:/bin", LIFE=LIFE, ENGINE=ENGINE, LIBRECHAT=LIBRECHAT, REPORTS=REPORTS,
             REPORTS_ROIHU=REPORTS_ROIHU)
    assert json.loads((tmp_path / "images.json").read_text()) == {
        "life": LIFE, "engine": ENGINE, "librechat": LIBRECHAT, "reports": REPORTS, "reports_roihu": REPORTS_ROIHU}


def test_librechat_push_outputs_the_labelled_image_with_its_digest(tmp_path):
    librechat = load("release.yml")["jobs"]["librechat"]
    assert '--tag "$IMAGE"' in step(librechat, "Build")["run"]
    # Records each call, keeps the Dockerfile piped to build and prints a digest on inspect.
    path = fake(tmp_path, "docker", 'if [ "$1" = build ]; then cat > "$DOCKERFILE"; else cat >/dev/null; fi\n'
                                    'echo "$@" >> "$CALLS"\n'
                                    'if [ "$1 $2 $3" = "buildx imagetools inspect" ]; then echo "sha256:' + "d" * 64 + '"; fi\n')
    calls, dockerfile, output = tmp_path / "calls", tmp_path / "Dockerfile", tmp_path / "output"
    run_step(step(librechat, "Push")["run"], tmp_path, PATH=path, CALLS=str(calls), DOCKERFILE=str(dockerfile),
             GITHUB_OUTPUT=str(output), VERSION="2026.12.13", **librechat["env"])
    image = "ghcr.io/0xmuluh/omicsbase-librechat:2026.12.13"
    assert calls.read_text().splitlines() == [
        "login ghcr.io -u ci --password-stdin",
        f"build -t {image} -",
        f"push {image}",
        f"buildx imagetools inspect {image} --format {{{{.Manifest.Digest}}}}"]
    assert dockerfile.read_text().splitlines()[0] == "FROM omicsbase-librechat:ci"
    assert "org.opencontainers.image.source=https://github.com/0xMuluh/omicsbase" in dockerfile.read_text()
    assert "org.opencontainers.image.version=2026.12.13" in dockerfile.read_text()
    assert output.read_text() == f"image={image}@sha256:{'d' * 64}\n"


def test_latest_moves_to_each_digest(tmp_path):
    path = fake(tmp_path, "docker", 'cat >/dev/null\necho "$@" >> "$CALLS"\n')
    calls = tmp_path / "calls"
    run_step(step(load("release.yml")["jobs"]["release"], "Move latest")["run"], tmp_path,
             PATH=path, CALLS=str(calls),
             LIFE=LIFE, ENGINE=ENGINE, LIBRECHAT=LIBRECHAT, REPORTS=REPORTS)
    lines = calls.read_text().splitlines()
    assert lines[0] == "login ghcr.io -u ci --password-stdin"
    assert lines[1:] == [
        f"buildx imagetools create --tag ghcr.io/0xmuluh/omicsbase-{name}:latest "
        f"ghcr.io/0xmuluh/omicsbase-{name}@sha256:{digit * 64}"
        for name, digit in [("life", "e"), ("engine", "a"), ("librechat", "b"), ("reports", "c")]]


@pytest.mark.parametrize("exists, command", [
    (True, "release upload 2026.12.13 images.json --clobber"),
    (False, "release create 2026.12.13 images.json --verify-tag --generate-notes")])
def test_images_json_goes_to_the_github_release(tmp_path, exists, command):
    path = fake(tmp_path, "gh", 'echo "$@" >> "$CALLS"\n'
                                'if [ "$1 $2" = "release view" ]; then exit "$VIEW"; fi\n')
    calls = tmp_path / "calls"
    run_step(step(load("release.yml")["jobs"]["release"], "GitHub release")["run"], tmp_path,
             PATH=path, CALLS=str(calls), VERSION="2026.12.13", VIEW="0" if exists else "1")
    assert calls.read_text().splitlines() == ["release view 2026.12.13", command]
