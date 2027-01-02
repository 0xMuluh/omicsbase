# Third-party notices

- LibreChat: https://github.com/danny-avila/LibreChat, fork tracked as submodule in `librechat/` via `.gitmodules`. The original MIT license is retained as `licenses/LIBRECHAT-LICENSE`.
- OpenHands: https://github.com/all-hands-ai/OpenHands, fork tracked as submodule in `openhands/` via `.gitmodules`. Notices are retained in `licenses/OPENHANDS-LICENSE`.
- Prism: https://github.com/PrismJS/prism. A vendored minified bundle appears in `patches/omicsbase_shared/prism.min.js` and inline in `report.html` within the LibreChat additions snapshot. The upstream license is retained as `licenses/PRISM-LICENSE`; the exact bundled Prism version has not yet been established.
- Monaco Editor: https://github.com/microsoft/monaco-editor, MIT license. Both forks put its `min/vs` folder unchanged into their build, in the version their `package.json` names, with the package's `LICENSE` and `ThirdPartyNotices.txt` beside it: at `assets/monaco/<version>/` in the app and at `monaco/` in Reports.
- Bioconductor Docker: https://github.com/Bioconductor/bioconductor_docker. `engine/image/install_bioc_sysdeps.sh` is a verbatim copy of `bioc_scripts/install_bioc_sysdeps.sh` at commit 5f0f328 (branch RELEASE_3_24). Its Artistic License 2.0 is retained as `licenses/BIOCONDUCTOR-DOCKER-LICENSE`.
- Bioconductor ai-agent-skills: https://github.com/Bioconductor/ai-agent-skills. The LibreChat image contains its skill `bioc-pkg-finder`, at the commit in `scripts/shared_skills.json`. The skill's folder keeps the MIT license.

These notices do not replace dependency licenses installed or shipped with upstream applications. This checkpoint does not claim a complete distribution-level license inventory.

The curated knowledge installer downloads separately licensed book sources. Exact revisions and original license statements are documented in [knowledge/ATTRIBUTION.md](knowledge/ATTRIBUTION.md); downloaded books and their generated index are not relicensed under MIT.
