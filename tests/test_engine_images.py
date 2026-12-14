"""The engine image chain (engine/image/*.Dockerfile) and scripts/build_engine.py, read
without building anything."""
import re
import shlex
import unittest
from pathlib import Path

from scripts.build_engine import LAYERS, ROOT, build_commands

IMAGE = ROOT / "engine" / "image"
CONTEXT = ROOT / "engine"
RESTRICTED = re.compile(rb"banksy|imcrtools|rtriangle|rsirius|rusirius", re.I)


def dockerfile(layer):
    return (IMAGE / f"{layer}.Dockerfile").read_text()


def instructions(text):
    """Dockerfile instructions with continuation lines joined and comments dropped."""
    lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    return [line.strip() for line in re.sub(r"\\\n", " ", "\n".join(lines)).splitlines() if line.strip()]


class BuildCommandTests(unittest.TestCase):
    def test_each_layer_builds_on_the_one_before(self):
        commands = build_commands("default", "dev", "academic")
        self.assertEqual([image for _, image in commands],
                         ["omicsbase-base:dev", "omicsbase-life:dev", "omicsbase-engine:dev"])
        base, life, academic = (command for command, _ in commands)
        self.assertNotIn("--build-arg", base)
        self.assertIn("BASE_IMAGE=omicsbase-base:dev", life)
        self.assertIn("LIFE_IMAGE=omicsbase-life:dev", academic)
        for command, _ in commands:
            self.assertEqual(command[:3], ["docker", "--context", "default"])
            self.assertEqual(command[-1], str(CONTEXT))
            self.assertTrue(Path(command[command.index("-f") + 1]).is_file())

    def test_stops_after_the_last_layer_asked_for(self):
        self.assertEqual([image for _, image in build_commands("default", "1", "life")],
                         ["omicsbase-base:1", "omicsbase-life:1"])
        self.assertEqual(len(build_commands("default", "1", "base")), 1)

    def test_every_layer_gets_the_secrets(self):
        for command, _ in build_commands("default", "1", "academic", ["id=github_pat,env=GITHUB_PAT"]):
            self.assertEqual(command[command.index("--secret") + 1], "id=github_pat,env=GITHUB_PAT")
        self.assertNotIn("--secret", build_commands("default", "1", "base")[0][0])


class DockerfileTests(unittest.TestCase):
    def test_build_arguments_and_their_defaults_match_the_script(self):
        for (layer, _, arg), (_, below, _) in zip(LAYERS[1:], LAYERS):
            self.assertIn(f"ARG {arg}={below}:dev", dockerfile(layer), layer)

    def test_copied_files_exist_in_the_context(self):
        for layer, _, _ in LAYERS:
            for line in instructions(dockerfile(layer)):
                if not line.startswith("COPY "):
                    continue
                words = shlex.split(line)
                if any(w.startswith("--from") for w in words):
                    continue
                for source in [w for w in words[1:-1] if not w.startswith("--")]:
                    if source in (".", "knowledge/knowledge.db"):  # the index is built, not in git
                        continue
                    self.assertTrue((CONTEXT / source).exists(), f"{layer}: {source}")

    def test_base_and_life_layers_never_receive_the_full_index(self):
        base = instructions(dockerfile("base"))
        self.assertIn("COPY --exclude=knowledge/knowledge.db --exclude=knowledge/package_exports.json . /app/engine",
                      base)
        life = dockerfile("life")
        stages = re.split(r"^FROM ", life, flags=re.M)[1:]
        self.assertEqual(len(stages), 2)
        self.assertTrue(stages[0].startswith("${BASE_IMAGE} AS knowledge"))
        self.assertIn("remove_package_docs", stages[0])
        final = instructions(stages[1])
        self.assertIn("remove_package_exports", stages[0])
        self.assertIn("COPY --from=knowledge /tmp/knowledge.db /tmp/package_exports.json /app/engine/knowledge/",
                      final)
        self.assertFalse([line for line in final if line.startswith("COPY knowledge/")])

    def test_files_naming_restricted_packages_stay_out_of_the_base(self):
        ignored = {"knowledge/package_docs.json"}
        self.assertLessEqual(ignored, set((CONTEXT / ".dockerignore").read_text().splitlines()))
        copy = next(line for line in instructions(dockerfile("base")) if line.endswith(" . /app/engine"))
        excluded = {word.split("=", 1)[1] for word in shlex.split(copy) if word.startswith("--exclude=")}
        # Of the other files the base copies, only the lists of names may name them.
        naming = set()
        for path in CONTEXT.rglob("*"):
            relative = path.relative_to(CONTEXT).as_posix()
            if (not path.is_file() or relative in ignored | excluded
                    or {"tests", "__pycache__"} & set(path.relative_to(CONTEXT).parts)):
                continue
            if RESTRICTED.search(path.read_bytes()):
                naming.add(relative)
        self.assertEqual(naming, {"image/licence-guard.R", "image/r-package-list.R"})

    def test_life_installs_the_guard_before_its_packages(self):
        life = instructions(dockerfile("life"))
        # R's system profile: notes start R with --vanilla, which skips Rprofile.site.
        guard = next(i for i, line in enumerate(life)
                     if "licence-guard.R" in line and '"$(R RHOME)/library/base/R/Rprofile"' in line)
        installs = [i for i, line in enumerate(life) if "r-packages.R life" in line]
        self.assertEqual(len(installs), 3)
        self.assertLess(guard, min(installs))

    def test_academic_turns_the_guard_off_before_installing(self):
        academic = instructions(dockerfile("academic"))
        first = next(line for line in academic if "r-packages.R academic" in line)
        self.assertIn('rm "$(R RHOME)/etc/omicsbase-restricted-packages"', first)
        self.assertLess(first.index("rm "), first.index("r-packages.R academic"))

    def test_every_layer_and_stage_of_the_list_is_installed(self):
        text = re.sub(r"#.*", "", (IMAGE / "r-package-list.R").read_text())
        listed = re.search(r"r_packages <- list\((.*)\)\s*$", text, re.S).group(1)
        stages = {layer: re.findall(r"(\w+) = \w+_packages", body)
                  for layer, body in re.findall(r"(\w+) = list\(([^()]*)\)", listed)}
        self.assertEqual(stages, {"base": ["cran"], "life": ["cran", "bioc", "github"],
                                  "academic": ["bioc", "github"]})
        for layer, layer_stages in stages.items():
            text = " ".join(instructions(dockerfile(layer)))
            for stage in layer_stages:
                self.assertIn(f"r-packages.R {layer} {stage}", text)


# The home, note and cache folders the LUMI-K and Rahti deployments set.
FOLDERS = [("HOME", "/app/home"), ("PROJECTS_DIR", "/data/projects"),
           ("EXPERIMENT_HUB_CACHE", "/data/cache/ExperimentHub"),
           ("ANNOTATION_HUB_CACHE", "/data/cache/AnnotationHub"),
           ("R_USER_CACHE_DIR", "/data/cache/R"), ("XDG_CACHE_HOME", "/data/cache/xdg")]


class LumiKTests(unittest.TestCase):
    def test_push_script_copies_the_release_unchanged(self):
        script = (ROOT / "scripts" / "push_engine_lumik.sh").read_text()
        self.assertNotIn("docker build", script)
        self.assertIn('docker tag "$ENGINE" "$LUMIK"', script)

    def test_manifests_set_what_the_image_no_longer_does(self):
        for manifest in ("deployment/lumi-k/engine.yaml", "deployment/rahti/engine.yaml"):
            text = (ROOT / manifest).read_text()
            for name, value in FOLDERS:
                self.assertRegex(text, rf"- name: {name}\n\s+value: {re.escape(value)}\n", manifest)

    def test_rollout_gives_the_running_deployment_the_same_folders(self):
        docs = (ROOT / "docs" / "develop" / "production.qmd").read_text()
        command = re.search(r"oc set env deploy/omicsbase-engine -c engine (.*?)\n\s*```", docs, re.S).group(1)
        self.assertEqual(shlex.split(command.replace("\\\n", " ")), [f"{name}={value}" for name, value in FOLDERS])


if __name__ == "__main__":
    unittest.main()
