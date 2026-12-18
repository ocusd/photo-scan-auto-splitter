"""End-to-end GUI smoke tests with generated images and real processing.

Requires a display (Windows desktop or xvfb-run on Linux). Dialog selection is
scripted; no user files or shell-open actions are used.
"""
import gc
import json
from pathlib import Path
import tempfile
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image
import photosplit as ps
from test_photosplit import print_image


class GuiIntegrationTests(unittest.TestCase):
    def tearDown(self):
        gc.collect()

    def run_case(self, review, orientation_mode=None):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            source = folder / 'synthetic.png'
            image = Image.new('RGB', (800, 650), 'white')
            for k in range(4):
                image.paste(print_image(300, 200, k, markers=True),
                            (40 + (k % 2) * 360, 50 + (k // 2) * 280))
            image.save(source)
            before = source.read_bytes()
            output = folder / 'split'
            original_tk = tk.Tk
            roots, errors = [], []
            began = [False]
            reviewed = [False]
            deadline = time.monotonic() + 25

            def descendants(widget):
                for child in widget.winfo_children():
                    yield child
                    yield from descendants(child)

            class Root(original_tk):
                def __init__(self):
                    super().__init__()
                    roots.append(self)
                    self.withdraw()
                    self.after(20, tick)

                def destroy(self):
                    for timer in self.tk.call('after', 'info'):
                        self.after_cancel(timer)
                    super().destroy()

            def close():
                root = roots[0]
                root.tk.call(root.protocol('WM_DELETE_WINDOW'))

            def tick():
                root = roots[0]
                try:
                    widgets = list(descendants(root))
                    buttons = {str(w['text']): w for w in widgets if isinstance(w, ttk.Button)}
                    if time.monotonic() > deadline:
                        raise AssertionError('End-to-end GUI timed out')
                    if not began[0]:
                        buttons['Add images...'].invoke()
                        checks = [w for w in widgets if isinstance(w, ttk.Checkbutton)]
                        if orientation_mode:
                            root.setvar(checks[0]['variable'], True)
                        if review:
                            root.setvar(checks[1]['variable'], True)
                        buttons['Split photos'].invoke()
                        began[0] = True
                    elif review and not reviewed[0] and 'OK - split with this mask' in buttons:
                        buttons['OK - split with this mask'].invoke()
                        reviewed[0] = True
                    elif str(buttons['Split photos']['state']) == 'normal':
                        status = next(w for w in widgets if isinstance(w, ttk.Label) and w['textvariable'])
                        text = root.getvar(status['textvariable'])
                        if orientation_mode == 'uncertain':
                            self.assertIn('orientation uncertain for 4 photo(s)', text)
                        else:
                            self.assertNotIn('Errors:', text)
                        self.assertIn('4 photos saved', text)
                        self.assertEqual(reviewed[0], review)
                        close()
                        return
                    root.after(20, tick)
                except BaseException as exc:
                    errors.append(exc)
                    close()

            with patch.object(tk, 'Tk', Root), \
                 patch.object(filedialog, 'askopenfilenames', return_value=(str(source),)), \
                 patch.object(messagebox, 'askyesno', return_value=True):
                self.assertEqual(ps.run_gui(), 0)
            if errors:
                raise errors[0]
            paths = list(output.glob('*.png'))
            self.assertEqual(len(paths), 4)
            for path in paths:
                with Image.open(path) as saved:
                    self.assertGreaterEqual(saved.width * saved.height, .97 * 300 * 200)
                    saved.verify()
            manifests = list(output.glob('photosplit-run-*.json'))
            self.assertEqual(len(manifests), 1)
            manifest = json.loads(manifests[0].read_text(encoding='utf-8'))
            self.assertEqual(manifest['records'][0]['status'], 'ok')
            self.assertEqual(len(manifest['records'][0]['outputs']), 4)
            if orientation_mode:
                record = manifest['records'][0]
                self.assertEqual(len(record['orientation']), 4)
                self.assertEqual(record['orientation_review_required'], orientation_mode == 'uncertain')
                for item in record['orientation']:
                    self.assertEqual(item['applied_correction_ccw_deg'],
                                     0 if orientation_mode == 'uncertain' else 90)
                    with Image.open(item['output']) as saved:
                        self.assertEqual(saved.size, (300, 200) if orientation_mode == 'uncertain' else (200, 300))
            self.assertEqual(source.read_bytes(), before)

    def test_automatic_gui_saves_real_images(self):
        self.run_case(False)

    def test_mask_review_gui_saves_real_images(self):
        self.run_case(True)

    def test_gui_orientation_saves_rotation_decisions(self):
        backend = SimpleNamespace(predict=lambda image: SimpleNamespace(angle_cw=90, confidence=.95, abstain=False))
        with patch('orientation._get_backend', return_value=backend):
            self.run_case(False, orientation_mode='accepted')

    def test_gui_orientation_abstention_is_visible(self):
        backend = SimpleNamespace(predict=lambda image: SimpleNamespace(angle_cw=90, confidence=.4, abstain=True))
        with patch('orientation._get_backend', return_value=backend):
            self.run_case(False, orientation_mode='uncertain')


if __name__ == '__main__':
    unittest.main()
