"""Run the driver's framebuffer damage path without a kernel or USB adapter."""

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class FrameDamageTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("cc"), "requires a C compiler")
    def test_sparse_updates_resume_after_broad_repaint(self):
        source = (ROOT / "driver/ms912x_transfer.c").read_text()
        start = source.index("static const struct drm_rect empty_damage")
        with tempfile.TemporaryDirectory(prefix="ms912x-test.") as temporary:
            directory = Path(temporary)
            (directory / "frame_damage.inc").write_text(source[start:])
            executable = directory / "test-frame-damage"
            subprocess.run([
                "cc", "-O2", "-std=gnu17", "-Wall", "-Wextra", "-Werror",
                "-Wno-sign-compare", "-I", str(directory),
                str(ROOT / "tests/test_frame_damage.c"), "-o", str(executable),
            ], check=True)
            result = subprocess.run([executable], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
