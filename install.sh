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
python_flags=(-B)
if (( EUID == 0 )); then
    python_flags+=(-I)
fi
# Leave standard input attached to the terminal for sudo and APT prompts.
exec "$python" "${python_flags[@]}" /dev/fd/3 "$source_dir" "$@" 3<<'PY'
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


def distro_apt():
    from platform import freedesktop_os_release

    try:
        distro = freedesktop_os_release()
    except OSError:
        return
    if distro.get("ID") in ("debian", "ubuntu"):
        return shutil.which("apt-get")


def apt_install(apt, packages):
    if not apt:
        return
    result = subprocess.run([apt, "install", "--no-install-recommends", "--", *packages])
    if result.returncode:
        raise SystemExit("Driver dependency installation did not complete. Review the APT output above and retry.")


def driver_dependencies(headers, release):
    apt = distro_apt()
    if not (headers / "Makefile").is_file():
        apt_install(apt, [f"linux-headers-{release}"])
    if not (headers / "Makefile").is_file():
        raise SystemExit(f"Install the headers for kernel {release}. DKMS looks for them in {headers}.")

    tools = {
        "dkms": "dkms", "make": "build-essential", "cc": "build-essential",
        "modprobe": "kmod", "modinfo": "kmod",
    }
    config = headers / "include/config/auto.conf"
    if config.is_file():
        config_text = config.read_text()
        gcc_version = re.search(r"^CONFIG_GCC_VERSION=([1-9][0-9]*)$", config_text, re.MULTILINE)
        if apt and gcc_version:
            compiler = f"gcc-{int(gcc_version[1]) // 10000}"
            if not shutil.which(f"x86_64-linux-gnu-{compiler}"):
                tools[compiler] = compiler
        if "CONFIG_DEBUG_INFO_BTF_MODULES=y" in config_text and (headers / "vmlinux").is_file():
            tools["pahole"] = "pahole"

    missing = [tool for tool in tools if not shutil.which(tool)]
    if missing:
        apt_install(apt, list(dict.fromkeys(tools[tool] for tool in missing)))
    missing = [tool for tool in missing if not shutil.which(tool)]
    if missing:
        raise SystemExit("Install the missing driver build dependencies: " + ", ".join(missing) + ".")


def activate_driver(version):
    module = Path("/sys/module/ms912x")
    version_file = module / "version"
    loaded = module.is_dir()
    if loaded:
        try:
            current_version = version_file.read_text().strip()
        except OSError:
            print("Kept the running ms912x module because its version could not be verified.")
            return
        if current_version == version:
            print(f"ms912x {version} is already active.")
            return

    info = subprocess.run(
        [shutil.which("modinfo"), "-F", "version", "ms912x"],
        stdout=subprocess.PIPE, text=True,
    )
    if info.returncode or info.stdout.strip() != version:
        raise SystemExit(f"DKMS installed ms912x {version}, but modinfo could not resolve that version.")

    modprobe = shutil.which("modprobe")
    if loaded:
        usb_driver = Path("/sys/bus/usb/drivers/ms912x")
        try:
            # Removing a bound USB device can take down an active Xorg session.
            can_reload = (module / "refcnt").read_text().strip() == "0" and not any(
                ":" in entry.name and entry.is_symlink() for entry in usb_driver.iterdir()
            )
        except OSError:
            can_reload = False
        if not can_reload:
            print(f"Kept ms912x {current_version} active. Retry after the module has no USB devices or users.")
            return

        result = subprocess.run([modprobe, "-r", "ms912x"])
        if result.returncode:
            raise SystemExit("Could not unload the previous ms912x module. See the modprobe output above.")

    result = subprocess.run([modprobe, "ms912x"])
    if result.returncode or not version_file.is_file() or version_file.read_text().strip() != version:
        raise SystemExit(f"DKMS installed ms912x {version}, but the kernel did not load that version.")
    print(f"Loaded ms912x {version} in the running kernel.")


def install_driver(source, release):
    if sys.platform != "linux" or os.uname().machine != "x86_64":
        raise SystemExit("This driver is built for Linux x86_64.")
    if os.geteuid() != 0:
        raise SystemExit("DKMS installation requires administrator privileges. Run sudo ./install.sh --driver.")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]*", release):
        raise SystemExit(f"Invalid kernel release: {release}")

    headers = Path("/lib/modules") / release / "build"
    version = re.search(r'^PACKAGE_VERSION="([A-Za-z0-9._+-]+)"$', (source / "dkms.conf").read_text(), re.MULTILINE)
    if not version:
        raise SystemExit("Could not read the bundled ms912x version from dkms.conf.")
    driver_dependencies(headers, release)

    dkms = shutil.which("dkms")
    target = ["-m", "ms912x", "-v", version[1], "-k", release]
    status = subprocess.run([dkms, "status", *target], stdout=subprocess.PIPE, text=True)
    if status.returncode:
        raise SystemExit(status.returncode)

    if not status.stdout.strip():
        # DKMS copies the registered tree into /usr/src. Supply only source files.
        files = [source / name for name in DRIVER_FILES]
        files.extend(path for pattern in ("ms912x_*.c", "ms912x*.h") for path in source.glob(pattern))
        with tempfile.TemporaryDirectory(prefix="ms912x-dkms.", dir="/tmp") as staging:
            for path in files:
                shutil.copyfile(path, Path(staging) / path.name)
            result = subprocess.run([dkms, "add", staging])
        if result.returncode:
            raise SystemExit(result.returncode)

    if not any(line.partition(": ")[2].startswith("installed") for line in status.stdout.splitlines()):
        result = subprocess.run([dkms, "install", *target])
        if result.returncode:
            raise SystemExit(result.returncode)
    print(f"Installed ms912x with DKMS for {release}.", flush=True)

    if release != os.uname().release:
        print(f"Boot into {release} to use the module.")
    else:
        activate_driver(version[1])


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


def setup_connected_driver(source):
    if sys.platform != "linux" or os.uname().machine != "x86_64":
        return

    sys.path.insert(0, str(source / "display_manager"))
    from backend import connected_adapter_ids

    adapters = connected_adapter_ids()
    if not adapters or Path("/sys/module/ms912x").is_dir():
        return

    release = os.uname().release
    modinfo = shutil.which("modinfo")
    if modinfo and subprocess.run(
        [modinfo, "-k", release, "ms912x"], stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, check=False,
    ).returncode == 0:
        return

    print(
        f"Detected MacroSilicon adapter(s): {', '.join(adapters)}. "
        f"Installing the bundled ms912x driver for {release}.",
        flush=True,
    )
    if os.geteuid() == 0:
        install_driver(source / "driver", release)
        return

    sudo = shutil.which("sudo")
    if not sudo:
        raise SystemExit(
            f"{APP_NAME} was installed. To set up the driver, run ./install.sh --driver as an administrator."
        )
    result = subprocess.run([sudo, "--", "/bin/bash", str(source / "install.sh"), "--driver"], check=False)
    if result.returncode:
        raise SystemExit(
            f"{APP_NAME} was installed, but driver setup failed. Retry with sudo ./install.sh --driver."
        )


def main():
    parser = argparse.ArgumentParser(
        prog="install.sh", description=f"Install {APP_NAME} or its Linux driver."
    )
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--driver", action="store_true", help="Build and install the ms912x module with DKMS.")
    action.add_argument("--app-only", action="store_true", help="Install the app without checking for a USB driver.")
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
        if not arguments.app_only and not arguments.uninstall:
            setup_connected_driver(source)


if __name__ == "__main__":
    try:
        main()
    except OSError as exc:
        raise SystemExit(f"{APP_NAME} setup failed: {exc}") from exc
PY
