"""Exercise the AppleSMC device in the installed Reims QEMU without a guest disk."""
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time


def check(qemu):
    helper = qemu.with_name('reims-vgpu-compile')
    if not os.access(helper, os.X_OK):
        raise RuntimeError(f'Pipeline compiler helper not executable: {helper}')
    cache = Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'reims-vgpu-rt'
    print(f'Pipeline compiler helper: {helper}')
    print(f'Pipeline cache: {cache} ({"present" if cache.is_dir() else "not created yet"})')
    scratch = Path(os.environ.get('TMPDIR') or Path.home() / '.hermes/cache/scratch')
    with tempfile.TemporaryDirectory(prefix='smc-', dir=scratch) as directory:
        endpoint = str(Path(directory) / 'io')
        with tempfile.TemporaryFile(dir=scratch) as log:
            command = [str(qemu), '-L', '/usr/share/qemu', '-machine', 'q35,accel=qtest', '-m', '64M',
                       '-nodefaults', '-display', 'none', '-qtest', f'unix:{endpoint},server=on,wait=off',
                       '-qtest-log', '/dev/null', '-device', 'isa-applesmc,osk=' + 'x' * 64]
            with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log) as proc:
                try:
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                        sock.settimeout(2)
                        deadline = time.monotonic() + 5
                        while True:
                            try:
                                sock.connect(endpoint)
                                break
                            except (FileNotFoundError, ConnectionRefusedError):
                                if proc.poll() is not None or time.monotonic() >= deadline:
                                    log.seek(0)
                                    raise RuntimeError('Diskless QEMU qtest did not start: ' + log.read().decode(errors='replace').strip())
                                time.sleep(.04)
                        with sock.makefile('rb') as replies:
                            keys = exercise(sock, replies)
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=3)
    print(f'AppleSMC GET_KEY_BY_INDEX: {", ".join(k.decode().rstrip() for k in keys)}; '
          'past-end error 0xb8 and subsequent valid read verified')
    print('PASS (no guest disk, NVRAM, display changes, or host privileges)')
    return 0


def exercise(sock, replies):
    def io(command):
        sock.sendall((command + '\n').encode())
        while True:
            response = replies.readline().decode().strip()
            if response.startswith('IRQ '):
                continue
            if not (response == 'OK' or response.startswith('OK ')):
                raise RuntimeError(f'QEMU qtest rejected {command}: {response or "connection closed"}')
            return int(response.split()[1], 0) if response != 'OK' else None

    def write(port, value):
        io(f'outb {port:#x} {value:#x}')

    def read(port):
        value = io(f'inb {port:#x}')
        if value is None:
            raise RuntimeError(f'Missing value when reading port {port:#x}')
        return value

    def lookup(index):
        write(0x304, 0x12)
        if read(0x304) & 0xF != 0xC:
            raise RuntimeError('AppleSMC did not acknowledge GET_KEY_BY_INDEX')
        for byte in index.to_bytes(4, 'big'):
            write(0x300, byte)
        status, error = read(0x304) & 0xF, read(0x31E)
        if (status, error) == (0, 0xB8):
            return None
        if (status, error) != (5, 0):
            raise RuntimeError(f'Unexpected AppleSMC status/error at index {index}: {status:#x}/{error:#x}')
        result = bytes(read(0x300) for _ in range(4))
        if read(0x304) & 0xF:
            raise RuntimeError('AppleSMC did not finish after four bytes')
        return result

    expected = [b'MSSD', b'MSSP', b'NATJ', b'REV ']
    keys = [lookup(i) for i in range(len(expected))]
    if keys != expected or lookup(len(expected)) is not None or lookup(0x01000000) is not None or lookup(0) != expected[0]:
        raise RuntimeError(f'Unexpected AppleSMC enumeration or error recovery: {keys}')
    return expected
