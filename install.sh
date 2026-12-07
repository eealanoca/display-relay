#!/usr/bin/env bash
set -euo pipefail

source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
if [[ -x /usr/bin/python3 ]]; then
    python=/usr/bin/python3
else
    python=$(command -v python3) || {
        printf '%s\n' 'Python 3 is required.' >&2
        exit 1
    }
fi
python_flags=()
if (( EUID == 0 )); then
    python_flags=(-I)
fi
exec "$python" "${python_flags[@]}" - "$source_dir" "$@" <<'PY'
import argparse
import errno
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


APP_ID = "org.msdisplay.PantallasUSB"
APP_NAME = "Display Relay"
APP_FILES = ("ui.py", "backend.py", "style.css", "icon.png")
DRIVER_FILES = ("Kbuild", "Makefile", "dkms.conf", "LICENSE")


def xdg_home(variable, fallback):
    value = Path(os.environ.get(variable, ""))
    return value if value.is_absolute() else Path.home() / fallback


def write_file(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    staging = Path(temporary.name)
    try:
        with temporary:
            temporary.write(content)
        staging.chmod(0o644)
        staging.replace(path)
    finally:
        staging.unlink(missing_ok=True)


def desktop_value(value):
    return (
        str(value).replace("\\", "\\\\").replace("\n", "\\n")
        .replace("\r", "\\r").replace("\t", "\\t")
    )


def executable_argument(path):
    value = str(path).replace("\\", "\\\\")
    for character in '"`$':
        value = value.replace(character, "\\" + character)
    return '"' + value.replace("%", "%%") + '"'


def desktop_entry(manager, autostart=False):
    script = manager / ("backend.py" if autostart else "ui.py")
    command = f"{executable_argument(sys.executable)} -B {executable_argument(script)}"
    if autostart:
        command += " --watch"
    comment = (
        "Apply display profiles at login or when a monitor is connected"
        if autostart else "Manage external display resolutions, refresh rates, and profiles"
    )
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Version=1.0",
        "Name=" + (f"{APP_NAME} · Automatic Settings" if autostart else APP_NAME),
        "Comment=" + comment,
        f"Exec={desktop_value(command)}",
        f"TryExec={desktop_value(sys.executable)}",
        f"Icon={desktop_value(manager / 'icon.png')}",
        "Terminal=false",
    ]
    if autostart:
        lines.append("X-GNOME-Autostart-enabled=true")
    else:
        lines.extend([
            "StartupNotify=true",
            "StartupWMClass=" + APP_ID,
            "Categories=Settings;HardwareSettings;",
            "Keywords=monitor;display;USB;HDMI;resolution;refresh rate;",
        ])
    return ("\n".join(lines) + "\n").encode()


def install_driver(source, release):
    if sys.platform != "linux" or os.uname().machine != "x86_64":
        raise SystemExit("This driver is built for Linux x86_64.")
    if os.geteuid() != 0:
        raise SystemExit("DKMS installation requires administrator privileges. Run sudo ./install.sh --driver.")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]*", release):
        raise SystemExit(f"Invalid kernel release: {release}")

    tools = {name: shutil.which(name) for name in ("dkms", "make", "cc")}
    missing = [name for name, command in tools.items() if command is None]
    if missing:
        raise SystemExit("Install the missing driver build dependencies: " + ", ".join(missing) + ".")
    headers = Path("/lib/modules") / release / "build"
    if not (headers / "Makefile").is_file():
        raise SystemExit(f"Install the headers for kernel {release}. DKMS looks for them in {headers}.")

    # DKMS copies the source tree during registration. Supply a clean copy
    # outside the checkout so it cannot pick up manually built files.
    files = [source / name for name in DRIVER_FILES]
    files.extend(path for pattern in ("ms912x_*.c", "ms912x*.h") for path in source.glob(pattern))
    with tempfile.TemporaryDirectory(prefix="ms912x-dkms.", dir="/tmp") as staging:
        for path in files:
            shutil.copyfile(path, Path(staging) / path.name)
        result = subprocess.run([tools["dkms"], "install", staging, "-k", release], check=False)
    if result.returncode:
        raise SystemExit(result.returncode)
    print(f"Installed ms912x with DKMS for {release}. Reboot to load the new module.")


def setup_manager(source, uninstall):
    if os.geteuid() == 0 and os.environ.get("SUDO_USER"):
        raise SystemExit("Install the app from your own account without sudo.")
    manager = Path.home() / "Applications" / "ms912x" / "manager"
    launcher = xdg_home("XDG_DATA_HOME", ".local/share") / "applications" / f"{APP_ID}.desktop"
    autostart = xdg_home("XDG_CONFIG_HOME", ".config") / "autostart" / f"{APP_ID}.desktop"

    if uninstall:
        autostart.unlink(missing_ok=True)
        launcher.unlink(missing_ok=True)
        for name in APP_FILES:
            (manager / name).unlink(missing_ok=True)
        try:
            manager.rmdir()
        except OSError as exc:
            if exc.errno not in (errno.ENOENT, errno.ENOTEMPTY):
                raise
        print(f"Uninstalled {APP_NAME}. Display profiles and driver files are still installed.")
        return

    if sys.version_info < (3, 10):
        raise SystemExit(f"{APP_NAME} requires Python 3.10 or later.")
    if not shutil.which("xrandr"):
        raise SystemExit("xrandr is required. On Ubuntu, run sudo apt install x11-xserver-utils.")
    try:
        import cairo
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_foreign("cairo")
    except (ImportError, ValueError) as exc:
        raise SystemExit(
            "GTK 4 and Cairo are required. On Ubuntu, run "
            "sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-4.0."
        ) from exc

    files = {name: (source / name).read_bytes() for name in APP_FILES}
    for name, contents in files.items():
        write_file(manager / name, contents)
    write_file(launcher, desktop_entry(manager))
    write_file(autostart, desktop_entry(manager, autostart=True))
    print(f"Installed {APP_NAME} in {manager}")
    print(f"Open {APP_NAME} from your desktop's application menu.")


def main():
    parser = argparse.ArgumentParser(
        prog="install.sh", description=f"Install {APP_NAME} or its Linux driver."
    )
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--driver", action="store_true", help="Build and install the ms912x module with DKMS.")
    action.add_argument("--uninstall", action="store_true", help="Remove the app and its launchers.")
    parser.add_argument("--kernel", metavar="RELEASE", help="Select the kernel release for --driver.")
    arguments = parser.parse_args(sys.argv[2:])
    if arguments.kernel and not arguments.driver:
        parser.error("--kernel requires --driver.")
    source = Path(sys.argv[1])
    if arguments.driver:
        install_driver(source / "driver", arguments.kernel or os.uname().release)
    else:
        setup_manager(source / "display_manager", arguments.uninstall)


if __name__ == "__main__":
    try:
        main()
    except OSError as exc:
        raise SystemExit(f"{APP_NAME} setup failed: {exc}") from exc
PY
