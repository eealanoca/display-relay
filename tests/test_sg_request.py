"""Run the driver's USB worker against a userspace scatterlist and USB mock."""

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class UsbRequestTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('cc'), 'requires a C compiler')
    def test_usb_prefix_restored_on_success_and_errors(self):
        source = (ROOT / 'driver/ms912x_transfer.c').read_text()
        start = source.index('static int ms912x_send_request(')
        stop = source.index('static void ms912x_request_work(', start)
        with tempfile.TemporaryDirectory(prefix='ms912x-test.') as temporary:
            directory = Path(temporary)
            (directory / 'send_request.inc').write_text(source[start:stop])
            executable = directory / 'test-sg'
            subprocess.run([
                'cc', '-O2', '-std=gnu17', '-Wall', '-Wextra', '-Werror',
                '-I', str(directory), str(ROOT / 'tests/test_sg_request.c'),
                '-o', str(executable),
            ], check=True)
            result = subprocess.run([executable], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('error restoration checks passed', result.stdout)


if __name__ == '__main__':
    unittest.main()
