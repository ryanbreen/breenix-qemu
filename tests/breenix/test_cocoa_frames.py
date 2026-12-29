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


class Machine:
    """A QEMU with the driver, whose guest has two buffers to show."""

    def __init__(self, binary, platform='metal'):
        self.directory = tempfile.TemporaryDirectory(prefix='cocoa-frames-', dir='/tmp')
        self.path = Path(self.directory.name)
        library = self.path / 'driver.dylib'
        subprocess.run(['/usr/bin/clang', '-Wall', '-Werror', '-Wno-deprecated-declarations', '-dynamiclib',
                        '-framework', 'Cocoa', '-framework', 'Metal', '-framework', 'QuartzCore',
                        str(HERE / 'cocoa_frames_driver.m'), '-o', str(library)], check=True)
        kernel = self.path / 'idle.bin'
        kernel.write_bytes(bytes.fromhex('7f2003d5ffffff17'))  # wfi; b .-4
        self.log = open(self.path / 'log', 'w+')
        env = dict(os.environ, DYLD_INSERT_LIBRARIES=str(library), COCOA_FRAMES_DIR=str(self.path),
                   BREENIX_HOST_RENDERER_JSON=str(self.path / 'renderer.json'))
        env.pop('ANGLE_DEFAULT_PLATFORM', None)
        if platform is not None:
            env['ANGLE_DEFAULT_PLATFORM'] = platform
        self.qemu = subprocess.Popen(
            [binary, '-accel', 'hvf', '-M', 'virt,gic-version=3', '-cpu', 'host', '-m', '128', '-net', 'none',
             '-kernel', str(kernel), '-display', 'cocoa,gl=es', '-serial', 'vc', '-monitor', 'none',
             '-global', 'virtio-mmio.force-legacy=false', '-device', 'virtio-gpu-gl-device,id=gpu',
             '-qmp', f'unix:{self.path}/qmp,server=on,wait=off',
             '-qtest', f'unix:{self.path}/qtest,server=on,wait=off', '-qtest-log', '/dev/null'],
            env=env, stderr=self.log, stdout=self.log)
        try:
            self.guest = guest = Guest(f'{self.path}/qtest')
            width, height = 1280, 800
            self.rectangle = struct.pack('<IIII', 0, 0, width, height)
            guest.send(CTX_CREATE, struct.pack('<II64s', 4, 0, b'test'), 1)
            for resource in (1, 2):
                guest.send(CREATE_3D, struct.pack('<12I', resource, TEXTURE_2D, BGRX8888,
                                                  RENDER_TARGET | SAMPLER_VIEW | SCANOUT,
                                                  width, height, 1, 1, 0, 0, 0, 0))
                guest.send(CTX_ATTACH, struct.pack('<II', resource, 0), 1)
            guest.finish()
        except BaseException:
            self.qemu.terminate()
            print(self.log.name, (self.path / 'log').read_text()[-2000:])
            raise

    def scan_out(self, resource):
        self.guest.send(SET_SCANOUT, self.rectangle + struct.pack('<II', 0, resource), 1)

    def flush(self, resource, fenced=True):
        return self.guest.send(FLUSH, self.rectangle + struct.pack('<II', resource, 0), 1, fenced=fenced)

    def lines(self):
        """What the driver and QEMU have written, by word."""
        return [line.split() for line in (self.path / 'log').read_text().splitlines()]

    def drawables(self):
        """When each drawable was asked for."""
        return [float(line[2]) for line in self.lines() if line and line[0] == 'drawable']

    def stop(self):
        self.qemu.terminate()
        self.qemu.wait(20)
        lines = self.lines()
        self.guest.stream.close()
        self.guest.socket.close()
        self.log.close()
        self.directory.cleanup()
        return lines


def observe(binary, seconds=3):
    machine = Machine(binary)
    guest = machine.guest
    try:
        start = now()
        frames = 0
        while now() < start + seconds:
            resource = 1 + frames % 2
            due = now() + 0.01
            machine.scan_out(resource)
            fence = machine.flush(resource)
            last = now()
            while fence not in guest.reap():
                assert now() < last + 5, 'a flush was never answered'
            frames += 1
            time.sleep(max(0, due - now()))
        guest.finish()
        time.sleep(1)
    finally:
        lines = machine.stop()
    text = ' '.join(' '.join(line) for line in lines if line and line[0] not in ('answer', 'drawable', 'copy'))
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


@unittest.skipUnless(BINARY, 'QEMU_GL_BINARY names no built QEMU')
class Faults(unittest.TestCase):
    def setUp(self):
        self.machine = Machine(BINARY)
        self.addCleanup(self.machine.stop)
        self.machine.scan_out(1)
        self.machine.flush(1)
        self.machine.guest.finish()
        time.sleep(0.5)

    def hold(self):
        """A flush that waits for a display with nothing to give."""
        (self.machine.path / 'dark').touch()
        self.machine.flush(1)
        self.machine.guest.finish()
        fence = self.machine.flush(1)
        self.assertNotIn(fence, self.machine.guest.reap())
        return fence

    def test_later_frames_do_not_extend_the_wait_of_a_flush(self):
        fence, start = self.hold(), now()
        while fence not in self.machine.guest.reap():
            self.assertLess(now(), start + 1, 'the flush was not answered')
            self.machine.flush(1, fenced=False)
            time.sleep(0.01)

    def test_another_console_answers_the_flush_and_the_frame_comes_back(self):
        fence, start = self.hold(), now()
        (self.machine.path / 'console').write_text('1')
        while fence not in self.machine.guest.reap():
            self.assertLess(now(), start + 1, 'the flush was not answered')
        time.sleep(0.2)
        (self.machine.path / 'dark').unlink()
        back = now()
        (self.machine.path / 'console').write_text('0')
        time.sleep(0.5)
        self.assertGreater(max(self.machine.drawables()), back)

    def test_a_copy_that_failed_is_made_again(self):
        (self.machine.path / 'fail').touch()
        self.machine.flush(1)
        time.sleep(0.5)
        (self.machine.path / 'fail').unlink()
        time.sleep(0.5)
        copies = [line[1] for line in self.machine.lines() if line and line[0] == 'copy']
        first = copies.index('failed')
        self.assertGreater(copies.count('failed'), 1)
        self.assertEqual(copies[first:].count('good'), 1, copies)
        self.assertEqual(copies[-1], 'good')


if __name__ == '__main__':
    if BINARY and os.environ.get('QEMU_FRAMES_REPORT'):
        seen = observe(BINARY)
        answers = seen['answers']
        print(f"flushed {seen['frames']}, drawables {len(seen['waits'])} on {sorted({w[0] for w in seen['waits']})}, "
              f"main thread answered in {1000 * answers[len(answers) // 2]:.1f} ms (median), "
              f"{1000 * answers[-1]:.1f} ms (longest)", seen['text'])
    else:
        unittest.main()
