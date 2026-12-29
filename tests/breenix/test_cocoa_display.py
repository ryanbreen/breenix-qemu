#!/usr/bin/env python3
"""The GL display that the Cocoa window draws on, and how a screendump finds a console.

QEMU_GL_BINARY names the built qemu-system-aarch64 to test. The machine is that of
test_cocoa_frames.py.

SPDX-License-Identifier: GPL-2.0-or-later
"""
import json
import socket
import unittest

from test_cocoa_frames import BINARY, Machine


@unittest.skipUnless(BINARY, 'QEMU_GL_BINARY names no built QEMU')
class Display(unittest.TestCase):
    def test_the_renderer_draws_on_metal_whatever_the_environment_says(self):
        # On ANGLE's OpenGL backend, the main loop and the renderer thread would share one CGL context.
        for platform in (None, '', 'gl', 'metal'):
            with self.subTest(ANGLE_DEFAULT_PLATFORM=platform):
                machine = Machine(BINARY, platform)
                try:
                    records = json.loads((machine.path / 'renderer.json').read_text())['records']
                finally:
                    machine.stop()
                self.assertIn('ANGLE Metal Renderer', records[0]['gl_renderer'])

    def test_a_screendump_of_a_head_that_no_console_shows_is_refused(self):
        # The machine has a text console too, which has no device.
        machine = Machine(BINARY)
        self.addCleanup(machine.stop)
        with socket.socket(socket.AF_UNIX) as monitor:
            monitor.settimeout(10)
            monitor.connect(f'{machine.path}/qmp')
            stream = monitor.makefile('rw')

            def command(name, **arguments):
                stream.write(json.dumps({'execute': name, 'arguments': arguments}) + '\n')
                stream.flush()
                while True:
                    line = stream.readline()
                    self.assertTrue(line, 'QEMU ended')
                    answer = json.loads(line)
                    if 'return' in answer or 'error' in answer:
                        return answer

            stream.readline()
            command('qmp_capabilities')
            picture = str(machine.path / 'picture.ppm')
            self.assertIn('return', command('screendump', filename=picture, device='gpu', head=0))
            refused = command('screendump', filename=picture, device='gpu', head=1)
            self.assertIn('not bound to a QemuConsole', refused['error']['desc'])
            self.assertIn('return', command('query-status'))


if __name__ == '__main__':
    unittest.main()
