"""build/patches/dfu-util-usbdk.patch: on Windows dfu-util uses WinUSB unless JIBO_USB_BACKEND=usbdk, falls back to
UsbDk when WinUSB finds no Jibo, and matches the toolkit's UsbDk port paths by hub port.
python3 -m unittest discover -s tests -p "test_*.py\""""
import ctypes
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / "build/patches/dfu-util-usbdk.patch"
CC = shutil.which("cc") or shutil.which("gcc")


def new_file(name):
    body = PATCH.read_text().split("+++ b/" + name, 1)[1].split("\ndiff ", 1)[0]
    return "\n".join(line[1:] for line in body.splitlines()[2:]) + "\n"  # after the +++ and @@ lines


@unittest.skipUnless(CC, "a host C compiler is required")
class BackendRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        folder = Path(cls.temp.name)
        (folder / "beetle_usb.h").write_text(new_file("src/beetle_usb.h"))
        (folder / "harness.c").write_text('#include "beetle_usb.h"\nint beetle_usbdk;\n'
                                          "int wanted(const char *b) { return beetle_usbdk_wanted(b); }\n"
                                          "int matches(const char *p, const char *w, int e) { return beetle_path_matches(p, w, e); }\n")
        subprocess.run([CC, "-shared", "-fPIC", "-Wall", "-Werror", "-o", str(folder / "h.so"), str(folder / "harness.c")],
                       check=True, capture_output=True)
        cls.lib = ctypes.CDLL(str(folder / "h.so"))
        cls.lib.wanted.argtypes = [ctypes.c_char_p]
        cls.lib.matches.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_usbdk_only_when_asked(self):
        self.assertEqual([self.lib.wanted(value) for value in (None, b"", b"winusb", b"USBDK", b"usbdk")], [0, 0, 0, 0, 1])

    def test_winusb_compares_the_hub_port_and_usbdk_the_whole_path(self):
        self.assertTrue(self.lib.matches(b"3-2.4", b"7-4", 0))      # WinUSB path vs UsbDk "filter-port"
        self.assertTrue(self.lib.matches(b"1-4", b"7-4", 0))
        self.assertFalse(self.lib.matches(b"3-2.4", b"7-2", 0))
        self.assertFalse(self.lib.matches(b"3-2.14", b"7-4", 0))
        self.assertTrue(self.lib.matches(b"7-4", b"7-4", 1))
        self.assertFalse(self.lib.matches(b"3-4", b"7-4", 1))


class PatchTests(unittest.TestCase):
    def test_windows_rules_are_wired_into_dfu_util(self):
        text = PATCH.read_text()
        self.assertNotIn("+\tlibusb_set_option(ctx, LIBUSB_OPTION_USE_USBDK);\n+#endif\n \n \tif (verbose", text,
                         "UsbDk must not be forced unconditionally")
        for line in ('+\tbeetle_usbdk = beetle_usbdk_wanted(getenv("JIBO_USB_BACKEND"));',
                     "+\tif (dfu_root == NULL && !beetle_usbdk) {",       # no Jibo over WinUSB: retry with UsbDk
                     "+\tif ((int)transfer_size > 4096 && !beetle_usbdk) {",  # WinUSB's 4 KiB control limit
                     "beetle_path_matches(get_path(dev), match_path, BEETLE_FINAL_PASS)"):
            self.assertIn(line, text)

    @unittest.skipUnless(shutil.which("patch") and (ROOT / ".build/dfu-util-0.11.tar.gz").is_file(),
                         "needs patch and the pinned dfu-util tarball (build/dfu.py downloads it)")
    def test_applies_to_the_pinned_dfu_util_without_fuzz(self):
        with tempfile.TemporaryDirectory() as temp:
            subprocess.run(["tar", "-xzf", str(ROOT / ".build/dfu-util-0.11.tar.gz"), "-C", temp], check=True)
            subprocess.run(["patch", "-p1", "--batch", "--fuzz=0", "-i", str(PATCH)], cwd=Path(temp) / "dfu-util-0.11",
                           check=True, capture_output=True)


if __name__ == "__main__":
    unittest.main()
