# Photo Scan Auto Splitter — preservation-focused fork

A local Python/tkinter tool for separating scanned sheets into individual images.
This fork of [GIT-PROTONU/photo-scan-auto-splitter](https://github.com/GIT-PROTONU/photo-scan-auto-splitter)
starts at upstream **v1.8.2** and fixes verified file-overwrite and excessive-cropping
bugs. It is **not a security certification or a promise of perfect photo detection**.

## Status and important safeguards

- **Existing files are never overwritten.** Use a separate, preferably empty output
  directory for each run. Same-named scans from different folders will produce a
  visible collision error rather than silently replacing one another.
- Each image is fully saved before its final filename is published atomically.
  Output requires a local filesystem with hard-link support (e.g. NTFS/ext4).
  Network paths, output-directory symlinks/reparse points and input-containing
  output directories are rejected. Unsupported atomic publication fails closed.
- The default extraction fits a boundary rectangle with **zero deliberate inset**.
  A tiny scanner-background margin is preferable to deleting image content.
- Automatic white-band border trimming is disabled: the same pattern can occur
  inside a legitimate photograph.
- A finite **80-megapixel** input limit remains enabled. Multi-frame TIFF/WebP inputs
  are rejected rather than silently reading just their first frame.
- Failed files and zero-photo detections require review. CLI failures return a
  nonzero exit code; batch manifests identify results and errors.
- No application upload/telemetry service is used. Keep originals independently
  backed up and review the extracted images before using them as your photo library.

**Do not use the upstream v1.8.2 EXE expecting these fixes.** It contains the old
code. Use this fork's source, or a build produced from a reviewed commit with the
pinned build process in [docs/BUILD.md](docs/BUILD.md). No binary is certified safe
merely because the source was reviewed. GitHub build artifacts, if available, are
unsigned unless explicitly stated otherwise in their verified build provenance.

## Run from source

Python **3.12 or newer**, NumPy, Pillow, and tkinter for the GUI are required.
Use an isolated virtual environment and the pinned dependencies rather than a
system-wide install. See [docs/BUILD.md](docs/BUILD.md) for exact installation,
hash checking, tests and Windows packaging.

```text
python photosplit.py                         # GUI
python photosplit.py scans --format jpeg -o extracted
python photosplit.py page.jpg --format jpeg --quality 95 --tolerance 16
```

Inputs can be individual files and/or folders; folder collection is non-recursive.
Supported single-frame inputs: JPG/JPEG, PNG, TIFF, BMP, WebP. PNG is the default
output; JPEG uses quality 95 by default with chroma subsampling disabled. Output
names are `<scan stem>_01.jpg`, `<scan stem>_02.jpg`, etc. No resizing is applied as
a separate operation. Straightening uses interpolation; JPEG saving is lossy.
Original ICC profiles and DPI are retained where available; camera EXIF is not
blindly copied because its orientation/dimensions may no longer describe the crop.

CLI options:
- `-o`, `--out`: output folder; default is a separate `split` child folder beside
  each source. An output directory containing any input is forbidden.
- `--format png|jpeg`: output format.
- `--quality 1..100`: JPEG quality.
- `--tolerance`: finite background color-distance threshold (0 through about 441.7).
  CLI default 16; GUI default 20. On an entirely low-contrast page the analysis
  halves the threshold before labeling to avoid fragmenting pale prints.
- `--rotate`: opt-in offline model for upright **0/90/180/270-degree** orientation.
  Requires the [optional orientation setup](docs/ORIENTATION.md), or the container
  variant below. Replaces the old edge/brightness heuristic; deskew is separate and
  automatic. Missing model/dependencies are an explicit error, never a download.

An output collision is an error, not an implicit overwrite/skip. Completed files
from earlier in a scan or batch remain available if a later file fails. The batch
is not an all-or-nothing transaction. Keep the manifest and inspect any errors;
do not assume every original produced a complete set of results.

## Run in a Podman container (CLI batch mode)

The container processes files locally, with **read-only source photos** at `/input`
and a **separate writable output mount** at `/output`. It does not run the GUI or
need display forwarding. The image defaults to JPEG, quality 95, tolerance 16.

### Build and run — rootless Linux, x86_64

From this repository's checkout, build the image once:

```bash
podman build --platform linux/amd64 -t localhost/photosplit:local -f Containerfile .
```

The official Python 3.12/Debian slim base is pinned by digest; Python dependencies
use the existing hash-checked wheel lock. The build needs Internet access, but the
processing command below has **no network**. `.containerignore` allows only the
application/build files into the context, never your scans or `.git` directory.
No image is automatically published or downloaded from this fork's registry.

Replace the source path below with your absolute photo-directory path. Use a new,
separate output directory that you own; the two directories must not be the same,
aliases of one another, or contain one another. Do not expose originals through
the writable output mount. Folder processing is **non-recursive**.

```bash
SOURCE="/absolute/path/to/scanned-photos"
OUTPUT="$HOME/photosplit-output"
mkdir -p "$OUTPUT"

podman run --rm --pull=never \
  --userns=keep-id:uid=1000,gid=1000 \
  --network=none --cap-drop=all --security-opt=no-new-privileges \
  --read-only --read-only-tmpfs=false \
  --tmpfs=/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777 \
  -v "$SOURCE:/input:ro" \
  -v "$OUTPUT:/output:rw" \
  localhost/photosplit:local
```

`ro` is enforced by the container mount, not just by application convention.
`--read-only` protects the image's filesystem; `/tmp` is disposable scratch space.
The image runs as UID/GID 1000, and `keep-id` maps that identity to the calling
rootless user's host identity, so bind-mounted outputs belong to you. Run without
`sudo`. The caller must already be allowed to read the source and write the output.
Do not add `:U` to either mount: it recursively changes host ownership. If source
access is granted only through a supplementary group, rootless containers may
need `--group-add=keep-groups` with the `crun` runtime; this is optional and is not
part of the tested default. Do not loosen the originals' permissions to work around
an unexplained access error.

To change settings, append the **complete** CLI arguments (they replace the image's
defaults), for example:

```text
localhost/photosplit:local /input --out /output --format png --tolerance 20
```

Use that as the final line of the run command, not as a standalone shell command.
To show CLI help, use `podman run --rm --network=none localhost/photosplit:local --help`.

### Named output volume instead of a host directory

Create a fresh volume:

```bash
podman volume create photosplit-output
```

Use the same run command, replacing **only** the output mount with:

```bash
  -v photosplit-output:/output:rw
```

The named volume persists after `--rm` removes the container. Podman initializes a
new volume's ownership for the image user; an existing volume with incompatible
ownership can fail with a permission error. Do not recursively change permissions
on an existing volume containing valuable data just to make a run work.

To copy its results out (on the Podman host/VM, with a fresh destination):

```bash
EXPORT_DIR=$(mktemp -d "$HOME/photosplit-export.XXXXXX")
mkdir "$EXPORT_DIR/photos"
podman volume export photosplit-output --output "$EXPORT_DIR/output.tar" &&
  tar --keep-old-files --no-same-owner -xf "$EXPORT_DIR/output.tar" -C "$EXPORT_DIR/photos"
printf 'Export directory: %s\n' "$EXPORT_DIR"
```

### Platform and filesystem notes

- **SELinux:** the commands deliberately omit `:z`/`:Z`, because Podman relabels
  host files even when a mount is `ro`. If access is denied, use an administrator-
  approved labeling policy, or copy scans to a disposable staging directory and
  add `:Z` to **that copy's** source mount (`:ro,Z`) and to a fresh output mount
  (`:rw,Z`). Never blindly relabel original photos, a home directory or system
  directories. The automated test labels only disposable synthetic fixtures.
- **Windows/macOS:** Podman runs Linux containers in a machine/VM. The examples
  above are Bash commands for the **Linux Podman host**; bind paths must exist and
  be accessible there, not merely on the client computer. Use shared directories
  configured for your Podman machine and their VM-visible paths (or run the
  commands inside `podman machine ssh`). Do not paste Bash variable/continuation
  syntax unchanged into PowerShell. A remote named volume and its export live on
  the Podman server/VM; copy the export back through your configured sharing.
- **Architecture:** this image and the wheel lock support **Linux amd64/x86_64**,
  not native ARM or Alpine/musl. `--platform` selects a target; it does not install
  emulation. ARM machines need separately configured amd64 emulation (not tested).
- **Output filesystem:** atomic no-overwrite publication needs hard links **within
  `/output`**, not between input and output. A Linux Podman named volume is useful
  if a Windows/VM shared directory lacks hard-link support. Unsupported filesystems
  fail rather than falling back to unsafe writes. Use a local filesystem; container
  mount paths can hide an underlying network filesystem from application checks.
- Keep source mounts free of nested mounts with different write permissions. Do
  not grant `--privileged`, mount engine sockets, or mount your whole home directory.
  These restrictions reduce exposure; a container is not a security certification.
- Existing crop names cause a **nonzero exit code**, not replacement or silent
  skipping. A failed batch may still have completed outputs; inspect its manifests.
  Keep backups and review crop quality before deleting anything.

Container build details and the reproducible synthetic smoke-test command are in
[docs/BUILD.md](docs/BUILD.md#podman-cli-container).

### Optional upright-photo orientation

Build the separate orientation-enabled image (Linux amd64):

```bash
podman build --platform linux/amd64 --target orientation \
  -t localhost/photosplit:orientation -f Containerfile .
```

This downloads **about 312 MB of model weights**, plus hash-locked CPU inference
dependencies, during the **build only**. It uses the Apache-2.0 RightWayUp Max INT8
model at a pinned revision; model files and license notices are checked by SHA256.
This is a relatively new model project, not a security certification or a promise
of correct orientation. The reviewed source and quality limits are documented in
[docs/ORIENTATION.md](docs/ORIENTATION.md).

Use the same protected run command, replacing `localhost/photosplit:local` with
`localhost/photosplit:orientation`. That variant's default arguments include
`--rotate`; input remains read-only and processing runs with **no network**.
For explicit settings, the final line can instead be:

```text
localhost/photosplit:orientation /input --out /output --format jpeg --rotate
```

Each extracted print is evaluated separately. Accepted quarter-turns use a
pixel-preserving transpose, not another arbitrary-angle interpolation. **Uncertain
photos stay unchanged**, with the suggested/applied angle, model score and reason
recorded per crop in the JSON manifest. A score is not a measured probability of
being correct on your collection. The CLI returns **1** when any orientation needs
review, even if all crops were saved successfully; read the manifest before retrying.
In the GUI, select **Guess upright orientation (optional offline model)** after
following the optional setup. Ordinary Windows EXE builds do not bundle the model.

To disable guessing, omit `--rotate` from a complete explicit argument list.
Always review results; landscapes, unusual poses, abstract scenes and damaged
prints can be ambiguous. The model does not replace human judgment.

## GUI

1. Add scanned image files (multi-select is supported).
2. Choose a separate output folder, PNG or JPEG, and tolerance.
3. Optionally enable **Pause per scan** for mask review, **One subfolder per scan**,
   **Also copy the original scan**, or upright guessing with the optional model.
4. Start splitting. Review the result count and errors, then inspect the output photos.

Review tools include paint/erase, add/remove rectangles, shape handles, undo and
reset. **These previews show mask components, not a certified preview of the final
crops.** Subsequent splitting can change piece counts and boundaries. Always inspect
saved results, especially for touching photos, white borders and very small prints.
Per-scan subdirectories use the input stem; they do not solve collisions between
identically named files from different directories. Use distinct output folders.

Settings are validated and frozen for a batch. Closing during work requests
cancellation and waits for the current processing/save operation to finish;
large inputs may therefore take time to close safely. This is intentionally not
a forced termination that can leave a half-written JPEG under its final name.

## How extraction works and its limits

The program estimates the scanner background from a narrow, bounded image perimeter
(rather than sampling deeply into tightly packed prints), repairs tiny obstructions
in near-empty page-spanning gutters, labels
foreground regions, attempts watershed/color-seam splits of touching prints, then
extracts a minimum-area enclosing rectangle from each detected boundary. A local
affine transform straightens the print without repeatedly rotating the whole page.

The small-print filter now permits pieces below 1% of page area. Pale prints are
not automatically discarded merely for being mostly white. Color seams help with
touching prints of similar brightness, but there is **no semantic recognition**
that reliably separates a real print boundary from a horizon or stripe in a scene.

Known limitations:
- White borders on an identical white scanner background are not identifiable;
  the detected boundary may follow the visible inner image instead of the paper.
- Touching/overlapping photographs, decorative album pages, strong scene lines,
  uneven backgrounds and severe noise can still merge, split or omit photos.
- A hidden part of an overlapping photograph cannot be reconstructed by cropping.
- Extremely small pieces are filtered as noise; detection counts need human review.
- Min-area rectangles favor preservation, sometimes retaining extra scanner
  background or neighboring material rather than trimming ambiguous content.
- Same-account processes with hostile filesystem access are outside this tool's
  protection boundary; it is not an OS sandbox.
- If photos cover the scanner perimeter, background inference remains ambiguous.
  Gutter repair cannot reliably distinguish a true separator from identical white
  scene content that spans essentially the entire sheet. Keep visible gaps/margins.

## Tests and security work

```text
python -m unittest discover -s tests -v
```

Tests generate their own images. They verify edge-marker preservation and output
sizes, mixed formats, touching/color-boundary examples, pale/small prints, deskew,
no-overwrite races, failed-save cleanup, input limits, batch errors and metadata.
See [docs/CHANGES.md](docs/CHANGES.md) for the findings addressed and remaining
validation gaps. Synthetic success does not replace testing representative real scans.

## License

MIT; original copyright and attribution are retained in [LICENSE](LICENSE).
