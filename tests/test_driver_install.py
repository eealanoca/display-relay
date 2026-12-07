from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "install.sh"
SOURCE = INSTALLER.read_text().split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]


class DriverInstallTest(unittest.TestCase):
    def setUp(self):
        self.installer = {"__name__": "installer_test"}
        exec(compile(SOURCE, str(INSTALLER), "exec"), self.installer)

    def test_apt_can_read_confirmation_from_installer_stdin(self):
        entry_point = INSTALLER.read_text().replace(
            "        main()\n", '        apt_install(sys.argv[2], ["dkms"])\n', 1
        )
        with tempfile.TemporaryDirectory() as directory:
            wrapper = Path(directory) / "install.sh"
            wrapper.write_text(entry_point)
            apt = Path(directory) / "apt-get"
            apt.write_text(
                "#!/bin/sh\n"
                "printf 'Do you want to continue? [Y/n] ' >&2\n"
                'read -r answer && [ "$answer" = y ] || exit 1\n'
                "printf 'Confirmed\\n'\n"
            )
            apt.chmod(0o755)
            result = subprocess.run(
                ["bash", wrapper, apt], input="y\n", capture_output=True, text=True,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "Confirmed\n")

    def test_only_missing_ubuntu_packages_are_downloaded(self):
        release = "6.8.0-149-generic"
        available = {"make", "cc", "modprobe"}
        downloads = []

        with tempfile.TemporaryDirectory() as stage:
            headers = Path(stage) / "build"

            def fake_apt(apt, packages):
                self.assertEqual(apt, "/usr/bin/apt-get")
                downloads.append(packages)
                if packages == [f"linux-headers-{release}"]:
                    config = headers / "include/config"
                    config.mkdir(parents=True)
                    (headers / "Makefile").touch()
                    (config / "auto.conf").write_text("CONFIG_GCC_VERSION=120300\n")
                else:
                    available.update(packages)

            with patch.dict(self.installer, distro_apt=lambda: "/usr/bin/apt-get", apt_install=fake_apt):
                with patch("shutil.which", side_effect=lambda tool: tool if tool in available else None):
                    self.installer["driver_dependencies"](headers, release)
                    self.installer["driver_dependencies"](headers, release)

        self.assertEqual(downloads, [[f"linux-headers-{release}"], ["dkms", "gcc-12"]])

    def test_dkms_registers_clean_sources_before_installing_on_ubuntu(self):
        source = ROOT / "driver"
        release = "6.8.0-1-test"
        version = next(
            line.split('"')[1] for line in (source / "dkms.conf").read_text().splitlines()
            if line.startswith("PACKAGE_VERSION=")
        )
        target = ["-m", "ms912x", "-v", version, "-k", release]

        for status, expected_actions in (
            ("", ["status", "add", "install"]),
            (f"ms912x/{version}: added\n", ["status", "install"]),
            (f"ms912x/{version}, {release}, x86_64: installed\n", ["status"]),
        ):
            with self.subTest(status=status):
                actions = []
                staged_sources = []

                def fake_run(command, **kwargs):
                    executable, action, *args = command
                    self.assertEqual(executable, "/usr/sbin/dkms")
                    actions.append(action)
                    if action == "add":
                        self.assertEqual(len(args), 1)
                        staging = Path(args[0])
                        staged_sources.extend(staging.iterdir())
                        self.assertEqual((staging / "dkms.conf").read_bytes(), (source / "dkms.conf").read_bytes())
                        self.assertFalse((staging / "ms912x.ko").exists())
                    else:
                        self.assertEqual(args, target)
                    return subprocess.CompletedProcess(command, 0, status if action == "status" else "")

                with (
                    patch.dict(self.installer, driver_dependencies=lambda *_: None),
                    patch("os.geteuid", return_value=0),
                    patch("shutil.which", return_value="/usr/sbin/dkms"),
                    patch("subprocess.run", side_effect=fake_run),
                    redirect_stdout(StringIO()),
                ):
                    self.installer["install_driver"](source, release)

                self.assertEqual(actions, expected_actions)
                self.assertTrue(all(not path.exists() for path in staged_sources))
