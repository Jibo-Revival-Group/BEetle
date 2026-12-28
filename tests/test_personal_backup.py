"""Personal backups and their restore in BEep's USB helper, against a fake Jibo whose partitions are real ext4 images
(the toolkit's jibo_files, jibo_j5b and jibo_blocks run for real): python3 -m unittest discover -s tests."""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from test_beep_dfu import FakeToolkit, beep_dfu, jibo_j5b

TOOLS = all(shutil.which(tool) for tool in ("mke2fs", "debugfs", "e2fsck"))
OTHER = b"OTHER-FILE-DATA!"  # every byte of every file a personal backup leaves out
MIB = 1 << 20


def ext4(path, size, files):
    tree = path.with_suffix(".tree")
    for name, data in files.items():
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_bytes(data)
    tree.mkdir(exist_ok=True)
    subprocess.run(["mke2fs", "-q", "-F", "-t", "ext4", "-O", "none,has_journal,dir_index,extent,uninit_bg", "-b", "4096",  # stock Jibo features
                    "-d", str(tree), str(path), str(size // 4096)],
                   check=True, capture_output=True)
    shutil.rmtree(tree)
    return path


class Device:
    """One partition through the block mailbox: read, hashes and write on its image, with a log of reads."""

    def __init__(self, path):
        self.path, self.reads, self.writes = Path(path), [], []

    def read(self, offset, length):
        self.reads.append((offset, length))
        with self.path.open("rb") as stream:
            stream.seek(offset)
            return stream.read(length)

    def hashes(self, offset, count):
        with self.path.open("rb") as stream:
            stream.seek(offset)
            data = stream.read(count * 4096)
        return [hashlib.sha256(data[i * 4096:(i + 1) * 4096]).digest() for i in range(count)]

    def write(self, offset, data):
        self.writes.append((offset, len(data)))
        with self.path.open("r+b") as stream:
            stream.seek(offset)
            stream.write(data)


class Jibo(FakeToolkit):
    """A Jibo whose var, root slots and skills partition are ext4 images; with or without the block mailbox."""
    PERSONAL = {"jibo/Knowledge/memories.db": os.urandom(300_000), "jibo/Knowledge/people/owner.json": b'{"n": 1}',
                "jibo/Photos/p1.jpg": os.urandom(900_000), "jibo/Recordings/r1.wav": os.urandom(120_000),
                "mfg/calibration_manifest.json": b'{"result": "PASS"}'}

    def __init__(self, test, mailbox=True, pointercal=("rootfsA",)):
        super().__init__("dfu")
        work = Path(tempfile.mkdtemp())
        test.addCleanup(shutil.rmtree, work, True)
        test.addCleanup(shutil.rmtree, self.BACKUP_ROOT, True)
        other = lambda n: (OTHER * (n // len(OTHER) + 1))[:n]
        self.disks = {
            "var": ext4(work / "var.img", 2 * MIB, {"jibo/credentials.json": b'{"accessKeyId": "k"}'}),
            "skills": ext4(work / "skills.img", 48 * MIB, dict(self.PERSONAL, **{
                "jibo/Jibo/Skills/@be/be/index.js": other(400_000), "jibo/Media/song.mp3": other(3 * MIB)})),
        }
        for slot in ("rootfsA", "rootfsB"):
            self.disks[slot] = ext4(work / (slot + ".img"), 8 * MIB, dict(
                {"etc/hostname": other(20)}, **({"etc/pointercal": b"1 2 3 4 5 6 65536\n"} if slot in pointercal else {})))
        self.parts = {name: Device(image) for name, image in self.disks.items()}
        self.mailbox = mailbox
        patcher = unittest.mock.patch.object(beep_dfu, "block_mailbox", lambda port, listing, dfu_util: (
            self.parts.__getitem__ if self.mailbox else None))
        patcher.start()
        test.addCleanup(patcher.stop)

    def available_backup_partitions(self, port):
        port, tag, found = super().available_backup_partitions(port)
        for name, image in self.disks.items():
            found[name]["size_bytes"] = image.stat().st_size
        return port, tag, found

    def content(self, name):
        return self.disks[name].read_bytes() if name in self.disks else super().content(name)

    def assert_never_read_other_files(self, test):
        for name, device in self.parts.items():
            image = self.disks[name].read_bytes()
            for offset, length in device.reads:
                for unit in range(offset // 4096, -(-(offset + length) // 4096)):
                    test.assertNotEqual(image[unit * 4096:(unit + 1) * 4096], OTHER * 256, (name, unit))


@unittest.skipUnless(TOOLS, "ext4 tools are required")
class PersonalBackupTests(unittest.TestCase):
    def saved(self, result):
        path = Path(result["file"])
        self.assertEqual(sorted(p.name for p in path.parent.parent.rglob("*") if p.is_file()), [path.name])  # no temp copies
        reader = jibo_j5b.Reader(path)
        self.assertEqual((reader.metadata["scope"], reader.metadata["planned"], list(reader.partitions)),
                         ("personal", ["var"], ["var"]))
        self.assertEqual(result["scope"], "personal")
        return reader

    def assert_his_files(self, reader, api):
        files = {e["path"]: e for e in reader.file_sets["skills"]["entries"]}
        for name, data in Jibo.PERSONAL.items():
            self.assertEqual(b"".join(reader.file_chunks(files["/" + name])), data, name)
        self.assertFalse([p for p in files if "Skills" in p or "Media" in p])
        self.assertEqual(reader.read("var", 0, 2 * MIB), api.disks["var"].read_bytes())

    def test_with_the_mailbox_var_is_saved_whole_and_only_his_files_are_read(self):
        api = Jibo(self)
        result = beep_dfu.backup(api, {"personal": True, "version": "9.9.9"})
        self.assertEqual(api.calls, [("backup", ("var",), "1-2")])  # nothing else read whole
        reader = self.saved(result)
        self.assert_his_files(reader, api)
        self.assertEqual(list(reader.file_sets), ["skills", "rootfsA"])  # rootfsB isn't needed: rootfsA has it
        self.assertEqual([e["path"] for e in reader.file_sets["rootfsA"]["entries"]], ["/etc/pointercal"])
        api.assert_never_read_other_files(self)
        self.assertFalse(api.parts["rootfsB"].reads)
        self.assertLess(sum(n for _, n in api.parts["skills"].reads), 1_500_000 + MIB)  # his 1.4 MB + metadata
        self.assertLess(result["bytes"], 3 * MIB)

    def test_an_older_loader_reads_each_partition_whole_and_keeps_only_his_files(self):
        api = Jibo(self, mailbox=False)
        reader = self.saved(beep_dfu.backup(api, {"personal": True}))
        self.assertEqual(api.calls, [("backup", ("var",), "1-2"), ("backup", ("skills",), "1-2"),
                                     ("backup", ("rootfsA",), "1-2")])
        self.assert_his_files(reader, api)

    def test_the_second_root_slot_is_read_when_the_first_has_no_calibration(self):
        api = Jibo(self, pointercal=("rootfsB",))
        reader = self.saved(beep_dfu.backup(api, {"personal": True}))
        self.assertEqual([e["path"] for e in reader.file_sets["rootfsB"]["entries"]], ["/etc/pointercal"])
        self.assertEqual(reader.file_sets["rootfsA"]["entries"], [])

    def test_slow_mode_copies_his_files_straight_from_emmc(self):
        api = Jibo(self, mailbox=False)
        layout = {name: {"first_lba": i * 100000, "size_bytes": image.stat().st_size, "last_lba": 0}
                  for i, (name, image) in enumerate(api.disks.items())}
        for name in ("services",):
            layout[name] = {"first_lba": 900000, "size_bytes": 4096, "last_lba": 0}
        reads = []

        class Emmc:
            device_tag, base_sector = "tegra-chip-id-sha256:me", 0

            def read_to_file(self, sector, count, path, label):
                name = next(n for n, item in layout.items() if item["first_lba"] == sector)
                shutil.copyfile(api.disks[name], path)
                return Path(path)

            def read(self, offset, length):
                name = next(n for n, item in layout.items() if item["first_lba"] == self.base_sector)
                reads.append(name)
                return api.parts[name].read(offset, length)

        result = beep_dfu.slow_backup(api, {"personal": True}, Emmc(), layout)
        reader = self.saved(result)
        self.assert_his_files(reader, api)
        self.assertEqual(sorted(set(reads)), ["rootfsA", "skills"])
        api.assert_never_read_other_files(self)


@unittest.skipUnless(TOOLS, "ext4 tools are required")
class RestoreTests(unittest.TestCase):
    def setUp(self):
        self.api = Jibo(self)
        self.backup = beep_dfu.backup(self.api, {"personal": True})["file"]
        self.reader = jibo_j5b.Reader(self.backup)

    def debugfs(self, name, script):
        subprocess.run(["debugfs", "-w", "-f", "-", str(self.api.disks[name])], input=script, text=True,
                       capture_output=True, check=True)

    def test_his_files_and_var_go_back_and_nothing_else_changes(self):
        api = self.api
        self.debugfs("skills", "rm /jibo/Knowledge/memories.db\nrm /jibo/Photos/p1.jpg\n")
        self.debugfs("var", "rm /jibo/credentials.json\nmkdir /jibo/new\n")
        other = {name: subprocess.run(["debugfs", "-R", "cat " + name, str(api.disks["skills"])], capture_output=True).stdout
                 for name in ("/jibo/Jibo/Skills/@be/be/index.js", "/jibo/Media/song.mp3")}
        with unittest.mock.patch("sys.stdout"):
            result = beep_dfu.restore(api, {"file": self.backup})
        self.assertEqual((result["status"], result["files"]), ("restored", 6))
        self.assertEqual(api.disks["var"].read_bytes(), self.reader.read("var", 0, 2 * MIB))
        for name in ("skills", "rootfsA"):
            check = subprocess.run(["e2fsck", "-fn", str(api.disks[name])], capture_output=True, text=True)
            self.assertEqual(check.returncode, 0, check.stdout)
        for name, data in Jibo.PERSONAL.items():
            got = subprocess.run(["debugfs", "-R", "cat /" + name, str(api.disks["skills"])], capture_output=True).stdout
            self.assertEqual(got, data, name)
        for name, data in other.items():
            got = subprocess.run(["debugfs", "-R", "cat " + name, str(api.disks["skills"])], capture_output=True).stdout
            self.assertEqual(got, data, name)
        self.assertFalse(list(api.BACKUP_ROOT.glob("restore-*")))  # working copies go once it's verified

    def test_a_restore_that_stopped_at_any_write_is_finished_by_the_next_one(self):
        api, clean = self.api, {name: image.read_bytes() for name, image in self.api.disks.items()}
        api._new_operation_dir = lambda out=None, prefix="x": Path(tempfile.mkdtemp(prefix=prefix + "-", dir=api.BACKUP_ROOT))
        write, left = Device.write, [0]

        def stopping(device, offset, data):
            if left[0] <= 0:
                raise OSError("USB error (simulated)")
            left[0] -= 1
            write(device, offset, data)
        cut, stopped = 0, True
        while stopped:
            for name, data in clean.items():
                api.disks[name].write_bytes(data)
            self.debugfs("skills", "rm /jibo/Knowledge/memories.db\nrm /jibo/Photos/p1.jpg\n")
            self.debugfs("var", "rm /jibo/credentials.json\nmkdir /jibo/new\n")
            left[0] = cut
            with unittest.mock.patch("sys.stdout"), unittest.mock.patch.object(Device, "write", stopping):
                try:
                    beep_dfu.restore(api, {"file": self.backup})
                    stopped = False
                except RuntimeError as exc:
                    self.assertIn("Don't start Jibo yet", str(exc))
            with self.subTest(cut=cut), unittest.mock.patch("sys.stdout"):
                if stopped:
                    beep_dfu.restore(api, {"file": self.backup})
                self.assertEqual(api.disks["var"].read_bytes(), self.reader.read("var", 0, 2 * MIB))
                for name in ("skills", "rootfsA"):
                    self.assertEqual(subprocess.run(["e2fsck", "-fn", str(api.disks[name])], capture_output=True).returncode, 0)
                for name, data in Jibo.PERSONAL.items():
                    got = subprocess.run(["debugfs", "-R", "cat /" + name, str(api.disks["skills"])], capture_output=True).stdout
                    self.assertEqual(got, data, name)
            for folder in api.BACKUP_ROOT.glob("restore-*"):  # what stopped before changing anything
                shutil.rmtree(folder)
            cut += 1
        self.assertGreater(cut, 6)

    def assert_refused(self, message, **request):
        snapshot = {name: image.read_bytes() for name, image in self.api.disks.items()}
        with self.assertRaisesRegex(RuntimeError, message):
            beep_dfu.restore(self.api, dict({"file": self.backup}, **request))
        self.assertEqual({name: image.read_bytes() for name, image in self.api.disks.items()}, snapshot)

    def test_another_jibo_is_refused(self):
        self.api.tag = "serial-sha256:someone-else"
        self.assert_refused("different Jibo.*Nothing on Jibo was changed")

    def test_an_older_loader_is_refused_before_anything_is_written(self):
        self.api.mailbox = False
        self.assert_refused("can't put files back.*Nothing on Jibo was changed")

    def test_a_damaged_backup_or_a_full_backup_is_refused(self):
        raw = bytearray(Path(self.backup).read_bytes())
        raw[raw.index(b'{"result": "PASS"}')] ^= 1
        Path(self.backup).write_bytes(bytes(raw))
        with unittest.mock.patch("sys.stdout"):
            self.assert_refused("damaged.*Nothing on Jibo was changed")
        full = beep_dfu.backup(FakeToolkit("dfu"), {"skills": False})["file"]
        self.assert_refused("full backup.*Nothing on Jibo was changed", file=full)


if __name__ == "__main__":
    unittest.main()
