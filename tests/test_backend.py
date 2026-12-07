import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'display_manager'))
import backend


def monitor_edid():
    base = bytearray(128)
    base[:8] = bytes.fromhex('00ffffffffffff00')
    base[8:12] = bytes.fromhex('22f02030')
    base[18:20] = bytes((1, 3))
    base[24] = 2
    base[54:62] = bytes.fromhex('7d4b80a072b02d40')
    base[72:90] = b'\x00\x00\x00\xfc\x00Monitor test\n'
    base[90:108] = b'\x00\x00\x00\xff\x00ABC-123      '
    base[127] = -sum(base) % 256
    return bytes(base)


def fixture(connector, edid, modes):
    edid_lines = '\n'.join('    ' + edid[i:i + 16].hex() for i in range(0, len(edid), 16))
    return f'''Screen 0: minimum 320 x 200, current 3840 x 1080, maximum 16384 x 16384
eDP connected primary 1920x1080+0+0 (normal)
   1920x1080     60.00*+
{connector} connected 1920x1080+1920+0 (normal)
    EDID:
{edid_lines}
    CONNECTOR_ID: 35
    non-desktop: 0
{modes}'''


class DisplayModesTest(unittest.TestCase):
    def setUp(self):
        self.edid = monitor_edid()
        metadata = backend.Connector('HDMI-A-2', '35', self.edid, 'USB 2', '480 Mb/s', '534d:6021')
        modes = '   1920x1080     60.00*   60.00    59.94\n   1680x1050     59.95\n   1280x720      60.00'
        self.displays = backend._parse_displays(fixture('HDMI-2-2', self.edid, modes), [metadata])
        self.display, = self.displays

    def test_usb_monitor_native_timing_and_fallback(self):
        self.assertEqual(self.display.label, 'Monitor test')
        self.assertEqual(self.display.native, (1920, 1200))
        self.assertAlmostEqual(self.display.native_rate, 59.885, places=2)
        self.assertEqual(self.display.usb_id, '534d:6021')
        self.assertEqual(self.display.usb_speed, '480 Mb/s')
        self.assertEqual(len(self.display.modes), 4)
        self.assertEqual(backend.recommended_mode(self.display), self.display.current)

    def test_direct_connection_prefers_native_and_keeps_identity(self):
        metadata = backend.Connector('HDMI-A-1', '35', self.edid, 'Direct HDMI')
        modes = '   1920x1200     59.89+\n   1920x1080     60.00*'
        monitor, = backend._parse_displays(fixture('HDMI-A-0', self.edid, modes), [metadata])
        self.assertEqual(monitor.identity, self.display.identity)
        self.assertEqual(backend.recommended_mode(monitor), backend.Mode(1920, 1200, 59.89, True))

    def test_restoration_targets_only_the_external_output(self):
        with patch.object(backend, 'get_displays', return_value=self.displays), patch.object(backend, '_xrandr') as xrandr:
            backend.restore_mode(self.display, self.display.current)
            xrandr.assert_called_once_with('--output', 'HDMI-2-2', '--mode', '1920x1080', '--rate', '60.0', '--pos', '1920x0')

    def test_unsupported_mode_never_reaches_xrandr(self):
        with patch.object(backend, 'get_displays', return_value=self.displays), patch.object(backend, '_xrandr') as xrandr:
            with self.assertRaises(backend.DisplayError):
                backend.apply_mode(self.display, backend.Mode(1920, 1200, 60))
            xrandr.assert_not_called()

    def test_saved_profile_and_startup_preference(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, XDG_CONFIG_HOME=temp):
            self.assertTrue(backend.get_settings()['autostart'])
            manual = backend.Mode(1280, 720, 60)
            backend.save_profile(self.display, False, manual)
            backend.set_autostart(False)
            settings = backend.get_settings()
            self.assertFalse(settings['autostart'])
            self.assertEqual(backend._profile_mode(self.display, settings['profiles']), manual)
            backend.save_profile(self.display, True, None)
            self.assertEqual(backend._profile_mode(self.display, backend.get_settings()['profiles']), self.display.current)


if __name__ == '__main__':
    unittest.main()
