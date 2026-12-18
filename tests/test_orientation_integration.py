"""Synthetic application integration; model inference is stubbed, never downloaded."""
import argparse
import contextlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw
import orientation
import photosplit as ps
from safe_output import OutputWriteError


class OrientationIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'scan.png'
        image = Image.new('RGB', (400, 300), 'white')
        ImageDraw.Draw(image).rectangle((50, 50, 349, 249), fill=(60, 80, 120))
        image.save(self.source)
        self.out = self.root / 'output'
        self.args = argparse.Namespace(inputs=[str(self.source)], out=str(self.out),
                                       format='png', quality=95, tolerance=16, rotate=True)

    def cli(self):
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            code = ps.run_cli(self.args)
        records = json.loads(next(self.out.glob('photosplit-run-*.json')).read_text())['records']
        return code, stream.getvalue(), records

    def test_missing_model_fails_explicitly_without_crops(self):
        with patch.object(orientation, 'preflight', return_value={'available': False, 'reason': 'missing model'}):
            code, text, records = self.cli()
        self.assertEqual(code, 1)
        self.assertIn('missing model', text)
        self.assertEqual(records[0]['status'], 'error')
        self.assertEqual(records[0]['outputs'], [])
        self.assertFalse(list(self.out.glob('*.png')))

    def test_successful_rotation_and_manifest(self):
        backend = SimpleNamespace(predict=lambda image: SimpleNamespace(angle_cw=90, confidence=.95, abstain=False))
        with patch.object(orientation, '_get_backend', return_value=backend):
            code, text, records = self.cli()
        self.assertEqual(code, 0)
        item = records[0]['orientation'][0]
        self.assertEqual(item['applied_correction_ccw_deg'], 90)
        self.assertEqual(item['output'], records[0]['outputs'][0])
        self.assertFalse(records[0]['orientation_review_required'])
        with Image.open(item['output']) as im:
            self.assertEqual(im.size, (200, 300))

    def test_abstention_saves_unchanged_and_signals_review(self):
        backend = SimpleNamespace(predict=lambda image: SimpleNamespace(angle_cw=90, confidence=.4, abstain=True))
        with patch.object(orientation, '_get_backend', return_value=backend):
            code, text, records = self.cli()
        self.assertEqual(code, 1)
        self.assertIn('REVIEW REQUIRED: orientation uncertain', text)
        self.assertEqual(records[0]['status'], 'ok')  # Crop saving succeeded.
        self.assertTrue(records[0]['orientation_review_required'])
        item = records[0]['orientation'][0]
        self.assertTrue(item['abstained'])
        self.assertEqual(item['applied_correction_ccw_deg'], 0)
        with Image.open(item['output']) as im:
            self.assertEqual(im.size, (300, 200))

    def test_disabled_feature_never_loads_backend(self):
        self.args.rotate = False
        with patch.object(orientation, '_get_backend', side_effect=AssertionError('must not load')):
            code, _, records = self.cli()
        self.assertEqual(code, 0)
        self.assertNotIn('orientation', records[0])

    def test_partial_write_decisions_only_cover_committed_outputs(self):
        images = [Image.new('RGB', (20, 30)) for _ in range(2)]
        for image in images:
            image.info['photosplit_orientation'] = {'abstained': False, 'applied_correction_ccw_deg': 90}
        failure = OutputWriteError(OSError('synthetic write failure'), ['committed.png'])
        with patch.object(ps, 'extract_parts', return_value=images), \
                patch.object(ps, 'save_images_new', side_effect=failure):
            with self.assertRaises(OutputWriteError) as error:
                ps.process_state({'path': str(self.source)}, None, self.out, 'png', 95, True)
        record = {}
        ps._record_orientation(record, error.exception.written)
        self.assertEqual(len(record['orientation']), 1)
        self.assertEqual(record['orientation'][0]['output'], 'committed.png')


if __name__ == '__main__':
    unittest.main()
