---
paths:
  - "pyproject.toml"
  - "uv.lock"
  - "scripts/frontend/package*.json"
  - "scripts/check_licenses.py"
  - "LICENSE"
---

# Dependency licenses

## Dependency licenses - permissive, or weak copyleft under conditions

The project ships under the Business Source License 1.1 and converts to MIT on the change date (`LICENSE`). A GPL or AGPL dependency fits neither: the GPL forbids the use restrictions of the Additional Use Grant, and nothing relicenses it to MIT in 2029. Check the licence of every runtime dependency (Python, npm, vendored asset, native library inside a wheel, model weights) **before adding it** and when a bump crosses a major version.

| Licence | Verdict |
|---|---|
| MIT, BSD-2/3-Clause, Apache-2.0, ISC, PSF, ZPL-2.1, Zlib, 0BSD, HPND, CC0, Unlicense | Allowed |
| LGPL, MPL-2.0 | Allowed on conditions: installed unmodified from the package index, never vendored, patched or copied into the tree, and replaceable. A browser build under LGPL (`heic-to`) stays a file of its own, never merged into a bundle. MPL copyleft is per file |
| GPL, AGPL, SSPL, non-commercial, no licence, unknown | Forbidden |
| Dual or multi licence | Allowed if one option is allowed (`MIT OR GPL-2.0`); `AND` needs every part allowed |

- **Read the licence of what ships, not of the package.** A BSD wheel can bundle GPL libraries: `pillow-heif`'s wheels carry `libx265` (GPL-2.0), which is why the application depends on `pi-heif-decoder`, the decode-only twin without it (module `pi_heif`). Read what a wheel bundles for its security too, not only its license: the system's updates never patch a library inside a wheel, and vulnerability scanners do not see it. `pi-heif`, dropped upstream, kept shipping a libheif from before its memory-safety fixes. For anything shipping native code read `<package>.libs/`, `*.dist-info/licenses/` and `LICENSES_bundled.txt`. The `License` metadata field is often empty, `UNKNOWN` or a free-text blob (`myl-discovery` declared "GNU GENERAL PUBLIC LICENSE"): open the licence file.
- **Dev dependencies are exempt, application code is not.** The image installs with `--no-dev`, so nothing in `[dependency-groups] dev` is distributed and a GPL test tool is tolerated there. It is never imported by application code, and the `pyproject.toml` comment says why it is there (`pillow-heif` encodes the HEIC test fixtures).
- **Model weights and datasets carry their own licence.** A non-commercial one stays opt-in and documented (`docs/photos/README.md`, *Weights licence*).
- **A GPL-only candidate is a stop-and-ask**, not a reason to hand-write a replacement (see `backend/file-formats.md`). Look for a permissive alternative first, and check its release history: one release years ago is not maintained.
- **A subprocess or a service is not a dependency.** ffmpeg, the ClamAV daemon or Cairo reached through a socket, a pipe or a command line are separate programs, outside this policy.

`scripts/check_licenses.py` applies this table to the runtime Python packages of `uv.lock` and the bundled npm packages of the frontend lockfile, and flags a wheel whose bundled-libraries notice names a GPL library. The `License policy` job of `.github/workflows/audit.yml` runs it on every change to the manifests, and `core.tests.test_license_policy` runs its npm half in the suite. A package whose metadata says nothing usable goes in the script's `REVIEWED` table with the reason it is fine - a new entry is a decision, never a way to get green.

```bash
uv sync --frozen --no-dev && uv run --no-sync python scripts/check_licenses.py   # then `uv sync --frozen` to get the dev group back
```

The Docker image label `org.opencontainers.image.licenses` carries the SPDX identifier of the project's own licence (`BUSL-1.1`).
