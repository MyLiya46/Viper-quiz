import unittest

from viper import windows_hotkeys


class WindowsHotkeyTests(unittest.TestCase):
    def test_parse_hotkey_accepts_modifiers_and_disables_keyboard_repeat(self):
        self.assertEqual(
            windows_hotkeys.parse_hotkey(" Shift + Ctrl + alt + p "),
            (0x4007, ord("P")),
        )

    def test_parse_hotkey_rejects_an_invalid_or_reserved_chord(self):
        for chord in ("P", "Win+P", "Ctrl+F12", "Ctrl+Ctrl+P", "Ctrl+P+Q"):
            with self.subTest(chord=chord), self.assertRaises(ValueError):
                windows_hotkeys.parse_hotkey(chord)
