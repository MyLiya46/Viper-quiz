from __future__ import annotations

import tempfile
import tkinter as tk
import unittest
from pathlib import Path

from PIL import Image, ImageTk

from viper.qr_ui import build_qr_label


class QrRenderingTests(unittest.TestCase):
    def test_qr_label_displays_image_instead_of_pyimage_placeholder(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            image_path = Path(temporary_directory) / "qr.png"
            Image.new("RGB", (80, 80), "white").save(image_path)

            root = tk.Tk()
            root.withdraw()
            try:
                label = build_qr_label(
                    root,
                    image_path,
                    tk_module=tk,
                    image_tk_module=ImageTk,
                    background="white",
                )
                self.assertEqual(label.cget("text"), "")
                self.assertTrue(str(label.cget("image")))
                self.assertNotIn("pyimage", label.cget("text"))
            finally:
                root.destroy()


if __name__ == "__main__":
    unittest.main()
