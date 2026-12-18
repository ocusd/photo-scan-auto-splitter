"""Opt-in rootless Linux/amd64 Podman integration test; synthetic data only.

Run after building the image: python3 tests/container_smoke.py
Not part of unittest discovery; requires Podman, but no host Python packages.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import uuid
import zlib


def synthetic_png(path):
    """Four 450x300 rectangles on a white 1100x850 sheet, using stdlib only."""
    width, height = 1100, 850
    colors = [(45, 100, 160), (150, 60, 65), (65, 140, 70), (150, 100, 45)]
    rows = []
    for y in range(height):
        row = bytearray(b'\xff' * (width * 3))
        for k, color in enumerate(colors):
            x0, y0 = 50 + (k % 2) * 490, 60 + (k // 2) * 340
            if y0 <= y < y0 + 300:
                row[x0 * 3:(x0 + 450) * 3] = bytes(color) * 450
        rows.append(b'\0' + row)

    def chunk(kind, data):
        return (struct.pack('!I', len(data)) + kind + data +
                struct.pack('!I', zlib.crc32(kind + data)))

    path.write_bytes(b'\x89PNG\r\n\x1a\n' +
                     chunk(b'IHDR', struct.pack('!2I5B', width, height, 8, 2, 0, 0, 0)) +
                     chunk(b'IDAT', zlib.compress(b''.join(rows))) + chunk(b'IEND', b''))


PROBE = r'''
import errno, os
from pathlib import Path
assert os.getuid() == 1000 and os.getgid() == 1000
# All probe targets would be writable by this UID without read-only mounts.
assert Path('/home/photosplit').stat().st_uid == os.getuid()
for target in ('/input/write-probe', '/input/scan.png', '/home/photosplit/write-probe'):
    try:
        with open(target, 'ab') as f:
            f.write(b'UNEXPECTED WRITE')
    except OSError as e:
        assert e.errno == errno.EROFS, (target, e)
    else:
        raise AssertionError('Write unexpectedly succeeded: ' + target)
status = Path('/proc/self/status').read_text()
assert 'NoNewPrivs:\t1' in status
caps = next(line.split()[1] for line in status.splitlines() if line.startswith('CapEff:'))
assert int(caps, 16) == 0
assert set(os.listdir('/sys/class/net')) == {'lo'}
a, b = Path('/output/link-probe'), Path('/output/link-probe-2')
a.write_bytes(b'complete')
os.link(a, b)
assert a.stat().st_ino == b.stat().st_ino
a.unlink(); b.unlink()
t = Path('/tmp/temp-probe'); t.write_text('ok'); t.unlink()
print('Mount/isolation/hard-link probes passed')
'''

SNAPSHOT = r'''
import hashlib, json
from pathlib import Path
from PIL import Image
root = Path('/output')
files = sorted(root.glob('scan_*.jpg'))
assert len(files) == 4, [p.name for p in root.iterdir()]
for p in files:
    with Image.open(p) as im:
        im.load()
        assert im.format == 'JPEG'
        assert 448 <= im.width <= 454 and 298 <= im.height <= 304, im.size
assert not list(root.glob('.photosplit-*'))
manifests = sorted(root.glob('photosplit-run-*.json'))
assert len(manifests) in (1, 2), manifests
statuses = []
for p in manifests:
    manifest = json.loads(p.read_text())
    assert manifest['schema'] == 1
    assert len(manifest['records']) == 1
    record = manifest['records'][0]
    assert record['input'] == '/input/scan.png'
    statuses.append(record['status'])
    if record['status'] == 'ok':
        assert sorted(record['outputs']) == [str(p) for p in files]
        assert 'error' not in record
    else:
        assert record['status'] == 'error'
        assert record['outputs'] == []
        assert record['error'].startswith('Refusing to overwrite existing output: /output/scan_')
assert sorted(statuses) == (['ok'] if len(manifests) == 1 else ['error', 'ok']), statuses
print(json.dumps({p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in root.iterdir() if p.is_file()}, sort_keys=True))
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', default='localhost/photosplit:local')
    args = parser.parse_args()
    if os.name != 'posix' or os.getuid() == 0:
        raise SystemExit('Run as a non-root user on Linux with rootless Podman.')

    def command(argv, expected=0):
        result = subprocess.run(argv, text=True, capture_output=True, timeout=240)
        if result.returncode != expected:
            raise AssertionError(f'{argv!r}\nexit={result.returncode}\n{result.stdout}\n{result.stderr}')
        return result.stdout.strip()

    assert command(['podman', 'info', '--format', '{{.Host.Security.Rootless}}']) == 'true'
    with tempfile.TemporaryDirectory(prefix='photosplit-container-') as temp:
        root = Path(temp)
        source, output = root / 'source', root / 'output'
        source.mkdir(); output.mkdir()
        synthetic_png(source / 'scan.png')
        original = (source / 'scan.png').read_bytes()
        volume = 'photosplit-smoke-' + uuid.uuid4().hex
        command(['podman', 'volume', 'create', volume])
        try:
            for target in (str(output), volume):
                # :Z applies only to disposable synthetic data in this test.
                base = ['podman', 'run', '--rm', '--pull=never',
                        '--userns=keep-id:uid=1000,gid=1000', '--network=none',
                        '--cap-drop=all', '--security-opt=no-new-privileges',
                        '--read-only', '--read-only-tmpfs=false',
                        '--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777',
                        '-v', f'{source}:/input:ro,Z', '-v', f'{target}:/output:rw,Z']

                def python(code):
                    return command(base + ['--entrypoint=python', args.image, '-c', code])

                print(python(PROBE))
                command(base + [args.image])  # Test the image's default CMD.
                before = json.loads(python(SNAPSHOT))
                assert len(before) == 5, before  # Four JPGs and one manifest.
                command(base + [args.image], expected=1)  # Collision must be visible.
                after = json.loads(python(SNAPSHOT))
                assert len(after) == 6, after  # New failure manifest, no replacement.
                assert all(after.get(k) == v for k, v in before.items())
                assert (source / 'scan.png').read_bytes() == original
                assert [p.name for p in source.iterdir()] == ['scan.png']
                if target == str(output):
                    assert len(list(output.glob('*.jpg'))) == 4
                    assert all((p.stat().st_uid, p.stat().st_gid) == (os.getuid(), os.getgid())
                               for p in output.iterdir())
                    assert {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                            for p in output.iterdir()} == after
                print(('Bind output' if target == str(output) else 'Named volume') +
                      ': four readable crops; rerun refused; source and existing outputs unchanged')
        finally:
            # Remove only the unique disposable test volume, never a user's volume.
            command(['podman', 'volume', 'rm', volume])
    print('Podman smoke test passed')


if __name__ == '__main__':
    main()
