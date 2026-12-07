from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "display_manager"))
import backend


class InstallFlowTest(unittest.TestCase):
    def setUp(self):
        script = (ROOT / "install.sh").read_text().split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
        self.installer = {"__name__": "display_relay_installer"}
        exec(compile(script, str(ROOT / "install.sh"), "exec"), self.installer)

    def test_default_installs_app_then_checks_for_driver(self):
        steps = []
        with patch.object(sys, "argv", ["-", str(ROOT)]), patch.dict(self.installer, {
            "setup_manager": lambda *args: steps.append(("app", *args)),
            "setup_connected_driver": lambda *args: steps.append(("driver", *args)),
        }):
            self.installer["main"]()
        self.assertEqual(steps, [("app", ROOT / "display_manager", False), ("driver", ROOT)])

    def test_app_only_and_uninstall_skip_driver(self):
        for option, uninstall in (("--app-only", False), ("--uninstall", True)):
            with self.subTest(option=option), patch.object(sys, "argv", ["-", str(ROOT), option]), patch.dict(
                self.installer, {"setup_manager": Mock(), "setup_connected_driver": Mock()}
            ):
                self.installer["main"]()
                self.installer["setup_manager"].assert_called_once_with(ROOT / "display_manager", uninstall)
                self.installer["setup_connected_driver"].assert_not_called()

    def test_usb_detection_ignores_unrelated_devices(self):
        with tempfile.TemporaryDirectory() as directory:
            usb_path = Path(directory)
            for name, vendor, product in (("3-1", "534d", "6021"), ("3-2", "abcd", "6021")):
                device = usb_path / name
                device.mkdir()
                (device / "idVendor").write_text(vendor + "\n")
                (device / "idProduct").write_text(product + "\n")
            self.assertEqual(backend.connected_adapter_ids(usb_path), ["534d:6021"])

    def test_connected_adapter_uses_bundled_installer_only_when_module_is_missing(self):
        for module_status in (0, 1):
            with self.subTest(module_status=module_status), patch.object(sys, "path", sys.path[:]), patch.object(
                backend, "connected_adapter_ids", return_value=["534d:6021"]
            ), patch("pathlib.Path.is_dir", return_value=False), patch(
                "os.uname", return_value=SimpleNamespace(machine="x86_64", release="6.8.0-test")
            ), patch("os.geteuid", return_value=1000), patch(
                "shutil.which", side_effect=lambda name: "/usr/bin/" + name
            ), patch("subprocess.run", side_effect=[
                SimpleNamespace(returncode=module_status), SimpleNamespace(returncode=0)
            ]) as run, patch("builtins.print"):
                self.installer["setup_connected_driver"](ROOT)

            expected = [call(
                ["/usr/bin/modinfo", "-k", "6.8.0-test", "ms912x"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
            )]
            if module_status:
                expected.append(call(
                    ["/usr/bin/sudo", "--", "/bin/bash", str(ROOT / "install.sh"), "--driver"], check=False,
                ))
            self.assertEqual(run.call_args_list, expected)


if __name__ == "__main__":
    unittest.main()
