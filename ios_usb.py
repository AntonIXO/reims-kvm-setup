#!/usr/bin/env python3
"""Attach a cabled iPhone or iPad over QMP, or remember its port for future launches."""
import argparse
import os
import re
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from pin_reims import qmp

STATE = Path(__file__).resolve().parent / 'reims'
SOCKET = str(STATE / 'qmp.sock')
USB = Path('/sys/bus/usb/devices')
DEVICE = 'ios-debug-phone'
PERIPHERAL = '/machine/peripheral'
QOM = f'{PERIPHERAL}/{DEVICE}'
PORT = r'[1-9][0-9]{0,2}-[1-9][0-9]*(?:\.[1-9][0-9]*)*'
SELECTION = 'ios-usb-port'
SERVICE = 'usbmuxd.service'
SYSTEMCTL = '/usr/bin/systemctl'

# The privileged child holds only a session-scoped mask. EOF from the launcher
# releases it, without asking for another password during shutdown.
MUX_SCOPE = r'''
set -eu
unit=usbmuxd.service
ctl=/usr/bin/systemctl
mask=/run/systemd/system/usbmuxd.service
[[ $("$ctl" show -p LoadState --value "$unit") != masked ]]
was_active=$("$ctl" show -p ActiveState --value "$unit")
restore() {
    if [[ $(/usr/bin/readlink -- "$mask") == /dev/null ]]; then
        "$ctl" unmask --runtime "$unit"
        case "$was_active" in active|activating|reloading) "$ctl" start "$unit" ;; esac
    fi
}
trap restore EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
"$ctl" mask --runtime --now "$unit" >&2
[[ $("$ctl" show -p LoadState --value "$unit") == masked ]]
[[ $("$ctl" show -p ActiveState --value "$unit") == inactive ]]
printf 'ready\n'
read -r _ || true
'''


class MuxUnavailable(RuntimeError):
    pass


def mux_state():
    result = subprocess.run([SYSTEMCTL, 'show', '-p', 'LoadState', '-p', 'ActiveState', SERVICE],
                            capture_output=True, text=True, timeout=5)
    state = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    if state.get('LoadState') == 'not-found':
        return 'not-found', state.get('ActiveState')
    if result.returncode or not {'LoadState', 'ActiveState'} <= state.keys():
        raise MuxUnavailable('cannot read Linux usbmuxd state')
    return state['LoadState'], state['ActiveState']


@contextmanager
def usbmux_scope():
    try:
        load, active = mux_state()
    except (OSError, subprocess.SubprocessError) as exc:
        raise MuxUnavailable(f'cannot inspect Linux usbmuxd: {exc}') from exc
    if load == 'not-found' or (load, active) == ('masked', 'inactive'):
        yield
        return
    sudo = ['sudo'] if sys.stdin.isatty() else ['sudo', '-n']
    try:
        proc = subprocess.Popen([*sudo, '/usr/bin/bash', '-c', MUX_SCOPE],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    except OSError as exc:
        raise MuxUnavailable(f'cannot reserve USB for QEMU: {exc}') from exc
    assert proc.stdin is not None and proc.stdout is not None
    taken = False
    try:
        taken = proc.stdout.readline().strip() == 'ready'
        if not taken:
            raise MuxUnavailable('cannot reserve USB for QEMU; start from a terminal and authorize sudo')
        yield
    finally:
        proc.stdin.close()
        try:
            result = proc.wait(timeout=20)
        finally:
            proc.stdout.close()
        if taken and (result or mux_state()[0] == 'masked'):
            raise RuntimeError('Linux usbmuxd did not restore after the VM exited; check systemctl status usbmuxd')


def remembered_device(state):
    try:
        text = (state / SELECTION).read_text(encoding='ascii').strip()
    except FileNotFoundError:
        return None
    if not re.fullmatch(rf'{PORT} [0-9a-f]{{4}}', text):
        raise ValueError(f'Invalid {SELECTION}; run ios_usb.py remember with the iPhone plugged in')
    port, product = text.split(' ')
    bus, route = port.split('-', 1)
    return (f'usb-host,id={DEVICE},bus=xhci.0,hostbus={bus},hostport={route},'
            f'vendorid=0x05ac,productid=0x{product},guest-reset=off,reset-on-close=off')


def remember(state, port, product):
    state.mkdir(mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', dir=state, encoding='ascii', delete=False) as file:
        tmp = Path(file.name)
        try:
            file.write(f'{port} {product:04x}\n')
            file.flush()
            tmp.replace(state / SELECTION)
        finally:
            tmp.unlink(missing_ok=True)


def call(command, args=None):
    return list(qmp(SOCKET, [(command, args or {})]))[0]


def prop(name):
    return call('qom-get', {'path': QOM, 'property': name})


def exists():
    return any(item['name'] == DEVICE for item in call('qom-list', {'path': PERIPHERAL}))


def find_phone(port):
    matches = []
    for node in USB.iterdir():
        if not re.fullmatch(PORT, node.name):
            continue
        if port and node.name != port:
            continue
        try:
            if (node / 'idVendor').read_text().strip() != '05ac':
                continue
            model = (node / 'product').read_text().strip()
            if not model.startswith(('iPhone', 'iPad')):
                continue
            bus = int((node / 'busnum').read_text())
            address = int((node / 'devnum').read_text())
            pid = int((node / 'idProduct').read_text(), 16)
            matches.append((node.name, model, bus, address, pid))
        except FileNotFoundError:
            continue  # device disconnected or re-enumerated
    if not matches:
        raise ValueError('No Apple iPhone or iPad found at the requested USB port')
    if len(matches) > 1:
        raise ValueError('Multiple iOS devices; pass --port with one of: ' + ', '.join(x[0] for x in matches))
    return matches[0]


def show():
    if not exists():
        print('No iOS device configured in the Reims VM')
        return
    port = f'{prop("hostbus")}-{prop("hostport")}'
    state = 'connected over USB' if prop('attached') else 'waiting for the host USB device'
    print(f'iOS device on Linux USB port {port}: {state}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('attach', 'status', 'detach', 'remember', 'forget'))
    parser.add_argument('--port', help='physical Linux USB topology name, e.g. 1-1')
    args = parser.parse_args()
    try:
        if args.action == 'remember':
            port, model, _, _, product = find_phone(args.port)
            remember(STATE, port, product)
            print(f'{model} on Linux USB port {port} saved for automatic passthrough')
        elif args.action == 'forget':
            (STATE / SELECTION).unlink(missing_ok=True)
            print('Automatic iOS passthrough disabled for future launches')
        elif args.action == 'status':
            show()
        elif args.action == 'detach':
            if exists():
                call('device_del', {'id': DEVICE})
                deadline = time.monotonic() + 4
                while exists() and time.monotonic() < deadline:
                    time.sleep(0.1)
                if exists():
                    raise RuntimeError('QEMU did not confirm USB detachment')
            show()
        else:
            port, model, bus, addr, pid = find_phone(args.port)
            if exists():
                if (prop('hostbus'), prop('hostport'), prop('vendorid'), prop('productid')) != (bus, port.split('-', 1)[1], 0x05ac, pid):
                    raise ValueError('A different port or device is configured; detach it before switching')
            else:
                if not os.access(f'/dev/bus/usb/{bus:03d}/{addr:03d}', os.R_OK | os.W_OK):
                    raise PermissionError('The VM user cannot open this iOS device; check its udev/seat permissions')
                call('device_add', {'driver': 'usb-host', 'bus': 'xhci.0', 'id': DEVICE,
                                    'hostbus': bus, 'hostport': port.split('-', 1)[1],
                                    'vendorid': 0x05ac, 'productid': pid,
                                    'guest-reset': False, 'reset-on-close': False})
            show()
    except (OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
