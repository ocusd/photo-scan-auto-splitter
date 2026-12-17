# Build, dependency, and release controls

## Supported targets

- Runtime/test matrix: CPython **3.12 and 3.14**, Windows x64 and Linux x86_64 (glibc 2.28+).
- Windows executable: CPython **3.12 x64**, `PhotoSplit.spec`, PyInstaller **6.22.3**.
- NumPy **2.5.3** and Pillow **12.3.0** are deliberately retained, not silently upgraded. Both versions, Python constraints, non-yanked wheels, and SHA256 values were verified against official PyPI JSON on 2026-12-17. These pins do not mean the latest available versions.
- Other Python versions, macOS, ARM, free-threaded Python, and musl are not covered by these locks. Tkinter comes from the Python/OS installation, not PyPI.

## Local runtime/test installation

Use an isolated virtual environment; do not install these dependencies globally.

```text
python -m venv .venv
# Windows: .venv\Scripts\python.exe
# Linux:   .venv/bin/python
<venv-python> -m pip --isolated install --require-hashes --only-binary=:all: -r requirements.txt
<venv-python> -m pip check
<venv-python> -m unittest discover -s tests -v
```

The requirement file itself enables hash enforcement and wheels-only installation. Its eight approved hashes cover exactly four wheels per runtime package: CPython 3.12/3.14, Windows x64/Linux x86_64. Source distributions and unlisted wheel variants fail closed. `--isolated` ignores user pip configuration and environment overrides. These controls verify downloaded bytes; they do not prove package code is safe.

The suite includes real-Tk lifecycle tests using withdrawn roots and stubbed image APIs. On Linux, install the distribution's Tk support if the selected interpreter lacks it. With no desktop display, run `xvfb-run -a <venv-python> -m unittest discover -s tests -v` (Ubuntu/Debian packages: `xvfb` and `xauth`). Windows uses the plain Python command above.

Linux CI runs under `xvfb-run -a`, checks that both `xvfb-run` and `xauth` exist, and first creates/updates/destroys a real Tk root so unavailable display support fails explicitly rather than silently skipping GUI coverage. The [official Ubuntu 24.04 hosted-image inventory](https://github.com/actions/runner-images/blob/main/images/ubuntu/Ubuntu2404-Readme.md) listed `xvfb` version `2:21.1.12-1ubuntu1.9` when checked on 2026-12-17; it did not separately list `xauth`, so CI verifies that prerequisite at runtime. These lifecycle tests are not interactive GUI acceptance or visual-layout testing.

## Windows build and SBOM

In a fresh **Windows x64 / Python 3.12** environment:

```text
<venv-python> -m pip --isolated install --require-hashes --only-binary=:all: -r requirements-build.txt
<venv-python> -m pip check
<venv-python> -m unittest discover -s tests -v
<venv-python> -m PyInstaller --clean --noconfirm PhotoSplit.spec
<venv-python> -m cyclonedx_py environment --output-format JSON --spec-version 1.6 --output-reproducible --validate --output-file dist/PhotoSplit-build-environment.cdx.json
```

`requirements-build.txt` includes the runtime lock and the complete resolved transitive PyInstaller/CycloneDX toolchain (39 additional packages). It is intentionally platform/interpreter-specific. The hashes for its selected wheels were independently matched to `https://pypi.org/pypi/<name>/<version>/json`. Resolution used pip's `--dry-run --ignore-installed --only-binary=:all:`; downloaded wheels/metadata were not executed during lock generation or validation, and nothing was installed globally.

The maintained [CycloneDX Python tool](https://github.com/CycloneDX/cyclonedx-python/tree/v9.0.2) produces and validates a CycloneDX 1.6 JSON **build-environment** SBOM. It lists Python distributions present during the build, including tooling; it is not an exact manifest of the executable or a complete inventory of bundled Tcl/Tk, the Python runtime, DLLs, or all native libraries. The CLI flags were checked against the upstream v9.0.2 usage documentation. No custom SBOM format is used.

CI also emits:

- `PhotoSplit.exe`;
- `PhotoSplit-build-environment.cdx.json`;
- `build-info.json` with source commit/ref, run, interpreter, runner-image label, and source/spec/lock hashes;
- `SHA256SUMS` covering the preceding three files.

Checksums detect changed bytes, not publisher identity. The build metadata is descriptive, not independently signed. PyInstaller outputs are **not Authenticode-signed**. Bit-for-bit reproducibility is not claimed: hosted runner images, Python patch releases, bundled pip, and OS tooling remain outside the dependency lock. The hosted `gh` CLI is also supplied by GitHub's runner image.

## Workflow privilege separation

`.github/workflows/build-exe.yml` runs on ordinary branch pushes, pull requests, and manual dispatch. Tag pushes do **not** automatically publish or create releases.

1. The four-cell unit-test matrix must pass. Discovery explicitly rejects zero tests before `python -m unittest discover -s tests -v` (wrapped with `xvfb-run -a` on Linux for real-Tk lifecycle coverage).
2. The Windows build depends on all tests and has only `contents: read`.
3. A separate optional provenance job downloads the artifact from the **same workflow run**. Only it receives `id-token: write` and `attestations: write`; it never checks out or executes project source.
4. A separate optional publish job receives only `contents: write`, downloads the same-run artifact, verifies checksums, and uploads assets to an **already existing draft release**. It does not create tags, create releases, publish drafts, or overwrite existing assets. No checkout/source execution occurs in this job.

All checkout uses set `persist-credentials: false`. All action references are immutable commit SHAs. There are no shared dependency caches, `pull_request_target`, cross-run artifact selection, or privileged `workflow_run` consumers.

### Deliberate release procedure

A maintainer must first review the exact source and workflow, create a version tag (for example `v1.2.3`), and create its draft GitHub release. None of these steps is automated here.

Before using `publish`, configure the repository's **Settings → Environments → release** environment with required reviewers and appropriate deployment tag restrictions. Merely naming an environment in YAML does **not** enforce human approval: if protection rules are absent or unavailable on the repository plan, maintainers must not assume this gate exists. No settings are changed by this patch.

Then manually dispatch the workflow **on that tag**, enabling `publish` if assets should be uploaded. The accepted release tag pattern is `v` followed by a digit and then letters, digits, dots, underscores, or hyphens. Publication is opt-in and limited to existing drafts; a maintainer reviews and publishes the draft separately.

For a public repository, optionally enable `attest` to request GitHub build-provenance attestations via the pinned official action. Private repositories skip this option to avoid assuming a paid GitHub attestation entitlement. If requested public attestation fails, publishing is blocked. Attestations require the repository/platform to support GitHub artifact attestations and OIDC. No attestation has been generated merely by committing this configuration. After a successful attested run, consumers can use GitHub CLI:

```text
gh attestation verify PhotoSplit.exe --repo OWNER/REPOSITORY
```

Attestation records workflow/repository identity and artifact digest; it does not certify code safety, Authenticode identity, or comprehensive SBOM coverage. The SBOM file is itself included as a provenance subject; this is not a separate signed SBOM predicate.

## Verified action references

The following exact upstream tag refs were resolved using `git ls-remote https://github.com/<owner>/<repo>.git refs/tags/<version>` on 2026-12-17:

| Action | Upstream tag | Commit |
| --- | --- | --- |
| `actions/checkout` | `v6.0.2` | `de0fac2e4500dabe0009e67214ff5f5447ce83dd` |
| `actions/setup-python` | `v6.2.0` | `a309ff8b426b58ec0e2a45f0f869d46889d02405` |
| `actions/upload-artifact` | `v6.0.0` | `b7c566a772e6b6bfb58ed0dc250532a479d7789f` |
| `actions/download-artifact` | `v7.0.0` | `37930b1c2abaa49bbe596cd826c3c89aef350131` |
| `actions/attest-build-provenance` | `v3.2.0` | `62fc1d596301d0ab9914e1fec14dc5c8d93f65cd` |

The provenance action's upstream `action.yml` was also inspected: its two nested action references are SHA-pinned. Hosted runners are used for the Node runtime supported by these action versions.

## Updating locks safely

1. Review upstream release notes and compatibility; do not assume an installed version is published.
2. In an isolated environment, resolve explicit top-level versions with official PyPI and `pip --isolated install --dry-run --ignore-installed --only-binary=:all: --python-version 3.12 --platform win_amd64 --implementation cp --abi cp312 --report <temporary-json> ...`. Do not allow source builds. Cross-target pip resolution does not emulate every environment marker, so perform Windows build resolution on Windows, explicitly audit markers with `python_version=3.12`, and validate the resulting lock on actual Python 3.12 CI. The initial Python 3.14-hosted resolution omitted `typing_extensions`, required only below Python 3.13; the explicit marker audit caught this and the lock includes its verified pin.
3. Read each exact-version PyPI JSON response. Select non-yanked wheels for supported targets, preserve only their `digests.sha256`, and pin **every** transitive dependency. Runtime pins and hashes remain in `requirements.txt`; Windows-only build/tooling pins go in `requirements-build.txt`.
4. Validate each runtime target with `pip --isolated install --dry-run --ignore-installed --require-hashes --only-binary=:all: --python-version <3.12|3.14> --platform <win_amd64|manylinux_2_28_x86_64> --implementation cp --abi <cp312|cp314> -r requirements.txt`. Validate the Windows 3.12 build lock similarly. Review lock diffs.
5. Run the full CI matrix, executable build, and SBOM validation before considering a release. Dependency/action pin updates should be reviewed changes, not automatic floating installs.

## Validation status of this hardening change

- Passed hash-enforced, wheels-only pip dry-run resolution for all four runtime targets, the native Windows/Python 3.14 runtime, and the full Windows/Python 3.12 build lock.
- Parsed workflow YAML with an already-installed YAML parser (duplicate keys rejected), checked all eight action invocations for full SHA pins, verified read-only build/test and no checkout in privileged jobs, parsed embedded Python snippets with `ast`, and passed scoped `git diff --check`.
- Official PyPI metadata and every admitted SHA256 were checked; action refs were verified from upstream tags. Dependency markers and extras were independently evaluated for Windows/Python 3.12, including the Python-3.12-only `typing_extensions` dependency.
- GitHub-hosted CI, actual Python 3.12 executable packaging, SBOM generation, provenance issuance, environment protection, and release upload require a later authorized workflow run. They are configured here, not represented as already successful.
