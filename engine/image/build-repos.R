# CRAN for every R step of the engine image build (r-packages.R and install_bioc_sysdeps.sh):
# Posit's binaries for this Ubuntu from its 2026-12-14 snapshot, which release 2026.12.14 built
# with. BH 1.93.0-1 (15 Dec 2026) breaks the source builds of BiocParallel and cytolib; return
# to .../resolute/latest once both build with BH >= 1.93. Bioconductor stays on its release.
# The images' own CRAN setting at run time is unchanged.
options(repos = c(CRAN = "https://packagemanager.posit.co/cran/__linux__/resolute/2026-12-14"))
