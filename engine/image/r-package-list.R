# The R packages of the engine images, one layer each (docs/develop/images.qmd). This file
# is the only list: r-packages.R installs from it and the image tests read it.
#
# base      general data tools for any field (omicsbase-base)
# life      life sciences, on top of base (omicsbase-life)
# academic  packages whose licence, or the service they use, does not allow commercial use,
#           on top of life; with the layers below it this is omicsbase-engine, the image
#           the UTU service runs

base_cran_packages <- c(
  "AER",
  "broom",
  "broom.mixed",
  "Cairo",
  "cardx",
  "caret",
  "circlize",
  "cluster",
  "cowplot",
  "data.table",
  "deSolve",
  "dplyr",
  "DT",
  "emmeans",
  "factoextra",
  "flextable",
  "forcats",
  "foreign",
  "fs",
  "ggplot2",
  "ggpubr",
  "ggrepel",
  "ggsignif",
  "ggtext",
  "ggVennDiagram",
  "glmmTMB",
  "glmnet",
  "glue",
  "gridExtra",
  "gt",
  "gtsummary",
  "haven",
  "htmltools",
  "janitor",
  "jsonlite",
  "kableExtra",
  "knitr",
  "lme4",
  "lmerTest",
  "logistf",
  "matrixStats",
  "metafor",
  "missForest",
  # caret no longer brings it (7.1.0 moved to yardstick); kept for notes that use it.
  "ModelMetrics",
  "NbClust",
  "nullabor",
  "officer",
  "openxlsx",
  "pals",
  "pander",
  "parameters",
  "patchwork",
  "permute",
  "pheatmap",
  "plotly",
  "pls",
  "purrr",
  "quarto",
  "RANN",
  "RColorBrewer",
  "readr",
  "readxl",
  "remotes",
  "reshape2",
  "Rfast",
  "rlang",
  "rmarkdown",
  "RSQLite",
  "scales",
  "shadowtext",
  "sjPlot",
  "stringdist",
  "stringr",
  "survminer",
  "tibble",
  "tidyr",
  "tidytext",
  "tidyverse",
  "TMB",
  "UpSetR",
  "vioplot",
  "yaml"
)

life_cran_packages <- c(
  "adegenet",
  "glmpca",
  "harmony",
  "immunarch",
  "ips",
  "MicrobiomeStat",
  "pcadapt",
  "phangorn",
  "rentrez",
  "Seurat",
  "SeuratObject",
  "sf",
  "spatstat",
  "spdep",
  "vegan"
)

life_bioc_packages <- c(
  # Core Containers & Utilities
  "Biostrings",
  "ComplexHeatmap",
  "MultiAssayExperiment",
  "multtest",
  "S4Vectors",
  "SummarizedExperiment",
  "TreeSummarizedExperiment",

  # Microbiome & Differential Abundance
  "ALDEx2",
  "ANCOMBC",
  "ape",
  "curatedMetagenomicData",
  "dada2",
  "DirichletMultinomial",
  "limma",
  "LimROTS",
  "Maaslin2",
  "maaslin3",
  "MMUPHin",
  "mia",
  "SIAMCAT",
  "miaTime",
  "miaViz",
  "microbiome",
  "microbiomeDataSets",
  "HMP16SData",
  "HoloFoodR",
  "MGnifyR",
  "MicrobiomeBenchmarkData",
  "phyloseq",

  # RNA-Seq & Transcriptomics
  "airway",
  "apeglm",
  "DESeq2",
  "edgeR",
  "IHW",
  "pasilla",
  "sva",
  "tximeta",
  "tximport",

  # Tidyomics
  "plyranges",
  "tidybulk",
  "tidySingleCellExperiment",
  "tidySpatialExperiment",
  "tidySummarizedExperiment",

  # Single-Cell Transcriptomics (OSCA & Scrapbook)
  "batchelor",
  "bluster",
  "celldex",
  "DropletUtils",
  "scater",
  "scDblFinder",
  "scran",
  "scrapper",
  "scRNAseq",
  "scuttle",
  "sechm",
  "SingleR",
  "slingshot",
  "TSCAN",

  # Spatial Transcriptomics (OSTA)
  "AUCell",
  "BayesSpace",
  "EBImage",
  "ggspavis",
  "hoodscanR",
  "imcdatasets",
  "nnSVG",
  "Voyager",
  "SFEData",
  "SpatialExperiment",
  "SpatialExperimentIO",
  "SpatialFeatureExperiment",
  "spatialLIBD",
  "spicyR",
  "SpotSweeper",
  "STexampleData",
  "VisiumIO",

  # Multi-Omics Factor Analysis
  "MOFA2",
  "MOFAdata",

  # Mass Spectrometry & Metabolomics (Metabonaut & RforMassSpectrometry)
  "CompoundDb",
  "faahKO",
  "MetaboAnnotation",
  "MetaboCoreUtils",
  "MsBackendMassbank",
  "MsBackendMetaboLights",
  "MsBackendMgf",
  "MsCoreUtils",
  "msdata",
  "MsDataHub",
  "MsExperiment",
  "QFeatures",
  "Spectra",
  "xcms",

  # Microbiome
  "lefser",
  # From CRAN, but it imports Bioconductor packages, so it installs in this stage.
  "mikropml",

  # Gene sets and enrichment
  "clusterProfiler",
  "fgsea",
  "msigdbr",

  # Gene annotation
  "org.Hs.eg.db",
  "org.Mm.eg.db",

  # Genomic variants, DNA methylation and ChIP-seq peaks, and GEO downloads
  "VariantAnnotation",
  "minfi",
  "IlluminaHumanMethylation450kanno.ilmn12.hg19",
  "ChIPseeker",
  "DiffBind",
  "GEOquery",

  # Bisulfite methylation sequencing
  "bsseq",
  "DSS",
  "DMRcate",
  "methylKit",

  # Cancer genomics: mutations and copy number
  "maftools",
  "DNAcopy",

  # Population genetics
  "SNPRelate",

  # Flow and mass cytometry
  "flowCore",
  "CATALYST",

  # Single-cell chromatin and regulatory activity
  # Signac is on CRAN but imports Bioconductor packages, so it installs in this stage.
  "Signac",
  "chromVAR",

  # Single-cell data and tools
  "TENxPBMCData",
  "muscData",
  "SingleCellMultiModal",
  "TabulaMurisSenisData",
  "HCAData",
  "DropletTestFiles",
  "zellkonverter",
  "velociraptor",

  # Spatial data and tools
  "TENxVisiumData",
  "MerfishData",
  "OSTA.data",
  "NanoStringNCTools",
  "SPOTlight",
  "spacexr",
  "osfr",

  # Bulk RNA-seq data
  "recount3",
  "tximportData",
  "macrophage",
  "fission",
  "tissueTreg",
  "GSE13015",
  "GSE62944",
  "bodymapRat",
  "ALL",
  "golubEsets",
  "breastCancerVDX",

  # Multi-omics and cancer data
  "curatedTCGAData",
  "RaggedExperiment",
  "TCGAutils",
  "depmap",
  "CRCL18",
  "mixOmics",

  # Proteomics data and tools
  "scpdata",
  "pRolocdata",
  "RforProteomics",
  "pRoloc",
  "scp",
  "msqrob2",
  "PSMatch",
  "MSnbase"
)

# Installed from GitHub after the CRAN and Bioconductor stages.
life_github_packages <- c(
  "stefpeschel/NetCoMi",
  "zdk123/SpiecEasi",
  "GraceYoon/SPRING",
  "RforMassSpectrometry/MsIO",
  "himelmallick/IntegratedLearner",
  # Not in the Bioconductor 3.24 repository: it installs there but fails R CMD check.
  "saezlab/decoupleR"
)

academic_bioc_packages <- c(
  # Academic use only ("file LICENSE" at Bioconductor 3.24).
  "Banksy",
  # GPL-3 itself, but it imports RTriangle (CC BY-NC-SA 4.0).
  "imcRtools"
)

academic_github_packages <- c(
  # Apache-2.0, but it drives SIRIUS, whose terms bar commercial use, through RSirius.
  "RforMassSpectrometry/RuSirius"
)

# The academic packages and the ones they bring in whose licence, or the service they use,
# does not allow commercial use (RTriangle: CC BY-NC-SA 4.0; RSirius drives SIRIUS). The
# life image refuses to install or load them (licence-guard.R), and its knowledge
# index leaves out their help pages. No package of the base or life lists may need one.
licence_restricted <- c("Banksy", "imcRtools", "RTriangle", "RuSirius", "RSirius")

r_packages <- list(
  base = list(cran = base_cran_packages),
  life = list(cran = life_cran_packages, bioc = life_bioc_packages, github = life_github_packages),
  academic = list(bioc = academic_bioc_packages, github = academic_github_packages)
)
