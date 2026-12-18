"""Optional, offline RightWayUp 1.0.0 Max INT8 adapter (see docs/ORIENTATION.md).

Importing this module does not import optional packages or access the network.
Input pixels must already be EXIF-normalized; nontrivial EXIF orientation abstains.
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import math
import os
from pathlib import Path
import threading

from PIL import Image

MODEL_REVISION = "69076d99f16fafbc3d7e12958390972b5f291e81"
MODEL_NAME = "max-l280-int8.onnx"
MODEL_SHA256 = "9e358f9c51587ec4472ac9496e52dbcaa428886613ebe338fb0654b10bdc3ccf"
MODEL_SIZE = 311661217
MAX_QUARTER_TURN_DISTANCE = 15.0
STRICT_THRESHOLD = 0.711
# Supporting documents are retained and checked, not executed or used as configuration.
ASSETS = {
    MODEL_NAME: (MODEL_SIZE, MODEL_SHA256),
    "LICENSE": (11358, "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"),
    "NOTICE": (3638, "21b3cba0850eeaf7159ac18b3f80b65d70c90d36718f5ad49ec5accaa0aca07e"),
    "README.md": (30768, "bd52fad2fbc01671543839988fe2357e280ee40d78e8b06e14c8456fc3d62a19"),
    "SHA256SUMS": (5061, "775824e76a11309f8942a53f75fe02f5348ca9783d96ac9f54ab95c8cbf8ac3b"),
    "tiers.json": (9917, "243276bce7120fb270aeac0b05f7901bd7fa4ce581f250993e7858a5c708b424"),
}


class OrientationUnavailable(RuntimeError):
    """Optional dependencies/model failed offline preflight."""


def resolve_model_dir(model_dir=None) -> Path:
    """Explicit directory > PHOTOSPLIT_MODEL_DIR > sibling models/rightwayup."""
    value = model_dir if model_dir is not None else os.environ.get("PHOTOSPLIT_MODEL_DIR")
    if value is not None and not str(value).strip():
        raise OrientationUnavailable("Model directory must not be empty")
    return (Path(value).expanduser() if value is not None else
            Path(__file__).resolve().parent / "models" / "rightwayup").resolve()


def verify_assets(model_dir) -> None:
    """Hash every allowlisted asset before the first session is constructed."""
    directory = Path(model_dir)
    for name, (size, digest) in ASSETS.items():
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise OrientationUnavailable(f"Missing or non-regular orientation asset: {name}")
        if path.stat().st_size != size:
            raise OrientationUnavailable(f"Orientation asset size mismatch: {name}")
        h = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                h.update(chunk)
        if h.hexdigest() != digest:
            raise OrientationUnavailable(f"Orientation asset hash mismatch: {name}")


_lock = threading.RLock()
_cached_directory = None
_cached_backend = None


def _get_backend(model_dir=None):
    global _cached_directory, _cached_backend
    directory = resolve_model_dir(model_dir)
    with _lock:
        if _cached_backend is not None and directory == _cached_directory:
            return _cached_backend
        try:
            for package, wanted in (("rightwayup", "1.0.0"), ("onnxruntime", "1.32.0")):
                if importlib.metadata.version(package) != wanted:
                    raise OrientationUnavailable(f"Expected {package}=={wanted}; use requirements-orientation.txt")
            verify_assets(directory)
            from rightwayup import Orienter
            backend = Orienter(tier="max", device="cpu", precision="int8",
                               abstain="strict", model_dir=str(directory), batch=False)
            if backend.device != "CPUExecutionProvider" or backend.threshold != STRICT_THRESHOLD:
                raise OrientationUnavailable("Unexpected RightWayUp provider or abstention threshold")
        except OrientationUnavailable:
            raise
        except Exception as exc:
            # Do not echo paths, image data, or third-party error strings into manifests.
            raise OrientationUnavailable(f"Offline orientation unavailable ({type(exc).__name__}); "
                                         "see docs/ORIENTATION.md") from exc
        _cached_directory, _cached_backend = directory, backend
        return backend


def preflight(model_dir=None) -> dict:
    """Load and verify the offline CPU backend; return a JSON-safe availability result.

    Call once before extraction when orientation is requested. No downloads, fallback,
    or input images. A false available value should stop the requested operation.
    """
    try:
        _get_backend(model_dir)
        return {"available": True, "reason": "ready", "backend": "rightwayup-1.0.0-max-int8"}
    except OrientationUnavailable as exc:
        return {"available": False, "reason": str(exc), "backend": "rightwayup-1.0.0-max-int8"}


def _decision() -> dict:
    return {
        "schema_version": 1, "backend": "rightwayup-1.0.0-max-int8",
        "model_revision": MODEL_REVISION, "model_sha256": MODEL_SHA256,
        "device": "cpu", "abstain_mode": "strict", "strict_threshold": STRICT_THRESHOLD,
        "max_quarter_turn_distance_deg": MAX_QUARTER_TURN_DISTANCE,
        "predicted_angle_cw_deg": None, "confidence": None, "upstream_abstain": None,
        "suggested_correction_ccw_deg": None, "quarter_turn_distance_deg": None,
        "applied_correction_ccw_deg": 0, "abstained": True,
        "status": "abstained", "reason": None,
    }


def orient_image(image: Image.Image, model_dir=None) -> tuple[Image.Image, dict]:
    """Return original or losslessly quarter-turned pixels and a JSON-safe decision.

    Failure/uncertainty returns the same image, never a heuristic guess. Preserves
    mode, info (including ICC/DPI/EXIF bytes), palette and source image. Caller must
    perform EXIF normalization before cropping, and must report abstentions.
    """
    if not isinstance(image, Image.Image):
        raise TypeError("orient_image requires a PIL Image")
    decision = _decision()
    try:
        if image.getexif().get(274, 1) != 1:
            decision["reason"] = "exif_not_normalized"
            return image, decision
        backend = _get_backend(model_dir)
    except OrientationUnavailable:
        decision["reason"] = "backend_unavailable"
        return image, decision
    except Exception:
        decision["reason"] = "invalid_image_metadata"
        return image, decision
    try:
        with _lock:
            result = backend.predict(image)
        angle, confidence = float(result.angle_cw), float(result.confidence)
        if (not math.isfinite(angle) or not 0 <= angle < 360 or
                not math.isfinite(confidence) or not 0 <= confidence <= 1 or
                type(result.abstain) is not bool):
            raise ValueError("Invalid model result")
        # Result.correction_ccw == angle_cw in upstream 1.0.0 (not its negative).
        quarter = (int(math.floor((angle + 45) / 90)) * 90) % 360
        distance = abs((angle - quarter + 180) % 360 - 180)
        decision.update(predicted_angle_cw_deg=angle, confidence=confidence,
                        upstream_abstain=result.abstain,
                        suggested_correction_ccw_deg=quarter,
                        quarter_turn_distance_deg=distance)
        if result.abstain:
            decision["reason"] = "upstream_abstained"
        elif confidence < STRICT_THRESHOLD:
            decision["reason"] = "below_strict_threshold"
        elif distance > MAX_QUARTER_TURN_DISTANCE:
            decision["reason"] = "not_near_quarter_turn"
        else:
            output = image if quarter == 0 else image.transpose({
                90: Image.Transpose.ROTATE_90, 180: Image.Transpose.ROTATE_180,
                270: Image.Transpose.ROTATE_270}[quarter])
            decision.update(abstained=False, status="applied" if quarter else "unchanged",
                            reason="quarter_turn_applied" if quarter else "already_upright",
                            applied_correction_ccw_deg=quarter)
            return output, decision
    except Exception:
        decision["reason"] = "prediction_failed"
    return image, decision
