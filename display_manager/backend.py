"""Display modes and automatic profiles for the Linux X11 session."""

import argparse
from dataclasses import dataclass
import fcntl
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time


class DisplayError(RuntimeError):
    pass


@dataclass(frozen=True)
class Mode:
    width: int
    height: int
    rate: float
    preferred: bool = False

    @property
    def resolution(self):
        return self.width, self.height


@dataclass(frozen=True)
class Display:
    name: str
    label: str
    identity: str
    transport: str
    native: tuple[int, int] | None
    modes: tuple[Mode, ...]
    current: Mode | None
    enabled: bool
    primary: bool
    usb_speed: str | None
    native_rate: float | None = None
    position: tuple[int, int] | None = None
    usb_id: str | None = None


@dataclass(frozen=True)
class Connector:
    name: str
    identifier: str
    edid: bytes
    transport: str
    usb_speed: str | None = None
    usb_id: str | None = None


DRM_PATH = Path('/sys/class/drm')
USB_PATH = Path('/sys/bus/usb/devices')
OUTPUT_HEADER = re.compile(r'^(\S+) (connected|disconnected)\b(.*)$')
POSITION = re.compile(r'\b\d+x\d+([+-]\d+)([+-]\d+)')
MODE_LINE = re.compile(r'^\s+(\d+)x(\d+)\s+(.+)$')
RATE = re.compile(r'^(\d+(?:\.\d+)?)([*+]*)$')
EDID_LINE = re.compile(r'^\s*([0-9a-fA-F]{32})\s*$')
DIRECT_CONNECTORS = ('HDMI', 'DP', 'DisplayPort', 'DVI', 'VGA')
ADAPTER_IDS = {'534d:6021', '534d:0821', '345f:9132', '345f:9133', '345f:9135'}


def _text(path):
    try:
        return path.read_text().strip()
    except OSError:
        return ''


def _bytes(path):
    try:
        return path.read_bytes()
    except OSError:
        return b''


def _xrandr(*arguments):
    if os.environ.get('XDG_SESSION_TYPE') == 'wayland':
        raise DisplayError('This version requires an X11 session. On Ubuntu, choose “Ubuntu on Xorg” at sign-in.')
    try:
        result = subprocess.run(
            ['xrandr', *arguments], capture_output=True, text=True, timeout=6,
            env={**os.environ, 'LC_ALL': 'C'}, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise DisplayError('Could not query XRandR. Check that an X11 session is active.') from error
    if result.returncode:
        detail = result.stderr.strip() or result.stdout.strip()
        raise DisplayError(f'XRandR rejected the operation. {detail}'.strip())
    return result.stdout


def _usb_device(path):
    for parent in (path, *path.parents):
        vendor = _text(parent / 'idVendor')
        if vendor:
            return f"{vendor}:{_text(parent / 'idProduct')}", _text(parent / 'speed')
    return None, ''


def _connectors():
    connectors = []
    for path in DRM_PATH.glob('card*-*'):
        if _text(path / 'status') != 'connected':
            continue
        usb_id, speed = _usb_device(path.resolve())
        name = path.name.split('-', 1)[1]
        if usb_id:
            transport = 'USB'
            if speed == '480':
                transport = 'USB 2'
            elif speed.isdecimal() and int(speed) >= 5000:
                transport = 'USB 3'
        else:
            transport = 'Direct HDMI' if name.startswith('HDMI') else name.split('-', 1)[0]
        connectors.append(Connector(
            name, _text(path / 'connector_id'), _bytes(path / 'edid'), transport,
            f'{speed} Mb/s' if speed else None, usb_id,
        ))
    return connectors


def _match_connector(connectors, identifier, edid):
    by_edid = [item for item in connectors if edid and item.edid == edid]
    if identifier:
        by_id = [item for item in (by_edid or connectors) if item.identifier == identifier
                 and (not edid or not item.edid or item.edid == edid)]
        if len(by_id) == 1:
            return by_id[0]
    if len(by_edid) == 1:
        return by_edid[0]
    return None


def _edid_details(edid, name):
    base = edid[:128]
    if len(base) != 128 or not base.startswith(bytes.fromhex('00ffffffffffff00')) or sum(base) % 256:
        return name, name, None, None
    label = name
    serial = ''
    native = native_rate = None
    # EDID puts the preferred timing in the first detailed descriptor.
    for offset in range(54, 126, 18):
        descriptor = base[offset:offset + 18]
        clock = int.from_bytes(descriptor[:2], 'little') * 10000
        if not clock:
            value = descriptor[5:18].split(b'\n')[0].decode('ascii', errors='ignore').strip(' \0')
            value = ''.join(char for char in value if char.isprintable())
            if descriptor[3] == 0xFC and value:
                label = value
            if descriptor[3] == 0xFF:
                serial = value
        elif offset == 54 and (base[24] & 2 or tuple(base[18:20]) >= (1, 4)):
            width = descriptor[2] + ((descriptor[4] & 0xF0) << 4)
            height = descriptor[5] + ((descriptor[7] & 0xF0) << 4)
            h_blank = descriptor[3] + ((descriptor[4] & 0x0F) << 8)
            v_blank = descriptor[6] + ((descriptor[7] & 0x0F) << 8)
            if width and height:
                native = width, height
                native_rate = clock / ((width + h_blank) * (height + v_blank))
    binary_serial = int.from_bytes(base[12:16], 'little')
    if not serial and binary_serial not in {0, 0x01010101, 0xFFFFFFFF}:
        serial = str(binary_serial)
    # Keep profiles separate for identical monitors without a usable serial.
    fingerprint = base[8:12] + serial.encode() if serial else base + name.encode()
    return label, sha256(fingerprint).hexdigest()[:24], native, native_rate


def _output_blocks(result):
    header = None
    lines = []
    for line in result.splitlines():
        match = OUTPUT_HEADER.match(line)
        if match:
            if header is not None:
                yield header, lines
            header = match.groups()
            lines = []
        elif header is not None:
            lines.append(line)
    if header is not None:
        yield header, lines


def _parse_displays(result, connectors):
    displays = []
    for (name, status, attributes), lines in _output_blocks(result):
        if status != 'connected' or name.startswith(('eDP', 'LVDS', 'DSI', 'XWAYLAND')):
            continue
        edid_parts = []
        identifier = ''
        reading_edid = False
        modes = {}
        current = None
        non_desktop = False
        for line in lines:
            value = line.strip()
            if value == 'EDID:':
                reading_edid = True
                continue
            if reading_edid:
                chunk = EDID_LINE.match(line)
                if chunk:
                    edid_parts.append(chunk[1])
                    continue
                reading_edid = False
            if value.startswith('CONNECTOR_ID:'):
                identifier = value.partition(':')[2].strip()
            if value == 'non-desktop: 1':
                non_desktop = True
            mode_line = MODE_LINE.match(line)
            if not mode_line:
                continue
            width, height = map(int, mode_line.groups()[:2])
            for token in mode_line[3].split():
                match = RATE.fullmatch(token)
                if match:
                    rate, flags = float(match[1]), match[2]
                    key = width, height, rate
                    old = modes.get(key)
                    mode = Mode(width, height, rate, '+' in flags or bool(old and old.preferred))
                    modes[key] = mode
                    if '*' in flags:
                        current = mode
        if non_desktop:
            continue
        edid = bytes.fromhex(''.join(edid_parts))
        connector = _match_connector(connectors, identifier, edid)
        if not connector and not name.startswith(DIRECT_CONNECTORS):
            continue
        label, identity, native, native_rate = _edid_details(edid or (connector.edid if connector else b''), name)
        position = POSITION.search(attributes)
        if current:
            current = modes[(*current.resolution, current.rate)]
        displays.append(Display(
            name, label, identity, connector.transport if connector else 'Video', native,
            tuple(modes.values()), current, position is not None, 'primary' in attributes.split(),
            connector.usb_speed if connector else None, native_rate,
            tuple(map(int, position.groups())) if position else None, connector.usb_id if connector else None,
        ))
    return sorted(displays, key=lambda item: (not bool(item.usb_id), item.name))


def get_displays():
    result = _xrandr('--current', '--props')
    if re.search(r'^XWAYLAND\S* connected\b', result, re.MULTILINE):
        raise DisplayError('This version requires an X11 session. On Ubuntu, choose “Ubuntu on Xorg” at sign-in.')
    return _parse_displays(result, _connectors())


def recommended_mode(display):
    native_modes = [mode for mode in display.modes if mode.resolution == display.native]
    if native_modes:
        return min(native_modes, key=lambda mode: (not mode.preferred, abs(mode.rate - (display.native_rate or 60))))
    return max(display.modes, default=None, key=lambda mode: (
        mode.preferred, mode.width * mode.height, -abs(mode.rate - 60), mode.width,
    ))


def _live_display(display):
    match = next((item for item in get_displays() if item.name == display.name and item.identity == display.identity), None)
    if match is None:
        raise DisplayError('The display was disconnected. Reconnect it and refresh the display list.')
    return match


def _apply(display, mode, position=None):
    if not mode:
        _xrandr('--output', display.name, '--off')
        return
    available = next((item for item in display.modes if item.resolution == mode.resolution and item.rate == mode.rate), None)
    if available is None:
        raise DisplayError('The current display and connection do not support this mode.')
    arguments = ['--output', display.name, '--mode', f'{available.width}x{available.height}', '--rate', str(available.rate)]
    if position:
        arguments += ['--pos', f'{position[0]}x{position[1]}']
    elif not display.enabled:
        for (name, status, attributes), _ in _output_blocks(_xrandr('--current')):
            if status == 'connected' and name != display.name and 'primary' in attributes.split() and POSITION.search(attributes):
                arguments += ['--right-of', name]
                break
    _xrandr(*arguments)


def apply_mode(display, mode):
    if mode is None:
        raise DisplayError('Choose an available resolution and refresh rate.')
    _apply(_live_display(display), mode)


def restore_mode(display, mode_or_none):
    _apply(_live_display(display), mode_or_none, display.position)


def _config_path():
    config_home = Path(os.environ.get('XDG_CONFIG_HOME', ''))
    if not config_home.is_absolute():
        config_home = Path.home() / '.config'
    return config_home / 'pantallas-usb' / 'settings.json'


def get_settings():
    settings = {'autostart': True, 'profiles': {}}
    try:
        saved = json.loads(_config_path().read_text())
    except (OSError, ValueError):
        return settings
    if isinstance(saved, dict):
        if isinstance(saved.get('autostart'), bool):
            settings['autostart'] = saved['autostart']
        if isinstance(saved.get('profiles'), dict):
            settings['profiles'] = {key: value for key, value in saved['profiles'].items() if isinstance(value, dict)}
    return settings


def _update_settings(change):
    path = _config_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with (path.parent / 'settings.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            settings = get_settings()
            change(settings)
            with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False) as output:
                temporary = Path(output.name)
                try:
                    json.dump(settings, output, indent=2)
                    output.write('\n')
                    output.flush()
                    os.replace(temporary, path)
                finally:
                    temporary.unlink(missing_ok=True)
    except OSError as error:
        raise DisplayError(f'Could not save settings. {error}') from error


def save_profile(display, automatic, mode):
    if not automatic and mode is None:
        raise DisplayError('Choose a display mode before saving the manual profile.')
    profile = {'automatic': bool(automatic)}
    if not automatic:
        profile.update(width=mode.width, height=mode.height, rate=mode.rate)
    _update_settings(lambda settings: settings['profiles'].__setitem__(display.identity, profile))


def set_autostart(enabled):
    _update_settings(lambda settings: settings.update(autostart=bool(enabled)))


def _profile_mode(display, profiles):
    profile = profiles.get(display.identity, {})
    if profile.get('automatic') is False:
        rate = profile.get('rate')
        if type(rate) in (int, float) and math.isfinite(rate):
            for mode in display.modes:
                if mode.resolution == (profile.get('width'), profile.get('height')) and abs(mode.rate - rate) < 0.01:
                    return mode
    return recommended_mode(display)


def _mode_text(mode):
    return f'{mode.width} × {mode.height} · {mode.rate:g} Hz' if mode else 'No active mode'


def connected_adapter_ids(usb_path=USB_PATH):
    if not usb_path.is_dir():
        return []
    return sorted({
        f"{_text(path / 'idVendor')}:{_text(path / 'idProduct')}" for path in usb_path.iterdir()
    } & ADAPTER_IDS)


def diagnostics(displays):
    usb_ids = connected_adapter_ids()
    driver = Path('/sys/module/ms912x')
    version = _text(driver / 'version')
    driver_status = 'loaded' if driver.is_dir() else 'not loaded'
    if version:
        driver_status = f'{driver_status} · {version}'
    lines = [
        'Display Relay', f'Kernel {os.uname().release}',
        f"Session {os.environ.get('XDG_SESSION_TYPE') or ('X11' if os.environ.get('DISPLAY') else 'no graphical session')}",
        f'ms912x driver {driver_status}',
        f"MacroSilicon adapters {', '.join(usb_ids) or 'none detected'}",
    ]
    if not displays:
        lines.append('No external displays detected')
    for display in displays:
        native = ' × '.join(map(str, display.native)) if display.native else 'no EDID data'
        lines.extend((
            '', f'{display.label} [{display.name}]',
            f"Connection {display.transport}{' · ' + display.usb_speed if display.usb_speed else ''}",
            f'Active {_mode_text(display.current)}', f'Native {native}',
            f'Recommended {_mode_text(recommended_mode(display))}',
            'Available modes', *(_mode_text(mode) for mode in display.modes),
        ))
    return '\n'.join(lines)


def watch():
    lock_root = Path(os.environ.get('XDG_RUNTIME_DIR') or _config_path().parent)
    lock_root.mkdir(parents=True, exist_ok=True)
    with (lock_root / 'pantallas-usb-watch.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        _watch_connected_displays()


def _watch_connected_displays():
    handled = set()
    seen = set()
    while Path(__file__).is_file():
        settings = get_settings()
        if settings['autostart']:
            try:
                displays = get_displays()
                # Adapt via USB, or on direct connections explicitly configured in the app.
                candidates = [item for item in displays if item.usb_id in ADAPTER_IDS or item.identity in settings['profiles']]
                present = {(item.name, item.identity) for item in candidates}
                handled.intersection_update(present)
                for display in candidates:
                    key = display.name, display.identity
                    if key in seen and key not in handled and display.modes:
                        handled.add(key)
                        target = _profile_mode(display, settings['profiles'])
                        if target and (not display.current or not _same_mode(display.current, target)):
                            try:
                                apply_mode(display, target)
                            except DisplayError as error:
                                print(error, file=sys.stderr)
                seen = present
            except DisplayError:
                seen.clear()
        else:
            handled.clear()
            seen.clear()
        time.sleep(3)


def _same_mode(first, second):
    return first.resolution == second.resolution and abs(first.rate - second.rate) < 0.01


def main():
    parser = argparse.ArgumentParser(description='Configure external displays')
    parser.add_argument('--watch', action='store_true', help='apply profiles at startup and when displays reconnect')
    args = parser.parse_args()
    if args.watch:
        if os.environ.get('XDG_SESSION_TYPE') != 'wayland' and os.environ.get('DISPLAY'):
            watch()
    else:
        try:
            print(diagnostics(get_displays()))
        except DisplayError as error:
            parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
