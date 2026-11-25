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

    @unittest.skipUnless(all(os.access(d, os.R_OK | os.W_OK) for d in ('/dev/kvm', '/dev/udmabuf')),
                         'the launcher checks for KVM and udmabuf access')
    def test_direct_launcher_audio_cpu_and_network_argv(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            vm = root / 'vm'
            state = vm / 'reims'
            binary = state / 'bin-zen4' / 'qemu-system-x86_64'
            binary.parent.mkdir(parents=True)
            for script in ('run_vm.sh', 'run_vm_reims.sh', 'reims_local.sh', 'reims_tune.py', 'pin_reims.py'):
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
            for capture in (False, True):
                with self.subTest(capture=capture):
                    runenv = dict(env)
                    if capture:
                        runenv['REIMS_VM_AUDIO_INPUT'] = 'on'
                    subprocess.run([str(vm / 'run_vm.sh')], env=runenv, check=True, capture_output=True, timeout=8)
                    args = json.loads((state / 'qemu.log').read_text())
                    self.assertIn('pipewire,id=hostaudio', args)
                    self.assertIn('virtio-sound-pci,id=audio,addr=0x7,audiodev=hostaudio,streams=1', args)
                    self.assertEqual(any(a.startswith('virtio-sound-pci,id=audioin,') for a in args), capture)
                    self.assertIn('cpus=12,maxcpus=12,sockets=1,cores=6,threads=2', args)
                    self.assertTrue(any(a.startswith('virtio-net-pci,netdev=net0,') for a in args))
                    self.assertFalse(any('prealloc=on' in a for a in args))


if __name__ == '__main__':
    unittest.main()
