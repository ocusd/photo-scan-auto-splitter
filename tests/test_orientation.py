"""Synthetic adapter/provisioner tests; no optional dependencies, downloads or photos."""
import hashlib
import io
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import orientation as ori

_spec = importlib.util.spec_from_file_location("fetch_orientation_model", Path(ori.__file__).parent / "tools" / "fetch_orientation_model.py")
fetcher = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fetcher)


class OrientationTests(unittest.TestCase):
    def setUp(self):
        self.image = Image.new("RGBA", (3, 2))
        self.image.putdata([(i, i + 10, i + 20, i + 100) for i in range(6)])
        exif = Image.Exif()
        exif[274] = 1
        exif[315] = "synthetic test"
        self.image.info.update(icc_profile=b"synthetic-icc", dpi=(300, 300), exif=exif.tobytes())

    def run_prediction(self, angle, confidence=0.95, abstain=False):
        backend = Mock()
        backend.predict.return_value = SimpleNamespace(angle_cw=angle, confidence=confidence, abstain=abstain)
        with patch.object(ori, "_get_backend", return_value=backend):
            result = ori.orient_image(self.image)
        json.dumps(result[1], allow_nan=False)
        return result

    def test_counterclockwise_sign_and_all_quarter_turns(self):
        # Explicit pixel order verifies sign independently of adapter transpose table.
        expected = {0: [0, 1, 2, 3, 4, 5], 90: [2, 5, 1, 4, 0, 3],
                    180: [5, 4, 3, 2, 1, 0], 270: [3, 0, 4, 1, 5, 2]}
        original = self.image.tobytes()
        for angle, values in expected.items():
            with self.subTest(angle=angle):
                output, decision = self.run_prediction(angle)
                self.assertEqual(list(output.tobytes()[::4]), values)
                self.assertEqual(output.size, (2, 3) if angle in (90, 270) else (3, 2))
                self.assertEqual(output.mode, "RGBA")
                self.assertEqual(output.info, self.image.info)
                self.assertEqual(decision["applied_correction_ccw_deg"], angle)
                self.assertFalse(decision["abstained"])
                self.assertEqual(self.image.tobytes(), original)

    def test_palette_preserved(self):
        self.image = self.image.convert("P")
        palette = self.image.getpalette()
        out, _ = self.run_prediction(90)
        self.assertEqual(out.mode, "P")
        self.assertEqual(out.getpalette(), palette)

    def test_boundaries_and_wrap(self):
        for angle, accepted, quarter in [(15, True, 0), (15.001, False, 0),
                                         (75, True, 90), (74.999, False, 90),
                                         (105, True, 90), (105.001, False, 90),
                                         (345, True, 0), (344.999, False, 0), (359.9, True, 0)]:
            with self.subTest(angle=angle):
                output, d = self.run_prediction(angle)
                self.assertEqual(d["abstained"], not accepted)
                self.assertEqual(d["suggested_correction_ccw_deg"], quarter)
                if not accepted:
                    self.assertIs(output, self.image)
                    self.assertEqual(d["applied_correction_ccw_deg"], 0)

    def test_upstream_rejection_never_overridden(self):
        output, d = self.run_prediction(90, 0.99, True)
        self.assertIs(output, self.image)
        self.assertEqual(d["suggested_correction_ccw_deg"], 90)
        self.assertEqual(d["applied_correction_ccw_deg"], 0)
        self.assertEqual(d["reason"], "upstream_abstained")

    def test_strict_confidence_guard(self):
        self.assertEqual(self.run_prediction(90, 0.71099)[1]["reason"], "below_strict_threshold")
        self.assertFalse(self.run_prediction(90, 0.711)[1]["abstained"])

    def test_invalid_predictions_are_json_safe_abstentions(self):
        for angle, confidence, abstain in [(float("nan"), .9, False), (float("inf"), .9, False),
                                          (-1, .9, False), (360, .9, False), (90, float("nan"), False),
                                          (90, -1, False), (90, 1.1, False), (90, .9, "false")]:
            output, d = self.run_prediction(angle, confidence, abstain)
            self.assertIs(output, self.image)
            self.assertEqual(d["reason"], "prediction_failed")
            self.assertTrue(d["abstained"])

    def test_unavailable_and_predict_failure(self):
        with patch.object(ori, "_get_backend", side_effect=ori.OrientationUnavailable("missing")):
            self.assertEqual(ori.orient_image(self.image)[1]["reason"], "backend_unavailable")
            self.assertFalse(ori.preflight()["available"])
        backend = Mock()
        backend.predict.side_effect = RuntimeError("do not expose input paths")
        with patch.object(ori, "_get_backend", return_value=backend):
            output, d = ori.orient_image(self.image)
            self.assertIs(output, self.image)
            self.assertEqual(d["reason"], "prediction_failed")
            self.assertNotIn("input paths", json.dumps(d))

    def test_non_normalized_exif_does_not_predict_or_mutate(self):
        exif = Image.Exif()
        exif[274] = 6
        self.image.info["exif"] = exif.tobytes()
        with patch.object(ori, "_get_backend") as load:
            output, d = ori.orient_image(self.image)
            load.assert_not_called()
        self.assertIs(output, self.image)
        self.assertEqual(d["reason"], "exif_not_normalized")
        self.assertEqual(self.image.getexif()[274], 6)

    def test_model_dir_resolution(self):
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {"PHOTOSPLIT_MODEL_DIR": td}):
            self.assertEqual(ori.resolve_model_dir(), Path(td).resolve())
            self.assertEqual(ori.resolve_model_dir(Path(td) / "other"), Path(td).resolve() / "other")
            with self.assertRaises(ori.OrientationUnavailable):
                ori.resolve_model_dir("")

    def test_constructor_is_explicit_offline_cpu_int8_strict(self):
        backend = SimpleNamespace(device="CPUExecutionProvider", threshold=.711)
        factory = Mock(return_value=backend)
        versions = {"rightwayup": "1.0.0", "onnxruntime": "1.32.0"}
        with tempfile.TemporaryDirectory() as td, patch.object(ori, "_cached_backend", None), \
                patch.object(ori, "_cached_directory", None), \
                patch.object(ori, "verify_assets") as verify, \
                patch.object(ori.importlib.metadata, "version", side_effect=versions.__getitem__), \
                patch.dict(sys.modules, {"rightwayup": SimpleNamespace(Orienter=factory)}):
            self.assertTrue(ori.preflight(td)["available"])
            self.assertTrue(ori.preflight(td)["available"])
            factory.assert_called_once_with(tier="max", device="cpu", precision="int8", abstain="strict",
                                            model_dir=str(Path(td).resolve()), batch=False)
            verify.assert_called_once()

    def test_asset_verification(self):
        data = b"synthetic"
        with tempfile.TemporaryDirectory() as td, patch.object(ori, "ASSETS", {"test": (len(data), hashlib.sha256(data).hexdigest())}):
            with self.assertRaises(ori.OrientationUnavailable):
                ori.verify_assets(td)
            p = Path(td) / "test"
            p.write_bytes(data)
            ori.verify_assets(td)
            p.write_bytes(b"corrupted")
            with self.assertRaises(ori.OrientationUnavailable):
                ori.verify_assets(td)


class ProvisionerTests(unittest.TestCase):
    def test_literal_pins_match_adapter(self):
        self.assertEqual(fetcher.ASSETS, ori.ASSETS)
        self.assertEqual(fetcher.REVISION, ori.MODEL_REVISION)

    def test_publish_hash_no_overwrite_and_cleanup(self):
        data = b"synthetic asset"
        digest = hashlib.sha256(data).hexdigest()
        with tempfile.TemporaryDirectory() as td:
            dst = Path(td) / "asset"
            self.assertEqual(fetcher._publish_bytes(dst, [data], len(data), digest), "downloaded")
            self.assertEqual(fetcher._publish_bytes(dst, [], len(data), digest), "verified-existing")
            with self.assertRaises(FileExistsError):
                fetcher._publish_bytes(dst, [b"other"], 5, hashlib.sha256(b"other").hexdigest())
            self.assertEqual(dst.read_bytes(), data)
            for chunks, size, sha in [([data], len(data), "0" * 64), ([data], 1, digest), ([b"s"], len(data), digest)]:
                with self.assertRaises(ValueError):
                    fetcher._publish_bytes(Path(td) / "bad", chunks, size, sha)
                self.assertFalse((Path(td) / "bad").exists())
            self.assertEqual([p.name for p in Path(td).iterdir()], ["asset"])

    def test_racing_destination_preserved(self):
        data = b"synthetic"
        with tempfile.TemporaryDirectory() as td:
            dst = Path(td) / "asset"
            def racing_chunks():
                dst.write_bytes(b"racer")
                yield data
            with self.assertRaises(FileExistsError):
                fetcher._publish_bytes(dst, racing_chunks(), len(data), hashlib.sha256(data).hexdigest())
            self.assertEqual(dst.read_bytes(), b"racer")
            self.assertEqual([p.name for p in Path(td).iterdir()], ["asset"])

    def test_explicit_online_required(self):
        with patch.object(fetcher, "fetch") as fetch, patch('sys.stderr', io.StringIO()), self.assertRaises(SystemExit):
            fetcher.main([])
        fetch.assert_not_called()


@unittest.skipUnless(os.environ.get("PHOTOSPLIT_ORIENTATION_SMOKE") == "1", "real model smoke is opt-in")
class RealModelSmoke(unittest.TestCase):
    def test_local_model_on_synthetic_image(self):
        # Not an accuracy benchmark. Requires already-provisioned assets/dependencies.
        available = ori.preflight()
        self.assertTrue(available["available"], available["reason"])
        image = Image.new("RGB", (80, 60), (128, 128, 128))
        output, decision = ori.orient_image(image)
        self.assertNotIn(decision["reason"], ("backend_unavailable", "prediction_failed"))
        self.assertEqual(sorted(output.size), sorted(image.size))
        json.dumps(decision, allow_nan=False)


if __name__ == "__main__":
    unittest.main()
