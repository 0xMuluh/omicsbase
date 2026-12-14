"""The R package lists of the image layers (engine/image/r-package-list.R) and what the image
under test holds of them: omicsbase-base, omicsbase-life or omicsbase-engine. Runs in the
images, where R is installed."""
import json
import os
import re
import shutil
import sqlite3
import subprocess
import unittest
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1]
PACKAGE_LIST = ENGINE / "image" / "r-package-list.R"
LAYERS = ["base", "life", "academic"]


def rscript(code):
    return subprocess.run(["Rscript", "-e", code], capture_output=True, text=True, check=True).stdout


def names(stages):
    """Package names of one layer; GitHub entries are owner/name."""
    return [package.split("/")[-1] for packages in stages.values() for package in packages]


@unittest.skipUnless(shutil.which("Rscript"), "needs R")
class ImageLayerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        found = json.loads(rscript(
            f'source("{PACKAGE_LIST}"); cat(jsonlite::toJSON(list('
            'layers = r_packages, restricted = licence_restricted, etc = R.home("etc"), '
            'installed = rownames(installed.packages()))))'))
        cls.layers = {layer: names(stages) for layer, stages in found["layers"].items()}
        cls.restricted = set(found["restricted"])
        cls.installed = set(found["installed"])
        guarded = (Path(found["etc"][0]) / "omicsbase-restricted-packages").exists()
        cls.layer = "academic" if "Banksy" in cls.installed else "life" if guarded else "base"

    def test_layers_in_order(self):
        self.assertEqual(list(self.layers), LAYERS)

    def test_every_package_is_listed_once(self):
        listed = [name for layer in LAYERS for name in self.layers[layer]]
        self.assertEqual(sorted({n for n in listed if listed.count(n) > 1}), [])

    def test_restricted_packages_are_listed_in_the_academic_layer_only(self):
        self.assertEqual(self.restricted & set(self.layers["base"] + self.layers["life"]), set())
        self.assertLessEqual(set(self.layers["academic"]), self.restricted)

    def test_image_holds_its_layers_and_nothing_above(self):
        below = LAYERS[:LAYERS.index(self.layer) + 1]
        wanted = {name for layer in below for name in self.layers[layer]}
        self.assertEqual(sorted(wanted - self.installed), [], f"missing from the {self.layer} image")
        above = {name for layer in LAYERS[len(below):] for name in self.layers[layer]}
        self.assertEqual(sorted(above & self.installed), [], f"in the {self.layer} image")

    def test_restricted_packages_only_in_the_academic_image(self):
        if self.layer == "academic":
            self.assertEqual(sorted(self.restricted - self.installed), [])
            # The licence guard is off there: the restricted packages load.
            self.assertEqual(rscript('cat(requireNamespace("Banksy", quietly = TRUE))'), "TRUE")
        else:
            self.assertEqual(sorted(self.restricted & self.installed), [])

    def test_knowledge_folder_names_restricted_packages_only_in_the_academic_image(self):
        if os.path.ismount(ENGINE):
            self.skipTest("the engine folder is mounted from a checkout")
        knowledge = ENGINE / "knowledge"
        self.assertFalse((knowledge / "package_docs.json").exists())
        exports = knowledge / "package_exports.json"
        if self.layer == "base":
            self.assertFalse(exports.exists())
            return
        exported = set(json.loads(exports.read_text())["packages"])
        if self.layer == "academic":
            self.assertLessEqual(self.restricted, exported)
        else:
            self.assertEqual(sorted(self.restricted & exported), [])

    def test_life_knowledge_index_has_no_noncommercial_source(self):
        if self.layer != "life":
            self.skipTest("the life image's index only")
        if os.path.ismount(ENGINE):
            self.skipTest("the engine folder is mounted from a checkout")
        noncommercial = re.compile(r"\bNC\b|non-?commercial", re.I)
        with sqlite3.connect(ENGINE / "knowledge" / "knowledge.db") as conn:
            sources = conn.execute("SELECT book_slug, metadata_json FROM knowledge_sources").fetchall()
        self.assertTrue(sources)
        flagged = sorted((slug, item["statement"]) for slug, data in sources
                         for item in json.loads(data).get("license_statements", [])
                         if noncommercial.search(item["statement"]))
        self.assertEqual(flagged, [])

    def test_base_has_no_bioconductor(self):
        if self.layer != "base":
            self.skipTest("Bioconductor is in the life image")
        self.assertNotIn("BiocGenerics", self.installed)
        self.assertNotIn("BiocManager", self.installed)


if __name__ == "__main__":
    unittest.main()
