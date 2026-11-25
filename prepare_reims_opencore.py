#!/usr/bin/env python3
"""Prepare a separate OpenCore image for Reims without modifying the original."""
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import tempfile
import tomllib

HERE = Path(__file__).resolve().parent
UPSTREAM = HERE.parent / 'reims-vgpu'
SOURCE = HERE / 'OpenCore' / 'OpenCore_updated.qcow2'
STATE = HERE / 'reims'
OUT = STATE / 'opencore-macintosh.qcow2'


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def main():
    STATE.mkdir(mode=0o700, exist_ok=True)
    kexts = UPSTREAM / 'guest' / 'prebuilt'
    with (kexts / 'set.toml').open('rb') as f:
        entries = tomllib.load(f)['kext']
    with tempfile.TemporaryDirectory(prefix='prepare-', dir=STATE) as scratch:
        tmp = Path(scratch)
        raw = tmp / 'opencore.raw'
        cfg = tmp / 'config.plist'
        staged = tmp / 'opencore.qcow2'
        run('qemu-img', 'convert', '-f', 'qcow2', '-O', 'raw', SOURCE, raw)
        table = json.loads(run('sfdisk', '--json', raw, capture_output=True).stdout)['partitiontable']
        efi, = (p for p in table['partitions'] if p['type'].lower() == 'c12a7328-f81f-11d2-ba4b-00a0c93ec93b')
        offset = efi['start'] * table['sectorsize']
        fat = f'{raw}@@{offset}'
        run('mcopy', '-i', fat, '::/EFI/OC/config.plist', cfg)
        with cfg.open('rb') as f:
            config = plistlib.load(f)
        # Filesystem lock + allow APFS: skip the EFI ESP and boot the only
        # normal OS entry (Macintosh HD), even with a fresh UEFI variable store.
        config['Misc']['Security']['ScanPolicy'] = 0x101
        config['Misc']['Boot']['ShowPicker'] = False
        config['Misc']['Boot']['HideAuxiliary'] = True
        add = config['Kernel']['Add']
        bundled = {entry['BundlePath'] for entry in entries}
        if bundled.intersection(k['BundlePath'] for k in add):
            raise SystemExit('The original OpenCore config already has Reims kext entries; not overwriting.')
        for kext in add:
            if kext['BundlePath'] == 'WhateverGreen.kext':
                kext['Enabled'] = False  # Reims uses its own framebuffer instead.
        for entry in entries:
            bundle = kexts / entry['BundlePath']
            executable = bundle / entry['ExecutablePath']
            if hashlib.sha256(executable.read_bytes()).hexdigest() != entry['sha256']:
                raise SystemExit(f'Upstream manifest does not match {executable}')
            run('mcopy', '-s', '-i', fat, bundle, '::/EFI/OC/Kexts/')
            add.append({'Enabled': True, **{k: v for k, v in entry.items() if k != 'sha256'}})
        with cfg.open('wb') as f:
            plistlib.dump(config, f)
        run('mcopy', '-o', '-i', fat, cfg, '::/EFI/OC/config.plist')
        run('qemu-img', 'convert', '-f', 'raw', '-O', 'qcow2', raw, staged)
        run('qemu-img', 'check', '-f', 'qcow2', staged)
        verified = tmp / 'readback.raw'
        run('qemu-img', 'convert', '-f', 'qcow2', '-O', 'raw', staged, verified)
        verified_fat = f'{verified}@@{offset}'
        readback = tmp / 'readback.plist'
        run('mcopy', '-i', verified_fat, '::/EFI/OC/config.plist', readback)
        if readback.read_bytes() != cfg.read_bytes():
            raise SystemExit('OpenCore config readback differs')
        for entry in entries:
            for rel in (entry['ExecutablePath'], entry['PlistPath']):
                rel = f"{entry['BundlePath']}/{rel}"
                run('mcopy', '-o', '-i', verified_fat, f'::/EFI/OC/Kexts/{rel}', tmp / 'readback-kext')
                if (tmp / 'readback-kext').read_bytes() != (kexts / rel).read_bytes():
                    raise SystemExit(f'OpenCore kext readback differs: {rel}')
        if OUT.exists():
            raise SystemExit(f'{OUT} already exists; not replacing it')
        os.rename(staged, OUT)
    vars_file = STATE / 'OVMF_VARS.fd'
    if not vars_file.exists():
        shutil.copyfile(HERE / 'OVMF_VARS-current.fd', vars_file)
    print(f'Prepared {OUT} and verified all {len(entries)} driver bundles; original EFI untouched.')


if __name__ == '__main__':
    main()
