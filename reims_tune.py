#!/usr/bin/env python3
"""Reims display policy and isolated run_vm.sh tuning trials."""
import argparse
from contextlib import contextmanager, ExitStack
import fcntl
import getpass
import hashlib
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

from pin_reims import qmp

VM = Path(__file__).resolve().parent
STATE = VM / 'reims'
DISPLAY_TRIALS = {
    '1080p120': (1920, 1080, 120), '1080p60': (1920, 1080, 60),
    '1080p60-vrr': (1920, 1080, 60), '1080p60-vrr-cpu8': (1920, 1080, 60),
    '1200p60': (1920, 1200, 60), 'large120': (2560, 1600, 120),
    'large60': (2560, 1600, 60), 'native120': (3200, 2000, 120),
}
PROFILES = {
    'baseline': {},
    'cpu8': {'CPUS': '8'},
    'scope': {},
    **dict.fromkeys(DISPLAY_TRIALS, {}),
    '1080p60-vrr-cpu8': {'CPUS': '8'},
    'prealloc': {'RAM_PREALLOC': 'on'},
    'virtio-net': {'NIC': 'virtio'},
    'vmxnet3-net': {'NIC': 'vmxnet3'},
    'no-audio': {'AUDIO_DEVICE': 'none'},
    'virtio-audio': {'AUDIO_DEVICE': 'virtio', 'AUDIO': 'pipewire', 'AUDIO_INPUT': 'on'},
    'virtio-audio-sandbox': {'AUDIO_DEVICE': 'virtio-sandbox', 'CLIPBOARD': 'off'},
    'nvme': {'STORAGE': 'nvme'},
    'gpu-high': {},
    'halt-poll': {},
}
BASELINE = {
    'BUILD': 'zen4', 'CPU': 'zen4', 'CPUS': '12', 'XSTATE': 'on',
    'NO_REIMS_KEXTS': 'off', 'CPU_TRACE': 'off', 'BOOT_PICKER': 'apfs',
    'PIN': 'on', 'MEM_LOCK': 'off', 'CPU_PM': 'off', 'RAM_PREALLOC': 'off',
    'STORAGE': 'virtio', 'NETWORK': 'passt', 'NIC': 'virtio',
    'AUDIO_DEVICE': 'virtio', 'AUDIO': 'pipewire', 'AUDIO_INPUT': 'off', 'RESOLUTION': '1440x900',
    'CLIPBOARD': 'on',
}
POLL = Path('/sys/module/kvm/parameters/halt_poll_ns')
DEFAULT_HALT_POLL = '4000000'


class HostSettingUnavailable(RuntimeError):
    """An optional tuning value could not be set, but the original is intact."""


def gpu_dpm():
    for p in Path('/sys/class/drm').glob('card[0-9]*/device'):
        if re.fullmatch(r'card\d+', p.parent.name) and (p / 'vendor').is_file() and (p / 'vendor').read_text().strip() == '0x1002' and (p / 'device').read_text().strip() == '0x15bf':
            return (p / 'power_dpm_force_performance_level').resolve(strict=True)
    raise RuntimeError('Radeon 780M DPM control not found')


def mem_available():
    return int(next(line.split()[1] for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith('MemAvailable:'))) // 1024


def sample_io(seconds):
    if not 1 <= seconds <= 20:
        raise RuntimeError('Use 1–20 seconds for --sample-io')
    root = Path('/sys/fs/cgroup')

    def totals():
        result = {}
        for path in root.rglob('io.pressure'):
            try:
                full = next(line for line in path.read_text().splitlines() if line.startswith('full '))
                result[str(path.parent.relative_to(root))] = int(full.rsplit('total=', 1)[1])
            except (OSError, StopIteration, ValueError):
                continue
        return result

    partition = STATE.stat().st_dev
    block = Path(f'/sys/dev/block/{os.major(partition)}:{os.minor(partition)}').resolve()
    if (block / 'partition').exists():
        block = block.parent

    def counters():
        try:
            return [int(x) for x in (block / 'stat').read_text().split()]
        except (OSError, ValueError):
            return []

    first, disk_first = totals(), counters()
    start = time.monotonic()
    time.sleep(seconds)
    second, disk_second = totals(), counters()
    elapsed = time.monotonic() - start
    print(f'I/O full-pressure sample: {elapsed:.1f} seconds (parent and child cgroups can overlap)')
    deltas = sorted(((second[name] - before, name) for name, before in first.items() if name in second), reverse=True)
    for delta, name in [(d, n) for d, n in deltas if d >= elapsed * 10000][:8]:
        print(f'  {delta / (elapsed * 10000):5.1f}%  {name}')
    if not deltas or deltas[0][0] < elapsed * 10000:
        print('  No cgroup reached 1% full I/O pressure in this sample')
    if min(len(disk_first), len(disk_second)) >= 10:
        print(f'Backing device {block.name}: busy {(disk_second[9] - disk_first[9]) / (elapsed * 10):.1f}%, '
              f'read {(disk_second[2] - disk_first[2]) / 2048:.1f} MiB, '
              f'wrote {(disk_second[6] - disk_first[6]) / 2048:.1f} MiB')


def status(sample_seconds=None):
    disk = os.statvfs(STATE)
    print(f'MemAvailable: {mem_available()} MiB; overlay filesystem available: {disk.f_bavail * disk.f_frsize // 2**20} MiB')
    for kind in ('cpu', 'memory', 'io'):
        print(f'{kind} PSI: {Path(f"/proc/pressure/{kind}").read_text().strip().replace(chr(10), "; ")}')
    ac = any(p.read_text().strip() == '1' for p in Path('/sys/class/power_supply').glob('*/online'))
    epp = sorted({f.read_text().strip() for f in Path('/sys/devices/system/cpu/cpufreq').glob('policy*/energy_performance_preference')})
    print(f'AC online: {ac}; AMD EPP: {", ".join(epp) or "unavailable"}')
    for label, get_path in [('KVM halt polling (ns)', lambda: POLL), ('GPU DPM', gpu_dpm)]:
        try:
            print(f'{label}: {get_path().read_text().strip()}')
        except (OSError, RuntimeError) as exc:
            print(f'{label}: {exc}')
    try:
        cpus, blocks = list(qmp(str(STATE / 'qmp.sock'), [('query-cpus-fast', {}), ('query-block', {})]))
        print('Live vCPU nice:', [os.getpriority(os.PRIO_PROCESS, c['thread-id']) for c in cpus])
        print('Live MacHDD:', next(e['inserted']['file'] for e in blocks if e['device'] == 'MacHDD'))
        task = Path(f'/proc/{cpus[0]["thread-id"]}')
        print('Live cgroup:', (task / 'cgroup').read_text().strip())
        print('Live memory:', '; '.join(line for line in (task / 'smaps_rollup').read_text().splitlines()
                                          if line.startswith(('ShmemPmdMapped:', 'Swap:'))))
    except (OSError, RuntimeError, ValueError, StopIteration):
        print('No live Reims VM on the shared QMP socket.')
    if sample_seconds is not None:
        sample_io(sample_seconds)
    return 0


class Mutter:
    def __init__(self):
        from gi.repository import Gio, GLib  # pyright: ignore[reportMissingImports] (system Python/PyGObject)
        self.gio, self.glib = Gio, GLib
        try:
            self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        except GLib.Error as exc:
            raise RuntimeError(f'GNOME session bus unavailable: {exc.message}') from exc
        self.name = 'org.gnome.Mutter.DisplayConfig'
        self.path = '/org/gnome/Mutter/DisplayConfig'

    def call(self, method, arg=None):
        try:
            return self.bus.call_sync(self.name, self.path, self.name, method, arg, None,
                                      self.gio.DBusCallFlags.NONE, 5000, None).unpack()
        except self.glib.Error as exc:
            raise RuntimeError(f'Mutter {method} failed: {exc.message}') from exc

    def current(self):
        serial, monitors, logical, props = self.call('GetCurrentState')
        if len(monitors) != 1 or len(logical) != 1 or not monitors[0][2].get('is-builtin'):
            raise RuntimeError('Display trial requires a single built-in GNOME/Mutter monitor')
        spec, modes, monitor_props = monitors[0]
        x, y, scale, transform, primary, specs, _ = logical[0]
        if specs != [spec]:
            raise RuntimeError('Monitor layout changed')
        active = next(m for m in modes if m[6].get('is-current'))
        optional = {'underscanning': ('b', monitor_props.get('is-underscanning')),
                    'color-mode': ('u', monitor_props.get('color-mode'))}
        monitor_config = {k: self.glib.Variant(t, v) for k, (t, v) in optional.items() if v is not None}
        return serial, spec, modes, active, (x, y, scale, transform, primary), props['layout-mode'], monitor_config

    def apply(self, mode, method, original):
        serial, spec, _, _, layout, layout_mode, cfg = self.current()
        if spec != original[1] or layout != original[4] or layout_mode != original[5]:
            raise RuntimeError('Monitor layout changed; refusing to overwrite it')
        self.call('ApplyMonitorsConfig', self.glib.Variant('(uua(iiduba(ssa{sv}))a{sv})',
                  (serial, method, [(*layout, [(spec[0], mode, cfg)])],
                   {'layout-mode': self.glib.Variant('u', layout_mode)})))

    @contextmanager
    def temporary(self, hz, original, vrr=False):
        current = original[3]
        target = next((m for m in original[2] if m[1:3] == current[1:3] and abs(m[3] - hz) < .1
                       and original[4][2] in m[5] and (m[6].get('refresh-rate-mode') == 'variable') == vrr), None)
        if target is None:
            raise RuntimeError(f'No {hz} Hz {"VRR" if vrr else "fixed"} mode at the current monitor size and scale')
        if current[0] == target[0]:
            yield
            return
        self.apply(target[0], 0, original)  # Verify the whole layout first.
        try:
            self.apply(target[0], 1, original)  # Temporary, not persisted to monitors.xml.
            if self.current()[3][0] != target[0]:
                raise RuntimeError('Temporary display mode did not take effect')
            print(f'Host display temporarily set to {target[0]}', flush=True)
            yield
        finally:
            mode = self.current()[3][0]
            if mode == target[0]:
                self.apply(current[0], 1, original)
                if self.current()[3][0] != current[0]:
                    raise RuntimeError(f'Failed to restore {current[0]}')
                print(f'Host display restored to {current[0]}', flush=True)
            elif mode != current[0]:
                print('Host display was changed separately; leaving that change alone.', file=sys.stderr)


# The privileged process waits on a private pipe. EOF (even on launcher failure) restores
# the value without needing a fresh sudo authorization. No user-supplied path or value.
ROOT_TRIAL = r'''
set -eu
p=$1; new=$2
read -r old < "$p"
case "$p:$old:$new" in
  /sys/module/kvm/parameters/halt_poll_ns:*:4000000) [[ $old =~ ^[0-9]+$ ]] || exit 2 ;;
  /sys/devices/*/power_dpm_force_performance_level:auto:high) ;;
  *) exit 2 ;;
esac
restore() {
  local value
  read -r value < "$p"
  if [[ $value == "$new" ]]; then
    printf '%s\n' "$old" > "$p"
    read -r value < "$p"
    [[ $value == "$old" ]]
  fi
}
trap restore EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
printf '%s\n' "$new" > "$p"
read -r actual < "$p"
[[ $actual == "$new" ]]
printf 'ready\n'
read -r _ || true
'''


@contextmanager
def temporary_knob(path, value):
    try:
        before = path.read_text().strip()
    except OSError as exc:
        raise HostSettingUnavailable(f'{path.name} is unavailable: {exc}') from exc
    if before == value:
        print(f'{path.name} already {value}; leaving it unchanged', flush=True)
        yield
        return
    # The child uses its stdin pipe to hold the trial open. In a real user terminal
    # sudo can authenticate on the controlling tty without using that pipe.
    sudo = ['sudo'] if sys.stdin.isatty() else ['sudo', '-n']
    try:
        p = subprocess.Popen([*sudo, '/usr/bin/bash', '-c', ROOT_TRIAL, 'reims-host-trial', str(path), value],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    except FileNotFoundError as exc:
        raise HostSettingUnavailable('Linux sudo is not installed') from exc
    assert p.stdin is not None and p.stdout is not None
    try:
        if p.stdout.readline().strip() != 'ready' or path.read_text().strip() != value:
            raise HostSettingUnavailable(f'{path.name} not changed; a writable setting and Linux sudo authorization are required')
        print(f'{path.name} temporarily {value} (was {before})', flush=True)
        yield
    finally:
        p.stdin.close()
        p.wait(timeout=10)
        p.stdout.close()
        if path.read_text().strip() != before:
            raise RuntimeError(f'{path} did not restore to {before}; check it now')


def launch(profile, trial_id, in_scope, *, direct=False):
    if profile == 'scope' and not in_scope:
        os.execvp('systemd-run', ['systemd-run', '--user', '--scope', '--quiet', '-p', 'CPUWeight=100',
                  '/usr/bin/python3', __file__, profile, '--id', trial_id, '--in-scope'])
    env = dict(os.environ)
    env.pop('_REIMS_IOS_USB_DEVICE', None)
    if not (env.get('DISPLAY') or env.get('WAYLAND_DISPLAY')):
        raise RuntimeError('Launch from your graphical desktop session')
    ios_mode = env.get('REIMS_VM_IOS_USB', 'auto')
    if ios_mode not in ('auto', 'off'):
        raise RuntimeError('Use REIMS_VM_IOS_USB=auto or off')
    config = {} if direct else BASELINE | PROFILES[profile]
    clipboard = env.get('REIMS_VM_CLIPBOARD')
    if clipboard is not None:
        if clipboard not in ('on', 'off'):
            raise RuntimeError('Use REIMS_VM_CLIPBOARD=on or off')
        config['CLIPBOARD'] = clipboard
    halt_poll = (env.get('REIMS_VM_HALT_POLL_NS') or DEFAULT_HALT_POLL) if direct else 'off'
    if halt_poll not in ('off', DEFAULT_HALT_POLL):
        raise RuntimeError('Use REIMS_VM_HALT_POLL_NS=4000000 or off')
    ram = int(env.get('REIMS_VM_RAM_MIB', '5120'))
    if not direct and not 3072 <= ram <= 5120:
        raise RuntimeError('Tuning trials allow 3072–5120 MiB guest RAM on this host')
    lock_path = STATE / 'launch.lock'
    proc = None
    with lock_path.open('a') as lock, ExitStack() as scopes:
        def interrupted(*_):
            if proc is None:
                raise KeyboardInterrupt
            if proc.poll() is None:
                proc.terminate()

        # Register before changing any temporary host setting; restore after those scopes unwind.
        scopes.callback(signal.signal, signal.SIGTERM, signal.signal(signal.SIGTERM, interrupted))
        scopes.callback(signal.signal, signal.SIGHUP, signal.signal(signal.SIGHUP, interrupted))
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError('A macOS VM is already running; shut it down cleanly first') from exc
        required = ram + 2048 if profile == 'prealloc' else max(2048, ram // 2 + 512)
        available = mem_available()
        if not direct and available < required:
            raise RuntimeError(f'{profile} needs at least {required} MiB host MemAvailable; found {available} MiB. No settings were changed.')
        disk = os.statvfs(STATE)
        if not direct and disk.f_bavail * disk.f_frsize < 5 * 2**30:
            raise RuntimeError('At least 5 GiB free disk is required for tuning overlays')
        if direct and halt_poll != 'off':
            try:
                scopes.enter_context(temporary_knob(POLL, halt_poll))
            except HostSettingUnavailable as exc:
                print(f'Reims launch: {exc}; continuing with the current KVM polling value', file=sys.stderr, flush=True)
        if profile in DISPLAY_TRIALS and not (direct and env.get('REIMS_VM_DISPLAY_MODE') == 'unchanged'):
            monitor = Mutter()
            original = monitor.current()
            scale = original[4][2]
            w, h, hz = DISPLAY_TRIALS[profile]
            override = env.get('REIMS_VM_RESOLUTION') if direct else None
            config['RESOLUTION'] = override or f'{round(w / scale)}x{round(h / scale)}'
            # Keep the host's existing 120 Hz mode, including VRR, if it already matches.
            if hz == 60 or abs(original[3][3] - hz) > .1:
                scopes.enter_context(monitor.temporary(hz, original, vrr=profile in ('1080p60-vrr', '1080p60-vrr-cpu8')))
        if profile in ('gpu-high', 'halt-poll'):
            if not any(p.read_text().strip() == '1' for p in Path('/sys/class/power_supply').glob('*/online')):
                raise RuntimeError('Host-wide power experiments require AC power')
            path, value = (gpu_dpm(), 'high') if profile == 'gpu-high' else (POLL, DEFAULT_HALT_POLL)
            scopes.enter_context(temporary_knob(path, value))
        if profile == 'virtio-audio-sandbox':
            from reims_audio_check import audio_sandbox
            env['REIMS_VM_AUDIO_TEST_SINK'] = scopes.enter_context(audio_sandbox())
            env['PIPEWIRE_PROPS'] = '{ node.dont-fallback = true node.dont-move = true node.dont-reconnect = true }'
        if ios_mode == 'auto' and profile != 'virtio-audio-sandbox':
            from ios_usb import MuxUnavailable, remembered_device, usbmux_scope
            try:
                phone = remembered_device(STATE)
                if phone:
                    scopes.enter_context(usbmux_scope())
                    env['_REIMS_IOS_USB_DEVICE'] = phone
            except (MuxUnavailable, OSError, ValueError) as exc:
                print(f'Reims launch: iOS USB passthrough skipped: {exc}', file=sys.stderr, flush=True)
        env.update({f'REIMS_VM_{k}': v for k, v in config.items()})
        env['REIMS_VM_LOCK_FD'] = str(lock.fileno())
        if not direct:
            env['REIMS_VM_TRIAL_ID'] = trial_id
            print(f'Isolated trial {trial_id}: {profile}, {ram} MiB guest RAM', flush=True)
        proc = subprocess.Popen([VM / 'run_vm_reims.sh', '--direct' if direct else '--tune-test'],
                                env=env, pass_fds=(lock.fileno(),))
        try:
            return proc.wait()
        except KeyboardInterrupt:
            return proc.wait()


SSH = ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes', '-o', 'ConnectTimeout=5']


def trial_guest():
    blocks, = list(qmp(str(STATE / 'qmp.sock'), [('query-block', {})]))
    disk = Path(next(e['inserted']['file'] for e in blocks if e['device'] == 'MacHDD'))
    if disk.parent != STATE or not re.fullmatch(r'trial-[a-zA-Z0-9_-]+-disk\.qcow2', disk.name):
        raise RuntimeError('Measurements only write temporary files in a named trial VM')
    selection = STATE / 'default-installation'
    if selection.exists() or selection.is_symlink():
        label = selection.read_text().rstrip('\n')
        if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}', label):
            raise RuntimeError('Invalid default macOS installation selection')
        if disk.samefile(STATE / f'trial-{label}-disk.qcow2'):
            raise RuntimeError('Measurements require a separate trial disk, not the default macOS installation')
    return SSH + ['-p', os.environ.get('REIMS_VM_SSH_PORT', '2222'), '-l',
                  os.environ.get('REIMS_VM_SSH_USER') or getpass.getuser(), '127.0.0.1']


def storage_check():
    guest = trial_guest()
    command = r'''
        set -eu
        ioreg -r -c AppleVirtIOBlockStorageDevice -d1 | grep -F '<class AppleVirtIOBlockStorageDevice,' || :
        ioreg -r -c IONVMeController -d1 | grep -E '<class [[:alnum:]]*NVMe[[:alnum:]]*Controller,' || :
        d=$(mktemp -d)
        trap 'rm -f "$d/probe"; rmdir "$d"' EXIT
        /usr/bin/time -p /usr/bin/perl -MIO::Handle -e '
            binmode STDIN;
            open my $f, ">:raw", $ARGV[0] or die "open: $!";
            while (read(STDIN, my $buf, 65536)) { print {$f} $buf or die "write: $!"; }
            $f->flush or die "flush: $!";
            $f->sync or die "fsync: $!";
            close $f or die "close: $!";
        ' "$d/probe"
        /usr/bin/stat -f 'bytes=%z' "$d/probe"
        /usr/bin/shasum -a 256 "$d/probe" | /usr/bin/awk '{print $1}'
    '''
    # Noncompressible bytes from the host, checked independently after guest fsync.
    payload = os.urandom(32 * 2**20)
    expected = hashlib.sha256(payload).hexdigest()
    result = subprocess.run(guest + [command], input=payload, capture_output=True, timeout=60)
    out = result.stdout.decode()
    sys.stdout.write(out)
    sys.stderr.write(result.stderr.decode(errors='replace'))
    result.check_returncode()
    if f'bytes={len(payload)}' not in out.splitlines() or expected not in out.splitlines():
        raise RuntimeError('Guest flushed-file size or SHA-256 did not match input')
    print('32 MiB write, fsync, and checksum readback: PASS')
    return 0


def cpu_check(runs):
    if not 1 <= runs <= 5:
        raise RuntimeError('Use 1–5 CPU runs')
    # Fixed amount of in-memory work across topologies; no files, windows, or display switches.
    command = f'''
        set -eu
        workers=$(sysctl -n hw.logicalcpu)
        sysctl hw.physicalcpu hw.logicalcpu
        work() {{
            jot 24 | xargs -P "$workers" -n 1 /bin/bash -o pipefail -c 'dd if=/dev/zero bs=1m count=128 2>/dev/null | /usr/bin/openssl dgst -sha256 >/dev/null' sha
        }}
        echo 'Warming up: SHA-256 of zero streams (no disk I/O)'
        work
        for i in $(jot {runs}); do
            echo "SHA-256 run $i: 24 x 128 MiB, workers=$workers"
            /usr/bin/time -p /bin/sh -c 'jot 24 | xargs -P "$1" -n 1 /bin/bash -o pipefail -c "dd if=/dev/zero bs=1m count=128 2>/dev/null | /usr/bin/openssl dgst -sha256 >/dev/null" sha' sha "$workers" 2>&1
        done
    '''
    result = subprocess.run(trial_guest() + [command], capture_output=True, text=True, timeout=90)
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    result.check_returncode()
    if len(re.findall(r'^real [0-9]+\.[0-9]+$', result.stdout, re.MULTILINE)) != runs:
        raise RuntimeError('Incomplete CPU timing output')
    return 0


def measure(runs, cpu, fullscreen):
    if not 1 <= runs <= 5:
        raise RuntimeError('Use 1–5 probe runs')
    guest = trial_guest()
    subprocess.run(guest + ['test "$(stat -f %Su /dev/console)" = "$(id -un)" || { printf "Guest desktop is not logged in.\\n" >&2; exit 1; }; sysctl hw.physicalcpu hw.logicalcpu vm.swapusage; system_profiler SPDisplaysDataType'], check=True, timeout=15)
    probe = VM.parent / 'reims-vgpu/guest/bundle/tools/present_probe.m'
    probe_window = '' if fullscreen else ' -w 400x240'
    if fullscreen:
        print('Warning: the fullscreen frame probe changes the entire guest display color on each frame.', file=sys.stderr, flush=True)
    command = f'''
        set -e
        d=$(mktemp -d)
        trap 'rm -f "$d/probe.m" "$d/present_probe"; rmdir "$d"' EXIT
        cp /dev/stdin "$d/probe.m"
        /usr/bin/time -p xcrun clang -O2 -fobjc-arc -framework AppKit -framework Metal -framework QuartzCore -framework CoreVideo "$d/probe.m" -o "$d/present_probe"
        for i in $(jot {runs}); do
            sudo -n launchctl asuser "$(id -u)" sudo -n -u "$(id -un)" "$d/present_probe" -t 5 -v 4{probe_window}
        done
    '''
    source = probe.read_text()
    if not fullscreen:
        # Leave a subtle variation so frames are visibly distinct, without bright color swings.
        bright = 'MTLClearColorMake(0.5 + 0.5 * sin(phase * 3), 0.5 + 0.5 * sin(phase * 5), 0.5, 1)'
        level = 'if (!windowed)\n\t\twin.level = NSStatusWindowLevel;'
        if source.count(bright) != 1 or source.count(level) != 1:
            raise RuntimeError('Upstream probe changed; review its windowed behavior before running it')
        source = source.replace(bright, 'MTLClearColorMake(0.22 + 0.025 * sin(phase * 3), 0.23, 0.24, 1)')
        source = source.replace(level, 'win.level = NSStatusWindowLevel;')
    fmt, arg = 'gap_ms_p50=%.2f gap_ms_max=%.2f', 'percentile(gaps, 1), percentile(latency'
    if source.count(fmt) == source.count(arg) == 1:
        source = source.replace(fmt, 'gap_ms_p50=%.2f gap_ms_p95=%.2f gap_ms_max=%.2f').replace(arg, 'percentile(gaps, 0.95), ' + arg)
    result = subprocess.run(guest + [command], input=source, capture_output=True, text=True, timeout=120)
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    result.check_returncode()
    ok = [line for line in result.stdout.splitlines() if line.startswith('present_probe: OK')]
    failed = len(ok) != runs or any(not re.search(r'\bpresented=[1-9]\d*\b', line) for line in ok)
    if cpu:
        if failed:
            print('Presentation comparison incomplete; running only the independent CPU check now.', file=sys.stderr, flush=True)
        cpu_check(runs)
    if failed:
        raise RuntimeError('Not all probe runs presented frames; keep the guest display visible for a comparable run')
    return 0


def main():
    if sys.argv[1:] == ['--launch-direct']:
        try:
            return launch('1080p60-vrr', '', False, direct=True)
        except KeyboardInterrupt:
            return 130
        except (OSError, RuntimeError, ValueError, ImportError, subprocess.SubprocessError) as exc:
            print(f'Reims launch: {exc}. To bypass automatic display management, set REIMS_VM_DISPLAY_MODE=unchanged.', file=sys.stderr)
            return 1
    parser = argparse.ArgumentParser(prog='run_vm.sh --tune', description=__doc__)
    parser.add_argument('profile', choices=['status', 'measure', 'audio-check', 'cpu-check', 'storage-check', 'smc-check', *PROFILES])
    parser.add_argument('--id', help='new overlay name instead of reusing this profile’s prior overlay')
    parser.add_argument('--runs', type=int, default=3, help='benchmark repetitions for measure or cpu-check')
    parser.add_argument('--sample-io', type=int, metavar='SECONDS', help='sample cgroup I/O stalls for status (1–20 seconds)')
    parser.add_argument('--cpu', action='store_true', help='also run a fixed CPU throughput workload during measure')
    parser.add_argument('--fullscreen', action='store_true', help='opt in to a full-screen color-changing frame probe')
    parser.add_argument('--in-scope', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.sample_io is not None and args.profile != 'status':
        parser.error('--sample-io requires status')
    trial_id = args.id or f'v2-{args.profile}'
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}', trial_id):
        parser.error('trial ID must be 1–48 letters, numbers, hyphens or underscores')
    try:
        if args.profile == 'status':
            return status(args.sample_io)
        if args.profile == 'measure':
            return measure(args.runs, args.cpu, args.fullscreen)
        if args.profile == 'storage-check':
            return storage_check()
        if args.profile == 'smc-check':
            from reims_smc_check import check
            build = os.environ.get('REIMS_VM_BUILD') or 'zen4'
            if build not in ('zen4', 'generic'):
                raise RuntimeError('Use REIMS_VM_BUILD=generic or zen4')
            return check(STATE / ('bin-zen4' if build == 'zen4' else 'bin') / 'qemu-system-x86_64')
        if args.profile == 'audio-check':
            from reims_audio_check import audio_check
            return audio_check(trial_guest(), str(STATE / 'qmp.sock'))
        if args.profile == 'cpu-check':
            return cpu_check(args.runs)
        return launch(args.profile, trial_id, args.in_scope)
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError, ValueError, ImportError, subprocess.SubprocessError) as exc:
        print(f'Reims tune: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
