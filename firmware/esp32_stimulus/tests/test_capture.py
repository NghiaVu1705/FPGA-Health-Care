import importlib.util
from pathlib import Path
import unittest
s = importlib.util.spec_from_file_location("capture", Path(__file__).resolve().parents[1]/"host/capture.py")
c = importlib.util.module_from_spec(s); s.loader.exec_module(c)
class Capture(unittest.TestCase):
    def test_roundtrip_bytes_and_status(self):
        event,data=c.parse_line(b'{"type":"telemetry","rx_us":4294968000,"hex":"c33c018000ff"}')
        self.assertEqual(data,bytes.fromhex("c33c018000ff")); self.assertEqual(event["rx_us"],4294968000)
        self.assertEqual(c.parse_line('{"type":"status","fault":1}')[1],b"")
    def test_bad_hex_and_missing_type(self):
        for line in ['[]','{}','{"type":"telemetry","hex":"0"}', '{"type":"telemetry","hex":"AA"}', '{"type":"telemetry","hex":"zz"}', 'not json']:
            with self.subTest(line=line), self.assertRaises(ValueError): c.parse_line(line)
if __name__ == "__main__": unittest.main()
