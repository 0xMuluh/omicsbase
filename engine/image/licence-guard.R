# OmicsBase licence guard (engine/image/licence-guard.R), added by life.Dockerfile to R's
# system profile, which every R process runs, with --vanilla too. The packages named in
# omicsbase-restricted-packages, in R's etc folder, have a licence, or use a service, that
# does not allow commercial use. R refuses to install them with install.packages, which
# BiocManager::install and remotes also use, leaves them out of what repositories offer,
# so no install fetches one as a dependency, and refuses to load them, however they were
# installed. The academic image deletes that list, which turns the guard off.
local(envir = new.env(parent = baseenv()), {
  restricted_file <- file.path(R.home("etc"), "omicsbase-restricted-packages")
  restricted <- if (file.exists(restricted_file)) readLines(restricted_file) else character()

  refuse <- function(packages) {
    stop(paste(packages, collapse = ", "), ": this image leaves out packages whose licence, ",
         "or the service they use, does not allow commercial use.", call. = FALSE)
  }

  # A package name, a source folder or a package file such as Banksy_1.10.0.tar.gz.
  package_name <- function(pkg) {
    description <- file.path(pkg, "DESCRIPTION")
    if (file.exists(description)) {
      return(unname(read.dcf(description, fields = "Package")[1L, 1L]))
    }
    sub("_.*$", "", basename(pkg))
  }

  if (length(restricted)) {
    # available.packages() drops them from every repository, after its default filters.
    options(available_packages_filters = list(add = TRUE, function(db) {
      db[!db[, "Package"] %in% restricted, , drop = FALSE]
    }))

    load_namespace <- loadNamespace
    guarded_load <- function(package, ...) {
      if (as.character(package)[[1L]] %in% restricted) refuse(as.character(package)[[1L]])
      load_namespace(package, ...)
    }
    unlockBinding("loadNamespace", baseenv())
    assign("loadNamespace", guarded_load, envir = baseenv())
    lockBinding("loadNamespace", baseenv())

    guard_install <- function(...) {
      utils <- asNamespace("utils")
      install <- get("install.packages", envir = utils)
      guarded_install <- function(pkgs, ...) {
        if (!missing(pkgs)) {
          blocked <- intersect(vapply(as.character(pkgs), package_name, ""), restricted)
          if (length(blocked)) refuse(blocked)
        }
        install(pkgs, ...)
      }
      unlockBinding("install.packages", utils)
      assign("install.packages", guarded_install, envir = utils)
      lockBinding("install.packages", utils)
    }
    # The system profile runs before R loads its default packages, so utils is not loaded yet.
    if (isNamespaceLoaded("utils")) {
      guard_install()
    } else {
      setHook(packageEvent("utils", "onLoad"), guard_install)
    }
  }
})
