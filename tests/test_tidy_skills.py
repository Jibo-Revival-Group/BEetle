import hashlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "dfu"), str(ROOT / "dfu" / "toolkit")]
import beep_dfu  # noqa: E402
import jibo_bench  # noqa: E402


@unittest.skipUnless(shutil.which("mke2fs") and shutil.which("e2fsck") and shutil.which("debugfs"), "e2fsprogs")
class TidySkillsTests(unittest.TestCase):
    def test_an_unclean_skills_partition_is_tidied_on_jibo_and_then_editable(self):
        with tempfile.TemporaryDirectory() as work:
            work = Path(work)
            image = work / "jibo.img"
            subprocess.run(["mke2fs", "-q", "-F", "-t", "ext4", "-b", "4096", "-O", jibo_bench.FEATURES, str(image), "64M"],
                           check=True)
            subprocess.run(["debugfs", "-w", "-R", "ssv state 0", str(image)], check=True, capture_output=True)
            disk = bytearray(image.read_bytes()) + bytearray(2560)  # like Jibo: not a whole 4 KiB block at the end
            sha = lambda b: hashlib.sha256(b).digest()  # noqa: E731

            class Device:
                partition, writes = "skills", []

                def read(self, offset, length):
                    assert offset + length <= len(disk) - 2560, "outside the whole blocks"
                    return bytes(disk[offset:offset + length])

                def write(self, offset, data):
                    self.writes.append(len(data))
                    disk[offset:offset + len(data)] = data

                def hashes(self, offset, count):
                    return [sha(disk[offset + i * 4096:offset + (i + 1) * 4096]) for i in range(count)]

            class Jibo:
                slow, sizes = False, {"skills": len(disk)}

                def device(self, name):
                    return Device()

            with self.assertRaisesRegex(jibo_bench.BenchError, "shut down cleanly"):
                jibo_bench.Ext4(Device().read, len(disk)).editable()
            tidy, shared = beep_dfu.tidy(Jibo(), "skills", work)
            self.assertEqual(shared, [])
            self.assertTrue(Device.writes)
            self.assertEqual(bytes(disk[:-2560]), tidy.read_bytes())
            jibo_bench.Ext4(Device().read, len(disk)).editable()  # clean now
            self.assertFalse((work / "skills-raw.img").exists())


if __name__ == "__main__":
    unittest.main()
