#!/usr/bin/env python3
"""Build and index documentation and vignettes from installed R packages into knowledge.db.

Extracts documentation statically using R's built-in tools; never executes user code.
"""

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.knowledge.indexer import index_package_docs

DEFAULT_PACKAGES = [
    # Containers
    "SummarizedExperiment",
    "TreeSummarizedExperiment",
    "SingleCellExperiment",
    "SpatialExperiment",
    "MultiAssayExperiment",
    # Microbiome (miaverse and OMA)
    "mia",
    "miaViz",
    "miaTime",
    "LimROTS",
    "microbiome",
    "phyloseq",
    "biomformat",
    "ggtree",
    "vegan",
    "ANCOMBC",
    "ALDEx2",
    "maaslin3",
    "MMUPHin",
    "SIAMCAT",
    "SpiecEasi",
    "DirichletMultinomial",
    "dada2",
    # Microbiome data access
    "curatedMetagenomicData",
    "microbiomeDataSets",
    "HMP16SData",
    "MicrobiomeBenchmarkData",
    "MGnifyR",
    "HoloFoodR",
    # Single-cell (OSCA, Scrapbook)
    "scrapper",
    "scuttle",
    "scran",
    "scater",
    "bluster",
    "batchelor",
    "SingleR",
    "celldex",
    "scDblFinder",
    "TSCAN",
    "slingshot",
    "TrajectoryUtils",
    "tidySingleCellExperiment",
    "scRNAseq",
    # Spatial (OSTA)
    "STexampleData",
    "ggspavis",
    "SpotSweeper",
    "nnSVG",
    "BayesSpace",
    "Banksy",
    "SpatialFeatureExperiment",
    "Voyager",
    "SFEData",
    "hoodscanR",
    "spicyR",
    "imcRtools",
    "cytomapper",
    "imcdatasets",
    "tidySpatialExperiment",
    # Multi-omics
    "MOFA2",
    "MOFAdata",
    # Bulk RNA-seq (rnaseqGene)
    "DESeq2",
    "edgeR",
    "limma",
    "apeglm",
    "IHW",
    "sva",
    "tximeta",
    "airway",
    "pasilla",
    # Mass spectrometry, metabolomics, proteomics
    "xcms",
    "MsExperiment",
    "Spectra",
    "MsCoreUtils",
    "MetaboCoreUtils",
    "MetaboAnnotation",
    "CompoundDb",
    "MsDataHub",
    "faahKO",
    "QFeatures",
    "PSMatch",
    "MSnbase",
    # Genomic variants, DNA methylation, ChIP-seq peaks, GEO and NCBI downloads, ODE models
    "VariantAnnotation",
    "minfi",
    "ChIPseeker",
    "DiffBind",
    "GEOquery",
    "rentrez",
    "deSolve",
    # Bisulfite methylation, cancer genomics, population genetics, cytometry, single-cell
    # chromatin and regulatory activity, immune repertoires, survival plots
    "bsseq",
    "DSS",
    "DMRcate",
    "methylKit",
    "maftools",
    "DNAcopy",
    "SNPRelate",
    "adegenet",
    "pcadapt",
    "flowCore",
    "CATALYST",
    "Signac",
    "chromVAR",
    "decoupleR",
    "immunarch",
    "survminer",
]


def extract_packages(packages: list[str], output_json: Path, exports_json: Path | None = None,
                     exports_only: bool = False) -> Path:
    """Run extract_package_docs.R to extract Rd topics and vignettes, and the names every
    installed package exports (used by the book index for its function map)."""
    extractor_script = ROOT / "engine" / "knowledge" / "extract_package_docs.R"
    if not extractor_script.exists():
        raise FileNotFoundError(f"Extractor script not found: {extractor_script}")

    cmd = ["Rscript", str(extractor_script), "--output", str(output_json)]
    if exports_json is not None:
        cmd += ["--exports-output", str(exports_json)]
    cmd += ["--exports-only"] if exports_only else packages
    print(f"Running R extraction for {len(packages)} packages...")
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        print(f"Extraction failed with code {res.returncode}:\n{res.stderr}")
        raise RuntimeError(f"R extraction script failed: {res.stderr}")
    print(res.stdout.strip())
    return output_json


def main():
    parser = argparse.ArgumentParser(description="Extract and index R package documentation.")
    parser.add_argument(
        "--db",
        type=Path,
        default=ROOT / "engine" / "knowledge" / "knowledge.db",
        help="Path to SQLite knowledge database",
    )
    parser.add_argument(
        "--output-json",
        type=Path,
        default=ROOT / "engine" / "knowledge" / "package_docs.json",
        help="Path to extracted JSON intermediary",
    )
    parser.add_argument(
        "--exports-json",
        type=Path,
        default=ROOT / "engine" / "knowledge" / "package_exports.json",
        help="Path for the exported names of all installed packages (read by scripts/setup_knowledge.py)",
    )
    parser.add_argument(
        "--exports-only",
        action="store_true",
        help="Only write --exports-json and stop; run this before scripts/setup_knowledge.py",
    )
    parser.add_argument(
        "--skip-extract",
        action="store_true",
        help="Skip R extraction step and re-index existing JSON",
    )
    parser.add_argument(
        "packages",
        nargs="*",
        default=DEFAULT_PACKAGES,
        help="Optional package names to extract (defaults to the analysis packages used by the examples)",
    )

    args = parser.parse_args()

    if args.exports_only:
        extract_packages([], args.output_json, args.exports_json, exports_only=True)
        return

    if not args.skip_extract or not args.output_json.exists():
        extract_packages(args.packages, args.output_json, args.exports_json)

    print(f"Indexing documentation into {args.db}...")
    stats = index_package_docs(args.output_json, args.db)
    print("\nSummary of indexed packages:")
    for pkg, count in stats.items():
        print(f"  {pkg:<28}: {count:>4} chunks")
    print("\nDone.")


if __name__ == "__main__":
    main()
