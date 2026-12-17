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
- `--rotate`: experimental upright-orientation guess. **Leave this off** unless
  you have checked its behavior on your collection. Deskew is separate and automatic.

An output collision is an error, not an implicit overwrite/skip. Completed files
from earlier in a scan or batch remain available if a later file fails. The batch
is not an all-or-nothing transaction. Keep the manifest and inspect any errors;
do not assume every original produced a complete set of results.

## GUI

1. Add scanned image files (multi-select is supported).
2. Choose a separate output folder, PNG or JPEG, and tolerance.
3. Optionally enable **Pause per scan** for mask review, **One subfolder per scan**,
   or **Also copy the original scan**.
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

The program estimates the scanner background from the image perimeter, labels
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
