"""Synthetic equivalents of tight margins and interrupted scanner gutters.

No pixels, crops, thumbnails or hashes from personal photographs belong here.
"""
from pathlib import Path
import tempfile
import unittest

import numpy as np
from PIL import Image, ImageDraw
import photosplit as ps


class TightLayoutTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'synthetic.png'

    def sheet(self, background=(255, 255, 255), bridge=False):
        im = Image.new('RGB', (1000, 1414), background)
        d = ImageDraw.Draw(im)
        for k, color in enumerate(((60, 80, 110), (130, 50, 60),
                                    (50, 120, 60), (140, 100, 30))):
            x, y = 10 + (k % 2) * 498, 10 + (k // 2) * 705
            d.rectangle((x, y, x + 481, y + 688), fill=color)
            # Strong scene edges must not be mistaken for paper borders.
            d.rectangle((x + 8, y + 260, x + 473, y + 450), fill=(160, 180, 200))
            for xx, yy in ((x + 10, y + 10), (x + 459, y + 10),
                           (x + 10, y + 666), (x + 459, y + 666)):
                d.rectangle((xx, yy, xx + 10, yy + 10), fill=(255, 0, 255))
        if bridge:
            d.rectangle((485, 380, 515, 389), fill=(90, 90, 90))
        im.save(self.path)
        return im

    def assert_four_preserved(self):
        outputs = ps.split_scan(self.path)
        self.assertEqual(len(outputs), 4)
        for im in outputs:
            self.assertGreaterEqual(im.width, 480)
            self.assertLess(im.width, 510)
            self.assertGreaterEqual(im.height, 687)
            self.assertLess(im.height, 700)
            a = np.asarray(im)
            magenta = (a[:, :, 0] > 220) & (a[:, :, 1] < 40) & (a[:, :, 2] > 220)
            self.assertGreaterEqual(int(magenta.sum()), 350)

    def test_tight_white_margins_preserve_four_complete_prints(self):
        self.sheet()
        st = ps.analyze_scan(self.path)
        np.testing.assert_array_equal(st['bg'], (255, 255, 255))
        self.assert_four_preserved()

    def test_tight_dark_scanner_background(self):
        self.sheet(background=(12, 18, 24))
        st = ps.analyze_scan(self.path)
        np.testing.assert_array_equal(st['bg'], (12, 18, 24))
        self.assert_four_preserved()

    def test_tiny_bridge_in_gutter_does_not_merge_or_slice_photos(self):
        self.sheet(bridge=True)
        before = self.path.read_bytes()
        self.assert_four_preserved()
        self.assertEqual(before, self.path.read_bytes())

    def test_jpeg_tight_layout(self):
        im = self.sheet(bridge=True)
        self.path = self.path.with_suffix('.jpg')
        im.save(self.path, quality=90, subsampling=0)
        self.assert_four_preserved()

    def test_internal_white_band_with_photo_rim_is_not_a_gutter(self):
        im = Image.new('RGB', (1000, 1000), 'white')
        d = ImageDraw.Draw(im)
        d.rectangle((100, 100, 899, 899), fill=(50, 90, 130))
        d.rectangle((460, 140, 530, 859), fill='white')
        for rotation in (Image.Transpose.ROTATE_90, Image.Transpose.ROTATE_180):
            im.transpose(rotation).save(self.path)
            outputs = ps.split_scan(self.path)
            self.assertEqual(len(outputs), 1)
            self.assertEqual(outputs[0].size, (800, 800))

    def test_gutter_repair_does_not_trim_outer_edges_or_clear_wide_content(self):
        m = np.zeros((500, 500), bool)
        m[20:480, 10:240] = True
        m[20:480, 260:490] = True
        m[200:240, 240:260] = True  # 8% occupied, not a tiny bridge.
        np.testing.assert_array_equal(ps._separate_sparse_gutters(m), m)

    def test_gutter_repair_leaves_original_mask_unchanged(self):
        m = np.zeros((500, 500), bool)
        m[20:480, 10:240] = True
        m[20:480, 260:490] = True
        m[250:255, 240:260] = True
        original = m.copy()
        repaired = ps._separate_sparse_gutters(m)
        np.testing.assert_array_equal(m, original)
        self.assertFalse(repaired[:, 248:251].any())
        self.assertTrue(repaired[250, 245])  # Not wholesale strip deletion.


if __name__ == '__main__':
    unittest.main()
