"""Synthetic real-Tk lifecycle tests against the integrated run_gui source.
Run: python -m unittest discover -s tests -v
"""
import ast
import gc
import math
import os
from pathlib import Path
import queue
import tempfile
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SOURCE_FILE = Path(__file__).resolve().parents[1] / 'photosplit.py'
MODULE_SOURCE = SOURCE_FILE.read_text(encoding='utf-8')
GUI_NODE = next(n for n in ast.parse(MODULE_SOURCE).body if isinstance(n, ast.FunctionDef) and n.name == 'run_gui')
SOURCE = ast.get_source_segment(MODULE_SOURCE, GUI_NODE)
HELPER_NODE = next(n for n in ast.parse(MODULE_SOURCE).body
                   if isinstance(n, ast.FunctionDef) and n.name == '_record_orientation')
HELPER_SOURCE = ast.get_source_segment(MODULE_SOURCE, HELPER_NODE)

class GuiTests(unittest.TestCase):
    def tearDown(self):
        # Destroyed Tk graphs from an earlier test must not be collected by
        # the next test's image worker thread.
        gc.collect()

    def scenario(self, mode):
        owner = threading.get_ident()
        calls, opened, threads, validations, failures = [], [], [], [], []
        captured_records = []
        gate = threading.Event()
        started = threading.Event()
        worker_returned = threading.Event()
        poll_fault = [False]
        stage = [0]
        roots = []
        real_tk = tk.Tk
        original_get = tk.Variable.get
        original_bool_get = tk.BooleanVar.get
        original_set = tk.Variable.set
        original_configure = tk.Misc.configure

        def assert_main():
            self.assertEqual(owner, threading.get_ident(), 'Tk accessed outside main thread')

        def guarded_get(var):
            assert_main()
            return original_get(var)

        def guarded_bool(var):
            assert_main()
            return original_bool_get(var)

        def guarded_set(var, value):
            assert_main()
            return original_set(var, value)

        def guarded_configure(widget, *args, **kwargs):
            assert_main()
            return original_configure(widget, *args, **kwargs)

        def descendants(widget):
            for child in widget.winfo_children():
                yield child
                yield from descendants(child)

        class Thread(threading.Thread):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                threads.append(self)
            def run(self):
                super().run()
                if mode == 'done_alive':
                    worker_returned.set()
                    gate.wait(5)

        class TestQueue(queue.Queue):
            def get_nowait(self):
                if mode == 'poll_exception' and started.is_set() and not poll_fault[0]:
                    poll_fault[0] = True
                    raise ValueError('synthetic polling failure')
                return super().get_nowait()

        with tempfile.TemporaryDirectory(prefix='gui-synthetic-', dir=Path(__file__).parent) as temporary:
            base = Path(temporary)
            inputs = (str(base / 'input' / 'synthetic1.png'), str(base / 'input' / 'synthetic2.png'))
            output = str(base / 'output')
            # Input names are deliberately nonexistent: no image is opened.
            def validate(directory, paths):
                validations.append((directory, tuple(paths)))
                if mode == 'validation_reject':
                    raise ValueError('synthetic unsafe output rejected')

            def analyze(path, tol):
                self.assertNotEqual(owner, threading.get_ident())
                calls.append(('analyze', path, tol))
                started.set()
                if mode in ('immutable', 'close_analyze', 'cancel_analyze') and path == inputs[0]:
                    if not gate.wait(5):
                        raise RuntimeError('test gate timeout')
                if mode == 'analyze_error':
                    raise ValueError('synthetic analysis failure')
                return {'path': path, 'mask': 'synthetic-mask'}

            def decision_paths(paths):
                class Paths(list):
                    pass
                result = Paths(paths)
                result.orientation = [{'output': path, 'abstained': True,
                                       'applied_correction_ccw_deg': 0,
                                       'reason': 'upstream_abstained'} for path in paths]
                return result

            def process(st, mask, directory, fmt, quality, rotate):
                self.assertNotEqual(owner, threading.get_ident())
                calls.append(('process', st['path'], directory, fmt, quality, rotate))
                if mode in ('partial_write', 'orientation_partial'):
                    exc = OSError('synthetic later crop save failure')
                    exc.written = ['committed-crop-1', 'committed-crop-2']
                    if mode == 'orientation_partial':
                        exc.written = decision_paths(exc.written)
                    raise exc
                if mode in ('cancel_write', 'close_write'):
                    started.set()
                    if not gate.wait(5):
                        raise RuntimeError('test gate timeout')
                if mode == 'orientation_copy_error':
                    return decision_paths(['synthetic-result'])
                return ['synthetic-result']

            def copy(path, directory):
                self.assertNotEqual(owner, threading.get_ident())
                calls.append(('copy', path, directory))
                if mode in ('copy_error', 'orientation_copy_error'):
                    raise ValueError('synthetic copy failure')

            def editor(root, state):
                assert_main()
                calls.append(('review', state['path']))
                if mode == 'review_exception':
                    tk.Toplevel(root)
                    raise ValueError('synthetic editor failure')
                if mode in ('review_callback', 'close_review'):
                    top = tk.Toplevel(root)
                    def callback():
                        if mode == 'review_callback':
                            raise ValueError('synthetic editor callback failure')
                        root.tk.call(root.protocol('WM_DELETE_WINDOW'))
                    root.after(15, callback)
                    top.wait_window()
                    return 'ok', 'edited'
                if mode == 'review_skip':
                    return 'skip', None
                if mode == 'review_invalid':
                    return 'unknown', None
                return 'ok', 'edited'

            class Root(real_tk):
                def __init__(self):
                    super().__init__()
                    roots.append(self)
                    self.withdraw()
                    self.after(10, lambda: safely(setup))
                def destroy(self):
                    if any(t.is_alive() for t in threads):
                        failures.append(AssertionError('root destroyed while worker alive'))
                    # Cancel test-controller timers that otherwise outlive a root.
                    for timer in self.tk.call('after', 'info'):
                        self.after_cancel(timer)
                    super().destroy()

            def close():
                roots[0].tk.call(roots[0].protocol('WM_DELETE_WINDOW'))

            def safely(fn):
                try:
                    fn()
                except BaseException as exc:
                    failures.append(exc)
                    gate.set()
                    close()

            controls = {}
            def status():
                return roots[0].getvar(controls['status']['textvariable'])
            def setvalue(key, value):
                roots[0].setvar(controls[key]['textvariable'], value)
            def setcheck(index, value):
                roots[0].setvar(controls['checks'][index]['variable'], value)

            def setup():
                root = roots[0]
                widgets = list(descendants(root))
                buttons = {str(w['text']): w for w in widgets if isinstance(w, ttk.Button)}
                controls.update(buttons)
                controls['out'] = next(w for w in widgets if type(w) is ttk.Entry)
                controls['tol'] = next(w for w in widgets if isinstance(w, ttk.Spinbox))
                controls['fmt'] = next(w for w in widgets if isinstance(w, ttk.Combobox))
                controls['checks'] = [w for w in widgets if isinstance(w, ttk.Checkbutton)]
                controls['status'] = next(w for w in widgets if isinstance(w, ttk.Label) and w['textvariable'])
                controls['Add images...'].invoke()
                setvalue('out', output)
                if mode.startswith('review_') or mode in ('close_review', 'poll_exception'):
                    setcheck(1, True)
                if mode in ('immutable', 'copy_error', 'orientation_copy_error'):
                    setcheck(3, True)
                if mode.startswith('orientation_'):
                    setcheck(0, True)
                if mode == 'invalid':
                    for invalid in ('', 'garbage', 'nan', 'inf', '-1', '441.8'):
                        setvalue('tol', invalid)
                        controls['Split photos'].invoke()
                        self.assertIn('Cannot start:', status())
                        self.assertFalse(threads)
                        self.assertFalse(Path(output).exists())
                    setvalue('tol', '20')
                if mode == 'boundaries':
                    setvalue('tol', '441.7')
                if mode == 'minimum':
                    setvalue('tol', '0')
                controls['Split photos'].invoke()
                if mode == 'validation_reject':
                    self.assertIn('unsafe output rejected', status())
                    self.assertFalse(threads)
                    self.assertFalse(Path(output).exists())
                    close()
                    return
                root.after(15, lambda: safely(tick))

            deadline = time.monotonic() + 9
            def tick():
                root = roots[0]
                if time.monotonic() > deadline:
                    raise AssertionError('GUI scenario timed out: ' + mode)
                if mode == 'done_alive' and worker_returned.is_set() and stage[0] == 0:
                    self.assertTrue(threads[0].is_alive())
                    self.assertEqual(str(controls['Split photos']['state']), 'disabled')
                    self.assertEqual(str(controls['Open output folder']['state']), 'disabled')
                    close()
                    self.assertTrue(root.winfo_exists())
                    root.after(180, gate.set)
                    stage[0] = 1
                    return
                if stage[0] == 0 and mode in ('immutable', 'close_analyze', 'close_write', 'cancel_analyze', 'cancel_write') and started.is_set():
                    for key in ('out', 'tol', 'fmt', 'Add images...', 'Remove selected', 'Clear', 'Browse...', 'Split photos'):
                        self.assertEqual(str(controls[key]['state']), 'disabled', key)
                    for check in controls['checks']:
                        self.assertEqual(str(check['state']), 'disabled')
                    if mode == 'immutable':
                        setvalue('tol', '99')
                        setvalue('fmt', 'JPEG (quality 88)')
                        setvalue('out', str(base / 'edited-output'))
                        for i in range(4):
                            setcheck(i, True if i != 3 else False)
                        gate.set()
                    elif mode in ('close_analyze', 'close_write'):
                        close()
                        self.assertTrue(root.winfo_exists())
                        self.assertTrue(threads[0].is_alive())
                        root.after(150, gate.set)
                        stage[0] = 1
                        return
                    else:
                        controls['Cancel batch'].invoke()
                        self.assertTrue(root.winfo_exists())
                        root.after(150, gate.set)
                    stage[0] = 1
                if threads and not any(t.is_alive() for t in threads) and str(controls['Split photos']['state']) == 'normal':
                    self.assertFalse(threads[0].daemon)
                    self.assertEqual(str(controls['fmt']['state']), 'readonly')
                    self.assertEqual(str(controls['out']['state']), 'normal')
                    analyses = [c for c in calls if c[0] == 'analyze']
                    processes = [c for c in calls if c[0] == 'process']
                    if mode == 'immutable':
                        self.assertEqual(len(analyses), 2)
                        self.assertTrue(all(c[2] == 20 for c in analyses))
                        self.assertTrue(all(c[2:] == (output, 'png', 95, False) for c in processes))
                        self.assertEqual(len([c for c in calls if c[0] == 'copy']), 2)
                        self.assertFalse(any(c[0] == 'review' for c in calls))
                    if mode in ('invalid', 'immutable', 'boundaries', 'copy_error', 'cancel_write', 'partial_write'):
                        setvalue('out', str(base / 'unrelated-text'))
                        controls['Open output folder'].invoke()
                        self.assertEqual(opened, [output])
                    if mode in ('review_exception', 'review_callback', 'review_invalid', 'poll_exception'):
                        self.assertFalse(processes)
                        self.assertIn('GUI error:', status())
                        self.assertFalse(any(isinstance(w, tk.Toplevel) for w in root.winfo_children()))
                    if mode == 'review_skip':
                        self.assertFalse(processes)
                        self.assertEqual(len(analyses), 2)
                    if mode == 'cancel_analyze':
                        self.assertFalse(processes)
                        self.assertEqual(len(analyses), 1)
                        self.assertIn('Cancelled', status())
                    if mode == 'cancel_write':
                        self.assertEqual(len(processes), 1)
                        self.assertIn('Cancelled', status())
                    if mode in ('partial_write', 'orientation_partial'):
                        self.assertIn('4 photos', status())
                        self.assertIn('synthetic later crop save failure', status())
                    if mode in ('copy_error', 'orientation_copy_error'):
                        self.assertIn('2 photos', status())
                        self.assertIn('synthetic copy failure', status())
                    if mode == 'analyze_error':
                        self.assertIn('synthetic analysis failure', status())
                        self.assertFalse(processes)
                    if mode == 'boundaries':
                        self.assertTrue(all(c[2] == 441.7 for c in analyses))
                    if mode == 'minimum':
                        self.assertTrue(all(c[2] == 0 for c in analyses))
                    close()
                    return
                root.after(15, lambda: safely(tick))

            def manifest(directory, records):
                captured_records.extend(records)
                return str(Path(directory) / 'synthetic-manifest.json')

            namespace = dict(APP_NAME='Synthetic PhotoSplit GUI test', APP_VERSION='test',
                os=os, math=math, queue=SimpleNamespace(Queue=TestQueue, Empty=queue.Empty),
                threading=SimpleNamespace(Thread=Thread, Event=threading.Event, Lock=threading.Lock),
                analyze_scan=analyze, process_state=process, copy_original_safe=copy,
                validate_output_directory=validate, mask_editor=editor, open_folder=opened.append,
                write_manifest=manifest)
            exec(compile(HELPER_SOURCE, '<orientation_manifest_helper>', 'exec'), namespace)
            exec(compile(SOURCE, '<run_gui_replacement>', 'exec'), namespace)
            with patch.object(tk, 'Tk', Root), patch.object(tk.Variable, 'get', guarded_get), \
                 patch.object(tk.BooleanVar, 'get', guarded_bool), patch.object(tk.Variable, 'set', guarded_set), \
                 patch.object(tk.Misc, 'configure', guarded_configure), \
                 patch.object(filedialog, 'askopenfilenames', return_value=inputs), \
                 patch.object(messagebox, 'askyesno', return_value=True):
                self.assertEqual(namespace['run_gui'](), 0)
            gate.set()
            self.assertFalse(any(t.is_alive() for t in threads))
            if failures:
                raise failures[0]
            if mode.startswith('orientation_'):
                self.assertEqual(len(captured_records), 2)
                for record in captured_records:
                    self.assertEqual(record['status'], 'error')
                    self.assertTrue(record['orientation_review_required'])
                    self.assertEqual(len(record['orientation']), 2 if mode == 'orientation_partial' else 1)
                    self.assertEqual([item['output'] for item in record['orientation']], record['outputs'])
            if mode in ('close_analyze', 'close_review'):
                self.assertFalse(any(c[0] == 'process' for c in calls))

    def test_static_shape(self):
        tree = ast.parse(SOURCE)
        self.assertEqual(len(tree.body), 1)
        self.assertIsInstance(tree.body[0], ast.FunctionDef)
        self.assertEqual(tree.body[0].name, 'run_gui')
        worker = next(n for n in tree.body[0].body if isinstance(n, ast.FunctionDef) and n.name == 'worker')
        names = {n.id for n in ast.walk(worker) if isinstance(n, ast.Name)}
        self.assertFalse(names & {'root', 'tk', 'ttk', 'files', 'tol', 'fmt', 'rot', 'step', 'sub', 'orig', 'out_var'})
        self.assertNotIn('shutil.copy2', SOURCE)
        self.assertIn('daemon=False', SOURCE)

for _mode in ('invalid', 'boundaries', 'immutable', 'validation_reject', 'review_exception',
              'review_callback', 'review_invalid', 'review_skip', 'close_analyze', 'close_review',
              'cancel_analyze', 'cancel_write', 'copy_error', 'analyze_error', 'poll_exception',
              'done_alive', 'close_write', 'minimum', 'review_ok', 'partial_write',
              'orientation_partial', 'orientation_copy_error'):
    setattr(GuiTests, 'test_' + _mode, lambda self, mode=_mode: self.scenario(mode))

if __name__ == '__main__':
    unittest.main(verbosity=2)
