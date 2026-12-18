# Optional offline upright-photo orientation

This is an **optional** post-crop operation, separate from scan alignment/deskew.
It uses the open-source **RightWayUp 1.0.0** library, **Max INT8**, CPU only, with
upstream **strict** abstention. It never uses a bright-top/sky/portrait heuristic
fallback. Baseline extraction needs neither this dependency set nor model weights.

## Integration API

```python
from orientation import preflight, orient_image

ready = preflight(model_dir)  # explicit path, or None for configured default
if not ready["available"]:
    raise RuntimeError(ready["reason"])
# After EXIF normalization and ordinary crop/deskew, before safe output saving:
crop, orientation_decision = orient_image(crop, model_dir=model_dir)
# Include orientation_decision in the output manifest, including abstentions.
```

`preflight(model_dir=None)` returns a JSON-safe dict with `available`, `reason`,
`backend`. It loads the session, so call it on the worker thread, before processing
an orientation-enabled batch. It is not merely a check that a filename exists.
`orient_image(image, model_dir=None)` returns `(PIL.Image, dict)`; it never saves.
The path order is explicit argument, `PHOTOSPLIT_MODEL_DIR`, then
`models/rightwayup` beside `orientation.py` (not the current working directory).
Empty paths fail closed. No runtime download or runtime Hub configuration is used.

A single model session is cached for the current resolved directory. A change of
directory replaces that cache. First initialization verifies **all six** pinned
upstream files, checks exact RightWayUp/ONNX Runtime versions, and constructs:

```python
Orienter(tier="max", device="cpu", precision="int8", abstain="strict",
         model_dir=str(resolved_directory), batch=False)
```

The model directory is a **trusted, read-only deployment artifact**, not a place
for untrusted concurrent writers. Hash-before-load is not an OS sandbox and does
not prevent a privileged writer changing files between verification and opening.
Cached sessions are not rehashed per photo. Restart to reload changed artifacts.

### Decision schema (version 1)

All angles are degrees. Corrections are **counter-clockwise**, in `{0,90,180,270}`.
The dict includes:

- `schema_version`, `backend`, `model_revision`, `model_sha256`, `device`,
  `abstain_mode`, `strict_threshold`, `max_quarter_turn_distance_deg`;
- `predicted_angle_cw_deg`: upstream clockwise content rotation, or null;
- `confidence`: upstream probability mass within +/-10 degrees, or null;
- `upstream_abstain`: boolean, or null before a valid prediction;
- `suggested_correction_ccw_deg`: nearest quarter turn even when rejected, or null;
- `quarter_turn_distance_deg`: circular distance to that quarter turn, or null;
- `applied_correction_ccw_deg`: actual pixel correction, always zero on abstention;
- `abstained`: boolean; `status`: `applied`, `unchanged`, or `abstained`;
- `reason`: `quarter_turn_applied`, `already_upright`, `upstream_abstained`,
  `below_strict_threshold`, `not_near_quarter_turn`, `backend_unavailable`,
  `prediction_failed`, `exif_not_normalized`, or `invalid_image_metadata`.

No input filenames, image data, raw exception strings or filesystem paths are
included in decisions. Invalid/nonfinite predictions abstain and remain valid
strict JSON. Backend errors leave the photo unchanged; the application must not
present these as successful orientation. Explicit preflight should reject missing
backend/model at the beginning of an enabled batch.

### Conservative acceptance and pixel preservation

Upstream rejection **always wins**. Max INT8's frozen strict threshold is **0.711**
(the same as its standard threshold in this release); the adapter also checks
that threshold defensively. Accepted angles must be within **15 degrees inclusive**
of a quarter turn. This extra quarter-turn distance test is our conservative
policy, not an upstream accuracy guarantee. For example, 91 degrees can apply 90;
120 degrees abstains rather than applying either 90 or a resampled 120-degree
rotation. 359 degrees suggests zero. A nonzero suggestion on an abstained result
is **not** an applied correction.

Only Pillow `transpose(ROTATE_90/180/270)` is used: no interpolation, canvas padding,
arbitrary-angle rotation, cropping, or mode conversion on output. RGBA alpha,
palette, ICC, DPI and existing `info`/EXIF bytes are retained. Prediction's internal
RGB conversion/280-pixel letterboxing does not replace output pixels. Input must
already be EXIF-normalized before cropping; orientation tag other than 1 abstains
rather than changing metadata or double-rotating. The adapter does not rewrite
embedded EXIF dimension/thumbnail fields; application-level metadata cleanup and
save-format rules remain the caller's responsibility. Zero correction/abstention
returns the **same** image object; applied correction returns a new one.

## Optional installation / packaging

Supported lock targets are conventional GIL **CPython 3.12 and 3.14**,
**Windows AMD64** and **Linux x86_64 glibc 2.28+**. Not ARM, macOS, musl or
free-threaded Python. `requirements-orientation.txt` includes `requirements.txt`,
retaining **NumPy 2.5.3 / Pillow 12.3.0**. All optional direct/transitive requirements
are exact-version and wheel-SHA256 locked. `onnxruntime==1.32.0` is the CPU wheel,
not onnxruntime-gpu. Hub and its transitive dependencies are retained because the
RightWayUp distribution declares them; its local-file path does not import Hub.
They are not permission to enable runtime networking.

Use an isolated environment, not a global install:

```text
python -m venv .venv-orientation
<venv-python> -m pip --isolated install --require-hashes --only-binary=:all: -r requirements-orientation.txt
<venv-python> -m pip check
```

For offline installation, provision the hash-locked wheels on an online build
machine for the precise target, then use `--no-index --find-links <wheelhouse>`
on the offline machine. The default application and executable must not silently
include this ~312 MB model. An orientation-enabled executable/container is a
separate opt-in packaging variant; include `orientation.py`, the pinned optional
packages with distribution metadata, native ONNX Runtime DLLs/shared libraries,
and the complete model directory. Preserve every dependency's license notices.
A generic PyInstaller collection is not automatically evidence that ONNX Runtime
loads correctly: perform target-machine preflight and synthetic smoke tests.

Containers should fetch only during an explicitly opted-in build/provisioning
stage and run with `--network none`, read-only model files, non-root user, read-only
inputs and separate writable outputs. Do not broaden the input/build context to
include private scans or arbitrary host model trees. Runtime offline behavior is
implemented in this adapter but process-wide network isolation remains recommended.

## Explicit ONLINE model provisioning

This utility is never called/imported by normal extraction. It uses stdlib only;
Pillow/RightWayUp/Hub are not needed to provision. Run only on a machine/stage where
public downloads are explicitly allowed:

```text
python tools/fetch_orientation_model.py --online --model-dir <deployment-model-dir>
```

The immutable source is:
`https://huggingface.co/ortusai/rightwayup/tree/69076d99f16fafbc3d7e12958390972b5f291e81`.
The provisioner fetches only these reviewed filenames, first supporting documents,
then model; it never fetches or executes repository Python:

| File | Bytes | SHA256 |
|---|---:|---|
| max-l280-int8.onnx | 311661217 | `9e358f9c51587ec4472ac9496e52dbcaa428886613ebe338fb0654b10bdc3ccf` |
| LICENSE | 11358 | `cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30` |
| NOTICE | 3638 | `21b3cba0850eeaf7159ac18b3f80b65d70c90d36718f5ad49ec5accaa0aca07e` |
| README.md | 30768 | `bd52fad2fbc01671543839988fe2357e280ee40d78e8b06e14c8456fc3d62a19` |
| SHA256SUMS | 5061 | `775824e76a11309f8942a53f75fe02f5348ca9783d96ac9f54ab95c8cbf8ac3b` |
| tiers.json | 9917 | `243276bce7120fb270aeac0b05f7901bd7fa4ce581f250993e7858a5c708b424` |

Each download streams into an exclusive same-directory `.part`, enforces exact
size and SHA256, flushes/fsyncs, then publishes via a no-overwrite hard link.
Unsupported filesystems fail closed. A matching existing file is verified and
reused; a different file or publication race is refused, never replaced. Failed
partials from this invocation are cleaned; already completed files are retained,
so rerunning after interruption is safe. A deterministic
`photosplit-model-manifest.json` additionally records the complete pin set.
Do **not** commit model binaries or downloaded model directories to Git. Keep the
original `LICENSE`, `NOTICE`, `SHA256SUMS`, metadata and generated manifest with
any redistributed weights. The upstream SHA256SUMS lists other variants too;
this utility intentionally downloads only Max INT8, not every listed artifact.

## Source / provenance review evidence (2026-12-18)

Reviewed **all Python modules** in the PyPI `rightwayup-1.0.0-py3-none-any.whl`
by reading ZIP members, without installation or executing that downloaded code.
Wheel SHA256:
`694aa8b27f6dd229ab811eecb1962af0e1fb508c3c23f11609a6adc00ab657db`,
verified against bytes and https://pypi.org/pypi/rightwayup/1.0.0/json.
Upstream source: https://github.com/ortusaitech/rightwayup.

Findings relevant to this adapter:

- `__init__.py` exports `Orienter`, `Result` and preprocessing helpers; it imports
  core, with no download at import.
- `core.py:Orienter._file` returns the explicit local model file or raises when
  missing; `hf_hub_download` occurs only in the **absent model_dir** branch.
- Constructor `device='cpu'` selects only `CPUExecutionProvider`; creates ordinary
  `onnxruntime.SessionOptions` / `InferenceSession`; no custom-op registration,
  pickle, subprocesses, arbitrary remote Python or `trust_remote_code` pathway.
- `core.py:Result.correction_ccw` returns `angle_cw`, not its negative.
  `Orienter.correct(..., snap=90)` maps positive 90 directly to
  `Image.Transpose.ROTATE_90`. Our asymmetric pixel-marker tests independently
  verify counter-clockwise sign for all quarter turns. We do not call `correct`
  because its RGB conversion would discard output mode/alpha/palette.
- `predict_batch` uses frozen INT8 Max threshold 0.711. `tiers.json` independently
  agrees. RGB preprocessing, letterboxing, decode and confidence stay upstream;
  no reimplementation of neural inference.
- `cli.py` was reviewed but is not invoked: its correction/save/force options
  are not the application's output safety implementation.

Pinned Hugging Face revision API independently confirmed revision, model LFS
SHA256 and **311661217** byte size; the downloaded `SHA256SUMS` agrees with the
LFS hash. All five supporting assets were fetched as bytes and independently
hashed at that revision. The complete **311661217-byte model was independently
streamed through SHA256**, matching the pinned digest; it was **not saved or
executed**. The provisioner and runtime repeat full-byte verification before use.
These checks authenticate expected bytes, not model semantics or a complete
supply-chain/security audit. Optional dependency metadata/wheel hashes were
reviewed, not every transitive library's source/native code. Metadata validation
confirmed the complete 22-package dependency closure (including the two baseline
packages), Python constraints, and compatible non-yanked hash-locked wheels for
all four supported Python/OS combinations; this is not four-platform execution.

## License and quality limits

Upstream declares Apache-2.0 for library/model weights; retain LICENSE/NOTICE and
honor Apache redistribution requirements. The model modifies Meta DINOv2 weights
obtained via timm. NOTICE documents these origins and training sources (PASS,
COCO/Open Images/CommonCatalog, DIODE, MEVA, Poly Haven); training images are not
redistributed. Published training manifests/data-card information are upstream
provenance, not a warranty that every source right has been independently audited.
No endorsement is implied. This is technical due diligence, not legal advice or
certification of a downloaded executable/model.

Strict calibration claims (upstream <=1% wrong among answered calibration images)
are **not** guarantees for personal scans. Abstention/incorrect rotations remain
possible for abstract images, landscapes, interiors, unusual framing, damaged
prints and ambiguous subjects. Private photos are not included in repository tests or fixtures. Owner-supplied
examples can be evaluated locally, but a small selected sample is not a real-world
accuracy benchmark. Always retain originals and review results; manual correction is
still necessary in some cases. Quarter-turn-only orientation does not fix arbitrary
camera roll and is not a replacement for geometric deskew.

## Tests

Baseline-only synthetic adapter/provisioning tests:

```text
<baseline-venv-python> -m unittest discover -s tests -p test_orientation.py -v
```

Coverage includes angle sign/pixel order, all quarter turns, dimensions, alpha,
palette/ICC/DPI/EXIF retention, unchanged source, wrap-around, inclusive 15-degree
boundary, upstream/strict rejection, invalid JSON values, missing backend,
constructor configuration/cache, hash corruption, no-overwrite publication races,
partial cleanup, and explicit online opt-in. No optional packages/model are needed.

For a separately authorized **offline** real-model load/inference smoke test,
provision first, set `PHOTOSPLIT_MODEL_DIR` and `PHOTOSPLIT_ORIENTATION_SMOKE=1`, then
run the same command in the optional environment. The smoke uses a generated gray
image, verifies inference ran and a serializable decision, and makes no semantic
upright-accuracy assertion. Prefer process-level network isolation for this test.
