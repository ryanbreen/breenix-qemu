#!/usr/bin/env python3
"""How frames of a virtio-gpu-gl guest reach the Cocoa window when the display is slow.

QEMU_GL_BINARY names the built qemu-system-aarch64 to test. It runs off screen with
cocoa_frames_driver.m inserted, which makes every wait for a drawable take 30 ms. The
guest is this script: it drives the virtio-gpu device over qtest and flushes a frame
100 times a second, or as soon as the device lets it.

SPDX-License-Identifier: GPL-2.0-or-later
"""
import os
from pathlib import Path
import socket
import struct
import subprocess
import tempfile
import time
import unittest

HERE = Path(__file__).resolve().parent
BINARY = os.environ.get('QEMU_GL_BINARY')

MMIO = 0x0a003e00           # the last virtio-mmio slot, which the first device gets
DESC, AVAIL, USED, DATA = 0x41000000, 0x41001000, 0x41002000, 0x41010000
ENTRIES = 64                # two descriptors, a request and its answer, for each of 32 slots
SLOT = 512
FENCE = 1
CTX_CREATE, CTX_ATTACH, CREATE_3D = 0x200, 0x202, 0x204
SET_SCANOUT, FLUSH = 0x103, 0x104
OK_NODATA = 0x1100
BGRX8888, TEXTURE_2D, RENDER_TARGET, SAMPLER_VIEW, SCANOUT = 2, 2, 1 << 1, 1 << 3, 1 << 18


def now():
    return time.clock_gettime(time.CLOCK_UPTIME_RAW)


class Guest:
    """One virtio-gpu control queue, polled."""

    def __init__(self, path):
        self.socket = socket.socket(socket.AF_UNIX)
        deadline = time.monotonic() + 20
        while True:
            try:
                self.socket.connect(path)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
        self.stream = self.socket.makefile('rw')
        self.sent = self.seen = self.fence = 0
        self.waiting = {}       # descriptor head: fence
        self.free = list(range(0, ENTRIES, 2))
        self.set(0x70, 0)
        self.set(0x70, 1 | 2)
        self.set(0x24, 0)
        self.set(0x20, 1)       # VIRGL
        self.set(0x24, 1)
        self.set(0x20, 1)       # VERSION_1
        self.set(0x70, 1 | 2 | 8)
        assert self.get(0x70) & 8
        self.set(0x30, 0)
        self.set(0x38, ENTRIES)
        for register, address in ((0x80, DESC), (0x90, AVAIL), (0xa0, USED)):
            self.set(register, address)
            self.set(register + 4, 0)
        self.set(0x44, 1)
        self.set(0x70, 1 | 2 | 8 | 4)

    def call(self, *words):
        self.stream.write(' '.join(str(w) for w in words) + '\n')
        self.stream.flush()
        while True:
            answer = self.stream.readline().split()
            if answer and answer[0] == 'IRQ':
                continue
            assert answer and answer[0] == 'OK', (words, answer)
            return answer[1:]

    def set(self, register, value):
        self.call('writel', hex(MMIO + register), hex(value))

    def get(self, register):
        return int(self.call('readl', hex(MMIO + register))[0], 16)

    def write(self, address, data):
        self.call('write', hex(address), len(data), '0x' + data.hex())

    def read(self, address, size):
        return bytes.fromhex(self.call('read', hex(address), size)[0][2:])

    def send(self, kind, body, context=0, fenced=False):
        head = self.free.pop(0)
        request = DATA + head * SLOT
        self.fence += 1
        header = struct.pack('<IIQII', kind, FENCE if fenced else 0, self.fence, context, 0)
        self.write(request, header + body)
        self.write(DESC + 16 * head, struct.pack('<QIHHQIHH', request, len(header + body), 1, head + 1,
                                                 request + SLOT, 24, 2, 0))
        self.write(AVAIL + 4 + 2 * (self.sent % ENTRIES), struct.pack('<H', head))
        self.sent += 1
        self.write(AVAIL + 2, struct.pack('<H', self.sent & 0xffff))
        self.waiting[head] = self.fence
        self.set(0x50, 0)
        return self.fence

    def reap(self):
        """The fences answered since the last call."""
        done = []
        index = struct.unpack('<H', self.read(USED + 2, 2))[0]
        while self.seen & 0xffff != index:
            head = struct.unpack('<I', self.read(USED + 4 + 8 * (self.seen % ENTRIES), 4))[0]
            status = struct.unpack('<I', self.read(DATA + head * SLOT + SLOT, 4))[0]
            assert status == OK_NODATA, hex(status)
            done.append(self.waiting.pop(head))
            self.free.append(head)
            self.seen += 1
        return done

    def finish(self, seconds=5):
        deadline = time.monotonic() + seconds
        while self.waiting:
            self.reap()
            assert time.monotonic() < deadline, f'{len(self.waiting)} commands never answered'


def observe(binary, seconds=3):
    with tempfile.TemporaryDirectory(prefix='cocoa-frames-', dir='/tmp') as tmp:
        library = Path(tmp) / 'driver.dylib'
        subprocess.run(['/usr/bin/clang', '-Wall', '-Werror', '-Wno-deprecated-declarations', '-dynamiclib',
                        '-framework', 'Cocoa', '-framework', 'QuartzCore',
                        str(HERE / 'cocoa_frames_driver.m'), '-o', str(library)], check=True)
        kernel = Path(tmp) / 'idle.bin'
        kernel.write_bytes(bytes.fromhex('7f2003d5ffffff17'))  # wfi; b .-4
        log = open(Path(tmp) / 'log', 'w+')
        env = dict(os.environ, DYLD_INSERT_LIBRARIES=str(library), ANGLE_DEFAULT_PLATFORM='metal')
        qemu = subprocess.Popen(
            [binary, '-accel', 'hvf', '-M', 'virt,gic-version=3', '-cpu', 'host', '-m', '128', '-net', 'none',
             '-kernel', str(kernel), '-display', 'cocoa,gl=es', '-serial', 'none', '-monitor', 'none',
             '-global', 'virtio-mmio.force-legacy=false', '-device', 'virtio-gpu-gl-device',
             '-qtest', f'unix:{tmp}/qtest,server=on,wait=off', '-qtest-log', '/dev/null'], env=env, stderr=log, stdout=log)
        try:
            guest = Guest(f'{tmp}/qtest')
            width, height = 1280, 800
            rectangle = struct.pack('<IIII', 0, 0, width, height)
            guest.send(CTX_CREATE, struct.pack('<II64s', 4, 0, b'test'), 1)
            for resource in (1, 2):
                guest.send(CREATE_3D, struct.pack('<12I', resource, TEXTURE_2D, BGRX8888,
                                                  RENDER_TARGET | SAMPLER_VIEW | SCANOUT,
                                                  width, height, 1, 1, 0, 0, 0, 0))
                guest.send(CTX_ATTACH, struct.pack('<II', resource, 0), 1)
            guest.finish()
            start = now()
            frames = 0
            while now() < start + seconds:
                resource = 1 + frames % 2
                due = now() + 0.01
                guest.send(SET_SCANOUT, rectangle + struct.pack('<II', 0, resource), 1)
                fence = guest.send(FLUSH, rectangle + struct.pack('<II', resource, 0), 1, fenced=True)
                last = now()
                while fence not in guest.reap():
                    assert now() < last + 5, 'a flush was never answered'
                frames += 1
                time.sleep(max(0, due - now()))
            guest.finish()
            time.sleep(1)
        finally:
            qemu.terminate()
            qemu.wait(20)
        log.seek(0)
        lines = [line.split() for line in log]
        text = ' '.join(' '.join(line) for line in lines if line and line[0] not in ('answer', 'drawable'))
        waits = [(line[1], float(line[2]), float(line[3])) for line in lines
                 if line and line[0] == 'drawable' and float(line[2]) >= start]
        answers = [float(line[2]) - float(line[1]) for line in lines
                   if line and line[0] == 'answer' and start <= float(line[1]) <= last]
        return {'frames': frames, 'shown': sum(end <= last for _, _, end in waits), 'last': last,
                'waits': waits, 'answers': sorted(answers), 'text': text}


@unittest.skipUnless(BINARY, 'QEMU_GL_BINARY names no built QEMU')
class Frames(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seen = observe(BINARY)

    def test_the_main_thread_never_waits_for_the_display(self):
        self.assertEqual({thread for thread, _, _ in self.seen['waits']}, {'other'}, self.seen['text'])
        self.assertLess(self.seen['answers'][-1], 0.1)

    def test_the_display_paces_the_guest(self):
        # One frame shown and at most one replaced for each wait, and the two at the ends.
        self.assertGreater(self.seen['shown'], 20)
        self.assertLessEqual(self.seen['frames'], 2 * self.seen['shown'] + 3)

    def test_the_last_frame_is_shown(self):
        self.assertGreater(self.seen['waits'][-1][2], self.seen['last'])


if __name__ == '__main__':
    if BINARY and os.environ.get('QEMU_FRAMES_REPORT'):
        seen = observe(BINARY)
        answers = seen['answers']
        print(f"flushed {seen['frames']}, drawables {len(seen['waits'])} on {sorted({w[0] for w in seen['waits']})}, "
              f"main thread answered in {1000 * answers[len(answers) // 2]:.1f} ms (median), "
              f"{1000 * answers[-1]:.1f} ms (longest)", seen['text'])
    else:
        unittest.main()
