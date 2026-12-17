"""Local, no-clobber output primitives. No elevated privileges are required.

Final files are published with a same-filesystem hard link, whose creation is
atomic and fails if the destination already exists. Unsupported filesystems fail
closed rather than falling back to an overwrite-prone rename.
"""
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import uuid


def _check_local_directory(path):
    raw = os.fspath(path)
    if str(raw).startswith(('\\\\', '//')):
        raise ValueError('Output must be a local directory, not a network path.')
    path = Path(os.path.abspath(raw))
    if os.name == 'nt':
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) == 4:
            raise ValueError('Output must not use a mapped network drive.')
    for node in (path, *path.parents):
        try:
            info = node.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or (getattr(info, 'st_file_attributes', 0) &
                                       getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)):
            raise ValueError('Output directory must not traverse a symlink or reparse point.')
        if not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError(str(node))
    return path


def validate_output_directory(outdir, input_paths=()):
    """Permit a separate child output directory, never an input-containing one."""
    out = _check_local_directory(outdir)
    resolved = out.resolve()
    for source in input_paths:
        src = Path(source).resolve()
        if src == resolved or resolved in src.parents:
            raise ValueError('Output directory must not contain any input scan; use a separate split folder.')
    out.mkdir(parents=True, exist_ok=True)
    _check_local_directory(out)
    return out


def atomic_write_new(destination, writer):
    """Call writer(temp_path), then atomically publish without replacing files."""
    dest = Path(destination)
    parent = _check_local_directory(dest.parent)
    if os.path.lexists(dest):
        raise FileExistsError('Refusing to overwrite existing output: ' + str(dest))
    fd, temp = tempfile.mkstemp(prefix='.photosplit-', suffix='.tmp', dir=parent)
    os.close(fd)
    try:
        writer(Path(temp))
        with open(temp, 'r+b') as stream:
            os.fsync(stream.fileno())
        # Atomic no-replace semantics, including when a destination appears
        # after the initial check. Neither symlinks nor hardlinks are followed.
        os.link(temp, dest)
    finally:
        try:
            os.unlink(temp)
        except FileNotFoundError:
            pass
    return str(dest)


class OutputWriteError(OSError):
    """A scan failed after some complete files were safely published."""
    def __init__(self, cause, written):
        super().__init__(str(cause))
        self.written = list(written)


def save_images_new(images, source, outdir, fmt, quality):
    if fmt not in ('png', 'jpeg'):
        raise ValueError('Output format must be png or jpeg.')
    if not 1 <= quality <= 100:
        raise ValueError('JPEG quality must be between 1 and 100.')
    directory = validate_output_directory(outdir, [source])
    stem = Path(source).stem
    extension = 'png' if fmt == 'png' else 'jpg'
    targets = [directory / f'{stem}_{i:02d}.{extension}' for i in range(1, len(images) + 1)]
    for target in targets:
        if os.path.lexists(target):
            raise FileExistsError('Refusing to overwrite existing output: ' + str(target))
    written = []
    for image, target in zip(images, targets):
        kwargs = {'format': 'PNG' if fmt == 'png' else 'JPEG'}
        if fmt == 'jpeg':
            kwargs.update(quality=quality, subsampling=0)
        for key in ('icc_profile', 'dpi'):
            if key in image.info:
                kwargs[key] = image.info[key]
        try:
            written.append(atomic_write_new(target, lambda tmp, im=image, kw=kwargs: im.save(tmp, **kw)))
        except Exception as exc:
            if written:
                raise OutputWriteError(exc, written) from exc
            raise
    return written


def copy_original_safe(source, outdir):
    directory = validate_output_directory(outdir, [source])
    return atomic_write_new(directory / Path(source).name,
                            lambda tmp: shutil.copyfile(source, tmp))


def write_manifest(outdir, records):
    directory = validate_output_directory(outdir)
    name = 'photosplit-run-' + uuid.uuid4().hex + '.json'
    payload = {'schema': 1, 'records': records}
    return atomic_write_new(directory / name,
                            lambda tmp: tmp.write_text(json.dumps(payload, indent=2), encoding='utf-8'))
