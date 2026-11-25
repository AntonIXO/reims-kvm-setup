"""Output-only VirtIO audio check, with no physical sink or source selected."""
from contextlib import contextmanager
import io
import json
import math
import os
from pathlib import Path
import re
import struct
import subprocess
from tempfile import TemporaryFile
import time
import uuid
import wave

from pin_reims import qmp

RATE = 48000
FREQUENCY = 997


def pactl(*args):
    return subprocess.run(['pactl', *args], check=True, capture_output=True, text=True, timeout=8).stdout.strip()


def names(kind):
    return {row.split()[1]: int(row.split()[0]) for row in pactl('list', 'short', kind).splitlines()}


@contextmanager
def audio_sandbox():
    sink = f'reims_audio_test_{uuid.uuid4().hex[:12]}'
    defaults = (pactl('get-default-sink'), pactl('get-default-source'))
    module = pactl('load-module', 'module-null-sink', f'sink_name={sink}', 'rate=48000', 'channels=2',
                  'sink_properties="device.description=Reims-audio-test priority.session=0"')
    try:
        if (pactl('get-default-sink'), pactl('get-default-source')) != defaults:
            raise RuntimeError('Virtual sink unexpectedly altered default audio routing')
        if sink not in names('sinks') or sink + '.monitor' not in names('sources'):
            raise RuntimeError('Private null sink and monitor did not appear')
        print(f'VirtIO playback sandbox: {sink} (no speakers or microphone)', flush=True)
        yield sink
    finally:
        pactl('unload-module', module)
        if sink in names('sinks') or sink + '.monitor' in names('sources'):
            raise RuntimeError('Private audio sink or monitor did not unload')
        print('VirtIO playback sandbox removed', flush=True)


def waveform(seconds, amplitude):
    data = io.BytesIO()
    with wave.open(data, 'wb') as pcm:
        pcm.setparams((2, 2, RATE, 0, 'NONE', 'not compressed'))
        pcm.writeframes(b''.join(struct.pack('<hh', sample, sample) for sample in (
            round(amplitude * math.sin(2 * math.pi * FREQUENCY * n / RATE))
            for n in range(round(seconds * RATE)))))
    return data.getvalue()


def tone_fraction(raw):
    samples = [s[0] for s in struct.iter_unpack('<h', raw[:len(raw) // 2 * 2])]
    width = RATE // 5
    coeff = 2 * math.cos(2 * math.pi * FREQUENCY / RATE)
    best = 0.0
    for offset in range(0, len(samples) - width + 1, width):
        chunk = samples[offset:offset + width]
        power = sum(x*x for x in chunk)
        if power < 4 * width:
            continue
        q1 = q2 = 0.0
        for sample in chunk:
            q1, q2 = sample + coeff*q1 - q2, q1
        best = max(best, 2 * (q1*q1 + q2*q2 - coeff*q1*q2) / (width * power))
    return best


def private_route(pid, sink):
    graph = json.loads(subprocess.run(['pw-dump'], check=True, capture_output=True, text=True, timeout=4).stdout)
    props = {o['id']: o.get('info', {}).get('props', {}) for o in graph}
    outputs = set()
    target = set()
    for obj in graph:
        if obj['type'] != 'PipeWire:Interface:Node':
            continue
        node = obj['id']
        p = props[node]
        if p.get('node.name') == sink and p.get('media.class') == 'Audio/Sink':
            target.add(node)
        process = p.get('application.process.id') or props.get(int(p.get('client.id', -1)), {}).get('application.process.id')
        if str(process) == pid and p.get('media.class') == 'Stream/Output/Audio':
            outputs.add(node)
    links = [o['info']['input-node-id'] for o in graph if o['type'] == 'PipeWire:Interface:Link'
             and o.get('info', {}).get('output-node-id') in outputs]
    return bool(links) and set(links) == target


def audio_check(guest, sock):
    cpus, = list(qmp(sock, [('query-cpus-fast', {})]))
    tid = cpus[0]['thread-id']
    pid = next(line.split()[1] for line in Path(f'/proc/{tid}/status').read_text().splitlines() if line.startswith('Tgid:'))
    argv = Path(f'/proc/{pid}/cmdline').read_bytes().decode().rstrip('\0').split('\0')
    audio = [argv[i+1] for i, a in enumerate(argv[:-1]) if a == '-audiodev']
    devices = [argv[i+1] for i, a in enumerate(argv[:-1]) if a == '-device']
    if len(audio) != 1 or not (match := re.fullmatch(r'pipewire,id=hostaudio,out\.name=(reims_audio_test_[a-f0-9]{12})', audio[0])) or any('input-streams=' in a or 'hda' in a for a in devices):
        raise RuntimeError('Audio check requires the output-only virtio-audio-sandbox trial')
    sink = match[1]
    monitor = sink + '.monitor'
    sink_index = names('sinks').get(sink)
    if sink_index is None or monitor not in names('sources'):
        raise RuntimeError('Private sink or monitor missing; refusing to play a tone')
    cmd = ('set -e; d=$(mktemp -d); trap \'rm -f "$d/test.wav"; rmdir "$d"\' EXIT; '
           'cp /dev/stdin "$d/test.wav"; /usr/bin/afplay "$d/test.wav"')
    # Inspect the native graph while afplay is active. Core Audio may close the stream after playback.
    scratch = os.environ.get('TMPDIR') or str(Path.home() / '.hermes/cache/scratch')
    linked = False
    with TemporaryFile(dir=scratch) as silence:
        silence.write(waveform(4, 0))
        silence.seek(0)
        with subprocess.Popen(guest + [cmd], stdin=silence) as play:
            try:
                end = time.monotonic() + 10
                while play.poll() is None and time.monotonic() < end:
                    if private_route(pid, sink):
                        linked = True
                        break
                    time.sleep(.15)
                if play.wait(timeout=8) != 0:
                    raise RuntimeError('Guest silent audio playback did not complete')
            finally:
                if play.poll() is None:
                    play.terminate()
                    play.wait(timeout=3)
    if not linked:
        raise RuntimeError('QEMU audio route not verified on the private sink; refusing to play a tone')
    print(f'QEMU playback route verified on private sink {sink}', flush=True)
    with TemporaryFile(dir=scratch) as captures:
        with subprocess.Popen(['parecord', '--raw', f'--device={monitor}', '--format=s16le', '--channels=1',
                               f'--rate={RATE}', '--latency-msec=50'], stdout=captures) as rec:
            try:
                time.sleep(.4)
                if rec.poll() is not None:
                    raise RuntimeError('Could not capture the private monitor stream')
                subprocess.run(guest + [cmd], input=waveform(2, 96), check=True, timeout=15)
                time.sleep(.3)
            finally:
                if rec.poll() is None:
                    rec.terminate()
                    rec.wait(timeout=3)
        captures.seek(0)
        raw = captures.read()
    ratio = tone_fraction(raw)
    if ratio < .75:
        raise RuntimeError(f'No verified {FREQUENCY} Hz playback in {len(raw)//2} samples from the private monitor')
    print(f'VirtIO playback PASS: detected {FREQUENCY} Hz in the private PipeWire monitor (tone energy fraction {ratio:.2f})')
    return 0
