from __future__ import annotations

import unittest
from contextlib import nullcontext
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch


class TerminalMenuTests(unittest.TestCase):
    def test_navigation_pages_and_confirms_the_highlighted_option(self) -> None:
        from viper.terminal_menu import choose_in_console

        for confirm in (" ", "\r"):
            with self.subTest(confirm=confirm):
                output = StringIO()
                keys = iter("\xe0M\xe0P\xe0K\xe0H" + confirm)
                console = SimpleNamespace(getwch=lambda: next(keys), kbhit=lambda: True)
                with (
                    patch("viper.terminal_menu._virtual_console", return_value=nullcontext(output)),
                    patch("viper.terminal_menu.get_terminal_size", return_value=(80, 7)),
                    patch.dict("sys.modules", {"msvcrt": console}),
                ):
                    chosen = choose_in_console("选择窗口", [str(i) for i in range(12)])

                self.assertEqual(chosen, 0)
                self.assertIn("> 5", output.getvalue())
                self.assertTrue(output.getvalue().endswith("\x1b[J"))

    def test_escape_cancels_without_selecting_the_highlighted_option(self) -> None:
        from viper.terminal_menu import SelectionCancelled, choose_in_console

        output = StringIO()
        with (
            patch("viper.terminal_menu._virtual_console", return_value=nullcontext(output)),
            patch.dict("sys.modules", {"msvcrt": SimpleNamespace(
                getwch=lambda: "\x1b", kbhit=lambda: True,
            )}),
        ):
            with self.assertRaises(SelectionCancelled):
                choose_in_console("选择窗口", ["测试窗口"])

        self.assertTrue(output.getvalue().endswith("\x1b[J"))
