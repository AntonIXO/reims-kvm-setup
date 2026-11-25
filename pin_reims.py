#!/usr/bin/env python3
"""Pin vCPUs and the disk IOThread to actual host SMT siblings via QMP."""
import argparse
import json
import os
from pathlib import Path
import socket
import time


def qmp(sock_path, commands):
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(4)
        s.connect(sock_path)
        f = s.makefile('rwb')
        if 'QMP' not in json.loads(f.readline()):
            raise ValueError('Not a QMP greeting')
        for name, args in [('qmp_capabilities', {}), *commands]:
            f.write((json.dumps({'execute': name, 'arguments': args, 'id': name}) + '\n').encode())
            f.flush()
            while True:
                res = json.loads(f.readline())
                if res.get('id') != name:
                    continue
                if 'error' in res:
                    raise RuntimeError(f'{name}: {res["error"]}')
                if name != 'qmp_capabilities':
                    yield res['return']
                break


def siblings(spec):
    result = set()
    for part in spec.split(','):
        lo, _, hi = part.partition('-')
        result.update(range(int(lo), int(hi or lo) + 1))
    return result


def pin(pid, sock_path):
    for _ in range(100):
        if not Path(f'/proc/{pid}').exists():
            raise RuntimeError('VM process exited before affinity could be applied')
        try:
            vcpus, iothreads = list(qmp(sock_path, [('query-cpus-fast', {}), ('query-iothreads', {})]))
            break
        except (FileNotFoundError, ConnectionRefusedError):
            time.sleep(0.2)
    else:
        raise RuntimeError('QMP not ready after 20 seconds')
    allowed = os.sched_getaffinity(pid)
    groups = sorted({tuple(sorted(siblings(Path(f'/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list').read_text().strip()) & allowed)) for cpu in allowed})
    topology = {6: (6, 1), 8: (4, 2), 12: (6, 2)}
    if len(vcpus) not in topology:
        raise RuntimeError(f'Expected 6, 8 or 12 vCPUs; got {len(vcpus)}')
    cores, threads_per_core = topology[len(vcpus)]
    required = cores + 2
    if len(groups) < required or any(len(g) != 2 for g in groups[:required]):
        raise RuntimeError(f'Expected {required} available SMT pairs; got {groups}')
    emulator = set(groups[1])
    mapping = [cpu for group in groups[2:required] for cpu in group[:threads_per_core]]
    for cpu in sorted(vcpus, key=lambda cpu: cpu['cpu-index']):
        tid = cpu['thread-id']
        target = mapping[cpu['cpu-index']]
        if not Path(f'/proc/{pid}/task/{tid}').exists():
            raise RuntimeError(f'QMP vCPU {tid} does not belong to PID {pid}')
        os.sched_setaffinity(tid, {target})
        if os.sched_getaffinity(tid) != {target}:
            raise RuntimeError(f'Affinity mismatch for vCPU {tid}')
    for tid in [pid, *(i['thread-id'] for i in iothreads if i['id'] == 'io0')]:
        if not Path(f'/proc/{pid}/task/{tid}').exists():
            raise RuntimeError(f'QMP IOThread {tid} does not belong to PID {pid}')
        os.sched_setaffinity(tid, emulator)
        if os.sched_getaffinity(tid) != emulator:
            raise RuntimeError(f'Affinity mismatch for {tid}')
    print(f'vCPUs: {mapping}; main/IOThread: {sorted(emulator)}', flush=True)


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('pid', type=int)
    ap.add_argument('socket')
    args = ap.parse_args()
    try:
        pin(args.pid, args.socket)
    except (OSError, ValueError, RuntimeError) as exc:
        ap.exit(1, f'Affinity not applied: {exc}\n')
