# Safety and preservation changes from upstream v1.8.2

Base: `GIT-PROTONU/photo-scan-auto-splitter` commit
`b78e9a5cc404fba155c0181070fa5fb8ebd6d090`.

## Tight-layout fixes and optional upright guessing

- Fixed scanner-background estimation for tightly packed sheets: the old broad
  perimeter band sampled photo content and could invert the segmentation mask.
  The replacement uses a narrow, bounded outer strip; covered edges remain ambiguous.
- Repair tiny foreground bridges in otherwise near-empty page-spanning gutters,
  without removing source pixels. Preserve complete print boundaries rather than
  cutting on scene edges after an accidental merge.
- Reject color seams that lack foreground support on both sides, preventing the
  tested internal white-band split. Synthetic tests include narrow white/dark
  margins, JPEGs, gutter obstructions, marker preservation and white scene bands.
- Replaced optional brightness-based upright guessing with reviewed local
  RightWayUp Max INT8 inference, conservative abstention and quarter-turn transpose.
  No runtime downloads. Missing backend fails visibly; uncertain photos remain
  unchanged and are flagged for review in CLI/GUI and per-output manifests.
- Added a separate orientation container target, complete optional wheel lock,
  hash-verified explicit model provisioner, synthetic adapter/integration tests,
  dependency-install matrix and real-model offline container smoke coverage.
- Supplied real-photo examples are local validation only; no originals, crops,
  thumbnails or image-derived fixtures are distributed in this repository.

## Podman CLI support

- Added a digest-pinned official Python/Debian CLI image with hash-locked runtime
  wheels and an allowlisted build context; no GUI forwarding or container registry
  publication.
- Documented rootless Podman commands with read-only source, separate writable bind
  or named-volume output, non-root identity mapping, offline processing, dropped
  capabilities, no-new-privileges, read-only root filesystem and temporary scratch.
- Added opt-in synthetic Podman integration coverage and an independent Linux CI
  workflow for mount enforcement, output ownership, crop extraction and rerun
  no-overwrite behavior. See [BUILD.md](BUILD.md#podman-cli-container) for test scope.
- Documented SELinux labeling risks, VM paths, amd64-only locks and hard-link needs.

## Fixed and regression-tested

- No silent output replacement: same-stem collisions and reruns fail visibly.
  Scan sources cannot share an input-containing output directory.
- Atomic no-replace publication through same-directory temporary files and a
  hard-link operation. Race-created destinations and existing hardlinks are not
  overwritten; failed writes remove their temporary files. Unsupported filesystems
  fail closed. Completed crops preceding a later failure are reported explicitly.
- Copied originals and processing manifests use the same no-overwrite primitive.
- Replaced repeated interior-band insets with a minimum-area enclosing boundary
  rectangle and a single optional inset (zero by default). Corrected mask-coordinate
  mapping and replaced repeated whole-page rotation with local affine extraction.
- Fixed left/right and stale-array geometry in the experimental border helper;
  removed it from normal extraction because legitimate scene content is ambiguous.
- Retained pale prints instead of treating all-white content as proof of blankness;
  low-contrast-page tolerance handling avoids stripe fragmentation in the fixture.
- Reduced the small-print threshold and improved touching-print seam evidence using
  color differences, rather than luminance alone.
- Genuine placement tilt beyond six degrees can be straightened by the enclosing
  rectangle. Upright semantic orientation remains a separate experimental option.
- ICC profiles and DPI retained on extracted/saved images. Camera EXIF is not
  copied blindly after transforming image geometry.
- Restored an 80-megapixel guard; reject multi-frame images instead of silently
  omitting later frames. Analysis dimensions and numeric settings are validated.
- CLI error/zero-detection paths return nonzero and write per-input manifests.
  Explicit missing paths are reported rather than silently ignored.
- GUI settings are validated and snapshotted once; live edits cannot change a batch.
  Polling survives invalid input/dialog exceptions. Review events always wake on
  cancellation/failure. A non-daemon worker completes its current operation before
  shutdown; normal closing never abandons an active writer.
- Completed-folder opening uses the verified directory, not arbitrary edited text.
- Hidden developer regression output no longer overwrites existing signatures;
  processing is single-worker to avoid eight simultaneous full-resolution decodes.
- Build inputs are version/hash locked; action refs are commit-pinned; builds/tests
  have read-only repository access. Optional publishing is separate and requires
  an existing draft release. See [BUILD.md](BUILD.md) for exact guarantees/limits.

## Validation performed locally

Environment: Windows, Python 3.14.7, NumPy 2.5.3, Pillow 12.3.0, Tk 9.0.4.

- **60/60 repository tests passed**, including 37 image/filesystem/CLI regressions,
  21 real-Tk lifecycle scenarios with synthetic processing stubs, and two end-to-end
  GUI tests using actual synthetic images, extraction, PNG saving and manifests.
- **24/24 original audit layout/tolerance runs** matched their expected counts,
  versus 18/24 on upstream. These are 12 designed layouts at two tolerances, not
  an unbiased real-photo accuracy benchmark.
- Clear 450x300 rectangles now extract at 450x300 instead of 423x261.
- A 4000x3000 scan containing four 1800x1200 prints now produces four 1802x1202
  images (a tiny preservation margin). All four near-edge magenta markers survive
  in every output. Upstream kept only about 84–86% of the original rectangle area
  and lost every marker.
- Original synthetic scans remain byte-identical. Visual contact-sheet inspection
  confirmed the designed changes. No private photographs or upstream EXE were used.
- The combined GUI suite initially revealed a test-harness Tk cleanup warning
  between destroyed test roots. Explicit main-thread collection between tests
  removed the warning; the full suite was rerun cleanly.

The committed tests generate their own fixtures; no personal scan files are
required. External audit artifacts are not included in this repository.

## Still requires human judgment

These fixes do not solve the fundamental ambiguity of touching photos versus
strong internal scene lines, invisible white borders, overlaps, album decorations,
scanner noise or very small fragments. A detected quadrilateral is not proof that
it encloses exactly one physical print. Review every saved crop before treating it
as complete, especially for difficult layouts. Never delete original scans based
on the output count or a passing synthetic test suite.

Same-account hostile filesystem races are outside the application's isolation
boundary. This is not an OS sandbox, a comprehensive dependency security audit,
or a certification of a distributed executable. Atomic final-name publication
also does not promise an all-or-nothing multi-image batch or power-loss durability
on every filesystem. Cancellation waits for the current operation rather than
forcibly terminating Python/native image code.

Hosted CI and packaging status must be read from the exact commit's GitHub Actions
run, not inferred from this document. No release is automatically published by
pushing this patch. Executable artifacts are not Authenticode-signed.
