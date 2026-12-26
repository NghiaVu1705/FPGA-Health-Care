import importlib.util
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("generator", HERE / "generate_samples.py")
generator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(generator)

class Sources(unittest.TestCase):
    def test_generated_artifacts_are_exact(self):
        h, m = generator.artifacts()
        self.assertEqual(h, (HERE / "stimulus_node/samples.h").read_text())
        self.assertEqual(m, (HERE / "samples_manifest.json").read_text())
        self.assertEqual([e["clip_candidates"] for e in json.loads(m)["entries"]], [0,0,0])

    def test_generator_refuses_range_length_and_format_corruption(self):
        original = Path.read_bytes
        source = generator.ROOT / "rtl/roms/replay_eeg.hex"
        raw = source.read_bytes()
        for bad in [b"0800" + raw[4:], raw[:-5], b"xxxx" + raw[4:]]:
            def altered(path): return bad if path == source else original(path)
            with self.subTest(bad=bad[:4]), patch.object(Path, "read_bytes", altered):
                with self.assertRaises(ValueError): generator.artifacts()

if __name__ == "__main__": unittest.main()
