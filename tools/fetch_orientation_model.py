#!/usr/bin/env python3
"""Explicit ONLINE provisioning only; never imported by the application.

Only a fixed public HF revision is fetched. No Hub SDK, remote Python, pickle,
custom operators, model parsing or execution. Uses stdlib only, including when
Pillow/the application dependencies are not installed.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import tempfile
import urllib.request

# Read literal pins from our own adapter without importing Pillow/optional code.
_SOURCE = Path(__file__).resolve().parents[1] / "orientation.py"
_PINS = {}
for _node in ast.parse(_SOURCE.read_text(encoding="utf-8")).body:
    if isinstance(_node, ast.Assign) and len(_node.targets) == 1 and isinstance(_node.targets[0], ast.Name):
        _name = _node.targets[0].id
        if _name in {"MODEL_REVISION", "MODEL_NAME", "MODEL_SHA256", "MODEL_SIZE"}:
            _PINS[_name] = ast.literal_eval(_node.value)
        elif _name == "ASSETS":
            # Substitute only the already-read literal constants in this dictionary.
            for _child in ast.walk(_node.value):
                for _field, _value in ast.iter_fields(_child):
                    if isinstance(_value, ast.Name) and _value.id in _PINS:
                        setattr(_child, _field, ast.Constant(_PINS[_value.id]))
                    elif isinstance(_value, list):
                        setattr(_child, _field, [ast.Constant(_PINS[x.id]) if isinstance(x, ast.Name)
                                               and x.id in _PINS else x for x in _value])
            ASSETS = ast.literal_eval(_node.value)
REVISION = _PINS["MODEL_REVISION"]
BASE_URL = f"https://huggingface.co/ortusai/rightwayup/resolve/{REVISION}/"


def _matches(path, size, digest):
    if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == digest


def _publish_bytes(destination, chunks, size, digest):
    """Stream bounded bytes to an exclusive same-directory .part, then hard-link.

    os.link provides no-overwrite publication on Windows NTFS/Linux local FS.
    Unsupported filesystems fail closed. Never replace an existing destination.
    """
    if destination.exists() or destination.is_symlink():
        if _matches(destination, size, digest):
            return "verified-existing"
        raise FileExistsError(f"Refusing different existing asset: {destination.name}")
    fd, temporary = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".part", dir=destination.parent)
    temporary = Path(temporary)
    try:
        count, h = 0, hashlib.sha256()
        with os.fdopen(fd, "wb") as stream:
            for chunk in chunks:
                count += len(chunk)
                if count > size:
                    raise ValueError(f"Asset exceeds pinned size: {destination.name}")
                h.update(chunk)
                stream.write(chunk)
            stream.flush()
            os.fsync(stream.fileno())
        if count != size or h.hexdigest() != digest:
            raise ValueError(f"Asset integrity mismatch: {destination.name}")
        os.link(temporary, destination)  # atomic and never replaces a racing file
        return "downloaded"
    finally:
        temporary.unlink(missing_ok=True)


def fetch(directory):
    directory = Path(directory).expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    # Legal/supporting files first; the model is the final upstream asset.
    for name in [n for n in ASSETS if n != _PINS["MODEL_NAME"]] + [_PINS["MODEL_NAME"]]:
        size, digest = ASSETS[name]
        destination = directory / name
        if destination.exists() or destination.is_symlink():
            status = _publish_bytes(destination, (), size, digest)
        else:
            request = urllib.request.Request(BASE_URL + name, headers={"User-Agent": "PhotoSplit-model-provisioner/1"})
            with urllib.request.urlopen(request, timeout=120) as response:
                if not response.geturl().startswith("https://"):
                    raise ValueError("Refusing non-HTTPS redirect")
                status = _publish_bytes(destination, iter(lambda: response.read(1024 * 1024), b""), size, digest)
        print(f"{name}: {status}")
    data = (json.dumps({"repository": "ortusai/rightwayup", "revision": REVISION,
                       "assets": {name: {"size": size, "sha256": digest}
                                  for name, (size, digest) in ASSETS.items()}}, indent=2, sort_keys=True) + "\n").encode()
    _publish_bytes(directory / "photosplit-model-manifest.json", [data], len(data), hashlib.sha256(data).hexdigest())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--online", action="store_true", required=True,
                        help="Explicitly allow public model downloads during provisioning")
    parser.add_argument("--model-dir", type=Path, default=_SOURCE.parent / "models" / "rightwayup")
    args = parser.parse_args(argv)
    fetch(args.model_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
