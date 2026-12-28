"""Mod Jibo and the settings steps stopped partway, then run again: BEep's helper on the toolkit's real code, against a
fake Jibo whose partitions are small real ext4 images."""
import json
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "dfu"), str(ROOT / "dfu" / "toolkit"), str(ROOT / "dfu" / "toolkit" / "tests")]
import beep_dfu  # noqa: E402
import jibo_bench as bench  # noqa: E402
import jibo_blocks  # noqa: E402
import jibo_images as images  # noqa: E402
import test_bench as toolkit_tests  # noqa: E402

TOOLS = all(shutil.which(tool) for tool in ("mke2fs", "debugfs", "e2fsck"))


class Jibo:
    """Jibo in the RAM loader; every write after the first left ones fails, like a USB error."""
    slow, left = False, None

    def __init__(self, **disks):
        self.disks = {name: Path(path) for name, path in disks.items()}
        self.sizes = {name: path.stat().st_size for name, path in self.disks.items()}

    def device(self, name):
        jibo = self

        class Device(toolkit_tests.FakeDevice):
            partition = name

            def write(self, offset, data):
                if jibo.left is not None:
                    if jibo.left <= 0:
                        raise OSError("USB error (simulated)")
                    jibo.left -= 1
                super().write(offset, data)

            def hashes(self, offset, count):  # bytes, like the mailbox
                return [bytes.fromhex(h) for h in super().hashes(offset, count)]
        return Device(self.disks[name])

    def local_copy(self, name, directory):
        shutil.copyfile(self.disks[name], directory / (name + "-copy.img"))
        return bench.FileSource(directory / (name + "-copy.img"))

    def read_var(self, directory):
        shutil.copyfile(self.disks["var"], directory / "var.img")
        return directory / "var.img"

    def write_var(self, before, edited, directory):
        return jibo_blocks.write_changed_blocks(self.device("var"), before, edited, directory, log=lambda line: None)


class Case(unittest.TestCase):
    def setUp(self):
        patcher = unittest.mock.patch.object(beep_dfu, "say", lambda line: None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def api(self, work):
        root = Path(tempfile.mkdtemp(dir=work))
        return types.SimpleNamespace(BACKUP_ROOT=root, images=images, _new_operation_dir=lambda out=None, prefix="x": Path(
            tempfile.mkdtemp(prefix=prefix + "-", dir=root)))


@unittest.skipUnless(TOOLS, "e2fsprogs")
class HalfModTests(Case):
    fixture = toolkit_tests.SkillsEditTests

    def setUp(self):
        super().setUp()
        self.disk = self.fixture("check_robot")
        self.disk.setUp()
        self.addCleanup(self.disk.doCleanups)
        self.clean = self.disk.work / "clean.img"
        shutil.copyfile(self.disk.robot, self.clean)
        self.jibo = Jibo(skills=self.disk.robot)

    def mod(self, api, left=None):
        """Mod Jibo's part that edits skills, with everything around it that a stop needs. Returns the error's text."""
        self.jibo.left = left
        directory = api._new_operation_dir(prefix="mod-jibo")

        def install(api, jibo, wifi, saved, system, services, directory):
            self.shared = beep_dfu.edit_healthy(jibo, "skills", directory, jibo.local_copy("skills", directory), lambda source:
                bench.replace_folders(jibo.device("skills"), jibo.sizes["skills"], self.disk.packages, directory / "skills",
                                      reference=source, log=lambda line: None))
            shutil.rmtree(directory)
        directory.rmdir()
        try:
            with unittest.mock.patch.object(beep_dfu, "_install_5x1", install):
                beep_dfu.undo_stopped(api, self.jibo)
                beep_dfu.install_5x1(api, self.jibo, None, None, None, None)
        except (RuntimeError, OSError) as exc:
            return str(exc)
        finally:
            self.jibo.left = None

    def writes(self):
        """How many writes a whole Mod makes."""
        directory = Path(tempfile.mkdtemp(dir=self.disk.work))
        device = self.jibo.device("skills")
        bench.replace_folders(device, self.disk.size, self.disk.packages, directory, log=lambda line: None)
        shutil.copyfile(self.clean, self.disk.robot)
        return len(device.writes)

    def state(self):
        return bench.Ext4(bench.FileSource(self.disk.robot).read, self.disk.size).state

    def test_a_mod_that_stopped_at_any_write_is_finished_by_the_next_one(self):
        total = self.writes()
        self.assertGreater(total, 20)
        clean = self.clean.read_bytes()
        for same in (True, False):
            for cut in range(0, total, 4 if same else 1):  # the toolkit's own tests undo a stop at every write
                with self.subTest(cut=cut, same_computer=same):
                    shutil.copyfile(self.clean, self.disk.robot)
                    api = self.api(self.disk.work)
                    error = self.mod(api, cut)
                    self.assertIn("USB error", error)
                    kept = [p.name for p in api.BACKUP_ROOT.rglob("*") if p.is_file()]
                    if kept:  # it had started changing blocks the filesystem uses
                        self.assertEqual(sorted(kept), ["rollback-blocks.bin", "rollback-blocks.json"])
                        self.assertTrue(error.startswith(beep_dfu.PARTWAY), error)
                        now = self.disk.robot.read_bytes()
                        known = json.loads(next(api.BACKUP_ROOT.rglob("*.json")).read_text())["blocks"]
                        if any(now[u * 4096:(u + 1) * 4096] != clean[u * 4096:(u + 1) * 4096] for u in known):
                            self.assertEqual(self.state(), 2)  # any computer can see it: not clean, with errors
                    else:
                        self.assertEqual(toolkit_tests.fsck(self.disk.robot).returncode, 0)
                    self.assertIsNone(self.mod(api if same else self.api(self.disk.work)))
                    self.disk.check_robot()
                    self.assertEqual(self.shared, [])
                    if same:
                        self.assertEqual(list(api.BACKUP_ROOT.iterdir()), [])

    def test_undoing_gives_back_exactly_the_used_blocks_from_before_and_survives_a_stop_itself(self):
        api = self.api(self.disk.work)
        self.mod(api, self.writes() - 3)
        self.jibo.left = 4
        with self.assertRaisesRegex(RuntimeError, "didn't finish.*Don't start him"):
            beep_dfu.undo_stopped(api, self.jibo)
        self.assertEqual(self.state(), 2)
        self.jibo.left = None
        beep_dfu.undo_stopped(api, self.jibo)
        before, after = self.clean.read_bytes(), self.disk.robot.read_bytes()
        used = bench.Ext4(bench.FileSource(self.clean).read, self.disk.size).allocated()
        self.assertEqual([u for u in used if before[u * 4096:(u + 1) * 4096] != after[u * 4096:(u + 1) * 4096]], [])
        self.assertEqual(list(api.BACKUP_ROOT.iterdir()), [])

    def test_two_stops_then_a_third_try(self):
        total = self.writes()
        for first in range(1, total, 12):
            for second in (3, total - 2):
                for same in (True, False):
                    with self.subTest(first=first, second=second, same_computer=same):
                        shutil.copyfile(self.clean, self.disk.robot)
                        api = self.api(self.disk.work)
                        self.mod(api, first)
                        self.mod(api if same else self.api(self.disk.work), second)
                        self.assertIsNone(self.mod(api if same else self.api(self.disk.work)))
                        self.disk.check_robot()

    def test_originals_dont_go_on_a_jibo_that_started_since(self):
        api = self.api(self.disk.work)
        self.mod(api, self.writes() - 5)
        with self.disk.robot.open("r+b") as stream:  # his kernel mounted it: mount count and time
            stream.seek(1024 + 0x2C)
            stream.write(b"\x01\x02\x03\x04")
        damaged = self.disk.robot.read_bytes()
        beep_dfu.undo_stopped(api, self.jibo)
        self.assertEqual(self.disk.robot.read_bytes(), damaged)
        self.assertIsNone(self.mod(api))
        self.disk.check_robot()

    def old_mod(self, work, left=None):
        """What BEep up to 2.3.3 did: no check, the changed blocks in order with the superblock last, no mark on Jibo."""
        def replace_blocks(device, units, old, new, directory, log=None, partition=None):
            with (Path(directory) / "rollback-blocks.bin").open("wb") as out:
                out.write(b"".join(old(u) for u in sorted(units)))
            (Path(directory) / "rollback-blocks.json").write_text(json.dumps(
                {"block_size": 4096, "blocks": sorted(units), "image": "rollback-blocks.bin"}))
            for first, count in jibo_blocks.ranges(u for u in units if u):
                device.write(first * 4096, b"".join(new(u) for u in range(first, first + count)))
            device.write(0, new(0))
        self.jibo.left = left
        try:
            with unittest.mock.patch.object(bench, "replace_blocks", replace_blocks), \
                    unittest.mock.patch.object(images, "_check_ext4", lambda image: None), \
                    unittest.mock.patch.object(bench.Ext4, "metadata", lambda fs: fs.allocated()):
                bench.replace_folders(self.jibo.device("skills"), self.disk.size, self.disk.packages, work, log=lambda line: None)
        except Exception as exc:  # whatever 2.3.3 stopped on
            return str(exc)
        finally:
            self.jibo.left = None

    def test_robots_left_damaged_by_older_versions_are_repaired(self):
        total, damaged = self.writes(), 0
        for cut in (*range(8), *range(8, total - 1, 9)):
            for second in (False, True):
                with self.subTest(cut=cut, second_mod=second):
                    shutil.copyfile(self.clean, self.disk.robot)
                    api = self.api(self.disk.work)
                    folder = api.BACKUP_ROOT / "mod-jibo-old" / "skills"
                    self.old_mod(folder, cut)
                    if second:
                        self.old_mod(self.disk.work / "second")
                        self.jibo.left = None
                    damaged += toolkit_tests.fsck(self.disk.robot).returncode != 0
                    self.assertTrue(self.state() & 1)  # nothing in the superblock says so
                    self.assertIsNone(self.mod(api))  # with the first computer's folder, whether it still fits or not
                    self.disk.check_robot()
        self.assertGreater(damaged, 15)

    def test_his_files_that_shared_space_are_named(self):
        """Jibo ran between a stopped Mod and the next: a file he saved then can sit on blocks a skill also has."""
        with self.disk.robot.open("r+b") as stream:
            fs = bench.Ext4(bench.FileSource(self.disk.robot).read, self.disk.size)
            photo, skill = fs.lookup("/jibo/Photos/p1.jpg"), fs.lookup("/jibo/Jibo/Skills/@be/be/big.bin")
            table = lambda n: fs.group((n - 1) // fs.inodes_per_group)[2] * fs.bs + (n - 1) % fs.inodes_per_group * fs.inode_size  # noqa: E731
            photo_at = fs.blocks(fs.inode(photo))[0]
            extent = bytearray(fs.inode(skill))
            extent[0x28 + 12 + 8:0x28 + 12 + 12] = photo_at.to_bytes(4, "little")  # the skill's first extent: his photo
            stream.seek(table(skill))
            stream.write(extent)
        self.assertIsNone(self.mod(self.api(self.disk.work)))
        self.assertEqual(self.shared, ["/jibo/Photos/p1.jpg", "/mfg", "/mfg/calibration.json"])  # the 2 MB file covers all three
        self.disk.check_robot()

    def test_a_repair_that_would_change_his_files_is_not_written(self):
        fs = bench.Ext4(bench.FileSource(self.disk.robot).read, self.disk.size)
        number = fs.lookup("/mfg/calibration.json")
        at = fs.group((number - 1) // fs.inodes_per_group)[2] * fs.bs + (number - 1) % fs.inodes_per_group * fs.inode_size
        with self.disk.robot.open("r+b") as stream:
            stream.seek(at + 0x28)  # his calibration's extent tree
            stream.write(b"\xff" * 12)
        snapshot = self.disk.robot.read_bytes()
        self.assertIn("without risking his memories", self.mod(self.api(self.disk.work)))
        self.assertEqual(self.disk.robot.read_bytes(), snapshot)


class MetaBgHalfModTests(HalfModTests):
    fixture = toolkit_tests.MetaBgSkillsEditTests


@unittest.skipUnless(TOOLS, "e2fsprogs")
class HalfSettingsTests(Case):
    """int-developer and Wi-Fi: var stopped at every write, then the step again on the same computer."""

    def test_the_next_try_puts_var_right(self):
        with tempfile.TemporaryDirectory() as work:
            var = toolkit_tests.VarEditTests("make_var")
            var.work = Path(work)
            clean = var.make_var("normal", b'{"accessKeyId":"AK","secretAccessKey":"SK"}')
            shutil.copyfile(clean, clean.with_suffix(".clean"))
            jibo, wifi = Jibo(var=clean), {"ssid": "Home", "password": "password1", "open": False}
            files = ("/jibo/identity.json", bench.CREDENTIALS)
            for change in (beep_dfu._int_developer_change, lambda api: beep_dfu._wifi_change(api, wifi)):
                cut, stopped = 0, True
                while stopped:
                    shutil.copyfile(clean.with_suffix(".clean"), clean)
                    api, before = self.api(work), {f: var.get(clean, f) for f in files}
                    jibo.left = cut
                    try:
                        beep_dfu.var_edit(api, jibo, change(api))
                        stopped = False
                    except RuntimeError as exc:
                        self.assertIn("Don't start him", str(exc))
                    jibo.left = None
                    if stopped:
                        result = beep_dfu.var_edit(api, jibo, change(api))
                        self.assertEqual(result["status"], "verified")
                    self.assertEqual(toolkit_tests.fsck(clean).returncode, 0)
                    self.assertEqual({f: var.get(clean, f) for f in files}, before)
                    self.assertEqual(list(api.BACKUP_ROOT.iterdir()), [])
                    cut += 1
                self.assertGreater(cut, 4)


if __name__ == "__main__":
    unittest.main()
