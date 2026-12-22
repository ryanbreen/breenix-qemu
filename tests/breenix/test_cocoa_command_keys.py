#!/usr/bin/env python3
"""Which Command chords the Cocoa window gives the guest, and which it keeps.

QEMU_GL_BINARY names the built qemu-system-aarch64 to test. It runs with no guest
software, off screen, with cocoa_keys_driver.m inserted; QEMU's input trace shows
each key the virtual machine is sent.

SPDX-License-Identifier: GPL-2.0-or-later
"""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
BINARY = os.environ.get('QEMU_GL_BINARY')
QCODES = {'comma': 'comma', 'equal': 'equal', 'minus': 'minus', 'backspace': 'backspace',
          'dot': 'dot', 'slash': 'slash'}
MODIFIERS = {'cmd': 'meta_l', 'shift': 'shift', 'opt': 'alt', 'ctrl': 'ctrl'}


def observe(binary):
    """Return ({state: {chord: (guest keys, host actions)}}, {menu title: shortcut})."""
    with tempfile.TemporaryDirectory(prefix='cocoa-keys-', dir='/tmp') as tmp:
        library = Path(tmp) / 'driver.dylib'
        subprocess.run(['/usr/bin/clang', '-Wall', '-Werror', '-Wno-deprecated-declarations', '-dynamiclib',
                        '-framework', 'Cocoa', '-framework', 'Carbon',
                        str(HERE / 'cocoa_keys_driver.m'), '-o', str(library)], check=True)
        kernel = Path(tmp) / 'idle.bin'
        kernel.write_bytes(bytes.fromhex('7f2003d5ffffff17'))  # wfi; b .-4
        env = dict(os.environ, DYLD_INSERT_LIBRARIES=str(library), ANGLE_DEFAULT_PLATFORM='metal')
        result = subprocess.run(
            [binary, '-accel', 'hvf', '-M', 'virt,gic-version=3', '-cpu', 'host', '-m', '128', '-net', 'none',
             '-kernel', str(kernel), '-display', 'cocoa,gl=es', '-serial', 'none', '-monitor', 'none',
             '-device', 'virtio-gpu-device', '-device', 'virtio-keyboard-device',
             '-device', 'virtio-tablet-device', '-trace', 'input_event_key_qcode'],
            env=env, capture_output=True, text=True, timeout=60)
    if result.returncode or 'driver: finished' not in result.stderr:
        raise AssertionError(f'exit {result.returncode}\n{result.stdout}{result.stderr}')
    states, menu, keys, host = {}, {}, None, None
    for line in result.stderr.splitlines():
        if line.startswith('menu '):
            title, shortcut = line[5:].rsplit('|', 1)
            menu[title] = shortcut
        elif line.startswith('chord '):
            _, state, chord = line.split()
            keys, host = states.setdefault(state, {}).setdefault(chord, ([], []))
        elif line.startswith('host '):
            host.append(line[5:])
        elif match := re.search(r'input_event_key_qcode con -?\d+, key qcode (\S+), down (\d)', line):
            keys.append(('+' if match[2] == '1' else '-') + match[1])
    return states, menu


def whole(chord):
    """The key events a guest sees for a chord typed on a keyboard of its own."""
    *held, key = chord.split('-')
    held = [MODIFIERS[name] for name in ('ctrl', 'opt', 'shift', 'cmd') if name in held]
    key = QCODES.get(key, key)
    return [f'+{m}' for m in held] + [f'+{key}', f'-{key}'] + [f'-{m}' for m in reversed(held)]


@unittest.skipUnless(BINARY, 'QEMU_GL_BINARY names no built QEMU')
class CommandKeys(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.states, cls.menu = observe(BINARY)

    def test_the_guest_gets_every_command_chord_wherever_the_pointer_is(self):
        for state in ('inside', 'outside'):
            for chord, (keys, host) in self.states[state].items():
                if chord == 'cmd-ctrl-f':
                    continue
                with self.subTest(state=state, chord=chord):
                    self.assertEqual((keys, host), (whole(chord), []))

    def test_full_screen_is_the_only_shortcut_the_window_keeps(self):
        self.assertIn('Quit QEMU', self.menu)
        self.assertEqual({title: key for title, key in self.menu.items() if key},
                         {'Enter Fullscreen': 'ctrl-cmd-f'})
        for state in ('inside', 'outside'):
            keys, host = self.states[state]['cmd-ctrl-f']
            self.assertEqual(host, ['doToggleFullScreen:'])
            self.assertNotIn('+f', keys)

    def test_a_window_without_the_keyboard_sends_no_command_chord(self):
        for chord, (keys, _) in self.states['unfocused'].items():
            if chord.startswith('cmd-'):
                with self.subTest(chord=chord):
                    self.assertFalse([k for k in keys if k[1:] not in ('shift', 'alt', 'ctrl')])


if __name__ == '__main__':
    if BINARY and os.environ.get('QEMU_KEYS_REPORT'):
        observed, shortcuts = observe(BINARY)
        print('menu', {title: key for title, key in shortcuts.items() if key})
        for name, chords in observed.items():
            for chord, (sent, actions) in chords.items():
                print(f'{name:10} {chord:16} guest: {" ".join(sent) or "-":50} host: {" ".join(actions) or "-"}')
    else:
        unittest.main()
