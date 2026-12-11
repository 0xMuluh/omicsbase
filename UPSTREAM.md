# Upstream forks

OmicsBase builds on two upstream projects through forks, kept as Git submodules. Our changes are ordinary commits on each fork's `omicsbase` branch, and this repository pins the exact fork commit it builds (`git submodule status` shows it).

| Submodule | Fork | Branch | Upstream | What we merge |
| --- | --- | --- | --- | --- |
| `librechat/` | [0xMuluh/LibreChat](https://github.com/0xMuluh/LibreChat) | `omicsbase` | [danny-avila/LibreChat](https://github.com/danny-avila/LibreChat) | its `main` branch |
| `openhands/` | [0xMuluh/OpenHands](https://github.com/0xMuluh/OpenHands) | `omicsbase` | [OpenHands/OpenHands](https://github.com/OpenHands/OpenHands) | its release tags |

The root tests check that each pinned commit is on its fork's `omicsbase` branch, so `git submodule update --remote` and a fresh checkout of that branch give what the images are built from.

- Changing code in a fork: [docs/develop/contributing.qmd](docs/develop/contributing.qmd)
- Merging upstream, testing and moving a pin: [docs/develop/upstream.qmd](docs/develop/upstream.qmd)
- Licences: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
