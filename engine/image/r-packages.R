# Install one stage of one image layer's R packages, as listed in r-package-list.R next to
# this file:
#
#   Rscript r-packages.R <base|life|academic> <cran|bioc|github>
#
# Packages come as binaries for this Ubuntu from Posit Package Manager, for CRAN and its
# Bioconductor mirror; Bioconductor's own container binaries are not published for 3.24.
options(
  Ncpus = min(4L, max(1L, parallel::detectCores(logical = TRUE) - 1L)),
  BIOCONDUCTOR_USE_CONTAINER_REPOSITORY = FALSE,
  BioC_mirror = "https://packagemanager.posit.co/bioconductor/__linux__/resolute/latest",
  repos = c(CRAN = "https://packagemanager.posit.co/cran/__linux__/resolute/latest")
)

script_args <- commandArgs(trailingOnly = FALSE)
script_file_arg <- grep("^--file=", script_args, value = TRUE)
script_dir <- if (length(script_file_arg) > 0) {
  dirname(normalizePath(sub("^--file=", "", script_file_arg[[1]])))
} else {
  getwd()
}

source(file.path(script_dir, "r-package-list.R"), local = TRUE)

args <- commandArgs(trailingOnly = TRUE)
if (length(args) != 2L) {
  stop("Usage: Rscript r-packages.R <", paste(names(r_packages), collapse = "|"), "> <cran|bioc|github>")
}
layer <- args[[1]]
install_stage <- args[[2]]
if (!layer %in% names(r_packages)) {
  stop("Unknown layer: ", layer, ". Layers: ", paste(names(r_packages), collapse = ", "))
}
if (!install_stage %in% names(r_packages[[layer]])) {
  stop("Layer ", layer, " has no ", install_stage, " stage. Its stages: ",
       paste(names(r_packages[[layer]]), collapse = ", "))
}
stage_packages <- r_packages[[layer]][[install_stage]]

package_present <- function(pkg) {
  isTRUE(requireNamespace(pkg, quietly = TRUE))
}

runtime_dependencies <- NA
cran_repo <- "https://packagemanager.posit.co/cran/__linux__/resolute/latest"

# CRAN packages held at an earlier snapshot of the same repository. BH 1.93.0-1 (15 Dec 2026)
# breaks the source builds of BiocParallel and cytolib; drop the hold once both build with it.
held_cran <- c(BH = "https://packagemanager.posit.co/cran/__linux__/resolute/2026-12-14")

# Installed before any stage, so that no later install pulls in the newer version as a
# dependency (install.packages only adds missing dependencies).
install_held_packages <- function() {
  for (pkg in names(held_cran)) {
    if (!package_present(pkg)) {
      cat("Installing held CRAN package:", pkg, "from", held_cran[[pkg]], "\n")
      install.packages(pkg, repos = held_cran[[pkg]], dependencies = runtime_dependencies)
    }
  }
}

missing_packages <- function(packages) {
  packages[!vapply(packages, package_present, logical(1))]
}

install_cran_package <- function(pkg) {
  if (package_present(pkg)) {
    cat("CRAN already installed:", pkg, "\n")
    return(TRUE)
  }

  cat("Installing CRAN package:", pkg, "\n")
  status <- tryCatch(
    {
      install.packages(
        pkg,
        repos = cran_repo,
        dependencies = runtime_dependencies,
        Ncpus = 2L
      )
      package_present(pkg)
    },
    error = function(error) {
      cat("CRAN install error for", pkg, ":", conditionMessage(error), "\n")
      FALSE
    }
  )

  if (!status) {
    cat("CRAN install failed for:", pkg, "\n")
  }
  status
}

install_cran_packages <- function(packages) {
  packages <- missing_packages(packages)
  if (length(packages) == 0) {
    cat("CRAN stage already satisfied.\n")
    return(invisible(TRUE))
  }

  cat("Installing CRAN package set:", paste(packages, collapse = ", "), "\n")
  tryCatch(
    install.packages(
      packages,
      repos = cran_repo,
      dependencies = runtime_dependencies,
      Ncpus = getOption("Ncpus", 1L)
    ),
    error = function(error) {
      cat("CRAN batch install error:", conditionMessage(error), "\n")
    }
  )

  # Fall back to one package at a time if the batch missed anything.
  still_missing <- missing_packages(packages)
  if (length(still_missing) > 0) {
    cat("Retrying missing CRAN packages individually:", paste(still_missing, collapse = ", "), "\n")
    for (pkg in still_missing) {
      install_cran_package(pkg)
    }
  }
}

install_bioc_packages <- function(packages) {
  packages <- missing_packages(packages)
  if (length(packages) == 0) {
    cat("Bioconductor stage already satisfied.\n")
    return(invisible(TRUE))
  }

  cat("Installing Bioconductor package set:", paste(packages, collapse = ", "), "\n")
  tryCatch(
    BiocManager::install(
      packages,
      ask = FALSE,
      update = FALSE,
      dependencies = runtime_dependencies,
      Ncpus = 1L,
      build_vignettes = FALSE
    ),
    error = function(error) {
      cat("Bioconductor batch install error:", conditionMessage(error), "\n")
    }
  )
}

install_github_package <- function(repo) {
  pkg <- basename(repo)
  if (package_present(pkg)) {
    cat("GitHub package already installed:", pkg, "\n")
    return(TRUE)
  }

  if (!package_present("remotes")) {
    install_cran_package("remotes")
  }

  cat("Installing GitHub package:", repo, "\n")
  status <- tryCatch(
    {
      remotes::install_github(
        repo,
        upgrade = "never",
        dependencies = runtime_dependencies,
        quiet = FALSE,
        force = FALSE,
        build_vignettes = FALSE
      )
      package_present(pkg)
    },
    error = function(error) {
      cat("GitHub install error for", repo, ":", conditionMessage(error), "\n")
      FALSE
    }
  )

  if (!status) {
    cat("GitHub install failed for:", repo, "\n")
  }
  status
}

# Bioconductor and GitHub packages resolve their dependencies from the Bioconductor
# repositories too; the CRAN stage reads CRAN only.
if (install_stage %in% c("bioc", "github")) {
  if (!package_present("BiocManager")) {
    install.packages("BiocManager", repos = "https://cloud.r-project.org")
  }
  options(repos = BiocManager::repositories(type = "both"))
  cat("Bioconductor version:", as.character(BiocManager::version()), "\n")
}

install_held_packages()

switch(
  install_stage,
  cran = install_cran_packages(stage_packages),
  bioc = install_bioc_packages(stage_packages),
  github = for (repo in stage_packages) install_github_package(repo)
)

missing_final <- missing_packages(if (install_stage == "github") basename(stage_packages) else stage_packages)
if (length(missing_final) > 0) {
  stop("R package install incomplete for ", layer, " ", install_stage, ". Missing: ",
       paste(missing_final, collapse = ", "))
}

cat("R package stage complete:", layer, install_stage, "\n")
