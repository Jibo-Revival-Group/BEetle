"""The USB helper's steps against a fake toolkit (no robot needed): python3 -m unittest discover -s tests -p "test_*.py"."""
import shutil
import subprocess
import sys
import tempfile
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

    def tool(self, name):
        return name

    def _dfu_context(self, port, dfu_util):
        return port, None, "tag"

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

    def configure_wifi_file_live(self, ssid, password, open_network, port, confirmation, guided):
        if self.journal:
            raise self.FileRpcStatusError(4)
        self.calls.append(("wifi-file", ssid, password, open_network, confirmation({})))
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
        return port, "tag", {"var": {}, "services": {}}

    def backup_partitions(self, partitions, port):
        self.calls.append(("backup", partitions, port))
        return {"status": "backup complete", "manifest": "/home/u/Jibo-Backups/Jibo/2026/backup-set.json"}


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

    def test_wifi_falls_back_to_the_whole_var_write_and_open_networks_send_no_password(self):
        api = FakeToolkit("dfu", journal=True)
        beep_dfu.wifi(api, {"ssid": "Cafe", "password": "ignored", "open": True})
        self.assertEqual(api.calls, [("wifi-full", "Cafe", None, True)])

    def test_backup_saves_every_partition_without_reentering_dfu(self):
        api = FakeToolkit("dfu")
        result = beep_dfu.backup(api)
        self.assertEqual(api.calls, [("backup", ("var", "services"), "1-2")])
        self.assertEqual(Path(result["folder"]), Path("/home/u/Jibo-Backups/Jibo/2026"))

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


TOOLKIT = Path(__file__).resolve().parents[1] / "dfu" / "toolkit"


@unittest.skipUnless((TOOLKIT / "jibo_images.py").is_file() and all(map(shutil.which, ("debugfs", "mke2fs", "resize2fs"))),
                     "needs the copied toolkit and e2fsprogs")
class CarryOverTest(unittest.TestCase):
    """Real ext4 images: his Wi-Fi and /opt data land in the 5x1 images, the image grows, e2fsck stays clean."""

    def ext4(self, path, blocks, tree=None):
        args = ["mke2fs", "-q", "-F", "-t", "ext4", "-O", "none,has_journal,dir_index,extent,uninit_bg", "-b", "1024"]
        subprocess.run(args + (["-d", str(tree)] if tree else []) + [str(path), str(blocks)], check=True)

    def test_wifi_and_memories_survive_into_the_5x1_images(self):
        sys.path.insert(0, str(TOOLKIT))
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            old = t / "old"
            (old / "etc").mkdir(parents=True)
            (old / "etc/wpa_supplicant.conf").write_text("network={\n ssid=\"Home\"\n}\n")
            self.ext4(t / "old-var.ext4", 4096, old)
            opt = t / "opt"
            (opt / "jibo/Knowledge/loop dir").mkdir(parents=True)
            (opt / "jibo/Knowledge/loop dir/nodes").write_text("zane\n")
            (opt / "jibo/Knowledge/beacon").mkdir()
            (opt / "jibo/Knowledge/beacon/hub.json").write_text("{}")
            (opt / "jibo/Photos").mkdir()
            (opt / "jibo/Photos/a.jpg").write_bytes(b"\xff" * 300000)
            (opt / "jibo/Photos/latest").symlink_to("a.jpg")
            self.ext4(t / "old-skills.ext4", 8192, opt)
            new = t / "new"
            (new / "etc").mkdir(parents=True)
            (new / "etc/wpa_supplicant.conf").write_text("stock\n")
            images = t / "images"
            images.mkdir()
            self.ext4(images / "var.ext4", 2048, new)
            five = t / "five"
            (five / "jibo/Knowledge/beacon").mkdir(parents=True)
            (five / "jibo/Knowledge/beacon/bbfw-update").write_text("flag\n")
            self.ext4(images / "skills.ext4", 2048, five)
            (t / "work").mkdir()
            kept = beep_dfu.carry_over(t / "old-var.ext4", t / "old-skills.ext4", images, t / "work")
            self.assertTrue(kept["wifi"])
            self.assertEqual(kept["files"], 8)
            self.assertGreater((images / "skills.ext4").stat().st_size, 2048 * 1024)
            self.assertEqual((images / "skills.ext4").stat().st_size % (8 << 20), 0)

            def cat(image, path):
                return subprocess.run(["debugfs", "-R", "cat " + path, str(image)], capture_output=True).stdout
            self.assertIn(b"Home", cat(images / "var.ext4", "/etc/wpa_supplicant.conf"))
            self.assertEqual(cat(images / "skills.ext4", '"/jibo/Knowledge/loop dir/nodes"'), b"zane\n")
            self.assertEqual(cat(images / "skills.ext4", "/jibo/Knowledge/beacon/bbfw-update"), b"flag\n")
            self.assertEqual(len(cat(images / "skills.ext4", "/jibo/Photos/a.jpg")), 300000)
            link = subprocess.run(["debugfs", "-R", "stat /jibo/Photos/latest", str(images / "skills.ext4")],
                                  capture_output=True, text=True).stdout
            self.assertIn("a.jpg", link)
            subprocess.run(["e2fsck", "-f", "-n", str(images / "skills.ext4")], check=True, capture_output=True)


if __name__ == "__main__":
    unittest.main()
