"""The USB helper's steps against a fake toolkit (no robot needed): python3 -m unittest discover -s tests -p "test_*.py"."""
import hashlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dfu"))
sys.path.insert(1, str(Path(__file__).resolve().parents[1] / "dfu" / "toolkit"))  # jibo_j5b (build/dfu.py toolkit)
import beep_dfu  # noqa: E402
import jibo_j5b  # noqa: E402


SYSTEM = ("rootfsA", "rootfsB", "services", "var")


class FakeToolkit:
    class FileRpcStatusError(Exception):
        def __init__(self, status):
            super().__init__(status)
            self.status = status

    def __init__(self, state, root=None, journal=False):
        self.state, self.calls, self.journal = state, [], journal
        self.BACKUP_ROOT = Path(root or tempfile.mkdtemp())

    def devices(self):
        return [{"port": "1-2", "state": self.state}] if self.state else []

    def enter_shofel_dfu(self, port, confirm_meerkat_rev02=False):
        self.calls.append(("enter", port, confirm_meerkat_rev02))
        self.state = "dfu"
        return {"port": "1-2"}

    def _operation(self, prefix):
        folder = self.BACKUP_ROOT / (prefix + "-x")
        folder.mkdir(parents=True)
        return str(folder)

    class DfuError(Exception):
        pass

    class images:
        class ImageError(Exception):
            pass

        @staticmethod
        def edit_mode(source, destination, mode):
            Path(destination).write_text(Path(source).read_text() + "|mode=" + mode)
            return {"previous_mode": "normal"}

        @staticmethod
        def edit_boot_network_status(source, destination, action):
            Path(destination).write_text(Path(source).read_text() + "|status=" + action)

        @staticmethod
        def edit_mode_wifi(source, destination, mode, ssid, password, open_network, network_status=None):
            Path(destination).write_text(Path(source).read_text() + "|mode=" + mode + "|wifi=" + ssid +
                                         "|status=" + network_status)
            return {"previous_mode": "normal"}

        @staticmethod
        def edit_wifi(source, destination, ssid, password, open_network, compact=False):
            Path(destination).write_text(Path(source).read_text() + "|wifi=" + ssid)
            return {"rtm2_wifi_startup_adjusted": False, "wifi_server_check_hook_added": True}

        @staticmethod
        def sha256_file(path):
            return hashlib.sha256(Path(path).read_bytes()).hexdigest()

    def tool(self, name):
        return name

    tag = "serial-sha256:me"

    listing = "alt=0, name=\"var\""

    def _dfu_context(self, port, dfu_util, include_output=False):
        return (port, None, self.tag) + ((self.listing,) if include_output else ())

    def _new_operation_dir(self, out=None, prefix="x"):
        return Path(self._operation(prefix))

    def _prepare_current_and_baseline(self, dfu_util, port, device_tag, directory):
        self.calls.append(("read-var", port))
        baseline = self.BACKUP_ROOT / "var-backup-auto"
        baseline.mkdir()
        (baseline / "var.img").write_text("var")
        return {"before": baseline / "var.img", "before_sha256": "h", "baseline": baseline / "var.img", "baseline_sha256": "h"}

    def _write_candidate(self, candidate, before, directory, port, dfu_util, confirmation, operation, *hashes):
        self.calls.append(("write-var", Path(candidate).read_text(), confirmation({})))
        return {"status": self.write_status}

    def _raise_live_operation_error(self, directory, operation, state, exc):
        raise self.DfuError(operation + ": " + str(exc))

    write_status = "verified"

    def set_mode_file_live(self, mode, **kwargs):
        if self.journal:
            raise self.FileRpcStatusError(4)
        self.calls.append(("mode", mode, kwargs["backup"], kwargs["confirmation"]({})))
        return {"status": "verified", "previous_mode": "normal", "operation_directory": self._operation("file-transaction")}

    def set_mode_live(self, mode, port, confirmation):
        self.calls.append(("mode-full", mode))
        (self.BACKUP_ROOT / "var-backup-mode").mkdir(parents=True)  # the toolkit's automatic copy
        return {"status": "verified", "current_mode": "normal", "operation_directory": self._operation("set-mode")}

    backups = []

    def saved_backups(self):
        return self.backups

    @staticmethod
    def _has_unique_device_tag(tag):
        return tag.startswith("serial-sha256:")

    def configure_wifi_file_live(self, ssid, password, open_network, port, confirmation, guided, backup=True):
        if self.journal:
            raise self.FileRpcStatusError(4)
        self.calls.append(("wifi-file", ssid, password, open_network, confirmation({})) + (() if backup else ("no-var-copy",)))
        return {"status": "verified", "wifi_server_check_hook_added": True}

    def configure_wifi_live(self, ssid, password, open_network, port, confirmation):
        self.calls.append(("wifi-full", ssid, password, open_network))
        return {"status": "verified"}

    def boot_network_status_live(self, action, port, confirmation):
        self.calls.append(("wifi-screen", action, confirmation({})))
        if not (self.BACKUP_ROOT / "var-backup-mode").exists():
            (self.BACKUP_ROOT / "var-backup-screen").mkdir()
        return {"status": "verified", "operation_directory": self._operation("boot-network-status")}

    def available_backup_partitions(self, port):
        return port, self.tag, {name: {"size_bytes": size, "first_lba": i * 100, "last_lba": i * 100 + 9} for i, (name, size) in
                                enumerate((("rootfsA", 1000), ("rootfsB", 1000), ("services", 2000), ("var", 500), ("skills", 9000)))}

    @staticmethod
    def _utc_now():
        return "2026-12-19T10:00:00Z"

    @staticmethod
    def _backup_folder_stamp(created):
        return created.replace(":", "-")

    def _robot_backup_dir(self, label):
        (self.BACKUP_ROOT / label).mkdir(parents=True, exist_ok=True)
        return self.BACKUP_ROOT / label

    @staticmethod
    def backup_folder_label(name, tag):
        return name or "robot-me"

    @staticmethod
    def saved_robot_name(tag):
        return None

    @staticmethod
    def robot_name_from_var_image(image):
        return "Jibo" if Path(image).read_bytes().startswith(b"backed-up-var") else None

    @staticmethod
    def _chown_to_invoking_user(path):
        pass

    def flash_images(self, images, port, confirmation):
        self.calls.append(("flash", sorted(images), confirmation({})))
        return {"status": "verified"}

    stop_during_skills = False

    def backup_partitions(self, partitions, port, out):
        """The toolkit's backup set, read into the temporary folder BEep names; images hold 'backed-up-<name>'
        then zeros up to the partition size."""
        self.calls.append(("backup", partitions, port))
        Path(out).mkdir(parents=True)
        if self.stop_during_skills and "skills" in partitions:
            beep_dfu.stop()  # the user presses Stop while skills is being read
            raise self.DfuError("Command failed: dfu-util")
        saved = []
        for name in partitions:
            image = Path(out) / (name + ".img")
            image.write_bytes(self.content(name))
            saved.append({"name": name, "image": str(image), "sha256": hashlib.sha256(image.read_bytes()).hexdigest()})
        return {"status": "backup complete", "manifest": str(Path(out) / "backup-set.json"), "partitions": saved}

    def content(self, name):
        size = self.available_backup_partitions(None)[2][name]["size_bytes"]
        return ("backed-up-" + name).encode().ljust(size, b"\0")


class StepsTests(unittest.TestCase):
    def test_int_developer_reads_var_once_then_writes_mode_and_wifi_screen_together(self):
        api = FakeToolkit("rcm")
        (api.BACKUP_ROOT / "var-backup-earlier").mkdir()  # the user's own older copy stays
        result = beep_dfu.int_developer(api)
        # var is the first thing read after entering DFU: no file requests before it
        self.assertEqual(api.calls, [("enter", "1-2", True), ("read-var", "1-2"),
                                     ("write-var", "var|mode=int-developer|status=install", True)])
        self.assertEqual(result, {"status": "verified", "previous_mode": "normal", "mode": "int-developer", "wifi_screen": True})
        self.assertEqual([p.name for p in api.BACKUP_ROOT.iterdir()], ["var-backup-earlier"])

    def test_a_failed_write_keeps_the_var_copy(self):
        api = FakeToolkit("dfu")
        api.write_status = "verification failed"
        with self.assertRaisesRegex(RuntimeError, "Jibo was not changed"):
            beep_dfu.int_developer(api)
        self.assertTrue((api.BACKUP_ROOT / "var-backup-auto" / "var.img").is_file())

    def test_a_failed_edit_reports_the_toolkits_error(self):
        api = FakeToolkit("dfu")
        api.write_status = None
        def broken(*a):
            raise api.images.ImageError("no mode.json")
        with unittest.mock.patch.object(FakeToolkit.images, "edit_mode", broken):
            with self.assertRaisesRegex(api.DfuError, "no mode.json"):
                beep_dfu.int_developer(api)
        self.assertEqual(api.calls, [("read-var", "1-2")])

    def test_wifi_uses_the_toolkits_quick_write_with_its_startup_fixes(self):
        api = FakeToolkit("rcm")
        result = beep_dfu.wifi(api, {"ssid": "Home", "password": "hunter22", "open": False})
        self.assertEqual(api.calls, [("enter", "1-2", True), ("wifi-file", "Home", "hunter22", False, True)])
        self.assertEqual(result, {"status": "verified", "ssid": "Home", "startup_fixed": True})

    def test_wifi_skips_the_var_copy_only_when_this_robot_has_a_complete_backup_with_var(self):
        api = FakeToolkit("dfu")
        api._dfu_context = lambda port, dfu_util: (port, None, "serial-sha256:me")
        system = {"device_tag": "serial-sha256:me", "state": "complete", "partitions": [{"name": "rootfsA"}, {"name": "var"}]}
        for backups, skipped in (([], False), ([dict(system, device_tag="serial-sha256:other")], False),
                                 ([dict(system, partitions=[{"name": "skills"}])], False),
                                 ([dict(system, state="incomplete")], False), ([system], True),
                                 ([dict(system, layout="j5b", manifest="/b/Jibo/x.j5b")], True)):  # a .j5b, as the toolkit lists it
            api.backups, api.calls = backups, []
            beep_dfu.wifi(api, {"ssid": "Home", "password": "pw", "open": False})
            self.assertEqual(api.calls[-1][-1] == "no-var-copy", skipped, backups)

    def test_wifi_falls_back_to_the_whole_var_write_and_open_networks_send_no_password(self):
        api = FakeToolkit("dfu", journal=True)
        beep_dfu.wifi(api, {"ssid": "Cafe", "password": "ignored", "open": True})
        self.assertEqual(api.calls, [("wifi-full", "Cafe", None, True)])

    def assert_backup(self, api, result, names):
        """One .j5b in Jibo-Backups/<his name>/, holding exactly what was read, and no temporary copies left."""
        path = api.BACKUP_ROOT / "Jibo" / "2026-12-19T10-00-00Z.j5b"
        self.assertEqual((Path(result["file"]), Path(result["folder"])), (path, path.parent))
        self.assertEqual(sorted(p.name for p in api.BACKUP_ROOT.rglob("*") if p.is_file()), [path.name])
        reader = jibo_j5b.Reader(path)
        self.assertEqual(list(reader.partitions), list(names))
        for name in names:
            out = io.BytesIO()
            reader.expand(name, out)
            self.assertEqual(out.getvalue(), api.content(name))
        self.assertEqual((reader.metadata["device_tag"], reader.metadata["beep_version"]), (api.tag, "9.9.9"))
        self.assertEqual([item["name"] for item in reader.metadata["layout"]], list(SYSTEM[:3]) + ["var", "skills"])
        self.assertEqual((result["bytes"], result["full_bytes"]),
                         (path.stat().st_size, sum(len(api.content(name)) for name in names)))
        return reader

    def test_backup_saves_one_j5b_with_the_system_first_then_skills(self):
        api = FakeToolkit("dfu")
        result = beep_dfu.backup(api, {"version": "9.9.9"})
        self.assertEqual(api.calls, [("backup", SYSTEM, "1-2"), ("backup", ("skills",), "1-2")])
        self.assertEqual(result["skills"], "saved")
        reader = self.assert_backup(api, result, SYSTEM + ("skills",))
        self.assertEqual((reader.metadata["planned"], reader.index["status"], reader.index["robot_name"]),
                         (list(SYSTEM) + ["skills"], "complete", "Jibo"))
        self.assertEqual(result["images"]["skills"], {"j5b": result["file"], "device_tag": api.tag,
                                                      "sha256": hashlib.sha256(api.content("skills")).hexdigest()})

    def test_backup_can_leave_skills_out(self):
        api = FakeToolkit("dfu")
        result = beep_dfu.backup(api, {"skills": False, "version": "9.9.9"})
        self.assertEqual(api.calls, [("backup", SYSTEM, "1-2")])
        self.assertEqual(result["skills"], "not chosen")
        self.assertEqual(self.assert_backup(api, result, SYSTEM).metadata["planned"], list(SYSTEM))

    def test_stop_during_skills_keeps_the_system_in_the_j5b(self):
        api = FakeToolkit("dfu")
        api.stop_during_skills = True
        self.addCleanup(beep_dfu.STOP.clear)
        result = beep_dfu.backup(api, {"version": "9.9.9"})
        self.assertEqual(result["skills"], "stopped")
        self.assertEqual(self.assert_backup(api, result, SYSTEM).index["status"], "stopped")

    def test_a_failed_skills_read_keeps_the_system_and_says_where(self):
        api = FakeToolkit("dfu")
        original = api.backup_partitions
        def fail_skills(partitions, port, out):
            if "skills" in partitions:
                raise api.DfuError("Command failed: dfu-util")
            return original(partitions, port, out)
        api.backup_partitions = fail_skills
        with self.assertRaisesRegex(RuntimeError, "memories, photos and skills didn't finish. His system is saved in .*j5b"):
            beep_dfu.backup(api, {"version": "9.9.9"})
        self.assertEqual(list(jibo_j5b.Reader(api.BACKUP_ROOT / "Jibo" / "2026-12-19T10-00-00Z.j5b").partitions), list(SYSTEM))

    def test_a_failed_system_read_leaves_no_backup_file(self):
        api = FakeToolkit("dfu")
        api.backup_partitions = lambda *a, **k: {"status": "failed", "message": "USB went away"}
        with self.assertRaisesRegex(RuntimeError, "USB went away"):
            beep_dfu.backup(api)
        self.assertFalse([p for p in api.BACKUP_ROOT.rglob("*") if p.is_file()])

    def fast_reader(self, api, unavailable=()):
        """A stand-in for the toolkit's jibo_fast_read: 512-byte blocks, empty runs sent as 'zero'."""
        fast, reads = types.ModuleType("jibo_fast_read"), []
        fast.BLOCK, fast.FastReadUnavailable = 512, type("FastReadUnavailable", (Exception,), {})
        fast.available = lambda listing: listing == api.listing
        def read_partition(port, name, start_block, count, sink, progress=None):
            reads.append((port, name, start_block, count))
            if name in unavailable:
                raise fast.FastReadUnavailable("Fast read only serves: var")
            data = api.content(name)
            for offset in range(0, len(data), 1536):  # chunks that don't line up with 4 KiB blocks
                chunk = data[offset:offset + 1536]
                sink("zero", offset, len(chunk)) if not any(chunk) else sink("data", offset, chunk)
                progress(offset)
            return hashlib.sha256(data).hexdigest()
        fast.read_partition = read_partition
        return fast, reads

    class Fast(FakeToolkit):
        def available_backup_partitions(self, port):
            return port, self.tag, {name: {"size_bytes": size, "first_lba": i, "last_lba": i}
                                    for i, (name, size) in enumerate((("rootfsA", 8 * 4096), ("var", 4 * 4096 + 512),
                                                                      ("skills", 16 * 4096)))}

    def test_the_fast_reader_streams_into_the_j5b_without_temporary_copies(self):
        api = self.Fast("dfu")
        fast, reads = self.fast_reader(api)
        with unittest.mock.patch.dict(sys.modules, {"jibo_fast_read": fast}):
            result = beep_dfu.backup(api, {"version": "9.9.9"})
        self.assertEqual(reads, [("1-2", "rootfsA", 0, 64), ("1-2", "var", 0, 33), ("1-2", "skills", 0, 128)])
        self.assertFalse([c for c in api.calls if c[0] == "backup"])
        path = Path(result["file"])
        self.assertEqual(path.parent.name, "Jibo")  # his name, read from var as it streamed past
        self.assertEqual(sorted(p.name for p in api.BACKUP_ROOT.rglob("*") if p.is_file()), [path.name])
        reader = jibo_j5b.Reader(path)
        for name in ("rootfsA", "var", "skills"):
            self.assertEqual(reader.read(name, 0, 1 << 20), api.content(name))
        self.assertLess(result["bytes"], 5 * 4096)  # 4 blocks with data of 29; the empty ones cost a few bytes each

    def test_only_the_partition_the_fast_reader_cant_serve_is_read_over_dfu(self):
        api = self.Fast("dfu")
        fast, reads = self.fast_reader(api, unavailable=("rootfsA",))
        with unittest.mock.patch.dict(sys.modules, {"jibo_fast_read": fast}):
            result = beep_dfu.backup(api, {"version": "9.9.9"})
        self.assertEqual([r[1] for r in reads], ["rootfsA", "var", "skills"])
        self.assertEqual(api.calls, [("backup", ("rootfsA",), "1-2")])  # var and skills stay on the fast read
        reader = jibo_j5b.Reader(result["file"])
        self.assertEqual(list(reader.partitions), ["rootfsA", "var", "skills"])
        self.assertEqual(reader.read("rootfsA", 0, 1 << 20), api.content("rootfsA"))

    def test_stop_ends_the_running_transfer_only_during_the_skills_read(self):
        self.addCleanup(beep_dfu.STOP.clear)
        child = unittest.mock.Mock()
        child.poll.return_value = None
        beep_dfu.RUNNING[0] = child
        beep_dfu.stop()  # during the system partitions: they finish, skills is skipped
        child.terminate.assert_not_called()
        with beep_dfu.stoppable():
            beep_dfu.stop()
        child.terminate.assert_called_once()
        beep_dfu.RUNNING[0] = None

    def test_no_robot_is_a_plain_message(self):
        with self.assertRaisesRegex(RuntimeError, "No Jibo"):
            beep_dfu.int_developer(FakeToolkit(None))

    def test_a_stalled_first_read_tells_the_user_to_restart_jibo_in_rcm(self):
        stall = ("Command failed: jibo_dfu_pipeline.py Pipelined DFU upload of var (524288000 bytes, 16 requests "
                 "queued) Error: DFU_UPLOAD block 0 stalled. An interrupted earlier read of this alternative can "
                 "cause this; re-enter DFU and retry. No partition write was attempted.")
        text = beep_dfu.explain(RuntimeError(stall))
        self.assertIn("RCM mode", text)
        self.assertIn("Nothing on Jibo was changed", text)
        self.assertTrue(text.endswith(stall))
        # a stall after a write (its readback) must not claim nothing changed
        self.assertNotIn("Nothing on Jibo", beep_dfu.explain(RuntimeError("DFU_UPLOAD block 0 stalled.")))
        self.assertEqual(beep_dfu.explain(RuntimeError("No Jibo found")), "No Jibo found")


class PresenceTests(unittest.TestCase):
    def watch(self, *sequence):
        states = iter(sequence)
        presence = beep_dfu.Presence(lambda: next(states))
        for _ in sequence[:-1]:
            presence.poll()
        return presence.intact()

    RCM, DFU, GONE = [{"port": "1-2", "state": "rcm"}], [{"port": "1-2", "state": "dfu"}], []

    def test_the_loader_start_gap_is_fine_but_any_gap_after_dfu_is_not(self):
        self.assertTrue(self.watch(self.RCM, self.GONE, self.RCM, self.DFU, self.DFU, self.DFU))
        self.assertFalse(self.watch(self.RCM, self.DFU))  # seen in DFU only at the very end: not enough
        self.assertFalse(self.watch(self.RCM, self.DFU, self.GONE, self.DFU))  # unplugged and back
        self.assertFalse(self.watch(self.DFU, self.RCM, self.DFU))  # restarted
        self.assertFalse(self.watch(self.DFU, [{"port": "1-3", "state": "dfu"}]))  # another port
        self.assertFalse(self.watch(self.DFU, self.DFU + [{"port": "1-3", "state": "dfu"}]))  # a second robot
        self.assertFalse(self.watch(self.RCM, self.RCM))  # never reached DFU

    def test_a_listing_error_counts_as_gone(self):
        calls = iter([self.DFU, OSError("libusb")])
        def devices():
            item = next(calls)
            if isinstance(item, Exception):
                raise item
            return item
        presence = beep_dfu.Presence(devices)
        presence.poll()
        self.assertFalse(presence.intact())


def describe(source):
    """A read source in events: "file:<image>" for an older backup set's image, "j5b:<partition>" for a .j5b."""
    return "j5b:" + source.partition if isinstance(source, jibo_j5b._Source) else source.name


class FakeBench:
    """jibo_bench (toolkit) and the loader's block mailbox, as BEep's helper sees them."""

    def __init__(self, test, mode="int-developer", order=("rootfsB", "rootfsA"), mailbox=True, fail=None):
        self.events, self.mode, self.order, self.mailbox = [], mode, list(order), mailbox
        bench = types.ModuleType("jibo_bench")
        bench.BEAM, bench.SLOTS = ("@be/be", "jibo-tbd"), ("rootfsA", "rootfsB")
        events = self.events

        class FileSource:
            def __init__(self, path):
                self.name = "file:" + Path(path).name

        class ReadHashes:
            def __init__(self, device):
                self.device, self.name = device, "slow:" + str(device.base_sector)

        def edit_var(source, destination, ssid, password=None, open_network=False):
            text = Path(source).read_text().rstrip("\0")
            events.append(("edit-var", text, ssid, password))
            Path(destination).write_text(text + "|bench")
            mode = "oobe"  # like the toolkit: every robot ends in setup mode
            return {"previous_mode": self.mode, "mode": mode, "oobe": mode == "oobe"}

        def write_order(sources):
            events.append(("order", {slot: source and describe(source) for slot, source in sources.items()}))
            return self.order

        def build_image(package, image, work, size, label="services", inode_ratio=8192):
            events.append(("build", Path(package).name, size, label, inode_ratio))
            Path(image).write_text(label + "-image")
            return Path(image)

        def install_image(device, image, log, label):
            if device.name == fail:
                raise bench.BenchError("Jibo's system didn't read back as written.")
            events.append(("install", device.name, Path(image).read_text()))
            return {"status": "verified"}

        bench.BenchError = type("BenchError", (Exception,), {})
        bench.Damaged = type("Damaged", (bench.BenchError,), {})
        bench.FileSource, bench.ReadHashes, bench.edit_var, bench.write_order, bench.build_image = (
            FileSource, ReadHashes, edit_var, write_order, build_image)
        bench.install_image = install_image
        bench._sparse = lambda stream: None

        def replace_folders(device, size, packages, work, reference, log):
            events.append(("skills", device.name, size, sorted(packages), reference and describe(reference)))
            Path(work).mkdir(exist_ok=True)
            (Path(work) / "rollback-blocks.json").write_text("{}")  # like the toolkit, just before its first write
        bench.replace_folders = replace_folders
        blocks = types.ModuleType("jibo_blocks")
        blocks.write_changed_blocks = lambda device, before, edited, directory, log: events.append(
            ("write-var", getattr(device, "name", None) or device.base_sector, Path(before).name,
             Path(edited).read_text())) or {"status": "verified"}
        rpc = types.ModuleType("jibo_block_rpc")
        rpc.PARTITIONS = ("var", "services", "skills", "rootfsA", "rootfsB")
        rpc.available = lambda listing: self.mailbox and "name=" in listing

        class BlockRpc:
            def __init__(self, transport, name):
                self.name = self.partition = name

            def read(self, offset, length):
                events.append(("read", self.name, offset, length))
                return b"v" * length
        rpc.BlockRpc = BlockRpc
        rpc.DfuUtil = lambda port, dfu_util: (port, dfu_util)
        patchers = [unittest.mock.patch.dict(sys.modules, {"jibo_bench": bench, "jibo_blocks": blocks,
                                                           "jibo_block_rpc": rpc}),
                    unittest.mock.patch.object(beep_dfu, "offer", lambda name: events.append(("offer", name)) or
                                               {"name": name}),
                    unittest.mock.patch.object(beep_dfu, "fetch_package", lambda item, folder, label: Path(
                        folder) / (item["name"].replace("/", "-") + ".tar"))]
        for patcher in patchers:
            patcher.start()
            test.addCleanup(patcher.stop)

    def names(self):
        return [event[0] for event in self.events]


class ModTests(unittest.TestCase):
    """Mod Jibo: the 5x1 install over USB, its order, and when the backup replaces reading Jibo."""
    WIFI = {"ssid": "Home", "password": "hunter22", "open": False}

    def setUp(self):
        # The watcher's thread polls every half second; here it looks once right after DFU starts, like that thread.
        self.watched, watched, robot = [], [], beep_dfu.robot
        self.watched = watched

        class Watched(beep_dfu.Presence):
            def start(self):
                watched.append(self)
                return self

        def robot_then_look(api):
            port = robot(api)
            watched[-1].poll()
            return port
        for name, value in (("Presence", Watched), ("robot", robot_then_look)):
            patcher = unittest.mock.patch.object(beep_dfu, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_mod(self, api, **request):
        return beep_dfu.mod(api, dict(self.WIFI, **request))

    BUILDS = [("build", "os.tar", 1000, "rootfs", 16384), ("build", "services.tar", 2000, "services", 8192)]

    def test_set_up_robot_with_the_mailbox_backup_first_then_system_services_and_var_from_the_backup(self):
        api, bench = FakeToolkit("rcm"), FakeBench(self)
        result = self.run_mod(api, backup=True)
        self.assertEqual([c for c in api.calls if c[0] != "backup"], [("enter", "1-2", True)])
        events = [e for e in bench.events if e[0] != "offer"]
        self.assertEqual(events, [
            ("edit-var", "backed-up-var", "Home", "hunter22"),
            ("order", {"rootfsA": "j5b:rootfsA", "rootfsB": "j5b:rootfsB"})] + self.BUILDS + [
            ("skills", "skills", 9000, ["@be/be", "jibo-tbd"], "j5b:skills"),  # BEam over USB, like BEnch
            ("install", "rootfsB", "rootfs-image"), ("install", "rootfsA", "rootfs-image"),
            ("install", "services", "services-image"), ("write-var", "var", "backup-var.img", "backed-up-var|bench")])
        self.assertEqual((result["mode"], result["oobe"], result["setup_skill"], result["beam"], result["ssid"]),
                         ("oobe", True, True, True, "Home"))
        self.assertNotIn("hunter22", json.dumps(result))
        self.assertTrue(Path(result["backup_file"]).is_file())  # the backup stays
        self.assertEqual(result["backup_bytes"], Path(result["backup_file"]).stat().st_size)
        self.assertFalse(list(api.BACKUP_ROOT.glob("mod-jibo-*")))  # working copies go once it's verified

    def test_the_slot_jibo_boots_is_written_after_the_other_one_and_var_last(self):
        api, bench = FakeToolkit("dfu"), FakeBench(self, order=("rootfsA", "rootfsB"))
        self.run_mod(api)
        self.assertEqual([e[1] for e in bench.events if e[0] in ("install", "write-var")],
                         ["rootfsA", "rootfsB", "services", "var"])

    def test_an_interrupted_system_write_stops_before_services_and_var_and_says_to_run_again(self):
        for failing in ("rootfsB", "rootfsA"):
            with self.subTest(failing=failing):
                api, bench = FakeToolkit("dfu"), FakeBench(self, fail=failing)
                with self.assertRaisesRegex(RuntimeError, "stopped partway.*run Mod Jibo again"):
                    self.run_mod(api)
                written = [e[1] for e in bench.events if e[0] in ("install", "write-var")]
                self.assertEqual(written, [] if failing == "rootfsB" else ["rootfsB"])  # the booting slot was untouched
                self.assertTrue(list(api.BACKUP_ROOT.glob("mod-jibo-*")))  # holds the changed blocks' originals

    def test_a_stop_before_anything_is_written_leaves_no_working_copies(self):
        api, bench = FakeToolkit("dfu"), FakeBench(self)
        with unittest.mock.patch.object(sys.modules["jibo_bench"], "replace_folders", side_effect=OSError(28, "No space")):
            with self.assertRaises(OSError):
                self.run_mod(api)
        self.assertFalse(list(api.BACKUP_ROOT.glob("mod-jibo-*")))

    def test_make_room_clears_old_leftovers_only_and_asks_below_14_gb(self):
        api = FakeToolkit("dfu")
        for name in ("mod-jibo-old", "mod-jibo-written", "mod-jibo-new", "Jibo"):
            (api.BACKUP_ROOT / name / "skills").mkdir(parents=True)
        (api.BACKUP_ROOT / "mod-jibo-written/skills/rollback-blocks.json").write_text("{}")
        for path in api.BACKUP_ROOT.rglob("*"):
            if "mod-jibo-new" not in str(path):
                os.utime(path, (1, 1))
        with unittest.mock.patch.object(beep_dfu.shutil, "disk_usage") as usage:
            usage.return_value.free = 14 * 10 ** 9
            beep_dfu.make_room(api)
            usage.return_value.free -= 1
            beep_dfu.make_room(api, True)
            with self.assertRaises(beep_dfu.LowSpace):
                beep_dfu.make_room(api)
        self.assertEqual({p.name for p in api.BACKUP_ROOT.iterdir()}, {"mod-jibo-written", "mod-jibo-new", "Jibo"})

    def test_never_set_up_robot_stays_in_setup_and_gets_beam_on_the_skills_partition_first(self):
        api, bench = FakeToolkit("dfu"), FakeBench(self, mode="oobe")
        result = self.run_mod(api, backup=True)
        self.assertEqual([e[0] for e in bench.events if e[0] in ("skills", "install", "write-var", "offer", "build")],
                         ["offer"] * 4 + ["build", "build", "skills", "install", "install", "install", "write-var"])
        self.assertIn(("skills", "skills", 9000, ["@be/be", "jibo-tbd"], "j5b:skills"), bench.events)
        self.assertEqual((result["mode"], result["oobe"], result["setup_skill"]), ("oobe", True, True))

    def test_without_a_backup_jibo_is_read_through_the_mailbox(self):
        api, bench = FakeToolkit("dfu"), FakeBench(self)
        self.run_mod(api)
        self.assertIn(("read", "var", 0, 500), bench.events)
        self.assertIn(("order", {"rootfsA": "rootfsA", "rootfsB": "rootfsB"}), bench.events)
        self.assertFalse(api.calls)  # nothing through the old whole-partition path

    def test_on_an_older_loader_every_robot_is_left_unchanged(self):
        # Every robot ends in setup mode, which needs BEam's setup skill, and an older loader can't write it.
        for mode in ("oobe", "int-developer", "normal"):
            with self.subTest(mode=mode):
                api, bench = FakeToolkit("dfu"), FakeBench(self, mode=mode, mailbox=False)
                with self.assertRaisesRegex(RuntimeError, "setup screens.*Nothing on Jibo was changed"):
                    self.run_mod(api)
                self.assertFalse([c for c in api.calls if c[0] in ("flash", "write-var")])
                self.assertNotIn("build", bench.names())

    def test_any_system_version_is_installed_but_an_unknown_layout_is_left_unchanged(self):
        # No version gate any more: the system is replaced too. Unequal root slots (or a missing partition) aren't a Jibo BEep knows.
        for sizes in ({"rootfsB": 999}, {"services": None}):
            with self.subTest(sizes=sizes):
                api, bench = FakeToolkit("dfu"), FakeBench(self)
                original = api.available_backup_partitions
                api.available_backup_partitions = lambda port: original(port)[:2] + (
                    dict(original(port)[2], **{k: {"size_bytes": v} for k, v in sizes.items()}),)
                with self.assertRaisesRegex(RuntimeError, "isn't laid out.*Nothing on Jibo was changed"):
                    self.run_mod(api)
                self.assertFalse([e for e in bench.names() if e in ("install", "write-var", "skills", "build")])

    def test_jibo_is_read_again_when_he_was_unplugged_after_the_backup(self):
        api, bench, original = FakeToolkit("rcm"), FakeBench(self), beep_dfu.backup
        def backup_then_replug(*args, **kwargs):
            saved = original(*args, **kwargs)
            api.state = None
            self.watched[0].poll()  # unplugged...
            api.state = "dfu"  # ...and back in DFU by the time the write starts
            return saved
        with unittest.mock.patch.object(beep_dfu, "backup", backup_then_replug):
            self.run_mod(api, backup=True)
        self.assertIn(("read", "var", 0, 500), bench.events)
        self.assertIn(("order", {"rootfsA": "rootfsA", "rootfsB": "rootfsB"}), bench.events)

    def test_jibo_is_read_again_when_the_emmc_cid_differs_or_a_backup_file_changed(self):
        for change in ("cid", "file"):
            with self.subTest(change=change):
                api, bench, original = FakeToolkit("dfu"), FakeBench(self), beep_dfu.backup
                def backup_then_change(*args, **kwargs):
                    saved = original(*args, **kwargs)
                    if change == "cid":
                        api.tag = "serial-sha256:another-robot"
                    else:  # one byte of var inside the .j5b changes on disk
                        path = Path(saved["file"])
                        raw = bytearray(path.read_bytes())
                        raw[raw.index(b"backed-up-var")] ^= 1
                        path.write_bytes(bytes(raw))
                    return saved
                with unittest.mock.patch.object(beep_dfu, "backup", backup_then_change):
                    self.run_mod(api, backup=True)
                self.assertIn(("read", "var", 0, 500), bench.events)
                order = [e[1] for e in bench.events if e[0] == "order"][0]
                self.assertEqual(order["rootfsA"], "rootfsA" if change == "cid" else "j5b:rootfsA")

    def test_an_older_backup_set_still_stands_in_for_reading_jibo(self):
        api, bench = FakeToolkit("dfu"), FakeBench(self, mode="oobe")
        folder = api.BACKUP_ROOT / "Jibo" / "2025"
        folder.mkdir(parents=True)
        images = {}
        for name in SYSTEM + ("skills",):
            (folder / (name + ".img")).write_bytes(api.content(name))
            images[name] = {"image": str(folder / (name + ".img")), "device_tag": api.tag,
                            "sha256": hashlib.sha256(api.content(name)).hexdigest()}
        with unittest.mock.patch.object(beep_dfu, "backup", lambda *a, **k: {
                "folder": str(folder), "skills": "saved", "images": images}):
            result = self.run_mod(api, backup=True)
        self.assertIn(("edit-var", "backed-up-var", "Home", "hunter22"), bench.events)
        self.assertIn(("order", {"rootfsA": "file:rootfsA.img", "rootfsB": "file:rootfsB.img"}), bench.events)
        self.assertIn(("skills", "skills", 9000, ["@be/be", "jibo-tbd"], "file:skills.img"), bench.events)
        self.assertIn(("write-var", "var", "var.img", "backed-up-var|bench"), bench.events)
        self.assertEqual((result["backup_folder"], result["backup_file"]), (str(folder), None))
        self.assertTrue((folder / "var.img").is_file())  # never converted or removed

    def test_a_personal_backup_stands_in_for_var_and_the_rest_of_jibo_is_read_live(self):
        api, bench = FakeToolkit("rcm"), FakeBench(self)
        with unittest.mock.patch.object(beep_dfu, "copy_files", lambda *a: bench.events.append(("copy-files",))):
            result = self.run_mod(api, backup="personal")
        self.assertEqual(api.calls, [("enter", "1-2", True), ("backup", ("var",), "1-2")])  # only var read whole
        events = [e for e in bench.events if e[0] != "offer"]
        self.assertEqual(events[:3], [("copy-files",), ("edit-var", "backed-up-var", "Home", "hunter22"),
                                      ("order", {"rootfsA": "rootfsA", "rootfsB": "rootfsB"})])
        self.assertIn(("skills", "skills", 9000, ["@be/be", "jibo-tbd"], None), events)  # metadata read live
        self.assertEqual(events[-1], ("write-var", "var", "backup-var.img", "backed-up-var|bench"))
        self.assertEqual(jibo_j5b.Reader(result["backup_file"]).metadata["scope"], "personal")

    def test_with_no_copy_of_skills_the_fast_read_reads_all_of_it_first(self):
        # ~3.4k small fast reads (~0.2 s each in the loader) for the metadata walk vs one ~6 min whole read
        api, bench, reads, copies = FakeToolkit("rcm"), FakeBench(self), [], []
        fast = types.ModuleType("jibo_fast_read")
        fast.BLOCK, fast.PARTITIONS = 512, ("skills",)
        fast.FastReadUnavailable = type("FastReadUnavailable", (Exception,), {})
        fast.available = lambda listing: True

        def read_partition(port, name, start, count, sink, progress=None):
            reads.append((name, start, count))
            if name != "skills":  # var's backup goes the regular way
                raise fast.FastReadUnavailable("Fast read only serves: skills")
            sink("data", 4096, b"s" * 512)
            sink("zero", 4608, 512)
            progress(count * 512)
            return "sha"
        fast.read_partition = read_partition
        replace = sys.modules["jibo_bench"].replace_folders

        def replace_folders(device, size, packages, work, reference, log):
            copies.append((Path(work).parent / "skills-copy.img").read_bytes())
            return replace(device, size, packages, work, reference, log)
        with unittest.mock.patch.dict(sys.modules, {"jibo_fast_read": fast}), \
                unittest.mock.patch.object(sys.modules["jibo_bench"], "replace_folders", replace_folders), \
                unittest.mock.patch.object(beep_dfu, "copy_files", lambda *a: None):
            self.run_mod(api, backup="personal")
        self.assertEqual([r for r in reads if r[0] == "skills"], [("skills", 0, 9000 // 512)])
        self.assertIn(("skills", "skills", 9000, ["@be/be", "jibo-tbd"], "file:skills-copy.img"), bench.events)
        self.assertEqual(copies, [bytes(4096) + b"s" * 512 + bytes(9000 // 512 * 512 - 4608)])

    def test_stopping_during_the_skills_backup_changes_nothing_on_jibo(self):
        api, bench = FakeToolkit("dfu"), FakeBench(self)
        api.stop_during_skills = True
        self.addCleanup(beep_dfu.STOP.clear)
        with self.assertRaisesRegex(RuntimeError, "Nothing on Jibo was changed"):
            self.run_mod(api, backup=True)
        self.assertEqual(bench.names(), ["offer", "offer"])


    def fast_writer(self, refuse=(), corrupt=()):
        """A stand-in for the toolkit's fast write: it keeps what was written per partition."""
        fast, disk = types.ModuleType("jibo_fast_read"), {}
        fast.BLOCK, fast.WRITE_PARTITIONS = 512, ("var", "services", "skills", "rootfsA", "rootfsB")
        fast.FastReadUnavailable = type("FastReadUnavailable", (Exception,), {})
        fast.available = lambda listing: True

        def write_partition(port, name, start, count, source, progress=None):
            if name in refuse:
                raise fast.FastReadUnavailable("refused")
            disk[name] = source.read()
            return hashlib.sha256(disk[name]).hexdigest()

        def read_partition(port, name, start, count, sink, progress=None):
            return hashlib.sha256(disk[name] + (b"x" if name in corrupt else b"")).hexdigest()
        fast.write_partition, fast.read_partition = write_partition, read_partition
        return fast, disk

    def test_the_fast_write_installs_system_and_services_whole_and_reads_them_back(self):
        api, bench = FakeToolkit("dfu"), FakeBench(self)
        fast, disk = self.fast_writer(refuse=("rootfsA",))
        with unittest.mock.patch.dict(sys.modules, {"jibo_fast_read": fast}):
            self.run_mod(api)
        self.assertEqual(sorted(disk), ["rootfsB", "services"])
        self.assertEqual(disk["services"], b"services-image")
        # the refused slot goes the regular way; var stays a changed-blocks write
        self.assertEqual([e[:2] for e in bench.events if e[0] in ("install", "write-var")],
                         [("install", "rootfsA"), ("write-var", "var")])

    def test_a_fast_write_that_doesnt_read_back_stops_partway(self):
        api, bench = FakeToolkit("dfu"), FakeBench(self)
        fast, _ = self.fast_writer(corrupt=("rootfsA",))
        with unittest.mock.patch.dict(sys.modules, {"jibo_fast_read": fast}), \
                self.assertRaisesRegex(RuntimeError, "(?s)stopped partway.*rootfsA didn't read back"):
            self.run_mod(api)
        self.assertNotIn("write-var", bench.names())

    def test_mailbox_writes_go_over_the_fast_write_without_hash_round_trips(self):
        fast, disk = self.fast_writer()
        sha = lambda data: hashlib.sha256(data).digest()  # noqa: E731

        class Mailbox:
            partition, seen, calls = "skills", {}, []

            def hashes(self, offset, count):
                self.calls.append(("hashes", offset, count))

            def write(self, offset, data):
                self.calls.append(("mailbox", offset, len(data)))

        mailbox = Mailbox()
        mailbox.seen.update({b: sha(bytes(4096)) for b in range(512)})
        device = beep_dfu.FastWrites(mailbox, fast, "1-2")
        self.assertEqual(device.write_units, 16384)
        big = b"\1" * (1 << 20)
        device.write(4096, big)
        self.assertEqual(disk["skills"], big)
        self.assertEqual(mailbox.calls, [])  # callers check every written block afterwards
        self.assertEqual(mailbox.seen[1], sha(b"\1" * 4096))
        device.write(0, bytes(4096))  # small ones too
        self.assertEqual((mailbox.calls, disk["skills"]), ([], bytes(4096)))
        del mailbox.seen[300]  # never read or hashed: the mailbox refuses it with its own reason
        device.write(1 << 20, big)
        self.assertEqual([c[0] for c in mailbox.calls], ["mailbox"])

    def test_mailbox_reads_and_hashes_go_over_the_fast_read_and_keep_block_hashes(self):
        disk = bytes(range(256)) * (5 << 12)  # 5 MiB of var

        class Fast:
            PARTITIONS, BLOCK, FastReadUnavailable = ("var",), 512, LookupError

            @staticmethod
            def read_partition(port, name, start, count, sink, progress=None):
                sink("data", start * 512, disk[start * 512:(start + count) * 512])

        class Mailbox:
            partition, seen, reads = "var", {}, []

            def read(self, offset, length):
                self.reads.append(length)
                return disk[offset:offset + length]

            def hashes(self, offset, count):
                self.reads.append("hashes")

        mailbox = Mailbox()
        device = beep_dfu.FastWrites(mailbox, Fast, "1-2")
        self.assertEqual(device.read(4100, 3 << 20), disk[4100:4100 + (3 << 20)])
        self.assertEqual(mailbox.seen[1], hashlib.sha256(disk[4096:8192]).digest())
        self.assertEqual(device.read(0, 100), disk[:100])  # small ones too
        self.assertEqual(device.hashes(8192, 3), [hashlib.sha256(disk[b * 4096:(b + 1) * 4096]).digest() for b in (2, 3, 4)])
        self.assertEqual(mailbox.reads, [])  # no ~1 s mailbox round trips
        Fast.PARTITIONS = ()  # a loader without the fast read: the mailbox
        device.read(0, 100), device.hashes(0, 1)
        self.assertEqual(mailbox.reads, [100, "hashes"])

    def test_a_slow_usb_port_is_named_once_and_progress_is_said_about_once_a_second(self):
        said = []
        self.addCleanup(beep_dfu._slow_port_said.clear)
        with unittest.mock.patch.object(beep_dfu, "say", said.append), \
                unittest.mock.patch.object(beep_dfu.time, "monotonic", side_effect=[0, 1, 30, 31, 31.5, 31.6]):
            progress = beep_dfu._progress(10 << 20, "Wrote")
            progress(4 << 20)  # 4 MiB in 1 s: fine
            progress(2 << 20)  # a new read, 2 MiB in 30 s: slow
            progress(3 << 20)
            progress(7 << 20)  # half a second later: no line
            progress(10 << 20)  # the end always gets one
        self.assertEqual(said, ["Wrote 4.0/10.0 MiB", beep_dfu.SLOW_PORT, "Wrote 2.0/10.0 MiB", "Wrote 3.0/10.0 MiB",
                                "Wrote 10.0/10.0 MiB"])


class PackageTests(unittest.TestCase):
    """BEaker's offer and the package download, against a fake BEaker on this computer."""

    def setUp(self):
        import http.server
        import threading
        self.body = b"outer tar " * 5000
        test, self.requests = self, []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                test.requests.append(("offer", self.headers["X-Amz-Target"], self.headers["User-Agent"], payload))
                sha1 = hashlib.sha1(test.body).hexdigest()
                answer = json.dumps(dict({"toVersion": "13.1.0", "shaHash": sha1, "length": len(test.body),
                                          "sha256": hashlib.sha256(test.body).hexdigest(),
                                          "url": "http://joap.5x1.com:80/packages/" + sha1 + "/bench-services.tar"},
                                         **test.offer_changes)).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(answer)

            def do_GET(self):
                test.requests.append(("get", self.path))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(test.served)

        self.offer_changes, self.served = {}, self.body
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.base = "http://127.0.0.1:{}".format(server.server_address[1])
        self.folder = Path(tempfile.mkdtemp())

    def test_offer_asks_like_jibo_and_the_download_is_checked_then_reused(self):
        item = beep_dfu.offer("services", self.base)
        self.assertEqual(self.requests, [("offer", "Update_20160301.GetUpdateFrom", "BEep",
                                          {"subsystem": "services", "fromVersion": "0.0.0", "filter": "fcs"})])
        with unittest.mock.patch("sys.stdout", io.StringIO()):
            path = beep_dfu.fetch_package(item, self.folder, "5x1's services")
            self.assertEqual(path.read_bytes(), self.body)
            self.assertEqual(self.requests[-1], ("get", item["path"]))  # from the https base, not the robot's http URL
            self.assertEqual(beep_dfu.fetch_package(item, self.folder, "5x1's services"), path)
        self.assertEqual(len(self.requests), 2)  # the good file was reused

    def test_a_download_that_doesnt_match_the_offer_is_thrown_away(self):
        item = beep_dfu.offer("services", self.base)
        self.served = self.body[:-1] + b"X"
        with unittest.mock.patch("sys.stdout", io.StringIO()), \
                self.assertRaisesRegex(RuntimeError, "didn't download correctly. Try again. Nothing on Jibo was changed"):
            beep_dfu.fetch_package(item, self.folder, "5x1's services")
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_odd_offers_and_no_server_change_nothing(self):
        for change in ({"sha256": "abc"}, {"shaHash": None}, {"url": "http://joap.5x1.com/packages/../../etc/passwd"}, {"length": "big"}):
            with self.subTest(change=change):
                self.offer_changes = change
                with self.assertRaisesRegex(RuntimeError, "doesn't understand"):
                    beep_dfu.offer("services", self.base)
        with self.assertRaisesRegex(RuntimeError, "couldn't reach 5x1's update server.*Nothing on Jibo was changed"):
            beep_dfu.offer("services", "http://127.0.0.1:9")


class SlowModeTests(unittest.TestCase):
    def setUp(self):
        self.api = FakeToolkit("rcm")
        self.written = []
        test = self

        class Emmc:
            device_tag, base_sector, reads = "tegra-chip-id-sha256:me", 0, []

            def read_to_file(self, sector, count, path, label):
                self.reads.append(label)
                Path(path).write_text("live-var")
                return Path(path)

        self.emmc = Emmc()
        layout = {name: {"first_lba": 100 * i, "size_bytes": 512 * max(i, 2), "last_lba": 0}  # equal root slots
                  for i, name in enumerate(("rootfsA", "rootfsB", "services", "var", "skills"), 1)}
        blocks = types.ModuleType("jibo_blocks")
        blocks.write_changed_blocks = lambda device, reference, edited, directory, log: (
            test.written.append((device.base_sector, Path(reference).read_text(), Path(edited).read_text())) or
            {"status": "verified", "blocks": 22})
        patcher = unittest.mock.patch.dict(sys.modules, {"jibo_blocks": blocks})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.slow_emmc = unittest.mock.patch.object(beep_dfu, "slow_emmc", lambda api: (self.emmc, layout))
        self.slow_emmc.start()
        self.addCleanup(self.slow_emmc.stop)

    def test_slow_int_developer_writes_only_changed_blocks_of_a_fresh_var_read_and_never_loads_the_loader(self):
        result = beep_dfu.slow(self.api, "int-developer", {"slow": True})
        self.assertEqual(self.written, [(400, "live-var", "live-var|mode=int-developer|status=install")])
        self.assertEqual(result["blocks_written"], 22)
        self.assertFalse([call for call in self.api.calls if call[0] == "enter"])

    def test_slow_mod_installs_from_the_slow_backup_of_the_same_chip(self):
        bench = FakeBench(self)
        result = beep_dfu.slow(self.api, "mod", dict(ModTests.WIFI, backup=True, slow=True))
        self.assertEqual(self.emmc.reads, ["Reading " + n + " in slow mode" for n in
                                           ("rootfsA", "rootfsB", "services", "var", "skills")])  # nothing read twice
        self.assertEqual([e for e in bench.events[2:] if e[0] != "offer"], [
            ("edit-var", "live-var", "Home", "hunter22"), ("order", {"rootfsA": "j5b:rootfsA", "rootfsB": "j5b:rootfsB"}),
            ("build", "os.tar", 1024, "rootfs", 16384), ("build", "services.tar", 1536, "services", 8192),
            ("skills", "slow:500", 2560, ["@be/be", "jibo-tbd"], "j5b:skills"),
            ("install", "slow:200", "rootfs-image"), ("install", "slow:100", "rootfs-image"),
            ("install", "slow:300", "services-image"), ("write-var", 400, "backup-var.img", "live-var|bench")])
        reader = jibo_j5b.Reader(result["backup_file"])
        self.assertEqual(list(reader.partitions), ["rootfsA", "rootfsB", "services", "var", "skills"])
        self.assertEqual(reader.metadata["device_tag"], "tegra-chip-id-sha256:me")
        self.assertFalse([call for call in self.api.calls if call[0] == "enter"])

    def test_slow_mod_adds_beam_only_from_a_backup_of_this_run(self):
        bench = FakeBench(self, mode="oobe")
        with self.assertRaisesRegex(RuntimeError, "In slow mode.*Nothing on Jibo was changed"):
            beep_dfu.slow(self.api, "mod", dict(ModTests.WIFI, slow=True))
        self.assertNotIn("install", bench.names())
        bench.events.clear()
        beep_dfu.slow(FakeToolkit("rcm"), "mod", dict(ModTests.WIFI, backup=True, slow=True))
        self.assertIn(("skills", "slow:500", 2560, ["@be/be", "jibo-tbd"], "j5b:skills"), bench.events)

    def test_slow_wifi(self):
        result = beep_dfu.slow(self.api, "wifi", dict(ModTests.WIFI, slow=True))
        self.assertEqual(self.written[0][2], "live-var|wifi=Home")
        self.assertEqual(result["ssid"], "Home")


class LoaderFailureTests(unittest.TestCase):
    def test_a_loader_that_wont_start_offers_slow_mode(self):
        api = FakeToolkit("rcm")
        api.calibration_service = types.SimpleNamespace()
        def fail(port, confirm_meerkat_rev02):
            raise api.DfuError("ShofEL did not confirm the loader launch.")
        api.enter_shofel_dfu = fail
        out = io.StringIO()
        with unittest.mock.patch.dict(sys.modules, {"jibo_dfu": api}), \
                unittest.mock.patch.object(beep_dfu, "configure", lambda: None), \
                unittest.mock.patch.object(beep_dfu, "usb_helper_needed", lambda: False), \
                unittest.mock.patch.object(sys, "stdin", io.StringIO("{}\n")), \
                unittest.mock.patch.object(sys, "stdout", out):
            self.assertEqual(beep_dfu.main(["int-developer"]), 1)
        result = json.loads(out.getvalue().splitlines()[-1][len("BEEP_RESULT "):])
        self.assertEqual(result, {"ok": False, "slow_mode": True,
                                  "error": beep_dfu.BACK_PORT + "ShofEL did not confirm the loader launch."})


if __name__ == "__main__":
    unittest.main()
