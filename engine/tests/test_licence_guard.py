"""The licence guard of the life-sciences image (engine/image/licence-guard.R): R refuses to
install or load the packages of licence_restricted, and installs and loads any other.
Runs in omicsbase-life; the base and academic images have no list, so it skips there.
Every install here is from a local folder into a temporary library, so nothing is
downloaded."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REFUSED = "this image leaves out packages whose licence, or the service they use, does not allow commercial use"


def rscript(code, **env):
    result = subprocess.run(["Rscript", "-e", code], capture_output=True, text=True,
                            env=dict(os.environ, **env))
    return result.stdout + result.stderr


def fake_package(root, name):
    """A source package folder with one function, hello()."""
    folder = root / name
    (folder / "R").mkdir(parents=True)
    (folder / "DESCRIPTION").write_text(
        f"Package: {name}\nVersion: 0.0.1\nTitle: Guard Test\nDescription: Guard test.\n"
        "License: MIT\nAuthor: OmicsBase\nMaintainer: OmicsBase <noreply@example.org>\n")
    (folder / "NAMESPACE").write_text("export(hello)\n")
    (folder / "R" / "hello.R").write_text("hello <- function() 'hello from the package'\n")
    return folder


def caught(expression):
    """R code that prints the error message of `expression`, or "no error"."""
    return f'cat(tryCatch({{{expression}; "no error"}}, error = function(e) conditionMessage(e)))'


@unittest.skipUnless(shutil.which("Rscript"), "needs R")
class LicenceGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        etc = subprocess.run(["Rscript", "-e", 'cat(R.home("etc"))'], capture_output=True, text=True,
                             check=True).stdout
        if not (Path(etc) / "omicsbase-restricted-packages").exists():
            raise unittest.SkipTest("this image has no licence guard")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ob-licence-guard-test-")
        self.root = Path(self.temp.name)
        self.lib = self.root / "library"
        self.lib.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def test_install_by_name_is_refused(self):
        out = rscript(caught(f'install.packages(c("ggplot2", "Banksy"), lib = "{self.lib}", repos = NULL)'))
        self.assertIn(f"Banksy: {REFUSED}", out)
        self.assertEqual(os.listdir(self.lib), [])

    def test_package_file_is_refused_by_its_name(self):
        out = rscript(caught(f'install.packages("/nowhere/RTriangle_1.6-0.15.tar.gz", lib = "{self.lib}", '
                             'repos = NULL, type = "source")'))
        self.assertIn(f"RTriangle: {REFUSED}", out)

    def test_source_folder_is_refused_by_its_description(self):
        folder = fake_package(self.root, "imcRtools")
        renamed = folder.rename(self.root / "downloaded")
        out = rscript(caught(f'install.packages("{renamed}", lib = "{self.lib}", repos = NULL, type = "source")'))
        self.assertIn(f"imcRtools: {REFUSED}", out)
        self.assertEqual(os.listdir(self.lib), [])

    def test_remotes_install_is_refused(self):
        folder = fake_package(self.root, "RuSirius")
        out = rscript(caught(f'remotes::install_local("{folder}", lib = "{self.lib}", build = FALSE, '
                             'dependencies = FALSE, upgrade = "never", quiet = TRUE)'))
        self.assertIn(f"RuSirius: {REFUSED}", out)
        self.assertEqual(os.listdir(self.lib), [])

    def test_package_in_the_library_does_not_load(self):
        # A package folder named Banksy, as any installer the guard does not see would leave it.
        probe = fake_package(self.root, "omicsbaseGuardProbe")
        rscript(f'install.packages("{probe}", lib = "{self.lib}", repos = NULL, type = "source")')
        shutil.copytree(self.lib / "omicsbaseGuardProbe", self.lib / "Banksy")
        out = rscript(f'.libPaths(c("{self.lib}", .libPaths())); '
                      + caught("library(Banksy)") + '; cat("", requireNamespace("Banksy", quietly = TRUE), "")'
                      + '; cat(tryCatch(Banksy::hello(), error = function(e) "refused"))')
        self.assertIn(f"Banksy: {REFUSED}", out)
        self.assertIn(" FALSE ", out)
        self.assertIn("refused", out)
        self.assertNotIn("hello from the package", out)

    def test_guard_holds_with_vanilla(self):
        # Notes start R with --vanilla, which skips the site profile.
        code = caught(f'install.packages("Banksy", lib = "{self.lib}", repos = NULL)')
        out = subprocess.run(["Rscript", "--vanilla", "-e", code], capture_output=True, text=True)
        self.assertIn(f"Banksy: {REFUSED}", out.stdout + out.stderr)

    def test_other_packages_install_and_load(self):
        folder = fake_package(self.root, "omicsbaseGuardProbe")
        out = rscript(f'install.packages("{folder}", lib = "{self.lib}", repos = NULL, type = "source"); '
                      f'library(omicsbaseGuardProbe, lib.loc = "{self.lib}"); cat(hello())')
        self.assertIn("hello from the package", out)


if __name__ == "__main__":
    unittest.main()
