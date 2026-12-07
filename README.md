# Display Relay for Linux

Display Relay manages external display modes and profiles. This project also contains the source for the `ms912x` Linux driver, which provides USB video output for compatible MacroSilicon adapters.

## Compatibility

- **Driver** — Linux x86_64 with compatible kernel headers and a build toolchain. The module declares USB IDs `534d:6021`, `534d:0821`, `345f:9132`, `345f:9133`, and `345f:9135`. Run `lsusb` to identify your adapter.
- **App** — Python 3.10 or later, GTK 4 with PyGObject and Cairo, and `xrandr` in an X11 session. The app and driver can be installed separately.

Builds of `ms912x` 1.1.0 were verified against the following x86_64 kernels. This table covers compilation.

| Kernel headers | Versions tested |
| --- | --- |
| Ubuntu | `6.8.0-151-generic` |
| Debian 13 | `6.12.117+deb13` |
| Ubuntu mainline | `6.6.120`, `6.18.1`, `7.2.0`, `7.3.0` |

Version 1.1.1 was also built and tested on a real `534d:6021` adapter with Ubuntu kernel `6.8.0-151-generic`. See [USB 2.0 performance](#usb-20-performance) for the outcome.

## Install the app

The following commands download Display Relay and its bundled driver, then install the desktop dependencies and app on Ubuntu.

```bash
git clone https://github.com/eealanoca/display-relay.git
cd display-relay
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-4.0 x11-xserver-utils
./install.sh
```

The app installs to `~/Applications/ms912x/manager` and adds a launcher and login entry for your account. Open **Display Relay** from the desktop application menu.

Connect a compatible USB adapter before running the installer. On Linux x86_64, setup detects the adapter and, when the running kernel has no `ms912x` module, asks for administrator access to build, register, and load the bundled driver. On Ubuntu and Debian, this step downloads missing build dependencies through APT. Use `./install.sh --app-only` for a desktop-only installation. If you connect the adapter later, run `./install.sh` again or follow the driver-only steps below.

- **Automatic** selects the monitor's preferred resolution when the driver exposes it, or selects an available mode otherwise.
- **Manual** lets you choose a resolution and refresh rate. You have 15 seconds to confirm a change before the app restores the previous mode.
- The automatic settings option applies your saved profile at login and when the monitor is reconnected.
- **Diagnostics** shows the active output, detected modes, and USB connection.

The selected refresh rate in Hz describes the output signal. The effective frame rate depends on graphics activity, the driver, and the USB link. The tested HP LA2405x reports a native mode of 1920 × 1200. The driver advertises modes up to 1920 pixels wide through the tested `534d:6021` adapter, with 1920 × 1080 as the widest available resolution. The computer's direct HDMI output supports the native mode in this setup. [HP monitor specifications](https://support.hp.com/us-en/product/product-specs/hp/model/5234166)

## Build and install the driver

Use the driver-only setup to build and register the kernel module with administrator access. On Ubuntu and Debian, the installer uses APT to obtain missing tools and kernel headers. On other distributions, install DKMS, a compatible compiler and the relevant kernel headers through your distribution's package manager.

```bash
sudo ./install.sh --driver
```

DKMS uses the driver source in this checkout and maintains the registered module across kernel updates. Setup activates the installed version on the running kernel when the previous module has no bound USB devices or active users. If an adapter is driving a display, setup leaves the current module loaded.

Some Xorg versions can crash when a USB display adapter is removed during the graphical session. If the adapter is connected, finish the Xorg session before unplugging it. Run setup with the adapter disconnected and reconnect after setup reports that the new version is loaded.

To target a different installed kernel, run `sudo ./install.sh --driver --kernel RELEASE`. On Secure Boot systems, follow your distribution's DKMS module signing procedure if the kernel rejects the module.

Use these commands to build and inspect a test module from source.

```bash
make -C driver
modinfo ./driver/ms912x.ko
```

The build also accepts `KVER=RELEASE` and writes `driver/ms912x.ko`. It runs in a temporary directory, so the project path can contain spaces.

## USB 2.0 performance

Exact pixel comparison is enabled by default for adapters connected at 480 Mb/s. It uses about 8.8 MiB of host memory per active adapter. The driver limits each DMA mapping to the transfer payload and can start a prepared transfer while it compares the next frame. Version 1.1.2 keeps the comparison cache valid after full-screen repaints and uses compositor damage hints across framebuffer swaps. A small change after a repaint can then return to partial uploads as soon as both adapter buffers are current. To disable pixel comparison, add `options ms912x pixel_diff=0` to a file in `/etc/modprobe.d/` and reload the module.

Version 1.1.3 switches USB 2 frame data to chunks of up to 64 KiB after a timeout, with one five-second deadline per frame. It attempts to clear the bulk endpoint once per series of consecutive timeouts or stalls while keeping the USB interface bound, then resumes with a full update. The kernel log records how many bytes transferred before an error. This recovery path is covered by simulated USB tests and awaits validation on physical adapters.

```bash
cc -O2 -std=gnu17 tests/test_pixel_delta.c -o /tmp/test-pixel-delta && /tmp/test-pixel-delta
```

In this synthetic 1080p test, the desktop marks the whole screen as changed while only a region of 96 × 48 pixels changes. The computed payload drops from **4,147,216 to 9,232 bytes per frame**, including 16 bytes of framing. These values describe modeled transfer sizes.

On the real HP LA2405x at 1080p and 60 Hz, version 1.1.0 reduced the typical payload for small updates and completed fewer transfers per second than 1.0.1. Version 1.1.1 recovered full-screen update cadence, while updates during small movements remained less regular in USB captures. Version 1.1.1 remains a test build on that setup.

## Uninstall

Run `./install.sh --uninstall` to remove the app and launchers. To remove a DKMS driver, look up the registered version with `dkms status ms912x` and run `sudo dkms remove ms912x/RELEASE --all`, replacing `RELEASE` with the registered driver version.

## Driver source

The driver derives from [rhgndf/ms912x at commit 061ba0c](https://github.com/rhgndf/ms912x/commit/061ba0c1114482a6b80919fd1c048abe70fcc92). The code in `driver/` retains its [GPL-2.0-only license](driver/LICENSE).
