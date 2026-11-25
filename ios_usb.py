#!/usr/bin/env python3
"""Attach only a cabled iPhone or iPad to the running Reims VM over QMP."""
import argparse
import os
import re
import time
from pathlib import Path

from pin_reims import qmp

SOCKET = str(Path(__file__).parent / 'reims/qmp.sock')
USB = Path('/sys/bus/usb/devices')
DEVICE = 'ios-debug-phone'
PERIPHERAL = '/machine/peripheral'
QOM = f'{PERIPHERAL}/{DEVICE}'


def call(command, args=None):
    return list(qmp(SOCKET, [(command, args or {})]))[0]


def prop(name):
    return call('qom-get', {'path': QOM, 'property': name})


def exists():
    return any(item['name'] == DEVICE for item in call('qom-list', {'path': PERIPHERAL}))


def find_phone(port):
    matches = []
    for node in USB.iterdir():
        if not re.fullmatch(r'[0-9]+-[0-9]+(?:\.[0-9]+)*', node.name):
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
    parser.add_argument('action', choices=('attach', 'status', 'detach'))
    parser.add_argument('--port', help='physical Linux USB topology name, e.g. 1-1')
    args = parser.parse_args()
    try:
        if args.action == 'status':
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
