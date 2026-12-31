# -*- coding: utf-8 -*-
"""FEAT-R3-02：模型文件 SHA-256 校验（model_integrity.sha256_file / verify_sha256）。"""
import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
import model_integrity as mi  # noqa: E402


class Sha256Test(unittest.TestCase):
    def test_1_sha256_file_matches_hashlib(self):
        with tempfile.NamedTemporaryFile(delete=False) as f:
            f.write(b"speakthread" * 1000)
            p = Path(f.name)
        self.assertEqual(mi.sha256_file(p), hashlib.sha256(b"speakthread" * 1000).hexdigest())
        self.assertIsNone(mi.sha256_file(p.with_suffix(".missing")))
        p.unlink(missing_ok=True)

    def test_2_verify_ok_and_tampered(self):
        data = b"model-bytes" * 128
        with tempfile.NamedTemporaryFile(delete=False) as f:
            f.write(data)
            p = Path(f.name)
        entry = {"id": "fake-model", "sha256": hashlib.sha256(data).hexdigest()}
        with patch.object(mi, "_model_primary_file", lambda m: p):
            self.assertTrue(mi.verify_sha256(entry))
            # 改 1 字节 → False
            p.write_bytes(data[:-1] + b"X")
            mi._SHA_CACHE.clear()
            self.assertFalse(mi.verify_sha256(entry))
        p.unlink(missing_ok=True)

    def test_3_manifest_without_sha256_or_missing_file(self):
        self.assertIsNone(mi.verify_sha256({"id": "x"}))
        with patch.object(mi, "_model_primary_file", lambda m: None):
            self.assertIsNone(mi.verify_sha256({"id": "x", "sha256": "0" * 64}))

    def test_4_installed_model_has_sha256_and_verifies(self):
        from models import MODELS
        with_sha = [m for m in MODELS if m.get("sha256")]
        self.assertGreaterEqual(len(with_sha), 3)
        for m in with_sha:
            r = mi.verify_sha256(m)
            if r is not None:
                self.assertTrue(r, m["id"])


if __name__ == "__main__":
    unittest.main()
