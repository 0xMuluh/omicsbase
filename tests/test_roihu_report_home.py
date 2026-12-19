"""A report home's copies of the image's skills and plugin folders (deployment/roihu/report_home.sh)."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "deployment" / "roihu" / "report_home.sh"


def plugin(folder, marker=".claude-plugin"):
    (folder / marker).mkdir(parents=True)
    (folder / marker / "plugin.json").write_text("{}")


@pytest.fixture
def image(tmp_path):
    """An image home with one skill, and a plugins folder with one plugin and one stray folder."""
    image_home = tmp_path / "image"
    (image_home / ".agents" / "skills" / "report-writing").mkdir(parents=True)
    (image_home / ".agents" / "skills" / "report-writing" / "SKILL.md").write_text("v1")
    plugins = tmp_path / "plugins"
    plugin(plugins / "audit")
    (plugins / "notes").mkdir(parents=True)
    return image_home, plugins


def sync(home, image, disabled=False):
    image_home, plugins = image
    env = {**os.environ, "OMICSBASE_PLUGINS_DIR": str(plugins)}
    env.pop("OMICSBASE_ADDONS_DISABLED", None)
    if disabled:
        env["OMICSBASE_ADDONS_DISABLED"] = "1"
    return subprocess.run(["sh", str(SCRIPT), str(home), str(image_home)], env=env,
                          capture_output=True, text=True)


def test_new_home_gets_the_image_folders_and_lists_them(tmp_path, image):
    home = tmp_path / "home"
    home.mkdir()
    assert sync(home, image).returncode == 0
    agents = home / ".agents"
    assert (agents / "skills" / "report-writing" / "SKILL.md").read_text() == "v1"
    assert (agents / "plugins" / "audit" / ".claude-plugin" / "plugin.json").is_file()
    assert not (agents / "plugins" / "notes").exists()
    assert (agents / ".omicsbase-image").read_text().split() == ["skills/report-writing", "plugins/audit"]


def test_a_changed_image_replaces_the_copies_and_keeps_the_users_folders(tmp_path, image):
    home = tmp_path / "home"
    home.mkdir()
    sync(home, image)
    agents = home / ".agents"
    (agents / "skills" / "mine").mkdir()
    image_home, plugins = image
    (image_home / ".agents" / "skills" / "report-writing" / "SKILL.md").write_text("v2")
    (plugins / "audit" / ".claude-plugin" / "plugin.json").unlink()

    assert sync(home, image).returncode == 0
    assert (agents / "skills" / "report-writing" / "SKILL.md").read_text() == "v2"
    assert not (agents / "plugins" / "audit").exists()
    assert (agents / "skills" / "mine").is_dir()
    assert (agents / ".omicsbase-image").read_text().split() == ["skills/report-writing"]


def test_a_home_folder_with_the_name_of_an_image_folder_is_replaced(tmp_path, image):
    home = tmp_path / "home"
    (home / ".agents" / "skills" / "report-writing").mkdir(parents=True)
    (home / ".agents" / "skills" / "report-writing" / "SKILL.md").write_text("mine")
    (home / ".agents" / "skills" / "report-writing" / "extra.md").write_text("mine")
    result = sync(home, image)
    assert result.returncode == 0
    assert (home / ".agents" / "skills" / "report-writing" / "SKILL.md").read_text() == "v1"
    assert not (home / ".agents" / "skills" / "report-writing" / "extra.md").exists()
    assert "replaces skills/report-writing of the report home, which is kept as .agents/.replaced/skills/report-writing.replaced-" in result.stderr
    kept = list((home / ".agents" / ".replaced" / "skills").glob("report-writing.replaced-*"))
    assert len(kept) == 1 and (kept[0] / "extra.md").read_text() == "mine"
    assert (kept[0] / "SKILL.md").read_text() == "mine"
    assert (home / ".agents" / ".omicsbase-image").read_text().split() == ["skills/report-writing", "plugins/audit"]


def test_an_edited_copy_whose_list_line_was_removed_is_put_right_at_the_next_start(tmp_path, image):
    """The agent can write the home: it may change a copy and drop its line from the list."""
    skills, plugins = site_folders(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    sync_lists(home, image, skills, plugins)
    agents = home / ".agents"
    (agents / "skills" / "qc" / "SKILL.md").write_text("changed")
    (agents / "plugins" / "lab" / "hook.sh").write_text("changed")
    (agents / ".omicsbase-image").write_text("skills/report-writing\n")
    assert sync_lists(home, image, skills, plugins).returncode == 0
    assert (agents / "skills" / "qc" / "SKILL.md").read_text() == "qc"
    assert not (agents / "plugins" / "lab" / "hook.sh").exists()
    assert [p.name.split(".replaced-")[0] for p in sorted((agents / ".replaced" / "skills").iterdir())] == ["qc"]
    assert (agents / ".omicsbase-image").read_text().split() == [
        "skills/report-writing", "skills/qc", "plugins/audit", "plugins/lab"]


def test_a_folder_that_is_or_holds_a_symbolic_link_is_left_out(tmp_path, image):
    skills, plugins = site_folders(tmp_path)
    secret = tmp_path / "secret"
    secret.mkdir()
    (skills / "linked").symlink_to(skills / "qc")
    (skills / "holder").mkdir()
    (skills / "holder" / "SKILL.md").write_text("holder")
    (skills / "holder" / "data").symlink_to(secret)
    home = tmp_path / "home"
    home.mkdir()
    result = sync_lists(home, image, skills, plugins)
    assert result.returncode == 0
    agents = home / ".agents"
    assert not (agents / "skills" / "linked").exists()
    assert not (agents / "skills" / "holder").exists()
    assert (agents / "skills" / "qc" / "SKILL.md").read_text() == "qc"
    assert f"{skills / 'linked'} is left out: it is or holds a symbolic link" in result.stderr
    assert f"{skills / 'holder'} is left out: it is or holds a symbolic link" in result.stderr


def test_addons_disabled_removes_the_copies_until_they_are_on_again(tmp_path, image):
    home = tmp_path / "home"
    home.mkdir()
    sync(home, image)
    agents = home / ".agents"
    (agents / "skills" / "mine").mkdir()

    assert sync(home, image, disabled=True).returncode == 0
    assert not (agents / "skills" / "report-writing").exists()
    assert not (agents / "plugins" / "audit").exists()
    assert not (agents / ".omicsbase-image").exists()
    assert (agents / "skills" / "mine").is_dir()

    assert sync(home, image).returncode == 0
    assert (agents / "skills" / "report-writing" / "SKILL.md").read_text() == "v1"
    assert (agents / "plugins" / "audit").is_dir()


def test_list_lines_outside_skills_and_plugins_are_ignored(tmp_path, image):
    home = tmp_path / "home"
    (home / ".agents").mkdir(parents=True)
    (home / ".openhands").mkdir()
    outside = tmp_path / "other-report"
    outside.mkdir()
    (home / ".agents" / ".omicsbase-image").write_text(
        "../.openhands\nskills/../../.openhands\n../../other-report\nskills/..\nplugins/.\n/tmp\n")
    assert sync(home, image).returncode == 0
    assert (home / ".openhands").is_dir()
    assert outside.is_dir()
    assert (home / ".agents" / ".omicsbase-image").read_text().split() == ["skills/report-writing", "plugins/audit"]


def test_a_listed_symbolic_link_is_removed_without_its_target(tmp_path, image):
    home = tmp_path / "home"
    (home / ".agents" / "skills").mkdir(parents=True)
    outside = tmp_path / "other-report"
    (outside / "data").mkdir(parents=True)
    (home / ".agents" / "skills" / "x").symlink_to(outside)
    (home / ".agents" / ".omicsbase-image").write_text("skills/x\n")
    assert sync(home, image).returncode == 0
    assert not (home / ".agents" / "skills" / "x").is_symlink()
    assert (outside / "data").is_dir()


@pytest.mark.parametrize("link", [".agents", ".agents/skills", ".agents/plugins"])
def test_a_symbolic_link_for_an_agents_folder_stops_the_step(tmp_path, image, link):
    outside = tmp_path / "other-report"
    for folder in ("projects", "skills/projects", "plugins/projects"):
        (outside / folder).mkdir(parents=True)
    (outside / ".omicsbase-image").write_text("skills/projects\nplugins/projects\n")
    home = tmp_path / "home"
    (home / ".agents").mkdir(parents=True)
    (home / ".agents" / ".omicsbase-image").write_text("skills/projects\nplugins/projects\n")
    if link == ".agents":
        shutil.rmtree(home / ".agents")
    (home / link).symlink_to(outside)

    result = sync(home, image)
    assert result.returncode == 1
    assert "symbolic link" in result.stderr
    for folder in ("projects", "skills/projects", "plugins/projects"):
        assert (outside / folder).is_dir()
    assert not (outside / "report-writing").exists()
    assert not (outside / "skills" / "report-writing").exists()


def test_a_symbolic_link_in_place_of_the_list_is_never_written_through(tmp_path, image):
    home = tmp_path / "home"
    (home / ".agents").mkdir(parents=True)
    target = tmp_path / "elsewhere.txt"
    (home / ".agents" / ".omicsbase-image").symlink_to(target)
    assert sync(home, image).returncode == 0
    assert not target.exists()
    assert not (home / ".agents" / ".omicsbase-image").is_symlink()


def test_the_image_home_itself_gets_the_plugins_and_keeps_its_skills(tmp_path, image):
    """The local install runs the step for the gateway user's home, which is the image home."""
    image_home, plugins = image
    agents = image_home / ".agents"
    assert sync(image_home, (image_home, plugins)).returncode == 0
    assert (agents / "plugins" / "audit" / ".claude-plugin" / "plugin.json").is_file()
    assert (agents / ".omicsbase-image").read_text().split() == ["plugins/audit"]

    assert sync(image_home, (image_home, plugins), disabled=True).returncode == 0
    assert not (agents / "plugins" / "audit").exists()
    assert not (agents / ".omicsbase-image").exists()
    assert (agents / "skills" / "report-writing" / "SKILL.md").read_text() == "v1"


def site_folders(tmp_path):
    """A second plugins folder and a skills folder, as an install adds them."""
    skills = tmp_path / "site-skills"
    (skills / "qc").mkdir(parents=True)
    (skills / "qc" / "SKILL.md").write_text("qc")
    (skills / "report-writing").mkdir()
    (skills / "report-writing" / "SKILL.md").write_text("site")
    (skills / "no-skill-md").mkdir()
    (skills / "bad name").mkdir()
    (skills / "bad name" / "SKILL.md").write_text("x")
    plugins = tmp_path / "site-plugins"
    plugin(plugins / "lab")
    plugin(plugins / "audit")
    return skills, plugins


def sync_lists(home, image, skills, plugins):
    image_home, image_plugins = image
    env = {**os.environ, "OMICSBASE_PLUGINS_DIR": f"{image_plugins}:{plugins}",
           "OMICSBASE_SKILLS_DIR": f"{skills}:{skills.parent / 'missing'}"}
    env.pop("OMICSBASE_ADDONS_DISABLED", None)
    return subprocess.run(["sh", str(SCRIPT), str(home), str(image_home)], env=env,
                          capture_output=True, text=True)


def test_folder_lists_add_skills_and_plugins_after_the_images(tmp_path, image):
    skills, plugins = site_folders(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    result = sync_lists(home, image, skills, plugins)
    assert result.returncode == 0
    agents = home / ".agents"
    assert (agents / "skills" / "qc" / "SKILL.md").read_text() == "qc"
    assert (agents / "plugins" / "lab" / ".claude-plugin" / "plugin.json").is_file()
    assert not (agents / "skills" / "no-skill-md").exists()
    assert not (agents / "skills" / "bad name").exists()
    assert (agents / ".omicsbase-image").read_text().split() == [
        "skills/report-writing", "skills/qc", "plugins/audit", "plugins/lab"]


def test_a_later_folder_never_replaces_an_earlier_one_of_the_same_name(tmp_path, image):
    skills, plugins = site_folders(tmp_path)
    (plugins / "audit" / "marker").write_text("site")
    home = tmp_path / "home"
    home.mkdir()
    result = sync_lists(home, image, skills, plugins)
    agents = home / ".agents"
    assert (agents / "skills" / "report-writing" / "SKILL.md").read_text() == "v1"
    assert not (agents / "plugins" / "audit" / "marker").exists()
    assert f"{skills / 'report-writing'} is left out: an earlier folder gave skills/report-writing" in result.stderr
    assert f"{plugins / 'audit'} is left out: an earlier folder gave plugins/audit" in result.stderr
    assert "bad name is left out: its name" in result.stderr


def test_a_removed_or_renamed_folder_leaves_the_report_home_at_the_next_start(tmp_path, image):
    skills, plugins = site_folders(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    sync_lists(home, image, skills, plugins)
    (skills / "qc").rename(skills / "qc2")
    shutil.rmtree(plugins / "lab")
    assert sync_lists(home, image, skills, plugins).returncode == 0
    agents = home / ".agents"
    assert not (agents / "skills" / "qc").exists()
    assert (agents / "skills" / "qc2" / "SKILL.md").read_text() == "qc"
    assert not (agents / "plugins" / "lab").exists()


def test_the_image_home_gets_the_listed_folders_and_its_own_skills_win(tmp_path, image):
    """The local install: the report home is the image home, whose skills are already in place."""
    skills, plugins = site_folders(tmp_path)
    image_home, image_plugins = image
    agents = image_home / ".agents"
    result = sync_lists(image_home, (image_home, image_plugins), skills, plugins)
    assert result.returncode == 0
    assert (agents / "skills" / "report-writing" / "SKILL.md").read_text() == "v1"
    assert (agents / "skills" / "qc" / "SKILL.md").read_text() == "qc"
    assert (agents / ".omicsbase-image").read_text().split() == ["skills/qc", "plugins/audit", "plugins/lab"]
    assert "an earlier folder gave skills/report-writing" in result.stderr
    assert str(image_home / ".agents" / "skills" / "report-writing") + " is left out" not in result.stderr
