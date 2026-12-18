"""The USB helper's steps against a fake toolkit (no robot needed): python3 -m unittest discover -s tests -p "test_*.py"."""
import hashlib
import io
import json
import sys
import tempfile
import types
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dfu"))
import beep_dfu  # noqa: E402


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

    def _dfu_context(self, port, dfu_util):
        return port, None, self.tag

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
        return port, self.tag, {"var": {}, "services": {}, "skills": {}}

    stop_during_skills = False

    def backup_partitions(self, partitions, port, out=None):
        self.calls.append(("backup", partitions, port) + ((Path(out).name,) if out else ()))
        if out:
            Path(out).mkdir(parents=True)
            if self.stop_during_skills:
                beep_dfu.stop()  # the user presses Stop while skills is being read
                raise self.DfuError("Command failed: dfu-util")
            return {"status": "backup complete", "manifest": str(Path(out) / "backup-set.json")}
        folder = self.BACKUP_ROOT / "Jibo" / "2026"
        (folder / "var").mkdir(parents=True)
        (folder / "var" / "var.img").write_text("backed-up-var")
        return {"status": "backup complete", "manifest": str(folder / "backup-set.json"),
                "partitions": [{"name": "services", "image": "s", "sha256": "x"},
                               {"name": "var", "image": str(folder / "var" / "var.img"),
                                "sha256": hashlib.sha256(b"backed-up-var").hexdigest()}]}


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
                                 ([dict(system, state="incomplete")], False), ([system], True)):
            api.backups, api.calls = backups, []
            beep_dfu.wifi(api, {"ssid": "Home", "password": "pw", "open": False})
            self.assertEqual(api.calls[-1][-1] == "no-var-copy", skipped, backups)

    def test_wifi_falls_back_to_the_whole_var_write_and_open_networks_send_no_password(self):
        api = FakeToolkit("dfu", journal=True)
        beep_dfu.wifi(api, {"ssid": "Cafe", "password": "ignored", "open": True})
        self.assertEqual(api.calls, [("wifi-full", "Cafe", None, True)])

    def test_backup_saves_the_system_set_first_then_skills_as_its_own_set(self):
        api = FakeToolkit("dfu")
        result = beep_dfu.backup(api)
        self.assertEqual(api.calls, [("backup", ("var", "services"), "1-2"), ("backup", ("skills",), "1-2", "2026-skills")])
        self.assertEqual(Path(result["folder"]), api.BACKUP_ROOT / "Jibo" / "2026")
        self.assertEqual(result["skills"], "saved")

    def test_backup_can_leave_skills_out(self):
        api = FakeToolkit("dfu")
        result = beep_dfu.backup(api, {"skills": False})
        self.assertEqual(api.calls, [("backup", ("var", "services"), "1-2")])
        self.assertEqual(result["skills"], "not chosen")

    def test_stop_during_skills_keeps_the_system_set_and_drops_the_partial_skills_set(self):
        api = FakeToolkit("dfu")
        api.stop_during_skills = True
        self.addCleanup(beep_dfu.STOP.clear)
        result = beep_dfu.backup(api)
        self.assertEqual(result["skills"], "stopped")
        self.assertTrue((api.BACKUP_ROOT / "Jibo" / "2026" / "var" / "var.img").is_file())
        self.assertFalse((api.BACKUP_ROOT / "Jibo" / "2026-skills").exists())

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


class ModTests(unittest.TestCase):
    """Mod Jibo: backup, then one edit and one write; the backup's var replaces the var read only when safe."""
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

    def test_backup_then_one_edit_and_one_write_from_the_backup_without_reading_var_again(self):
        api = FakeToolkit("rcm")
        result = self.run_mod(api, backup=True)
        self.assertEqual(api.calls, [("enter", "1-2", True), ("backup", ("var", "services"), "1-2"),
                                     ("backup", ("skills",), "1-2", "2026-skills"),
                                     ("write-var", "backed-up-var|mode=int-developer|wifi=Home|status=install", True)])
        self.assertEqual(result["ssid"], "Home")
        self.assertNotIn("hunter22", json.dumps(result))
        self.assertTrue((api.BACKUP_ROOT / "Jibo" / "2026" / "var" / "var.img").is_file())  # the backup stays

    def test_var_is_read_again_when_jibo_was_unplugged_after_the_backup(self):
        api, original = FakeToolkit("rcm"), beep_dfu.backup
        def backup_then_replug(*args, **kwargs):
            saved = original(*args, **kwargs)
            api.state = None
            self.watched[0].poll()  # unplugged...
            api.state = "dfu"  # ...and back in DFU by the time the write starts
            return saved
        with unittest.mock.patch.object(beep_dfu, "backup", backup_then_replug):
            self.run_mod(api, backup=True)
        self.assertIn(("read-var", "1-2"), api.calls)
        self.assertEqual(api.calls[-1][1].split("|")[0], "var")  # edited from the fresh read

    def test_var_is_read_again_when_the_emmc_cid_differs_or_the_backup_file_changed(self):
        for change in ("cid", "file"):
            with self.subTest(change=change):
                api = FakeToolkit("dfu")
                original = beep_dfu.backup
                def backup_then_change(*args, **kwargs):
                    saved = original(*args, **kwargs)
                    if change == "cid":
                        api.tag = "serial-sha256:another-robot"
                    else:
                        Path(saved["var"]["image"]).write_text("edited on disk")
                    return saved
                with unittest.mock.patch.object(beep_dfu, "backup", backup_then_change):
                    self.run_mod(api, backup=True)
                self.assertIn(("read-var", "1-2"), api.calls)
                self.assertEqual(api.calls[-1][1].split("|")[0], "var")  # edited from the fresh read

    def test_without_a_backup_var_is_read_and_its_temporary_copy_removed(self):
        api = FakeToolkit("dfu")
        result = self.run_mod(api)
        self.assertEqual(api.calls, [("read-var", "1-2"), ("write-var", "var|mode=int-developer|wifi=Home|status=install", True)])
        self.assertIsNone(result["backup_folder"])
        self.assertFalse(list(api.BACKUP_ROOT.glob("var-backup-*")))

    def test_stopping_during_the_skills_backup_changes_nothing_on_jibo(self):
        api = FakeToolkit("dfu")
        api.stop_during_skills = True
        self.addCleanup(beep_dfu.STOP.clear)
        with self.assertRaisesRegex(RuntimeError, "Nothing on Jibo was changed"):
            self.run_mod(api, backup=True)
        self.assertFalse([call for call in api.calls if call[0] == "write-var"])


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
        layout = {name: {"first_lba": 100 * i, "size_bytes": 512 * i, "last_lba": 0}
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

    def test_slow_mod_edits_the_slow_backups_var_from_the_same_chip(self):
        result = beep_dfu.slow(self.api, "mod", dict(ModTests.WIFI, backup=True, slow=True))
        self.assertEqual(self.emmc.reads, ["Reading " + n + " in slow mode" for n in
                                           ("rootfsA", "rootfsB", "services", "var", "skills")])  # var not read twice
        self.assertEqual(self.written[0][2], "live-var|mode=int-developer|wifi=Home|status=install")
        record = json.loads((Path(result["backup_folder"]) / "slow-backup.json").read_text())
        self.assertEqual(list(record["partitions"]), ["rootfsA", "rootfsB", "services", "var", "skills"])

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
        self.assertEqual(result, {"ok": False, "slow_mode": True, "error": "ShofEL did not confirm the loader launch."})


if __name__ == "__main__":
    unittest.main()
