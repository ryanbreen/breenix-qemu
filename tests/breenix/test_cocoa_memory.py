#!/usr/bin/env python3
"""What macOS may still read of a drawn window, after the guest has replaced it.

QEMU_GL_BINARY names the built qemu-system-aarch64 to test. It runs without GL and with
cocoa_memory_driver.m inserted, which stops the main thread after the window has drawn
and before macOS reads the pixels. The guest is this script, as in test_cocoa_frames.py.

SPDX-License-Identifier: GPL-2.0-or-later
"""
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import time
import unittest

from test_cocoa_frames import BINARY, HERE, MMIO, Guest

CREATE_2D, UNREF, SET_SCANOUT, FLUSH, TRANSFER_2D, ATTACH_BACKING = range(0x101, 0x107)
UPDATE_CURSOR = 0x300
BGRA8888, BGRX8888 = 1, 2
CURSOR_DESC, CURSOR_AVAIL, CURSOR_USED, CURSOR_DATA = 0x41004000, 0x41005000, 0x41006000, 0x41007000
PIXELS = 0x42000000


class Machine:
    """A QEMU with the driver and a virtio-gpu that has no GL."""

    def __init__(self, held):
        self.directory = tempfile.TemporaryDirectory(prefix='cocoa-memory-', dir='/tmp')
        self.path = Path(self.directory.name)
        library = self.path / 'driver.dylib'
        subprocess.run(['/usr/bin/clang', '-Wall', '-Werror', '-Wno-deprecated-declarations', '-dynamiclib',
                        '-framework', 'Cocoa', '-framework', 'QuartzCore',
                        str(HERE / 'cocoa_memory_driver.m'), '-o', str(library)], check=True)
        kernel = self.path / 'idle.bin'
        kernel.write_bytes(bytes.fromhex('7f2003d5ffffff17'))  # wfi; b .-4
        if held:
            self.hold()
        self.log = open(self.path / 'log', 'w+')
        self.qemu = subprocess.Popen(
            [BINARY, '-accel', 'hvf', '-M', 'virt,gic-version=3', '-cpu', 'host', '-m', '128', '-net', 'none',
             '-kernel', str(kernel), '-display', 'cocoa', '-serial', 'none', '-monitor', 'none',
             '-global', 'virtio-mmio.force-legacy=false', '-device', 'virtio-gpu-device',
             '-qtest', f'unix:{self.path}/qtest,server=on,wait=off', '-qtest-log', '/dev/null'],
            env=dict(os.environ, DYLD_INSERT_LIBRARIES=str(library), COCOA_MEMORY_DIR=str(self.path)),
            stderr=self.log, stdout=self.log)
        self.guest = Guest(f'{self.path}/qtest')

    def hold(self):
        (self.path / 'hold').touch()

    def let_go(self):
        (self.path / 'hold').unlink(missing_ok=True)

    def said(self, word):
        lines = (self.path / 'log').read_text().splitlines()
        return [line.split() for line in lines if line.startswith(word + ' ') or line == word]

    def wait_for(self, word, count):
        deadline = time.monotonic() + 20
        while len(self.said(word)) < count:
            assert self.qemu.poll() is None, f'QEMU ended with {self.qemu.returncode}'
            assert time.monotonic() < deadline, f'not {count} times "{word}"'
            time.sleep(0.01)

    def create(self, resource, width, height, pixel, form=BGRX8888):
        size = width * height * 4
        self.guest.call('memset', hex(PIXELS), size, hex(pixel))
        self.guest.send(CREATE_2D, struct.pack('<4I', resource, form, width, height))
        self.guest.send(ATTACH_BACKING, struct.pack('<IIQII', resource, 1, PIXELS, size, 0))
        self.guest.send(TRANSFER_2D, struct.pack('<4IQII', 0, 0, width, height, 0, resource, 0))
        self.guest.finish()

    def show(self, resource, width, height):
        rectangle = struct.pack('<4I', 0, 0, width, height)
        self.guest.send(SET_SCANOUT, rectangle + struct.pack('<II', 0, resource))
        self.guest.send(FLUSH, rectangle + struct.pack('<II', resource, 0))
        self.guest.finish()

    def forget(self, resource):
        self.guest.send(UNREF, struct.pack('<II', resource, 0))
        self.guest.finish()

    def shared_files(self):
        """The files of QEMU's own surfaces, each of which is open for as long as its memory is mapped."""
        found = subprocess.run(['/usr/sbin/lsof', '-a', '-p', str(self.qemu.pid), '-d', '0-999', '-Fn'],
                               capture_output=True, text=True).stdout
        return found.count('memfd-')

    def stop(self):
        self.let_go()
        self.qemu.terminate()
        self.qemu.wait(20)
        self.guest.stream.close()
        self.guest.socket.close()
        self.log.close()
        self.directory.cleanup()


@unittest.skipUnless(BINARY, 'QEMU_GL_BINARY names no built QEMU')
class Memory(unittest.TestCase):
    def test_a_surface_outlives_what_was_drawn_of_it(self):
        machine = Machine(held=True)
        self.addCleanup(machine.stop)
        machine.wait_for('drawn', 1)                # the picture that says that the guest shows nothing yet
        machine.create(1, 1280, 800, 0x80)
        machine.show(1, 1280, 800)
        machine.let_go()
        time.sleep(0.5)
        self.assertIsNone(machine.qemu.poll(), 'macOS read the first surface after QEMU had freed it')

        drawn = len(machine.said('drawn'))
        for turn in range(2, 12):
            width, height = (1024, 768) if turn % 2 == 0 else (1280, 800)
            machine.hold()
            machine.show(turn - 1, *((1280, 800) if turn % 2 == 0 else (1024, 768)))
            machine.wait_for('drawn', drawn + 1)
            machine.create(turn, width, height, 16 * turn)
            machine.show(turn, width, height)
            machine.forget(turn - 1)
            machine.let_go()
            time.sleep(0.2)
            self.assertIsNone(machine.qemu.poll(), f'macOS read surface {turn - 1} after QEMU had freed it')
            drawn = len(machine.said('drawn'))
        # The one on the screen, and at most the one that was drawn before it.
        self.assertIn(machine.shared_files(), (1, 2))

    def test_a_cursor_that_macos_has_does_not_change(self):
        machine = Machine(held=False)
        self.addCleanup(machine.stop)
        guest = machine.guest
        guest.set(0x30, 1)
        guest.set(0x38, 2)
        for register, address in ((0x80, CURSOR_DESC), (0x90, CURSOR_AVAIL), (0xa0, CURSOR_USED)):
            guest.set(register, address)
            guest.set(register + 4, 0)
        guest.set(0x44, 1)
        for number, pixel in ((1, 0x11), (2, 0x22)):
            machine.create(number, 64, 64, pixel, BGRA8888)
            guest.write(CURSOR_DATA, struct.pack('<IIQII', UPDATE_CURSOR, 0, 0, 0, 0) +
                        struct.pack('<8I', 0, 10, 10, 0, number, 0, 0, 0))
            guest.write(CURSOR_DESC, struct.pack('<QIHH', CURSOR_DATA, 56, 0, 0))
            guest.write(CURSOR_AVAIL + 2, struct.pack('<HH', number, 0) + (b'' if number == 1 else b'\0\0'))
            guest.set(0x50, 1)
            machine.wait_for('cursor', number)
        self.assertEqual([line[2] for line in machine.said('cursor')], ['11111111', '11111111'])


if __name__ == '__main__':
    unittest.main()
