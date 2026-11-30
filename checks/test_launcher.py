#!/usr/bin/env python3
"""Local launcher checks. Real guest disks and privileged host controls are not opened."""
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import clipboard_bridge
import ios_usb
import reims_tune as tune


class PolicyTests(unittest.TestCase):
    def test_direct_poll_scope_and_bypass(self):
        for override in (None, 'off', '4000000'):
            with self.subTest(override=override), tempfile.TemporaryDirectory() as name:
                transitions = []

                @contextmanager
                def knob(path, value):
                    transitions.append(('enter', path, value))
                    try:
                        yield
                    finally:
                        transitions.append(('restore', path, value))

                child = Mock()
                child.wait.return_value = 0
                env = dict(os.environ, DISPLAY=':fixture', REIMS_VM_DISPLAY_MODE='unchanged')
                env.pop('REIMS_VM_HALT_POLL_NS', None)
                if override is not None:
                    env['REIMS_VM_HALT_POLL_NS'] = override
                with patch.dict(os.environ, env, clear=True), patch.object(tune, 'STATE', Path(name)), \
                     patch.object(tune, 'temporary_knob', knob), patch.object(tune.subprocess, 'Popen', return_value=child), \
                     patch.object(tune, 'Mutter', side_effect=AssertionError('display must stay unchanged')):
                    self.assertEqual(tune.launch('1080p60-vrr', '', False, direct=True), 0)
                self.assertEqual(transitions, [] if override == 'off' else [
                    ('enter', tune.POLL, '4000000'), ('restore', tune.POLL, '4000000')])

    def test_locked_vm_is_not_touched(self):
        with tempfile.TemporaryDirectory() as name, (Path(name) / 'launch.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.dict(os.environ, {'DISPLAY': ':fixture'}), patch.object(tune, 'STATE', Path(name)), \
                 patch.object(tune, 'temporary_knob') as knob:
                with self.assertRaisesRegex(RuntimeError, 'already running'):
                    tune.launch('1080p60-vrr', '', False, direct=True)
                knob.assert_not_called()

    def test_clipboard_requires_trusted_ssh_and_selectable_guest_user(self):
        with patch.dict(os.environ, {'REIMS_VM_SSH_USER': 'fixture-guest'}):
            args = clipboard_bridge.guest_ssh(2222)
        self.assertIn('StrictHostKeyChecking=yes', args)
        self.assertEqual(args[args.index('-l') + 1], 'fixture-guest')
        self.assertEqual(args[-1], '127.0.0.1')

    def test_measurements_reject_trial_promoted_to_default(self):
        with tempfile.TemporaryDirectory() as name:
            state = Path(name)
            default = state / 'trial-working-disk.qcow2'
            other = state / 'trial-other-disk.qcow2'
            default.touch()
            other.touch()
            (state / 'default-installation').write_text('working\n')
            for disk in (default, other):
                blocks = [{'device': 'MacHDD', 'inserted': {'file': str(disk)}}]
                with patch.object(tune, 'STATE', state), patch.object(tune, 'qmp', return_value=[blocks]):
                    if disk == default:
                        with self.assertRaisesRegex(RuntimeError, 'not the default macOS installation'):
                            tune.trial_guest()
                    else:
                        self.assertEqual(tune.trial_guest()[-1], '127.0.0.1')

    def test_named_launch_keeps_clipboard_and_honors_explicit_opt_out(self):
        for override, expected in ((None, 'on'), ('off', 'off'), ('on', 'on')):
            with self.subTest(override=override), tempfile.TemporaryDirectory() as name:
                env = dict(os.environ, DISPLAY=':fixture', REIMS_VM_RAM_MIB='3072')
                env.pop('REIMS_VM_CLIPBOARD', None)
                if override is not None:
                    env['REIMS_VM_CLIPBOARD'] = override
                child = Mock()
                child.wait.return_value = 0
                disk = Mock(f_bavail=2**32, f_frsize=4096)
                with patch.dict(os.environ, env, clear=True), patch.object(tune, 'STATE', Path(name)), \
                     patch.object(tune, 'mem_available', return_value=8192), \
                     patch.object(tune.os, 'statvfs', return_value=disk), \
                     patch.object(tune.subprocess, 'Popen', return_value=child) as start:
                    self.assertEqual(tune.launch('baseline', 'fixture', False), 0)
                self.assertEqual(start.call_args.kwargs['env']['REIMS_VM_CLIPBOARD'], expected)
        self.assertEqual(tune.PROFILES['virtio-audio-sandbox']['CLIPBOARD'], 'off')

    def test_remembered_phone_uses_port_not_transient_device_address(self):
        with tempfile.TemporaryDirectory() as name:
            state = Path(name)
            self.assertIsNone(ios_usb.remembered_device(state))
            ios_usb.remember(state, '1-2.3', 0x12a8)
            self.assertEqual((state / ios_usb.SELECTION).stat().st_mode & 0o777, 0o600)
            device = ios_usb.remembered_device(state)
            assert device is not None
            self.assertIn('hostbus=1,hostport=2.3,vendorid=0x05ac,productid=0x12a8', device)
            self.assertNotIn('hostaddr', device)
            (state / ios_usb.SELECTION).write_text('1-2,pcap=/file 12a8')
            with self.assertRaises(ValueError):
                ios_usb.remembered_device(state)

    def test_unavailable_usbmux_authorization_does_not_prevent_vm_launch(self):
        with tempfile.TemporaryDirectory() as name:
            state = Path(name)
            ios_usb.remember(state, '1-2', 0x12a8)
            env = dict(os.environ, DISPLAY=':fixture', REIMS_VM_DISPLAY_MODE='unchanged',
                       REIMS_VM_HALT_POLL_NS='off', REIMS_VM_IOS_USB='auto', _REIMS_IOS_USB_DEVICE='ignore me')
            child = Mock()
            child.wait.return_value = 0
            with patch.dict(os.environ, env, clear=True), patch.object(tune, 'STATE', state), \
                 patch.object(ios_usb, 'usbmux_scope', side_effect=ios_usb.MuxUnavailable('test: no sudo')), \
                 patch.object(tune.subprocess, 'Popen', return_value=child) as start:
                self.assertEqual(tune.launch('1080p60-vrr', '', False, direct=True), 0)
            self.assertNotIn('_REIMS_IOS_USB_DEVICE', start.call_args.kwargs['env'])

    def test_mux_scope_preserves_preexisting_mask(self):
        with patch.object(ios_usb, 'mux_state', return_value=('masked', 'inactive')), \
             patch.object(ios_usb.subprocess, 'Popen') as start:
            with ios_usb.usbmux_scope():
                start.assert_not_called()
            start.assert_not_called()

    def test_mux_scope_script_restores_active_service_on_eof(self):
        with tempfile.TemporaryDirectory() as name:
            state = Path(name)
            active = state / 'active'
            mask = state / 'usbmuxd.service'
            stub = state / 'systemctl'
            active.touch()
            stub.write_text('''#!/usr/bin/bash
set -eu
case "$1 ${3:-}" in
  'show LoadState') if [[ -L $FIXTURE_MASK ]]; then echo masked; else echo loaded; fi ;;
  'show ActiveState') if [[ -e $FIXTURE_ACTIVE ]]; then echo active; else echo inactive; fi ;;
  'mask --now') ln -s /dev/null "$FIXTURE_MASK"; rm "$FIXTURE_ACTIVE" ;;
  'unmask usbmuxd.service') rm "$FIXTURE_MASK" ;;
  'start ') touch "$FIXTURE_ACTIVE" ;;
  *) exit 2 ;;
esac
''')
            stub.chmod(0o700)
            script = ios_usb.MUX_SCOPE.replace(ios_usb.SYSTEMCTL, str(stub)).replace(
                '/run/systemd/system/usbmuxd.service', str(mask))
            with subprocess.Popen(['/usr/bin/bash', '-c', script], text=True,
                                  env=dict(os.environ, FIXTURE_MASK=str(mask), FIXTURE_ACTIVE=str(active)),
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
                assert proc.stdin is not None and proc.stdout is not None
                try:
                    self.assertEqual(proc.stdout.readline().strip(), 'ready')
                    self.assertTrue(mask.is_symlink())
                    self.assertFalse(active.exists())
                finally:
                    proc.stdin.close()
                self.assertEqual(proc.wait(timeout=5), 0)
            self.assertFalse(mask.is_symlink())
            self.assertTrue(active.exists())

    @unittest.skipUnless(all(os.access(d, os.R_OK | os.W_OK) for d in ('/dev/kvm', '/dev/udmabuf')),
                         'the launcher checks for KVM and udmabuf access')
    def test_direct_launcher_audio_cpu_and_network_argv(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            vm = root / 'vm'
            state = vm / 'reims'
            binary = state / 'bin-zen4' / 'qemu-system-x86_64'
            binary.parent.mkdir(parents=True)
            for script in ('run_vm.sh', 'run_vm_reims.sh', 'reims_local.sh', 'reims_tune.py', 'pin_reims.py', 'ios_usb.py'):
                shutil.copy2(ROOT / script, vm / script)
            binary.write_text('#!/usr/bin/python3\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n')
            binary.chmod(0o700)
            for name in ('mac_hdd_ng.img', 'reims/opencore-macintosh.qcow2', 'reims/OVMF_VARS.fd',
                         'reims/bin-zen4/reims-vgpu-compile'):
                (vm / name).touch()
            # The binary is a test double and never consumes any real OSK.
            (state / 'apple-smc-osk').write_text('x' * 64 + '\n')
            passt = state / 'bin' / 'passt'
            passt.parent.mkdir()
            passt.touch(mode=0o700)
            rom = root / 'reims-vgpu' / 'firmware' / 'prebuilt' / 'ReimsGraphics.rom'
            rom.parent.mkdir(parents=True)
            rom.touch()
            tools = root / 'tools'
            tools.mkdir()
            (tools / 'qemu-img').symlink_to(shutil.which('true') or '/usr/bin/true')
            env = {k: v for k, v in os.environ.items() if not k.startswith('REIMS_VM_')}
            env.update(DISPLAY=':fixture', REIMS_VM_DISPLAY_MODE='unchanged', REIMS_VM_HALT_POLL_NS='off',
                       REIMS_VM_CLIPBOARD='off', REIMS_VM_PIN='off', TMPDIR=path,
                       PATH=str(tools) + os.pathsep + os.environ['PATH'])
            (tools / 'sudo').symlink_to(shutil.which('false') or '/usr/bin/false')
            # Only the copied fixture helper is changed. Never call real sudo.
            helper = vm / 'ios_usb.py'
            helper.write_text(helper.read_text() + "\n\ndef mux_state(): return 'masked', 'inactive'\n")
            for capture, phone in ((False, 'none'), (True, 'off'), (False, 'auto')):
                with self.subTest(capture=capture, phone=phone):
                    runenv = dict(env)
                    if capture:
                        runenv['REIMS_VM_AUDIO_INPUT'] = 'on'
                    if phone != 'none':
                        ios_usb.remember(state, '1-3.2', 0x12a8)
                        runenv['REIMS_VM_IOS_USB'] = phone

                    subprocess.run([str(vm / 'run_vm.sh')], env=runenv, check=True, capture_output=True, timeout=8)
                    args = json.loads((state / 'qemu.log').read_text())
                    self.assertIn('pipewire,id=hostaudio', args)
                    self.assertIn('virtio-sound-pci,id=audio,addr=0x7,audiodev=hostaudio,streams=1', args)
                    self.assertEqual(any(a.startswith('virtio-sound-pci,id=audioin,') for a in args), capture)
                    self.assertIn('cpus=12,maxcpus=12,sockets=1,cores=6,threads=2', args)
                    self.assertTrue(any(a.startswith('virtio-net-pci,netdev=net0,') for a in args))
                    self.assertFalse(any('prealloc=on' in a for a in args))
                    usb = [a for a in args if a.startswith('usb-host,')]
                    self.assertEqual(usb, [ios_usb.remembered_device(state)] if phone == 'auto' else [])

            base = vm / 'mac_hdd_ng.img'
            disk = state / 'trial-working-disk.qcow2'
            vars_path = state / 'trial-working-vars.fd'
            self.assertTrue(any(a.startswith(f'id=MacHDD,if=none,file={base},') for a in args))
            disk.touch()
            vars_path.touch()
            stamp = state / 'trial-working-base-stat'
            stamp.write_bytes(subprocess.check_output(['stat', '-c', '%y|%s|%i', str(base)]))
            (state / 'default-installation').write_text('working\n')

            subprocess.run([str(vm / 'run_vm.sh')], env=env, check=True, capture_output=True, timeout=8)
            args = json.loads((state / 'qemu.log').read_text())
            self.assertTrue(any(a.startswith(f'id=MacHDD,if=none,file={disk},') for a in args))
            self.assertIn(f'if=pflash,format=raw,file={vars_path}', args)

            (tools / 'qemu-system-x86_64').symlink_to(binary)
            (vm / 'OVMF_VARS-current.fd').touch()
            svga = subprocess.run([str(vm / 'run_vm.sh'), '--svga'], env=env, check=True,
                                  capture_output=True, text=True, timeout=8)
            args = json.loads(svga.stdout.splitlines()[-1])
            self.assertTrue(any(a.startswith(f'id=MacHDD,if=none,file={disk},') for a in args))
            self.assertIn(f'if=pflash,format=raw,file={vm / "OVMF_VARS-current.fd"}', args)

            trial = subprocess.run([str(vm / 'run_vm.sh'), '--tune-test'],
                                   env=dict(env, REIMS_VM_TRIAL_ID='working'),
                                   capture_output=True, text=True, timeout=8)
            self.assertNotEqual(trial.returncode, 0)
            self.assertIn('default macOS installation', trial.stderr)

            stamp.write_text('stale\n')
            stale = subprocess.run([str(vm / 'run_vm.sh')], env=env, capture_output=True, text=True, timeout=8)
            self.assertNotEqual(stale.returncode, 0)
            self.assertIn('backing disk changed', stale.stderr)


if __name__ == '__main__':
    unittest.main()
