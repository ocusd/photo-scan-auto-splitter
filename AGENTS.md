# Photo Scan Auto Splitter — fork maintenance

This fork starts from upstream v1.8.2 (`b78e9a5`). The old baseline hashes in
`dev/baselines.json` use unavailable personal scans and include cropping behavior
we deliberately fixed. They are historical evidence, not a required golden output.

## Commands

- `python -m unittest discover -s tests -v` — synthetic safety and crop regression suite.
- `python photosplit.py --help` — CLI smoke check.
- `python photosplit.py` — GUI; test on disposable generated scans.
- Follow `docs/BUILD.md` for the pinned, isolated build environment.
- Container CLI: `podman build --platform linux/amd64 -t localhost/photosplit:local -f Containerfile .`,
  then `python3 tests/container_smoke.py` on non-root Linux with rootless Podman.
  Preserve the allowlisted `.containerignore`, explicit `COPY`, digest pin and
  read-only input/separate writable output commands; never relabel real originals.

## Ownership and invariants

- `photosplit.py`: algorithms, CLI and tkinter GUI.
- `safe_output.py`: local output validation, no-overwrite atomic publication, manifests.
- `orientation.py`: optional local-only RightWayUp Max INT8 adapter; `--rotate`
  preflight must fail visibly without weights/dependencies. Respect abstention,
  preserve full-resolution pixels with quarter-turn transpose, and record applied
  vs suggested angles. Never restore a brightness fallback or runtime download.
- `tools/fetch_orientation_model.py`: explicit online build/provisioning only,
  immutable revision and hash/size checks. Models stay out of Git/build context.
  Provisioning uses owner-only temporary files; when provisioning as root during
  an image build, explicitly set known public assets to 0644/directories to 0755
  before switching to UID1000. Verify actual non-root model preflight in CI.
- Container default is the lightweight stage; `--target orientation` is opt-in.
  Its actual-model smoke must run with `--network=none` and synthetic images only.
- `tests/`: deterministic synthetic fixtures only. Never commit private photos.
- Default extraction must preserve detected photo boundaries. Do not restore
  iterative interior-band insets or automatically delete content based on white bands.
- Scanner-background sampling must stay narrowly bounded at the perimeter: broad
  page-percentage bands absorb photo content on tightly packed scans. Sparse-gutter
  repair is segmentation only, not permission to erase source pixels or trim edges.
- `_border_trim` is an experimental helper, not called by normal extraction.
- Finite image-size limits must remain enabled. Avoid full-page masks/rotation per crop.
- Outputs must never overwrite existing files, even if a destination appears during
  saving. Unsupported atomic-publication filesystems must fail closed.
- Normal outputs belong in a separate directory, never a directory containing inputs.
- Save each image fully before atomically publishing its final filename. A scan is
  not an all-or-nothing transaction: report any complete files preceding a later error.
- Batch failure/zero detection must be visible and have a nonzero CLI exit status.
- GUI worker code must not call tkinter; communicate via queues and events. Polling
  must survive invalid input/dialog exceptions. Shutdown must wait for active saves.
- Snapshot validated settings per batch. Do not silently change settings mid-scan.
- Build with locked dependencies and SHA-pinned actions. Build/tests are read-only;
  release publication receives write access separately.

## Validation boundaries

Synthetic count tests alone are insufficient: test dimensions, edge markers,
rotation, metadata, collision races, failure cleanup and GUI lifecycle. Keep
results honest: indistinguishable white borders, touching/overlapping photographs
and internal strong scene edges remain ambiguous without human review. Never
claim perfect detection or that source review certifies a distributed executable.
