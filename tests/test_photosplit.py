"""Synthetic regression tests: no personal photos or external downloads."""
import argparse
import contextlib
import io
import json
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import numpy as np
from PIL import Image, ImageDraw
import photosplit as ps
from safe_output import (atomic_write_new, copy_original_safe, save_images_new,
                         validate_output_directory)


def print_image(w=450, h=300, k=0, markers=False, pale=False):
    y, x = np.mgrid[:h, :w]
    colors = [(45, 100, 160), (150, 60, 65), (65, 140, 70), (150, 100, 45)]
    a = np.empty((h, w, 3), np.uint8)
    for c, v in enumerate(colors[k % 4]):
        a[:, :, c] = np.clip(v + 15 * np.sin(x / 31) + 12 * np.cos(y / 23), 0, 255)
    if pale:
        a[:] = np.clip(246 + 2 * np.sin(x[:, :, None] / 25), 0, 255)
    im = Image.fromarray(a)
    if markers:
        d = ImageDraw.Draw(im)
        for xx, yy in ((12, 12), (w - 24, 12), (12, h - 24), (w - 24, h - 24)):
            d.rectangle((xx, yy, xx + 10, yy + 10), fill=(255, 0, 255))
    return im


class FixtureTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.inputs = self.root / 'inputs'
        self.inputs.mkdir()
        self.out = self.root / 'output'
        self.out.mkdir()

    def scan(self, name='scan.png', prints=None, size=(1100, 850), background='white'):
        im = Image.new('RGB', size, background)
        if prints is None:
            prints = [(print_image(k=k), (50 + (k % 2) * 490, 60 + (k // 2) * 340)) for k in range(4)]
        for photo, point in prints:
            im.paste(photo, point)
        path = self.inputs / name
        im.save(path)
        return path


class CropTests(FixtureTest):
    def test_rectangle_refinement_applies_inset_once(self):
        pts = np.array([[0., 0.], [449., 0.], [449., 299.], [0., 299.]])
        q = ps._refine(pts, pts, 4)
        self.assertAlmostEqual(q[:, 0].max() - q[:, 0].min(), 442)
        self.assertAlmostEqual(q[:, 1].max() - q[:, 1].min(), 292)

    def test_separated_prints_preserve_size_and_edge_markers(self):
        path = self.scan(prints=[(print_image(k=k, markers=True),
                                 (50 + (k % 2) * 490, 60 + (k // 2) * 340)) for k in range(4)])
        before = path.read_bytes()
        pieces = ps.split_scan(path)
        self.assertEqual(len(pieces), 4)
        for im in pieces:
            self.assertGreaterEqual(im.width * im.height, 0.98 * 450 * 300)
            self.assertLessEqual(im.width * im.height, 1.06 * 450 * 300)
            a = np.asarray(im)
            magenta = (a[:, :, 0] > 220) & (a[:, :, 1] < 40) & (a[:, :, 2] > 220)
            self.assertGreaterEqual(int(magenta.sum()), 350)
        self.assertEqual(path.read_bytes(), before)

    def test_mixed_aspect_ratios(self):
        path = self.scan(size=(1100, 1000), prints=[(print_image(), (40, 40)),
                         (print_image(260, 420, 1), (600, 40)),
                         (print_image(360, 360, 2), (50, 540))])
        out = ps.split_scan(path)
        self.assertEqual(len(out), 3)
        self.assertTrue(any(im.height > im.width * 1.4 for im in out))
        self.assertTrue(any(abs(im.width - im.height) < 5 for im in out))

    def test_touching_grid_with_color_boundaries(self):
        path = self.scan(prints=[(print_image(k=k), (50 + (k % 2) * 450, 60 + (k // 2) * 300)) for k in range(4)])
        self.assertEqual(len(ps.split_scan(path)), 4)

    def test_pale_print_is_not_discarded_as_blank(self):
        path = self.scan(prints=[(print_image(650, 440, pale=True), (100, 100))])
        for tol in (16, 20):
            self.assertEqual(len(ps.split_scan(path, tol=tol)), 1)

    def test_small_print_below_one_percent_is_kept(self):
        path = self.scan(size=(1200, 1200), prints=[(print_image(500, 350), (60, 60)),
                          (print_image(110, 125, 2), (850, 850))])
        self.assertEqual(len(ps.split_scan(path)), 2)

    def test_blank_scan_has_no_outputs(self):
        self.assertEqual(ps.split_scan(self.scan(prints=[])), [])

    def test_ten_degree_print_is_deskewed(self):
        im = print_image(600, 400, markers=True).rotate(10, expand=True, fillcolor='white',
                                                     resample=Image.Resampling.BICUBIC)
        path = self.scan(size=(1000, 850), prints=[(im, ((1000 - im.width) // 2, (850 - im.height) // 2))])
        out = ps.split_scan(path)
        self.assertEqual(len(out), 1)
        self.assertLess(abs(out[0].width - 600), 15)
        self.assertLess(abs(out[0].height - 400), 15)
        self.assertLess(float((np.asarray(out[0]) > 235).all(2).mean()), 0.03)

    def test_border_helper_is_symmetric(self):
        im = Image.new('RGB', (800, 600), (60, 80, 110))
        ImageDraw.Draw(im).rectangle((80, 0, 99, 599), fill='white')
        left = ps._border_trim(im)
        right = ps._border_trim(im.transpose(Image.Transpose.FLIP_LEFT_RIGHT))
        self.assertEqual(left.size, (720, 600))
        self.assertEqual(left.size, right.size)

    def test_border_heuristic_not_used_in_extraction(self):
        with mock.patch.object(ps, '_border_trim', side_effect=AssertionError('must not run')):
            self.assertEqual(len(ps.split_scan(self.scan())), 4)

    def test_color_profile_and_dpi_survive_extraction(self):
        path = self.scan()
        st = ps.analyze_scan(path)
        st['im'].info.update(icc_profile=b'test-profile', dpi=(300, 300))
        for out in ps.extract_parts(st):
            self.assertEqual(out.info['icc_profile'], b'test-profile')
            self.assertEqual(out.info['dpi'], (300, 300))


class OutputTests(FixtureTest):
    def test_atomic_write_refuses_existing_file(self):
        p = self.out / 'existing.bin'; p.write_bytes(b'original')
        with self.assertRaises(FileExistsError):
            atomic_write_new(p, lambda tmp: tmp.write_bytes(b'replacement'))
        self.assertEqual(p.read_bytes(), b'original')

    def test_atomic_write_failure_has_no_final_or_temp_file(self):
        p = self.out / 'bad.bin'
        def fail(tmp):
            tmp.write_bytes(b'partial')
            raise OSError('synthetic disk failure')
        with self.assertRaises(OSError): atomic_write_new(p, fail)
        self.assertEqual(list(self.out.iterdir()), [])

    def test_atomic_write_racing_destination_is_not_replaced(self):
        p = self.out / 'race.bin'
        def writer(tmp):
            tmp.write_bytes(b'new')
            p.write_bytes(b'other writer')
        with self.assertRaises(FileExistsError): atomic_write_new(p, writer)
        self.assertEqual(p.read_bytes(), b'other writer')
        self.assertEqual(len(list(self.out.iterdir())), 1)

    def test_atomic_write_success(self):
        p = self.out / 'ok.bin'
        atomic_write_new(p, lambda tmp: tmp.write_bytes(b'complete'))
        self.assertEqual(p.read_bytes(), b'complete')
        self.assertEqual(len(list(self.out.iterdir())), 1)

    def test_same_basename_never_overwrites(self):
        a = self.scan(name='same.jpg')
        b = self.scan(name='same.png')
        first = ps.process_file(a, self.out, 'jpeg', 95, 16, False)
        before = {p: Path(p).read_bytes() for p in first}
        with self.assertRaises(FileExistsError): ps.process_file(b, self.out, 'jpeg', 95, 16, False)
        self.assertEqual(before, {p: Path(p).read_bytes() for p in first})

    def test_overlap_rejected_before_writing(self):
        p = self.scan()
        original = p.read_bytes()
        with self.assertRaises(ValueError): ps.process_file(p, self.inputs, 'png', 95, 16, False)
        self.assertEqual(p.read_bytes(), original)
        self.assertEqual(len(list(self.inputs.iterdir())), 1)

    def test_output_parent_of_input_rejected(self):
        with self.assertRaises(ValueError): validate_output_directory(self.root, [self.inputs / 'scan.jpg'])

    def test_separate_split_subdirectory_allowed(self):
        p = self.scan()
        self.assertEqual(validate_output_directory(self.inputs / 'split', [p]), self.inputs / 'split')

    def test_original_copy_refuses_collision(self):
        p = self.scan()
        copy_original_safe(p, self.out)
        before = (self.out / p.name).read_bytes()
        with self.assertRaises(FileExistsError): copy_original_safe(p, self.out)
        self.assertEqual((self.out / p.name).read_bytes(), before)

    def test_preflight_all_crop_targets(self):
        p = self.scan()
        (self.out / 'scan_02.png').write_bytes(b'keep')
        with self.assertRaises(FileExistsError):
            save_images_new([print_image(), print_image()], p, self.out, 'png', 95)
        self.assertFalse((self.out / 'scan_01.png').exists())

    def test_jpeg_output_and_metadata(self):
        p = self.scan(); image = print_image(); image.info['dpi'] = (300, 300)
        paths = save_images_new([image], p, self.out, 'jpeg', 95)
        with Image.open(paths[0]) as out:
            self.assertEqual(out.format, 'JPEG'); self.assertEqual(out.info['dpi'], (300, 300))

    def test_existing_file_not_opened_as_folder(self):
        p = self.out / 'not-a-folder.exe'; p.write_bytes(b'not executable')
        with self.assertRaises(ValueError): ps.open_folder(p)

    def test_unsupported_atomic_publish_fails_closed(self):
        p = self.out / 'unsupported.bin'
        with mock.patch('safe_output.os.link', side_effect=OSError('unsupported filesystem')):
            with self.assertRaises(OSError):
                atomic_write_new(p, lambda tmp: tmp.write_bytes(b'new'))
        self.assertEqual(list(self.out.iterdir()), [])

    def test_partial_scan_failure_reports_completed_files(self):
        from safe_output import OutputWriteError
        p = self.scan()
        bad = mock.Mock()
        bad.info = {}
        bad.save.side_effect = OSError('disk full')
        with self.assertRaises(OutputWriteError) as error:
            save_images_new([print_image(), bad], p, self.out, 'png', 95)
        self.assertEqual(error.exception.written, [str(self.out / 'scan_01.png')])
        self.assertEqual(len(list(self.out.iterdir())), 1)
        with Image.open(error.exception.written[0]) as image:
            image.verify()

    def test_existing_hardlink_output_does_not_change_original(self):
        original = self.inputs / 'original.bin'
        original.write_bytes(b'keep original')
        target = self.out / 'linked.bin'
        os.link(original, target)
        with self.assertRaises(FileExistsError):
            atomic_write_new(target, lambda tmp: tmp.write_bytes(b'bad'))
        self.assertEqual(original.read_bytes(), b'keep original')

    def test_network_output_rejected(self):
        with self.assertRaises(ValueError): validate_output_directory(r'\\\\server\\share\\output')

    def test_bad_quality_rejected(self):
        with self.assertRaises(ValueError): save_images_new([], self.inputs / 'a.jpg', self.out, 'jpeg', 101)


class InputAndCliTests(FixtureTest):
    def cli(self, inputs):
        a = argparse.Namespace(inputs=inputs, out=str(self.out), format='jpeg', quality=95,
                               tolerance=16, rotate=False)
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream): result = ps.run_cli(a)
        return result, stream.getvalue()

    def test_corrupt_input_nonzero_and_manifest(self):
        p = self.inputs / 'bad.jpg'; p.write_bytes(b'not an image')
        result, log = self.cli([str(p)])
        self.assertEqual(result, 1); self.assertIn('ERROR', log)
        manifest = json.loads(next(self.out.glob('photosplit-run-*.json')).read_text())
        self.assertEqual(manifest['records'][0]['status'], 'error')

    def test_missing_explicit_input_is_error(self):
        result, log = self.cli([str(self.inputs / 'missing.jpg')])
        self.assertEqual(result, 1); self.assertIn('ERROR', log)

    def test_zero_photos_requires_review(self):
        result, log = self.cli([str(self.scan(prints=[]))])
        self.assertEqual(result, 1); self.assertIn('REVIEW REQUIRED', log)

    def test_success_batch_returns_zero(self):
        result, log = self.cli([str(self.scan())])
        self.assertEqual(result, 0); self.assertIn('4 photos', log)

    def test_duplicate_inputs_are_deduplicated(self):
        p = str(self.scan())
        self.assertEqual(ps.collect_inputs([p, p]), [p])

    def test_multiframe_input_not_silently_truncated(self):
        p = self.inputs / 'pages.tiff'
        Image.new('RGB', (50, 50)).save(p, save_all=True, append_images=[Image.new('RGB', (50, 50))])
        with self.assertRaisesRegex(ValueError, 'Multi-frame'): ps.analyze_scan(p)

    def test_pixel_limit_before_processing(self):
        path = self.scan()
        with mock.patch.object(ps, 'MAX_INPUT_PIXELS', 100):
            with self.assertRaisesRegex(ValueError, 'pixel limit'): ps.analyze_scan(path)
        self.assertIsNotNone(Image.MAX_IMAGE_PIXELS)

    def test_invalid_tolerance_rejected(self):
        for tol in (-1, math.inf, math.nan, 500):
            with self.subTest(tol=tol), self.assertRaises(ValueError): ps.analyze_scan('unused', tol=tol)

    def test_analysis_size_bounded(self):
        for size in (0, 10000):
            with self.assertRaises(ValueError): ps.analyze_scan('unused', maxdim=size)


if __name__ == '__main__':
    unittest.main()
