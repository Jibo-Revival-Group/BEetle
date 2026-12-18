"""BEep's USB helper: the DFU Mod Toolkit's own code (copied into dfu/toolkit at build time),
run as a separate program so the app itself never needs administrator rights.

  beep_dfu.py status          one JSON line: {"robots": [{"port", "state"}], "usb_helper_needed": bool}
  beep_dfu.py int-developer   RCM -> DFU if needed, set int-developer and install the boot-screen Wi-Fi/IP
                              status. No backup is kept (a var copy made for the write is deleted after it verifies).
  beep_dfu.py backup          RCM -> DFU if needed, then back up to ~/Jibo-Backups: the system partitions as one
                              set, then skills as a second set unless stdin says {"skills": false}. A later
                              "stop" line on stdin ends the skills read; the system set stays.
  beep_dfu.py wifi            RCM -> DFU if needed, then save a Wi-Fi network like the toolkit's Configure Wi-Fi.
                              Reads {"ssid", "password", "open"} as JSON on stdin (never on the command line).
  beep_dfu.py mod             Mod Jibo: {"backup", "ssid", "password", "open"} on stdin. Optional full backup, then
                              int-developer + the boot-screen status + Wi-Fi as one var edit and one write.

Every USB step takes {"slow": true} on stdin for slow mode: no RAM loader, raw eMMC through ShofEL while Jibo
stays in RCM (much slower reads; var edits write only the changed blocks). When the RAM loader won't start, the
result has "slow_mode": true so BEep can offer it.
  beep_dfu.py usb-helper      Windows: install the UsbDk driver (Windows asks for permission).
  beep_dfu.py self-check      CI: every bundled tool runs and the toolkit loads.

Progress is plain text; the last line is `BEEP_RESULT {json}`.
"""
import json
import os
import runpy
import shutil
import subprocess
import sys
import threading
from contextlib import contextmanager, nullcontext
from pathlib import Path

HERE = Path(getattr(sys, "_MEIPASS", None) or Path(__file__).resolve().parent / "toolkit")
EXE = ".exe" if sys.platform == "win32" else ""
LIBUSB = HERE / "lib" / {"win32": "libusb-1.0.dll", "darwin": "libusb-1.0.dylib"}.get(sys.platform, "libusb-1.0.so.0")
USBDK_MSI = HERE / "windows" / "UsbDk_x64.msi"
MODE = "int-developer"
STOP = threading.Event()  # "stop" on stdin
_stage = {"stoppable": False, "lock": threading.Lock()}
RUNNING = [None]  # the last program the toolkit started (dfu-util, ShofEL), so Stop can end a skills read


class LoaderFailed(RuntimeError):
    """The RAM DFU loader didn't start; slow mode may still work."""


def configure():
    sys.path.insert(0, str(HERE))
    os.environ["PATH"] = str(HERE / "tools") + os.pathsep + os.environ.get("PATH", "")
    if LIBUSB.is_file():
        os.environ["JIBO_LIBUSB"] = str(LIBUSB)
    if sys.platform == "win32":
        os.environ.setdefault("CYGWIN", "nodosfilewarning")  # the bundled Cygwin debugfs/e2fsck
    original = subprocess.Popen.__init__

    def init(self, *args, **kwargs):
        if sys.platform == "win32":  # keep dfu-util, ShofEL and debugfs from flashing console windows
            kwargs.setdefault("creationflags", 0x08000000)  # CREATE_NO_WINDOW
        original(self, *args, **kwargs)
        RUNNING[0] = self
    subprocess.Popen.__init__ = init


@contextmanager
def stoppable():
    """Stop may end the running transfer only inside this block (the skills read)."""
    with _stage["lock"]:
        _stage["stoppable"] = True
    try:
        yield
    finally:
        with _stage["lock"]:
            _stage["stoppable"] = False


def stop():
    STOP.set()
    with _stage["lock"]:
        if _stage["stoppable"] and RUNNING[0] is not None and RUNNING[0].poll() is None:
            RUNNING[0].terminate()


def listen_for_stop(stream):
    threading.Thread(target=lambda: [stop() for line in stream if line.strip() == "stop"], daemon=True).start()


def usb_helper_needed():
    """Windows only: libusb reaches Jibo through the signed UsbDk driver, installed once."""
    return sys.platform == "win32" and subprocess.run(["sc", "query", "UsbDk"], capture_output=True).returncode != 0


def install_usb_helper():
    script = ("$p = Start-Process msiexec.exe -ArgumentList '/i','\"{}\"','/qn','/norestart' -Verb RunAs -Wait -PassThru; "
              "exit $p.ExitCode").format(str(USBDK_MSI).replace("'", "''"))
    result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                            capture_output=True, text=True)
    if result.returncode not in (0, 3010) or usb_helper_needed():
        raise RuntimeError("The USB driver was not installed. Try again and choose Yes when Windows asks.")
    return {"status": "installed"}


def robot(api):
    """The one Jibo on USB, moved from RCM into the toolkit's RAM DFU loader if needed. Returns its port."""
    found = api.devices()
    if not found:
        raise RuntimeError("No Jibo in RCM or DFU mode was found on USB.")
    if len(found) > 1:
        raise RuntimeError("More than one Jibo is plugged in. Unplug all but one.")
    if found[0]["state"] == "dfu":
        return found[0]["port"]
    # Every retail Jibo has the Meerkat Rev02 board the toolkit's loader is built for.
    try:
        return api.enter_shofel_dfu(found[0]["port"], confirm_meerkat_rev02=True)["port"]
    except Exception as exc:
        raise LoaderFailed(str(exc)) from exc


class Presence:
    """Watches Jibo on USB from the start of a step. RCM, a gap, then DFU is the expected loader start; once he
    is in DFU, any moment without exactly one Jibo in DFU on that port means he was unplugged or swapped, so a
    backup made earlier can no longer stand in for his var."""

    def __init__(self, devices, interval=0.5):
        self.devices, self.port, self.reached, self.broken = devices, None, False, False
        self._done = threading.Event()
        self._thread = threading.Thread(target=lambda: [self.poll() for _ in iter(lambda: self._done.wait(interval), True)],
                                        daemon=True)

    def start(self):
        self._thread.start()
        return self

    def poll(self):
        try:
            found = self.devices()
        except Exception:
            found = None  # can't see him: treat as gone
        in_dfu = bool(found) and len(found) == 1 and found[0]["state"] == "dfu"
        if not self.reached:
            self.reached, self.port = in_dfu, found[0]["port"] if in_dfu else None
        elif not in_dfu or found[0]["port"] != self.port:
            self.broken = True

    def intact(self):
        seen = self.reached  # he must have been seen in DFU before now, not only at this last look
        self.poll()
        return seen and not self.broken

    def stop(self):
        self._done.set()


def int_developer(api, request=None):
    return edit_var(api, robot(api))


def edit_var(api, port, wifi=None, reference=None):
    """int-developer plus the boot-screen Wi-Fi/IP status (and a Wi-Fi network when given) as one var edit, one
    write and one readback. The status needs a whole-var edit anyway, so var is read first, before any other
    request in this DFU session: after the old quick mode write (a file request) Jibo's loader could stall
    reading var. reference: var from a backup of this robot made earlier in this same DFU session; used instead
    of reading var again only when its eMMC CID matches and its file still has the SHA-256 the backup recorded."""
    images, yes = api.images, lambda plan: True
    dfu_util = api.tool("dfu-util")
    _, _, device_tag = api._dfu_context(port, dfu_util)
    copies_before = set(api.BACKUP_ROOT.glob("var-backup-*")) if api.BACKUP_ROOT.is_dir() else set()
    directory, state = api._new_operation_dir(None, "int-developer"), None
    operation = "set mode to " + MODE + " and install the boot-screen Wi-Fi/IP status" + (" and save Wi-Fi" if wifi else "")
    try:
        if reference and reference.get("device_tag") == device_tag and api._has_unique_device_tag(device_tag) \
                and images.sha256_file(reference["image"]) == reference["sha256"]:
            print("Using the backup BEep just made as the copy to edit (same robot, plugged in the whole time).", flush=True)
            image = Path(reference["image"])
            state = {"before": image, "before_sha256": reference["sha256"], "baseline": image,
                     "baseline_sha256": reference["sha256"]}
        else:
            if reference:
                print("This doesn't look like the robot that was backed up, so BEep reads var from him again.", flush=True)
            state = api._prepare_current_and_baseline(dfu_util, port, device_tag, directory)
        edited = directory / "edited-var.img"
        print("Adding the Wi-Fi/IP status to Jibo's boot screen…", flush=True)
        if wifi:
            previous = images.edit_mode_wifi(state["before"], edited, MODE, wifi["ssid"], wifi["password"],
                                             wifi["open"], network_status="install")["previous_mode"]
        else:
            mode_image = directory / "mode-var.img"
            previous = images.edit_mode(state["before"], mode_image, MODE)["previous_mode"]
            images.edit_boot_network_status(mode_image, edited, "install")
            mode_image.unlink()
        print("Mode change: " + previous + " → " + MODE, flush=True)
        result = api._write_candidate(edited, state["before"], directory, port, dfu_util,
                                      yes, operation, state["baseline"], state["before_sha256"],
                                      state["baseline_sha256"])
    except (api.DfuError, images.ImageError) as exc:
        api._raise_live_operation_error(directory, operation, state, exc)
    if result.get("status") not in ("verified", "unchanged"):
        raise RuntimeError("Jibo was not changed: " + str(result.get("status")))
    # Verified: drop what the write left behind, including the var copy made just for it.
    for folder in [directory] + sorted(set(api.BACKUP_ROOT.glob("var-backup-*")) - copies_before):
        shutil.rmtree(folder, ignore_errors=True)
    return dict({"status": result["status"], "previous_mode": previous, "mode": MODE, "wifi_screen": True},
                **({"ssid": wifi["ssid"]} if wifi else {}))


def wifi_request(request):
    open_network = bool(request.get("open"))
    return {"ssid": str(request.get("ssid") or ""), "open": open_network,
            "password": None if open_network else str(request.get("password") or "")}


def wifi(api, request):
    """The toolkit menu's Configure Wi-Fi: the quick file write (which also applies its Wi-Fi startup fixes),
    or its whole-var write when the loader can't edit this robot's files (that one saves a var backup first)."""
    network = wifi_request(request)
    ssid, open_network, password = network["ssid"], network["open"], network["password"]
    port, yes = robot(api), lambda plan: True
    try:
        try:
            # A finished Back up eMMC of this robot already holds var: skip the 500 MiB rollback read.
            result = api.configure_wifi_file_live(ssid, password, open_network, port=port, confirmation=yes,
                                                  guided=True, backup=not has_full_backup(api, port))
        except api.FileRpcStatusError as exc:
            if exc.status not in (3, 4):
                raise
            print("The quick file write can't edit this robot's Wi-Fi files; using the whole-var write "
                  "(it saves a backup of var first).", flush=True)
            result = api.configure_wifi_live(ssid, password, open_network, port=port, confirmation=yes)
    finally:
        password = request = network = None
    if result.get("status") not in ("verified", "already current", "unchanged"):
        raise RuntimeError("Wi-Fi was not saved: " + str(result.get("status")))
    return {"status": result["status"], "ssid": ssid,
            "startup_fixed": bool(result.get("rtm2_wifi_startup_adjusted") or result.get("wifi_server_check_hook_added"))}


def has_full_backup(api, port):
    """True when a complete backup set of this exact robot (eMMC CID tag) that includes var is saved."""
    _, _, tag = api._dfu_context(port, api.tool("dfu-util"))
    return api._has_unique_device_tag(tag) and any(
        entry.get("device_tag") == tag and entry.get("state") == "complete" and
        any(item.get("name") == "var" for item in entry.get("partitions", ()))
        for entry in api.saved_backups())


def backup(api, request=None, port=None):
    """The system partitions first, as one complete backup set, then skills (about 70% of the time) as a set
    of its own unless the user chose not to, so stopping during skills still leaves the essentials restorable."""
    request = request or {}
    port = port or robot(api)
    _, tag, available = api.available_backup_partitions(port)
    result = api.backup_partitions(tuple(name for name in available if name != "skills"), port)
    if result.get("status") != "backup complete":
        raise RuntimeError("The backup did not finish: " + str(result.get("message") or result.get("status")))
    folder = Path(result["manifest"]).parent
    var = next((item for item in result.get("partitions", ()) if item["name"] == "var"), None)
    saved = {"status": result["status"], "folder": str(folder), "skills": "not chosen",
             "var": var and {"image": var["image"], "sha256": var["sha256"], "device_tag": tag}}
    if "skills" in available and request.get("skills", True) and not STOP.is_set():
        out = folder.parent / (folder.name + "-skills")
        print("BEEP_STAGE skills", flush=True)  # BEep offers Stop from here on
        try:
            with stoppable():
                skills = api.backup_partitions(("skills",), port, out=out)
        except Exception:
            if not STOP.is_set():
                raise
            shutil.rmtree(out, ignore_errors=True)
            return dict(saved, skills="stopped")
        if skills.get("status") != "backup complete":
            raise RuntimeError("The skills backup did not finish: " + str(skills.get("message") or skills.get("status")))
        saved.update(skills="saved", skills_folder=str(out))
    return saved


def mod(api, request):
    """Mod Jibo over USB: an optional full backup, then int-developer, the boot-screen status and Wi-Fi in one
    var edit and one write. The backup's var stands in for a fresh var read only when Jibo stayed plugged in, in
    DFU, the whole time, and edit_var also finds the same eMMC CID."""
    wifi, saved = wifi_request(request), None
    request.pop("password", None)
    presence = Presence(api.devices).start()
    try:
        port = robot(api)
        if request.get("backup"):
            saved = backup(api, {"skills": True}, port)
            if saved["skills"] == "stopped":
                raise RuntimeError("Stopped during the skills backup. The system backup is saved in " + saved["folder"] +
                                   ". Nothing on Jibo was changed. To finish, put Jibo back in RCM mode and run Mod "
                                   "Jibo again (you can skip the backup).")
        reference = saved and saved["var"]
        if reference and not presence.intact():
            print("Jibo was unplugged or restarted since the backup, so BEep reads var from him again.", flush=True)
            reference = None
        result = edit_var(api, port, wifi, reference)
    finally:
        presence.stop()
        wifi = None
    return dict(result, backup_folder=saved["folder"] if saved else None)


# -- Slow mode: no RAM loader; raw eMMC through ShofEL's emmc_server while Jibo stays in RCM --------------

def slow_emmc(api):
    import jibo_blocks
    import jibo_updates
    emmc = jibo_blocks.ShofelEmmc(api)
    return emmc, emmc.layout(jibo_updates)


def slow_backup(api, request, emmc=None, layout=None):
    """The same partitions, system first, read straight from eMMC and saved as plain partition images with their
    SHA-256 in slow-backup.json (the toolkit's Restore reads only its own backup sets)."""
    if emmc is None:
        emmc, layout = slow_emmc(api)
    folder = Path(api._new_operation_dir(prefix="slow-backup"))
    names = ["rootfsA", "rootfsB", "services", "var"] + (["skills"] if request.get("skills", True) else [])
    record = {"kind": "beep-slow-backup", "device_tag": emmc.device_tag, "partitions": {}}
    saved = {"status": "backup complete", "folder": str(folder), "skills": "not chosen", "var": None}
    for name in names:
        extent, image = layout[name], folder / (name + ".img")
        if name == "skills":
            if STOP.is_set():
                break
            print("BEEP_STAGE skills", flush=True)
        try:
            with stoppable() if name == "skills" else nullcontext():
                emmc.read_to_file(extent["first_lba"], extent["size_bytes"] // 512, image,
                                  "Reading {} in slow mode".format(name))
        except Exception:
            if name != "skills" or not STOP.is_set():
                raise
            image.unlink(missing_ok=True)
            saved["skills"] = "stopped"
            break
        digest = api.images.sha256_file(image)
        record["partitions"][name] = dict(extent, image=image.name, sha256=digest)
        (folder / "slow-backup.json").write_text(json.dumps(record, indent=2))
        if name == "var":
            saved["var"] = {"image": str(image), "sha256": digest, "device_tag": emmc.device_tag}
        if name == "skills":
            saved["skills"] = "saved"
    return saved


def slow_var_edit(api, change, emmc=None, layout=None, reference=None):
    """Slow mode's var steps: edit a copy, then write only the changed 4 KiB blocks, checked first and read
    back after (jibo_blocks.write_changed_blocks). reference: var from slow_backup on this same chip."""
    import jibo_blocks
    if emmc is None:
        emmc, layout = slow_emmc(api)
    var, images = layout["var"], api.images
    directory = Path(api._new_operation_dir(prefix="slow-edit"))
    if not (reference and reference["device_tag"] == emmc.device_tag and
            images.sha256_file(reference["image"]) == reference["sha256"]):
        reference = {"image": emmc.read_to_file(var["first_lba"], var["size_bytes"] // 512, directory / "var.img",
                                                "Reading var in slow mode")}
    edited = directory / "edited-var.img"
    details = change(Path(reference["image"]), edited, directory)
    emmc.base_sector = var["first_lba"]
    result = jibo_blocks.write_changed_blocks(emmc, reference["image"], edited, directory,
                                              log=lambda line: print(line, flush=True))
    edited.unlink()
    (directory / "var.img").unlink(missing_ok=True)  # the changed blocks' originals stay as the rollback copy
    return dict(details, status=result["status"], blocks_written=result["blocks"], mode_folder=str(directory))


def _int_developer_change(api):
    def change(source, edited, directory):
        mode_image = directory / "mode-var.img"
        previous = api.images.edit_mode(source, mode_image, MODE)["previous_mode"]
        api.images.edit_boot_network_status(mode_image, edited, "install")
        mode_image.unlink()
        return {"previous_mode": previous, "mode": MODE, "wifi_screen": True}
    return change


def _mod_change(api, wifi):
    def change(source, edited, directory):
        previous = api.images.edit_mode_wifi(source, edited, MODE, wifi["ssid"], wifi["password"], wifi["open"],
                                             network_status="install")["previous_mode"]
        return {"previous_mode": previous, "mode": MODE, "wifi_screen": True, "ssid": wifi["ssid"]}
    return change


def slow(api, command, request):
    if command == "backup":
        return slow_backup(api, request)
    if command == "int-developer":
        return slow_var_edit(api, _int_developer_change(api))
    wifi = wifi_request(request)
    request.pop("password", None)
    if command == "wifi":
        def change(source, edited, directory):
            edit = api.images.edit_wifi(source, edited, wifi["ssid"], wifi["password"], wifi["open"], compact=True)
            return {"ssid": wifi["ssid"],
                    "startup_fixed": bool(edit["rtm2_wifi_startup_adjusted"] or edit["wifi_server_check_hook_added"])}
        return slow_var_edit(api, change)
    emmc, layout = slow_emmc(api)  # mod: one chip for the backup and the write
    saved = slow_backup(api, {"skills": True}, emmc, layout) if request.get("backup") else None
    if saved and saved["skills"] == "stopped":
        raise RuntimeError("Stopped during the skills backup. The system backup is saved in " + saved["folder"] +
                           ". Nothing on Jibo was changed.")
    result = slow_var_edit(api, _mod_change(api, wifi), emmc, layout, saved and saved["var"])
    return dict(result, backup_folder=saved["folder"] if saved else None)


def self_check(api):
    report = {}
    for name, args in (("dfu-util", ("--version",)), ("shofel2_t124", ("--dfu-stage-capability",)),
                       ("debugfs", ("-V",)), ("e2fsck", ("-V",))):
        run = subprocess.run([str(HERE / "tools" / (name + EXE)), *args], capture_output=True, text=True, timeout=30)
        output = (run.stdout + run.stderr).strip()
        if run.returncode or (name == "shofel2_t124" and output != "dfu-stage-launch=1"):
            raise RuntimeError(name + " failed: " + output)
        report[name] = output.splitlines()[0]
    import ctypes
    ctypes.CDLL(str(LIBUSB))
    if not api.DEFAULT_LOADER.is_file():
        raise RuntimeError("the RAM loader is missing: " + str(api.DEFAULT_LOADER))
    if sys.platform != "win32" or not usb_helper_needed():  # listing needs UsbDk on Windows
        report["usb_devices"] = len(api.devices())
    report["no_backup_option"] = "backup" in api.set_mode_file_live.__code__.co_varnames
    import jibo_blocks  # slow mode
    if not (HERE / "tools" / "emmc_server.bin").is_file():
        raise RuntimeError("slow mode's emmc_server.bin is missing")
    report["slow_mode"] = jibo_blocks.BLOCK == 4096
    import jibo_images
    report["wifi_screen_files"] = len(jibo_images.boot_network_status_assets())
    return report


def explain(exc):
    """The toolkit's message, plus what to do when Jibo's loader refuses a repeat read in one DFU session."""
    text = str(exc)
    if "DFU_UPLOAD block 0" not in text:
        return text
    # Jibo's RAM loader keeps its place in a partition after an interrupted read, so reading that
    # partition again only works after Jibo re-enters DFU from RCM.
    step = ("Nothing on Jibo was changed. " if "No partition write was attempted" in text else "")
    return ("Jibo's USB loader can't read this partition again until he restarts in RCM mode, usually "
            "because an earlier read was interrupted. " + step + "Shut Jibo down, put him back in RCM mode "
            "(hold the RCM button while you turn him on, with the USB cable plugged in), then try again."
            "\n\nDetails: " + text)


def main(argv):
    configure()
    if argv and argv[0].endswith("jibo_dfu_pipeline.py"):
        # The toolkit starts its Linux DFU helper as `sys.executable helper.py ...`.
        sys.argv = argv
        runpy.run_path(str(HERE / "jibo_dfu_pipeline.py"), run_name="__main__")
        return 0
    command = argv[0] if argv else ""
    try:
        if command == "usb-helper":
            result = install_usb_helper()
        elif command == "status":
            needed = usb_helper_needed()
            import jibo_dfu as api
            result = {"robots": [] if needed else api.devices(), "usb_helper_needed": needed}
        elif command in ("int-developer", "backup", "wifi", "mod", "self-check"):
            if usb_helper_needed() and command != "self-check":
                raise RuntimeError("Install the USB driver first.")
            import jibo_dfu as api
            api.calibration_service.CALIBRATION_SHARING_AVAILABLE = False  # BEep never shares robot data
            request = {} if command == "self-check" else json.loads(sys.stdin.readline() or "{}")
            listen_for_stop(sys.stdin)
            if request.get("slow"):
                result = slow(api, command, request)
            else:
                result = {"int-developer": int_developer, "backup": backup, "wifi": wifi, "mod": mod,
                          "self-check": lambda api, request: self_check(api)}[command](api, request)
            result.pop("var", None)
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except LoaderFailed as exc:
        print("BEEP_RESULT " + json.dumps({"ok": False, "slow_mode": True, "error": explain(exc)}), flush=True)
        return 1
    except Exception as exc:  # the toolkit's messages are written for people; pass them on
        print("BEEP_RESULT " + json.dumps({"ok": False, "error": explain(exc)}), flush=True)
        return 1
    print("BEEP_RESULT " + json.dumps(dict(result, ok=True)), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
