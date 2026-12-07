"""Exercise the driver's request worker with simulated USB completions."""

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class UsbRecoveryTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('cc'), 'requires a C compiler')
    def test_timeout_recovery_and_frame_order(self):
        source = (ROOT / 'driver/ms912x_transfer.c').read_text()
        start = source.index('static void ms912x_request_work(')
        stop = source.index('void ms912x_free_request(', start)
        with tempfile.TemporaryDirectory(prefix='ms912x-test.') as temporary:
            directory = Path(temporary)
            (directory / 'request_work.inc').write_text(source[start:stop])
            executable = directory / 'test-recovery'
            subprocess.run([
                'cc', '-O2', '-std=gnu17', '-Wall', '-Wextra', '-Werror',
                '-I', str(directory), str(ROOT / 'tests/test_sg_recovery.c'),
                '-o', str(executable),
            ], check=True)
            subprocess.run([executable], check=True)


if __name__ == '__main__':
    unittest.main()
