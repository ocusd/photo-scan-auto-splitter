"""Opt-in actual-model CLI smoke under rootless offline Podman; synthetic images only."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

from container_smoke import PROBE, synthetic_png


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', default='localhost/photosplit:orientation')
    args = parser.parse_args()
    if os.name != 'posix' or os.getuid() == 0:
        raise SystemExit('Requires non-root Linux and rootless Podman')
    with tempfile.TemporaryDirectory(prefix='photosplit-orientation-') as tmp:
        root = Path(tmp)
        source, output = root / 'source', root / 'output'
        source.mkdir(); output.mkdir()
        synthetic_png(source / 'scan.png')
        before = (source / 'scan.png').read_bytes()
        base = ['podman', 'run', '--rm', '--pull=never',
                '--userns=keep-id:uid=1000,gid=1000', '--network=none',
                '--cap-drop=all', '--security-opt=no-new-privileges',
                '--read-only', '--read-only-tmpfs=false',
                '--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777',
                '-v', f'{source}:/input:ro,Z', '-v', f'{output}:/output:rw,Z']

        def run(extra, codes=(0,)):
            result = subprocess.run(base + extra, text=True, capture_output=True, timeout=240)
            assert result.returncode in codes, (result.returncode, result.stdout, result.stderr)
            print(result.stdout, end='', flush=True)
            return result

        run(['--entrypoint=python', args.image, '-c', PROBE])
        run(['--entrypoint=python', args.image, '-c',
             "import orientation,sys; r=orientation.preflight(); assert r['available'],r; "
             "assert 'huggingface_hub' not in sys.modules; print('Offline local model preflight passed')"])
        result = run([args.image], codes=(0, 1))  # Default CMD includes --rotate.
        manifests = list(output.glob('photosplit-run-*.json'))
        assert len(manifests) == 1
        payload = json.loads(manifests[0].read_text())
        assert payload['schema'] == 1 and len(payload['records']) == 1
        record = payload['records'][0]
        assert record['status'] == 'ok' and len(record['outputs']) == 4, record
        decisions = record['orientation']
        assert len(decisions) == 4
        for item in decisions:
            assert item['output'] in record['outputs']
            assert item['backend'] == 'rightwayup-1.0.0-max-int8'
            assert item['reason'] not in ('backend_unavailable', 'prediction_failed')
            assert item['confidence'] is not None and 0 <= item['confidence'] <= 1
            assert item['applied_correction_ccw_deg'] in (0, 90, 180, 270)
            if item['abstained']:
                assert item['applied_correction_ccw_deg'] == 0
        uncertain = any(item['abstained'] for item in decisions)
        assert record['orientation_review_required'] == uncertain
        assert result.returncode == (1 if uncertain else 0)
        run(['--entrypoint=python', args.image, '-c',
             "from pathlib import Path; from PIL import Image; "
             "files=list(Path('/output').glob('*.jpg')); assert len(files)==4; "
             "images=[Image.open(p) for p in files]; "
             "assert all(sorted(im.size)==[300,450] for im in images); "
             "[im.load() for im in images]; print('Four valid quarter-turn crops')"])
        hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in output.iterdir()}
        run([args.image], codes=(1,))
        assert all(hashlib.sha256((output / name).read_bytes()).hexdigest() == sha
                   for name, sha in hashes.items())
        assert (source / 'scan.png').read_bytes() == before
        assert all((p.stat().st_uid, p.stat().st_gid) == (os.getuid(), os.getgid()) for p in output.iterdir())
        assert not list(output.glob('.photosplit-*'))
    print('Offline actual-model orientation container smoke passed')


if __name__ == '__main__':
    main()
