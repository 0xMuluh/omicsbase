"""The licence guard of the life-sciences image (engine/image/licence-guard.R): R refuses to
install or load the packages of licence_restricted, or fetch one as a dependency, and
installs and loads any other. Runs in omicsbase-life; the base and academic images have no
list, so it skips there. Every install here is from a local folder or repository into a
temporary library, so nothing is downloaded."""
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

REFUSED = "this image leaves out packages whose licence, or the service they use, does not allow commercial use"


def rscript(code, **env):
    result = subprocess.run(["Rscript", "-e", code], capture_output=True, text=True,
                            env=dict(os.environ, **env))
    return result.stdout + result.stderr


def fake_package(root, name, imports=None, code=True):
    """A source package folder with one function, hello(), or with no R code."""
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "DESCRIPTION").write_text(
        f"Package: {name}\nVersion: 0.0.1\nTitle: Guard Test\nDescription: Guard test.\n"
        "License: MIT\nAuthor: OmicsBase\nMaintainer: OmicsBase <noreply@example.org>\n"
        + (f"Imports: {imports}\n" if imports else ""))
    (folder / "NAMESPACE").write_text("export(hello)\n" if code else "")
    if code:
        (folder / "R").mkdir()
        (folder / "R" / "hello.R").write_text("hello <- function() 'hello from the package'\n")
    return folder


def local_repository(root, *folders):
    """A repository in root/repository that offers the source packages `folders`; its URL."""
    contrib = root / "repository" / "src" / "contrib"
    contrib.mkdir(parents=True)
    for folder in folders:
        with tarfile.open(contrib / f"{folder.name}_0.0.1.tar.gz", "w:gz") as archive:
            archive.add(folder, arcname=folder.name)
    subprocess.run(["Rscript", "-e", f'tools::write_PACKAGES("{contrib}", type = "source")'], check=True)
    return (root / "repository").as_uri()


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

    def test_restricted_dependency_is_not_fetched(self):
        # Binary installs, as from Posit Package Manager, load nothing while they install. With
        # --no-test-load, a source package without R code installs the same way, so without
        # the guard RTriangle would be fetched and unpacked as a dependency.
        repository = local_repository(
            self.root, fake_package(self.root, "RTriangle", code=False),
            fake_package(self.root, "omicsbaseGuardDependent", imports="RTriangle", code=False))
        out = rscript(f'install.packages("omicsbaseGuardDependent", lib = "{self.lib}", repos = "{repository}", '
                      'type = "source", INSTALL_opts = "--no-test-load")')
        self.assertRegex(out, r"dependency .RTriangle. is not available")
        self.assertNotIn("RTriangle", os.listdir(self.lib))

    def test_package_in_the_library_does_not_load(self):
        # An installed package named Banksy, as an installer the guard does not see would leave
        # it: the probe, renamed in its folder, its DESCRIPTION, its metadata and its code files.
        probe = fake_package(self.root, "omicsbaseGuardProbe")
        rscript(f'install.packages("{probe}", lib = "{self.lib}", repos = NULL, type = "source")')
        banksy = self.lib / "Banksy"
        (self.lib / "omicsbaseGuardProbe").rename(banksy)
        for code in (banksy / "R").glob("omicsbaseGuardProbe*"):
            code.rename(code.with_name(code.name.replace("omicsbaseGuardProbe", "Banksy")))
        rscript(f'd <- read.dcf("{banksy}/DESCRIPTION"); d[, "Package"] <- "Banksy"; '
                f'write.dcf(d, "{banksy}/DESCRIPTION"); '
                f'm <- readRDS("{banksy}/Meta/package.rds"); m$DESCRIPTION[["Package"]] <- "Banksy"; '
                f'saveRDS(m, "{banksy}/Meta/package.rds")')
        out = rscript(f'.libPaths(c("{self.lib}", .libPaths())); '
                      'cat("found", basename(find.package("Banksy")), "\\n"); '
                      + caught("library(Banksy)") + '; cat("\\n"); '
                      'cat("loaded", requireNamespace("Banksy", quietly = FALSE), "\\n"); '
                      + caught("Banksy::hello()"))
        self.assertIn("found Banksy", out)
        # library(), requireNamespace() and :: each print the refusal.
        self.assertEqual(out.count(f"Banksy: {REFUSED}"), 3, out)
        self.assertIn("loaded FALSE", out)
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
