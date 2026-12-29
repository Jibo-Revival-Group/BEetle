"""BEep's USB helper: the DFU Mod Toolkit's own code (copied into dfu/toolkit at build time),
run as a separate program so the app itself never needs administrator rights.

  beep_dfu.py status          one JSON line: {"robots": [{"port", "state"}], "usb_helper_needed": bool}
  beep_dfu.py int-developer   RCM -> DFU if needed, set int-developer and install the boot-screen Wi-Fi/IP
                              status. No backup is kept (a var copy made for the write is deleted after it verifies).
  beep_dfu.py backup          RCM -> DFU if needed, then back up to one .j5b file (Jibo 5x1 Backup, the toolkit's
                              docs/j5b.md) in ~/Jibo-Backups/<robot>/. Full backup: the system partitions first, then
                              skills (his memories, photos and skills) unless stdin says {"skills": false}; a later
                              "stop" line on stdin ends the skills read and the system part stays saved.
                              {"personal": true}: a personal backup, var whole plus his memories, photos, recordings
                              and calibration copied file by file (toolkit jibo_files).
  beep_dfu.py restore         Put a personal backup ({"file": path} on stdin) back on the Jibo it was made from.
  beep_dfu.py wifi            RCM -> DFU if needed, then save a Wi-Fi network like the toolkit's Configure Wi-Fi.
                              Reads {"ssid", "password", "open"} as JSON on stdin (never on the command line).
  beep_dfu.py mod             Mod Jibo: {"backup", "ssid", "password", "open"} on stdin. backup is "personal", "full"
                              (or true) or false for none; no ssid leaves his saved Wi-Fi as it is (BEep sends a
                              personal backup and no network: his setup screens ask for Wi-Fi). Then
                              5x1's system and services (BEnch) and skills (BEam, replacing every skill folder) over
                              USB, and in one var edit: mode oobe, Wi-Fi when given, and BEaker for updates. The owner
                              then unplugs USB, presses RESET and follows 5x1's setup screens.

Every USB step takes {"slow": true} on stdin for slow mode: no RAM loader, raw eMMC through ShofEL while Jibo
stays in RCM (much slower reads; var edits write only the changed blocks). When the RAM loader won't start, the
result has "slow_mode": true so BEep can offer it. With under 14 GB free on this computer, mod stops before it starts
with "low_space": true; {"low_space": true} on stdin runs it anyway.
  beep_dfu.py usb-helper      Windows: install the UsbDk driver (Windows asks for permission).
  beep_dfu.py self-check      CI: every bundled tool runs and the toolkit loads.

Progress is plain text; the last line is `BEEP_RESULT {json}`.
"""
import copy
import hashlib
import io
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import threading
import time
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


BACK_PORT = ("BEep couldn't start its USB program on Jibo. On a desktop PC, plug him into a USB port on the back, put him "
             "back in RCM mode and try again.\n\nDetails: ")


class LowSpace(RuntimeError):
    """This computer may not have room for Mod Jibo's working copies."""


class LoaderFailed(RuntimeError):
    """The RAM DFU loader didn't start; slow mode may still work."""


def configure():
    sys.path.insert(0, str(HERE))
    os.environ["PATH"] = str(HERE / "tools") + os.pathsep + os.environ.get("PATH", "")
    if LIBUSB.is_file():
        os.environ["JIBO_LIBUSB"] = str(LIBUSB)
    if sys.platform == "win32":
        os.environ.setdefault("CYGWIN", "nodosfilewarning")  # the bundled Cygwin debugfs/e2fsck
        for stream in (sys.stdout, sys.stderr):  # pipes default to the ANSI code page: BEep read "…" as U+FFFD
            stream.reconfigure(encoding="utf-8")
    original = subprocess.Popen.__init__

    def init(self, *args, **kwargs):
        if sys.platform == "win32":  # keep dfu-util, ShofEL and debugfs from flashing console windows
            kwargs.setdefault("creationflags", 0x08000000)  # CREATE_NO_WINDOW
            # Cygwin tools (e2fsck, debugfs) hang starting on BEep's stdin pipe while the stop listener reads it.
            kwargs.setdefault("stdin", subprocess.DEVNULL)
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
    port = robot(api)
    jibo = FastJibo(api, port)
    if not jibo.blocks:  # an older loader only writes all of var
        return edit_var(api, port)
    return var_edit(api, jibo, _int_developer_change(api))


def edit_var(api, port):
    """int-developer plus the boot-screen Wi-Fi/IP status as one var edit, one write and one readback. The status
    needs a whole-var edit anyway, so var is read first, before any other request in this DFU session: after the
    old quick mode write (a file request) Jibo's loader could stall reading var."""
    images, yes = api.images, lambda plan: True
    dfu_util = api.tool("dfu-util")
    _, _, device_tag = api._dfu_context(port, dfu_util)
    copies_before = set(api.BACKUP_ROOT.glob("var-backup-*")) if api.BACKUP_ROOT.is_dir() else set()
    directory, state = api._new_operation_dir(None, "int-developer"), None
    operation = "set mode to " + MODE + " and install the boot-screen Wi-Fi/IP status"
    try:
        state = api._prepare_current_and_baseline(dfu_util, port, device_tag, directory)
        edited, mode_image = directory / "edited-var.img", directory / "mode-var.img"
        print("Adding the Wi-Fi/IP status to Jibo's boot screen…", flush=True)
        previous = images.edit_mode(state["before"], mode_image, MODE)["previous_mode"]
        images.edit_boot_network_status(mode_image, edited, "install")
        mode_image.unlink()
        print("Mode change: " + previous + " → " + MODE, flush=True)
        result = api._write_candidate(edited, state["before"], directory, port, dfu_util,
                                      yes, operation, state["baseline"], state["before_sha256"],
                                      state["baseline_sha256"])
    except (api.DfuError, images.ImageError) as exc:
        with settings_write():
            api._raise_live_operation_error(directory, operation, state, exc)
    if result.get("status") not in ("verified", "unchanged"):
        raise RuntimeError("Jibo was not changed: " + str(result.get("status")))
    # Verified: drop what the write left behind, including the var copy made just for it.
    for folder in [directory] + sorted(set(api.BACKUP_ROOT.glob("var-backup-*")) - copies_before):
        shutil.rmtree(folder, ignore_errors=True)
    return {"status": result["status"], "previous_mode": previous, "mode": MODE, "wifi_screen": True}


@contextmanager
def settings_write():
    """The toolkit's error for a var write that had started, with what that means for Jibo."""
    try:
        yield
    except Exception as exc:
        if "operation files are preserved in" not in str(exc):  # its words once a write has started
            raise
        raise RuntimeError(SETTINGS_PARTWAY + str(exc)) from exc


@contextmanager
def readable_settings(api):
    """Say plainly what it means when var can't be edited because an earlier write of it stopped partway."""
    try:
        yield
    except api.images.ImageError as exc:
        if "beyond automatic journal replay" not in str(exc) and "is not valid UTF-8 JSON" not in str(exc):
            raise
        raise RuntimeError(SETTINGS_DAMAGED + str(exc)) from exc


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
            jibo = FastJibo(api, port)
            if jibo.blocks:
                return var_edit(api, jibo, _wifi_change(api, network))
            print("The quick file write can't edit this robot's Wi-Fi files; using the whole-var write "
                  "(it saves a backup of var first).", flush=True)
            with settings_write():
                result = api.configure_wifi_live(ssid, password, open_network, port=port, confirmation=yes)
    finally:
        password = request = network = None
    if result.get("status") not in ("verified", "already current", "unchanged"):
        raise RuntimeError("Wi-Fi was not saved: " + str(result.get("status")))
    return {"status": result["status"], "ssid": ssid,
            "startup_fixed": bool(result.get("rtm2_wifi_startup_adjusted") or result.get("wifi_server_check_hook_added"))}


def has_full_backup(api, port):
    """True when a complete backup of this exact robot (eMMC CID tag) that includes var is saved: a .j5b or an
    older backup set (the toolkit lists both)."""
    _, _, tag = api._dfu_context(port, api.tool("dfu-util"))
    return api._has_unique_device_tag(tag) and any(
        entry.get("device_tag") == tag and entry.get("state") == "complete" and
        any(item.get("name") == "var" for item in entry.get("partitions", ()))
        for entry in api.saved_backups())


def backup(api, request=None, port=None):
    """One .j5b: the system partitions first, then skills (about 70% of the time) unless the owner left it out,
    so stopping during skills still leaves the system part saved and restorable."""
    request = request or {}
    port = port or robot(api)
    _, tag, available = api.available_backup_partitions(port)
    fast = fast_reader(api, port)
    return save_backup(api, tag, available, request, fast_stage(api, port, fast, available) if fast else
                       dfu_stage(api, port), partition_reader(api, port))


def partition_reader(api, port):
    """files(name, work) for copy_files: read(offset, length) of one partition. The block mailbox reads only what is
    asked for; an older loader can only read whole partitions, so each one is read into a temporary image first and
    a personal backup then takes about as long as reading those partitions."""
    dfu_util = api.tool("dfu-util")
    _, _, _, listing = api._dfu_context(port, dfu_util, include_output=True)
    blocks = block_mailbox(port, listing, dfu_util)

    @contextmanager
    def files(name, work):
        if blocks:
            yield blocks(name).read
            return
        import jibo_bench
        say("This Jibo's USB program reads whole partitions, so BEep reads all of " + name + " and keeps only his files.")
        result = api.backup_partitions((name,), port, out=Path(work) / name)
        if result.get("status") != "backup complete":
            raise RuntimeError("The backup did not finish: " + str(result.get("message") or result.get("status")))
        image = Path(result["partitions"][0]["image"])
        try:
            yield jibo_bench.FileSource(image).read
        finally:
            image.unlink(missing_ok=True)
    return files


def copy_files(writer, available, files, work):
    """A personal backup's file sets: his memories, photos, recordings and factory calibration from skills, and the
    calibration on the first root slot that has it (toolkit jibo_files.personal_roots)."""
    import jibo_files
    for part, roots in jibo_files.personal_roots().items():
        found = False
        for name in ("rootfsA", "rootfsB") if part == "rootfs" else (part,):
            if found or name not in available:
                continue
            say("Copying his " + ("memories, photos, recordings and calibration" if part == "skills" else "calibration") +
                " from " + name + "…")
            with files(name, work) as read:
                writer.begin_files(name, roots)
                counts = jibo_files.capture(read, available[name]["size_bytes"], roots, writer.add_file, log=say)
            found = counts["files"] > 0
            say("Copied {} file{} ({} MB) from {}.".format(counts["files"], "" if counts["files"] == 1 else "s",
                                                         round(counts["bytes"] / 1e6, 1), name))


def fast_reader(api, port):
    """The toolkit's fast USB reader (jibo_fast_read) when this toolkit and loader have it, else None."""
    try:
        import jibo_fast_read
    except ImportError:
        return None
    _, _, _, listing = api._dfu_context(port, api.tool("dfu-util"), include_output=True)
    return jibo_fast_read if jibo_fast_read.available(listing) else None


SLOW_PORT = ("Jibo is plugged into a slow USB port on this computer, so this will take hours. Stop, plug Jibo's cable "
             "into a different USB port (usually one on the back of the computer, near the top), then start again.")
_slow_port_said = []


def progress_line(verb, done, total):
    """What BEep's window turns into time left and speed (the toolkit's bench says the same)."""
    return "{} {:.1f}/{:.1f} MiB".format(verb, done / 1048576, total / 1048576)


def _progress(total, verb=None):
    """A fast transfer's progress callback: with a verb, a "Wrote 12.0/500.0 MiB" line about once a second (the
    window turns them into time left and speed); ends the skills read when the owner pressed Stop, and says once
    when the USB port is slow (some computers' chipset ports move ~0.06 MB/s; the CPU's own ports ~30 MB/s)."""
    start = last = time.monotonic()

    def progress(done=0):
        nonlocal last
        if STOP.is_set() and _stage["stoppable"]:
            raise RuntimeError("Stopped.")
        now = time.monotonic()
        if done >= 1 << 20 and not _slow_port_said and done / max(now - start, 1e-6) < 1 << 20:
            _slow_port_said.append(True)
            say(SLOW_PORT)
        if verb and (now - last >= 1 or done >= total):
            last = now
            say(progress_line(verb, done, total))
    return progress


def _pack(api, writer, name, image, sha256=None):
    import jibo_j5b
    say("Saving " + name + " into the backup…")
    if jibo_j5b.pack_file(writer, name, image) != (sha256 or writer.partitions[-1]["sha256"]):
        raise RuntimeError("The copy of " + name + " changed on this computer before BEep saved it. Try the backup again.")
    return api.robot_name_from_var_image(image) if name == "var" else None


def dfu_stage(api, port):
    """Today's DFU reads: the toolkit reads into a temporary backup set, then each image goes into the .j5b
    (empty blocks found here) and the temporary copy is deleted."""
    def stage(writer, names, work):
        result = api.backup_partitions(tuple(names), port, out=work)
        if result.get("status") != "backup complete":
            raise RuntimeError("The backup did not finish: " + str(result.get("message") or result.get("status")))
        found = [_pack(api, writer, item["name"], item["image"], item["sha256"]) for item in result["partitions"]]
        return next((name for name in found if name), None)
    return stage


def fast_stage(api, port, fast, available):
    """The fast USB reader streams each partition straight into the .j5b, its empty blocks already marked.
    var is also kept as a temporary image to read Jibo's name from. A partition the fast read can't serve
    (it says so before sending anything) is read the regular way; the next one tries the fast read again."""
    def stage(writer, names, work):
        robot_name = None
        Path(work).mkdir(parents=True, exist_ok=True)
        for name in names:
            size = available[name]["size_bytes"]
            say("Reading " + name + "…")
            sink = writer.begin(name, size)
            try:
                with (Path(work) / "var.img").open("wb") if name == "var" else nullcontext() as copy:
                    def tee(kind, offset, value):
                        sink(kind, offset, value)
                        copy.write(value) if kind == "data" else copy.seek(value, 1)
                    digest = fast.read_partition(port, name, 0, size // fast.BLOCK, tee if copy else sink,
                                                 progress=_progress(size // fast.BLOCK * fast.BLOCK, "Read"))
                    if copy:
                        copy.truncate()
            except fast.FastReadUnavailable as exc:
                writer.abandon()
                say("The fast USB read can't read " + name + " (" + str(exc) + "), so BEep reads it the regular way.")
                robot_name = dfu_stage(api, port)(writer, [name], Path(work) / "dfu") or robot_name
                continue
            if writer.end() != digest:
                raise RuntimeError("The backup of " + name + " didn't match what Jibo sent. Try the backup again.")
            if name == "var":
                robot_name = api.robot_name_from_var_image(Path(work) / "var.img")
        return robot_name
    return stage


def save_backup(api, tag, available, request, stage, files=None):
    """Write Jibo-Backups/<robot>/<UTC time>.j5b through stage(writer, names, work folder) -> robot name or None:
    system partitions first, then skills unless left out. A personal backup is var through stage, then his files
    through files (copy_files). Returns where it is and how much smaller it is."""
    import jibo_j5b
    created = api._utc_now()
    personal = bool(request.get("personal"))
    system = ["var"] if personal else [name for name in available if name != "skills"]
    skills = not personal and "skills" in available and request.get("skills", True)
    stamp = api._backup_folder_stamp(created) + ".j5b"
    path = api._robot_backup_dir(api.backup_folder_label(api.saved_robot_name(tag), tag)) / stamp
    writer = jibo_j5b.Writer(path, {
        "kind": "jibo-5x1-backup", "created_utc": created, "device_tag": tag, "beep_version": request.get("version"),
        "layout": [{"name": name, "size_bytes": item.get("size_bytes"), "first_lba": item.get("first_lba"),
                    "last_lba": item.get("last_lba")} for name, item in available.items()],
        "planned": system + (["skills"] if skills else []), "scope": "personal" if personal else "full"})
    work, outcome, failure = Path(api._new_operation_dir(None, ".beep-reading")), "not chosen", None
    try:
        robot_name = stage(writer, system, work / "system")
        if personal:
            copy_files(writer, available, files, work / "files")
        if skills and not STOP.is_set():
            print("BEEP_STAGE skills", flush=True)  # BEep offers Stop from here on
            try:
                with stoppable():
                    stage(writer, ["skills"], work / "skills")
                outcome = "saved"
            except Exception as exc:
                writer.abandon()
                outcome, failure = "stopped", None if STOP.is_set() else exc
    except BaseException:
        writer.close()
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if robot_name and api.backup_folder_label(robot_name, tag) != path.parent.name:
        path = api._robot_backup_dir(api.backup_folder_label(robot_name, tag)) / stamp
    path = writer.finish(path, status="complete" if outcome != "stopped" else "stopped", robot_name=robot_name)
    path.chmod(0o600)
    api._chown_to_invoking_user(path)
    try:
        (writer.path.parent).rmdir()  # the folder named before var gave his name, when it stayed empty
    except OSError:
        pass
    saved = {"status": "backup complete", "file": str(path), "folder": str(path.parent), "skills": outcome,
             "scope": "personal" if personal else "full",
             "bytes": path.stat().st_size,
             "full_bytes": None if personal else sum(item["size"] for item in writer.partitions),
             "images": {item["name"]: {"j5b": str(path), "sha256": item["sha256"], "device_tag": tag}
                        for item in writer.partitions}}
    if failure:
        raise RuntimeError("The backup of his memories, photos and skills didn't finish. His system is saved in " +
                           str(path) + ".\n\nDetails: " + str(failure)) from failure
    return saved


def backup_source(item, name):
    """A saved partition (a .j5b's, or an image in an older backup set) as read(offset, length)."""
    import jibo_bench
    if item.get("j5b"):
        import jibo_j5b
        return jibo_j5b.Reader(item["j5b"]).source(name)
    return jibo_bench.FileSource(item["image"])


def backup_unchanged(api, item, name):
    """The saved partition still has the SHA-256 it was saved with."""
    if item.get("j5b"):
        import jibo_j5b
        try:
            reader = jibo_j5b.Reader(item["j5b"])
        except jibo_j5b.J5bError:
            return False
        return reader.partitions.get(name, {}).get("sha256") == item["sha256"] and reader.verify(name)
    return Path(item["image"]).is_file() and api.images.sha256_file(item["image"]) == item["sha256"]


def backup_file(item, name, directory):
    """The saved partition as an image file (a .j5b's is unpacked into directory and checked)."""
    if item.get("j5b"):
        import jibo_j5b
        image = Path(directory) / ("backup-" + name + ".img")
        jibo_j5b.Reader(item["j5b"]).expand(name, image)
        return image
    return Path(item["image"])


def mod(api, request):
    """Mod Jibo over USB: an optional full backup, then install_5x1. The backup's images stand in for reading
    Jibo again only when he stayed plugged in, in DFU, the whole time, and has the same eMMC CID."""
    wifi, saved = wifi_request(request), None
    request.pop("password", None)
    presence = Presence(api.devices).start()
    try:
        port = robot(api)
        system, services = bench_packages(api)
        undo_stopped(api, FastJibo(api, port))
        if request.get("backup"):
            saved = backup(api, backup_request(request), port)
            if saved["skills"] == "stopped":
                raise RuntimeError("Stopped during the backup of his memories, photos and skills. His system is saved "
                                   "in " + saved["file"] + ". Nothing on Jibo was changed. To finish, put Jibo back in "
                                   "RCM mode and run Mod Jibo again (you can skip the backup).")
            print("BEEP_STAGE install", flush=True)  # BEep's time left stops counting down the backup's total
        if saved and not presence.intact():
            print("Jibo was unplugged or restarted since the backup, so BEep reads him again.", flush=True)
            saved = dict(saved, images={})
        result = install_5x1(api, FastJibo(api, port), wifi, saved, system, services)
    finally:
        presence.stop()
        wifi = None
    return dict(result, **backup_summary(saved))


def backup_request(request):
    """Mod Jibo's backup choice: "personal", or a full backup ("full" or true, as before)."""
    return {"skills": True, "personal": request.get("backup") == "personal", "version": request.get("version")}


def backup_summary(saved):
    return {"backup_folder": saved["folder"] if saved else None, "backup_file": saved and saved.get("file"),
            "backup_bytes": saved and saved.get("bytes"), "backup_full_bytes": saved and saved.get("full_bytes")}


# -- Mod Jibo: 5x1 over USB (toolkit jibo_bench) ------------------------------------------------------

BEAKER = "https://joap.5x1.com"  # 5x1's update server; Jibo asks it the same question for his own updates
LAYOUT = ("This Jibo's storage isn't laid out like the Jibos BEep knows, so BEep won't install 5x1 on him. "
          "Nothing on Jibo was changed.")
PARTWAY = ("BEep stopped partway through changing Jibo's storage. Don't start him yet: put him back in RCM mode and run "
           "Mod Jibo again on this same computer, which kept what it needs to put that right.\n\nDetails: ")
UNDO_PARTWAY = ("BEep was putting back what an earlier step left half-changed on Jibo, and didn't finish. Don't start him yet: "
                "put him back in RCM mode and do this step again on this same computer.\n\nDetails: ")
SETTINGS_PARTWAY = ("BEep stopped partway through saving Jibo's settings. Don't start him yet: put him back in RCM mode and "
                    "do this step again on this same computer.\n\nDetails: ")
SETTINGS_DAMAGED = ("Jibo's settings are only partly saved, probably by a step that stopped partway. If that was on another "
                    "computer, run the same step again there: that computer kept what it needs to put them right. If not, "
                    "keep him turned off and ask for help on the Jibo Revival forum. Nothing on Jibo was changed.\n\n"
                    "Details: ")
UNSAFE_REPAIR = ("The list of files on Jibo's storage is damaged, and BEep can't repair it without risking his memories, "
                 "photos or calibration, so it didn't try. Nothing was repaired or installed. Keep him turned off, keep "
                 "every backup you have of him, and ask for help on the Jibo Revival forum.")
NO_SETUP = ("Mod Jibo leaves Jibo in 5x1's setup screens, and the USB program BEep started on him can't put them on. "
            "Nothing on Jibo was changed. Update BEep, put Jibo back in RCM mode and try again.")
NO_SETUP_SLOW = ("Mod Jibo leaves Jibo in 5x1's setup screens. In slow mode BEep can only put them on from a full backup "
                 "made in the same run. Nothing on Jibo was changed. Run Mod Jibo again and choose Full backup.")


def say(line):
    print(line, flush=True)


def _https():
    import ssl
    try:
        import certifi  # the frozen helper has no system CA store on Windows/macOS
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def offer(subsystem, base=None):
    """BEaker's newest full package for a subsystem: the answer Jibo's own update check gets (filter fcs)."""
    import urllib.parse
    import urllib.request
    base = base or BEAKER
    request = urllib.request.Request(
        base + "/", data=json.dumps({"subsystem": subsystem, "fromVersion": "0.0.0", "filter": "fcs"}).encode(),
        headers={"X-Amz-Target": "Update_20160301.GetUpdateFrom", "Content-Type": "application/x-amz-json-1.1",
                 "User-Agent": "BEep"})  # 5x1's front door refuses Python's default agent
    try:
        with urllib.request.urlopen(request, timeout=60, context=_https()) as response:
            found = json.loads(response.read())
    except Exception as exc:
        raise RuntimeError("BEep couldn't reach 5x1's update server. Check this computer's internet connection and try "
                           "again. Nothing on Jibo was changed.\n\nDetails: " + str(exc)) from exc
    sha1, sha256 = str(found.get("shaHash") or "").lower(), str(found.get("sha256") or "").lower()
    path, length = urllib.parse.urlparse(str(found.get("url") or "")).path, found.get("length")
    if not (re.fullmatch(r"[0-9a-f]{40}", sha1) and re.fullmatch(r"([0-9a-f]{64})?", sha256)
            and re.fullmatch(r"/packages/" + sha1 + r"/[A-Za-z0-9._-]+\.tar", path)
            and isinstance(length, int) and length > 0):
        raise RuntimeError("5x1's update server sent something BEep doesn't understand for " + subsystem +
                           ". Nothing on Jibo was changed. Update BEep and try again.")
    return {"subsystem": subsystem, "version": found.get("toVersion"), "path": path, "sha1": sha1,
            "sha256": sha256, "length": length, "base": base}


def bench_packages(api):
    """BEnch as a whole: 5x1's system (os) and services, downloaded and checked."""
    return (fetch_package(offer("os"), packages_folder(api), "5x1's system"),
            fetch_package(offer("services"), packages_folder(api), "5x1's services"))


def packages_folder(api):
    return api.BACKUP_ROOT / "5x1-packages"


def _package_ok(path, item):
    if not path.is_file() or path.stat().st_size != item["length"]:
        return False
    one, two = hashlib.sha1(), hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            one.update(block)
            two.update(block)
    return one.hexdigest() == item["sha1"] and two.hexdigest() == (item["sha256"] or two.hexdigest())  # SHA-256 when signed


def fetch_package(item, folder, label):
    """Download a package BEaker offered (kept between runs) and check its size, SHA-1 and SHA-256."""
    import urllib.request
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / (item["sha1"][:12] + "-" + item["path"].rsplit("/", 1)[1])
    if _package_ok(target, item):
        return target
    partial = target.with_name(target.name + ".part")
    try:
        request = urllib.request.Request(item["base"] + item["path"], headers={"User-Agent": "BEep"})
        with urllib.request.urlopen(request, timeout=60, context=_https()) as response, partial.open("wb") as out:
            done, shown = 0, -1
            for block in iter(lambda: response.read(1 << 20), b""):
                out.write(block)
                done += len(block)
                if done * 10 // item["length"] != shown:
                    shown = done * 10 // item["length"]
                    say("Downloading {}: {}%".format(label, min(100, shown * 10)))
    except Exception as exc:
        partial.unlink(missing_ok=True)
        raise RuntimeError("BEep couldn't download " + label + ". Check this computer's internet connection and try "
                           "again. Nothing on Jibo was changed.\n\nDetails: " + str(exc)) from exc
    if not _package_ok(partial, item):
        partial.unlink(missing_ok=True)
        raise RuntimeError(label[0].upper() + label[1:] + " didn't download correctly. Try again. Nothing on Jibo was changed.")
    partial.replace(target)
    return target


def block_mailbox(port, listing, dfu_util):
    """The RAM loader's block mailbox (one device per partition), or None when this loader has none."""
    try:
        import jibo_block_rpc
    except ImportError:  # a toolkit from before the mailbox
        return None
    if not jibo_block_rpc.available(listing):
        return None
    transport = jibo_block_rpc.DfuUtil(port, dfu_util)
    return lambda name: jibo_block_rpc.BlockRpc(transport, name)


def read_partition(device, size, path):
    with Path(path).open("wb") as out:
        for offset in range(0, size, 16 << 20):
            out.write(device.read(offset, min(16 << 20, size - offset)))
            say(progress_line("Read", min(offset + (16 << 20), size), size))
    return Path(path)


class FastJibo:
    """Jibo in the RAM loader. With its block mailbox every write is changed blocks; an older loader can only
    write whole partitions, so the system, services and var are written whole (each read back) and BEam can't
    be added."""
    slow = False

    def __init__(self, api, port):
        self.api, self.port, self.dfu_util, self.state = api, port, api.tool("dfu-util"), None
        _, _, self.tag, listing = api._dfu_context(port, self.dfu_util, include_output=True)
        self.sizes = {name: item.get("size_bytes") for name, item in api.available_backup_partitions(port)[2].items()}
        self.blocks = block_mailbox(port, listing, self.dfu_util)
        self.fast = fast_reader(api, port)

    def unique(self):
        return self.api._has_unique_device_tag(self.tag)

    def device(self, name):
        if not self.blocks:
            return None
        return FastWrites(self.blocks(name), self.fast, self.port) if self.fast else self.blocks(name)

    def read_var(self, directory):
        if self.blocks:
            return read_partition(self.device("var"), self.sizes["var"], Path(directory) / "var.img")
        self.state = self.api._prepare_current_and_baseline(self.dfu_util, self.port, self.tag, directory)
        return Path(self.state["before"])

    def local_copy(self, name, directory):
        """All of name over the fast read into a local image, as read(offset, length); None when the fast read can't
        serve it. Looking through skills piece by piece is ~3.4k requests at ~0.2 s each (cand4's loader); one whole
        read is ~6 min. shortcut: always read whole, revisit once a loader without that per-request cost ships."""
        import jibo_bench
        if not self.fast or name not in getattr(self.fast, "PARTITIONS", ()):
            return None
        size, path = self.sizes[name] // self.fast.BLOCK * self.fast.BLOCK, Path(directory) / (name + "-copy.img")
        say("Reading all of Jibo's {} ({} MiB) first: quicker than looking through it piece by piece…".format(
            name, size >> 20))
        with path.open("wb") as out:
            jibo_bench._sparse(out)
            out.truncate(size)

            def sink(kind, offset, value):
                if kind == "data":  # zero chunks stay holes
                    out.seek(offset)
                    out.write(value)
            try:
                self.fast.read_partition(self.port, name, 0, size // self.fast.BLOCK, sink, progress=_progress(size, "Read"))
            except self.fast.FastReadUnavailable:  # said before anything was sent
                return None
        return jibo_bench.FileSource(path)

    def system(self, slot):
        return self.device(slot)  # None without the mailbox: a whole slot isn't read just to pick the write order

    def write(self, name, image, label):
        import jibo_bench
        if self.fast and name in getattr(self.fast, "WRITE_PARTITIONS", ()):  # never recovery
            try:
                return fast_write(self.fast, self.port, name, image, label, self.api.images.sha256_file(image))
            except self.fast.FastReadUnavailable as exc:  # refused before anything was written
                say("The fast USB write can't write " + name + " (" + str(exc) + "), so BEep writes it the regular way.")
        if self.blocks:
            return jibo_bench.install_image(self.device(name), image, log=say, label=label)
        say("This Jibo's USB program writes whole partitions, so BEep writes all of 5x1's " + label + " and reads it back.")
        result = self.api.flash_images({name: str(image)}, port=self.port, confirmation=lambda plan: True)
        if result.get("status") != "verified":
            raise RuntimeError("5x1's " + label + " didn't install: " + str(result.get("status")))
        return result

    def write_var(self, before, edited, directory):
        if self.blocks:
            import jibo_blocks
            return jibo_blocks.write_changed_blocks(self.device("var"), before, edited, directory, log=say)
        digest = self.api.images.sha256_file(before)
        state = self.state or {"before": before, "before_sha256": digest, "baseline": before, "baseline_sha256": digest}
        result = self.api._write_candidate(edited, state["before"], directory, self.port, self.dfu_util,
                                           lambda plan: True, "install 5x1 over USB", state["baseline"],
                                           state["before_sha256"], state["baseline_sha256"])
        if result.get("status") not in ("verified", "unchanged"):
            raise RuntimeError("Jibo's settings were not saved: " + str(result.get("status")))
        return result


def fast_write(fast, port, name, image, label, digest):
    """The whole image over the fast bulk write. Jibo's SHA-256 of what he wrote and a fast read back of the
    partition both have to match the image."""
    image = Path(image)
    count = image.stat().st_size // fast.BLOCK
    say("Writing 5x1's {} ({} MiB)…".format(label, image.stat().st_size >> 20))
    with image.open("rb") as source:
        if fast.write_partition(port, name, 0, count, source, progress=_progress(count * fast.BLOCK, "Wrote")) != digest:
            raise RuntimeError("Jibo's " + name + " didn't receive 5x1's " + label + " intact.")
    say("Checking the new " + label + "…")
    if fast.read_partition(port, name, 0, count, lambda *_: None, progress=_progress(count * fast.BLOCK, "Checked")) != digest:
        raise RuntimeError("Jibo's " + name + " didn't read back as written.")
    return {"status": "verified"}


class FastWrites:
    """A block mailbox device whose reads, hash checks and writes go over the fast bulk read and write when the
    loader has them (the mailbox costs ~1 s per request and moves ~0.1-0.5 MB/s). The same checks as the
    mailbox's own: only blocks last read or hashed through this device are written, Jibo's SHA-256 of every
    transfer must equal ours, and callers check every written block again afterwards."""
    write_units = 16384  # jibo_bench._write: 64 MiB per write, so per-request overhead doesn't dominate
    window = 16384  # jibo_bench._differing: 64 MiB per hash check
    gap = 1024  # ...reading through gaps up to 4 MiB (~0.14 s): another request costs ~0.2 s on the robot

    def __init__(self, device, fast, port):
        self.device, self.fast, self.port = device, fast, port

    def __getattr__(self, name):
        return getattr(self.device, name)

    def _blocks(self, first, end):
        """4 KiB blocks [first, end) over the fast read, each one's hash recorded in seen like the mailbox does
        (so later writes keep their check); None when the fast read can't serve them."""
        device, size = self.device, 4096
        if not self.fast or device.partition not in getattr(self.fast, "PARTITIONS", ()):
            return None
        base, data = first * size, bytearray((end - first) * size)

        def sink(kind, at, chunk):
            if kind == "data":  # "zero" ranges are already zero
                data[at - base:at - base + len(chunk)] = chunk
        try:
            self.fast.read_partition(self.port, device.partition, base // self.fast.BLOCK,
                                     len(data) // self.fast.BLOCK, sink, progress=_progress(len(data)))  # callers say the progress
        except self.fast.FastReadUnavailable:
            return None
        device.seen.update((first + i, hashlib.sha256(data[i * size:(i + 1) * size]).digest()) for i in range(end - first))
        return data

    def read(self, offset, length):
        first, end = offset // 4096, -(-(offset + length) // 4096)
        data = self._blocks(first, end) if offset >= 0 and length > 0 else None
        if data is None:
            return self.device.read(offset, length)
        return bytes(data[offset - first * 4096:offset - first * 4096 + length])

    def hashes(self, offset, count):
        """Jibo's blocks hashed here from a fast read (whose SHA-256 Jibo computed too)."""
        first = offset // 4096
        data = self._blocks(first, first + count) if offset % 4096 == 0 and offset >= 0 and count > 0 else None
        if data is None:
            return self.device.hashes(offset, count)
        return [self.device.seen[block] for block in range(first, first + count)]

    def write(self, offset, data):
        device, size = self.device, 4096
        first, count = offset // size, len(data) // size
        if not self.fast or not data or offset % size or len(data) % size or \
                device.partition not in getattr(self.fast, "WRITE_PARTITIONS", ()):
            return device.write(offset, data)
        expected = [device.seen.get(block) for block in range(first, first + count)]
        if None in expected:
            return device.write(offset, data)  # the mailbox refuses it with its own reason
        # No hash round trips here: every caller hashed these blocks just before (seen) and checks all written
        # blocks again afterwards (install_image, apply_edit, var, tidy).
        try:
            written = self.fast.write_partition(self.port, device.partition, offset // self.fast.BLOCK,
                                                len(data) // self.fast.BLOCK, io.BytesIO(data))
        except self.fast.FastReadUnavailable:  # refused before anything was written
            self.fast = None
            return device.write(offset, data)
        if written != hashlib.sha256(data).hexdigest():
            raise RuntimeError("Jibo's {} didn't receive the write intact.".format(device.partition))
        device.seen.update((first + i, hashlib.sha256(data[i * size:(i + 1) * size]).digest()) for i in range(count))


class SlowJibo:
    """Jibo in RCM, raw eMMC through ShofEL (slow mode): no hashes on the robot, so they come from reads."""
    slow = True

    def __init__(self, api, emmc, layout):
        self.emmc, self.layout, self.tag = emmc, layout, emmc.device_tag
        self.sizes = {name: item["size_bytes"] for name, item in layout.items()}

    def unique(self):
        return True  # the tag is his Tegra chip ID

    def device(self, name):
        import jibo_bench
        part = copy.copy(self.emmc)
        part.base_sector = self.layout[name]["first_lba"]
        device = jibo_bench.ReadHashes(part)
        device.partition = name
        return device

    def read_var(self, directory):
        var = self.layout["var"]
        return self.emmc.read_to_file(var["first_lba"], var["size_bytes"] // 512, Path(directory) / "var.img",
                                      "Reading var in slow mode")

    def system(self, slot):
        return self.device(slot)

    def write(self, name, image, label):
        import jibo_bench
        return jibo_bench.install_image(self.device(name), image, log=say, label=label)

    def write_var(self, before, edited, directory):
        import jibo_blocks
        return jibo_blocks.write_changed_blocks(self.device("var").device, before, edited, directory, log=say)


MOD_SPACE = 14 * 10 ** 9


def unfinished(directory):
    """The records of changes to Jibo's storage that started and weren't finished (toolkit jibo_blocks.replace_blocks)."""
    return list(Path(directory).rglob("rollback-blocks.json"))


def drop_working_copies(directory):
    """Delete a Mod Jibo folder, but keep the originals of blocks that may already have been changed on Jibo."""
    records = unfinished(directory)
    if not records:
        shutil.rmtree(directory, ignore_errors=True)
    elif all('"new"' in record.read_text() for record in records):  # up to 2.3.3, undoing needs the images beside it
        for path in Path(directory).rglob("*"):
            if path.is_file() and not path.name.startswith("rollback-blocks."):
                path.unlink()


def undo_stopped(api, jibo):
    """Put back what a step that stopped partway on this computer had changed on this Jibo, newest first. A record
    that doesn't fit him (another Jibo, or he has started since) is left alone; the check before an edit then finds
    any damage."""
    records = [record for kind in ("mod-jibo", "restore", "var-edit", "slow-edit") for folder in api.BACKUP_ROOT.glob(kind + "-*")
               for record in unfinished(folder)]
    for record in sorted(records, key=lambda path: path.stat().st_mtime, reverse=True):
        import jibo_bench
        try:
            name = json.loads(record.read_text()).get("partition")
        except (OSError, ValueError):
            continue
        name = name or (record.parent.name if record.parent.name in jibo.sizes else "var")  # up to 2.3.3: not in the record
        device = jibo.device(name)
        try:
            if device is None or not jibo_bench.undo(device, record.parent, say):
                continue
        except Exception as exc:
            raise RuntimeError(UNDO_PARTWAY + str(exc)) from exc
        record.unlink()
        folder = api.BACKUP_ROOT / record.relative_to(api.BACKUP_ROOT).parts[0]
        if not unfinished(folder):
            shutil.rmtree(folder, ignore_errors=True)


def make_room(api, anyway=False):
    """Before Mod Jibo: clear what tries that never got to delete theirs left behind, then check the free space."""
    for directory in api.BACKUP_ROOT.glob("mod-jibo-*"):
        newest = max(p.lstat().st_mtime for p in [directory, *directory.rglob("*")])
        if time.time() - newest > 3600:  # newer could be a second BEep at work on another Jibo
            drop_working_copies(directory)
    free = shutil.disk_usage(api.BACKUP_ROOT.parent).free
    if free < MOD_SPACE and not anyway:
        raise LowSpace("This computer has {:.1f} GB free, and Mod Jibo may need 14 GB or more. Nothing on Jibo was "
                       "changed. Free up some space, then try again.".format(free / 1e9))


def install_5x1(api, jibo, wifi, saved, system, services):
    """_install_5x1 in its own working folder, which goes again if it stops before anything was written to Jibo."""
    directory = Path(api._new_operation_dir(None, "mod-jibo"))
    try:
        return _install_5x1(api, jibo, wifi, saved, system, services, directory)
    except BaseException as exc:
        drop_working_copies(directory)
        if unfinished(directory) and isinstance(exc, Exception) and not str(exc).startswith(PARTWAY):
            raise RuntimeError(PARTWAY + str(exc)) from exc
        raise


def _install_5x1(api, jibo, wifi, saved, system, services, directory):
    """After the backup: one var edit (mode, Wi-Fi, BEaker), BEam (every robot, when it can be written as changed blocks), BEnch's system
    and services built locally, then the writes: BEam, the system into both root slots (the one he probably boots
    last), services, var last. Nothing is written until every download, image and check is done. Backup images
    replace reads only while still valid (same robot, unchanged file).

    Both slots get the same system, like the factory flash and the state Jibo's own updater ends in (it copies
    the new slot over the old one). The slot choice (U-Boot's activeroot) lives in eMMC boot1, which the USB
    loader can't reach, so it isn't changed: whichever slot he boots holds the new system."""
    import jibo_bench as bench
    if not jibo.sizes.get("rootfsA") or jibo.sizes.get("rootfsA") != jibo.sizes.get("rootfsB") or \
            not jibo.sizes.get("services") or not jibo.sizes.get("var"):
        raise RuntimeError(LAYOUT)
    copies_before = set(api.BACKUP_ROOT.glob("var-backup-*")) if api.BACKUP_ROOT.is_dir() else set()
    images, checked = (saved or {}).get("images") or {}, {}

    def reference(name):
        """The backup's copy of a partition as read(offset, length), or None to read Jibo instead."""
        if name not in checked:
            item = images.get(name)
            checked[name] = bool(item) and item["device_tag"] == jibo.tag and jibo.unique() and \
                backup_unchanged(api, item, name)
            if item and not checked[name]:
                say("The backup of " + name + " doesn't match this Jibo any more, so BEep reads him instead.")
        return backup_source(images[name], name) if checked[name] else None

    if reference("var"):
        say("Using the backup BEep just made as the copy of var to edit.")
    before = backup_file(images["var"], "var", directory) if reference("var") else jibo.read_var(directory)
    edited = directory / "edited-var.img"
    say("Setting Jibo's mode, Wi-Fi network and update server…")
    with readable_settings(api):
        var = bench.edit_var(before, edited, wifi["ssid"], wifi["password"], wifi["open"])
    say("Mode: " + var["previous_mode"] + " → " + var["mode"])
    if var.get("phoenix_hosts_removed"):
        say("Took Phoenix's server names out of Jibo's hosts file.")
    order = bench.write_order({slot: reference(slot) or jibo.system(slot) for slot in bench.SLOTS})
    # BEam goes on over USB like BEnch, for every robot, replacing every skill folder (stock's, Phoenix's or any
    # other). Every robot ends in oobe mode and needs BEam's setup skill, so without a way to write only changed
    # blocks into the skills partition (old loader, or slow mode with no backup to edit) he is refused.
    beam, shared = {}, []
    can_beam = jibo.device("skills") is not None and not (jibo.slow and not reference("skills"))
    if var["oobe"] and not can_beam:
        raise RuntimeError(NO_SETUP if jibo.device("skills") is None else NO_SETUP_SLOW)
    if can_beam:
        beam = {name: fetch_package(offer(name), packages_folder(api), "5x1's " + name) for name in bench.BEAM}
    say("Building 5x1's system…")
    system_image = bench.build_image(system, directory / "system.img", directory / "build", size=jibo.sizes["rootfsA"],
                                     label="rootfs", inode_ratio=16384)
    say("Building 5x1's services…")
    image = bench.build_image(services, directory / "services.img", directory / "build", size=jibo.sizes["services"])
    if beam:  # first: it can still refuse (a partition that wasn't shut down cleanly) before anything is written
        say("Adding 5x1's skills and setup screens…")
        skills = reference("skills") or (not jibo.slow and jibo.local_copy("skills", directory)) or None
        shared = edit_healthy(jibo, "skills", directory, skills, lambda source: bench.replace_folders(
            jibo.device("skills"), jibo.sizes["skills"], beam, directory / "skills", reference=source, log=say))
    try:
        for number, slot in enumerate(order, 1):
            say("Installing 5x1's system ({} of 2)…".format(number))
            jibo.write(slot, system_image, "system")
        say("Installing 5x1's services…")
        services_result = jibo.write("services", image, "services")
        say("Saving Jibo's mode, Wi-Fi network and update server…")
        jibo.write_var(before, edited, directory)
    except Exception as exc:
        raise RuntimeError(PARTWAY + str(exc)) from exc
    # Verified: drop the working copies and downloads (the backup, if one was made, stays).
    for folder in [directory, packages_folder(api)] + sorted(set(api.BACKUP_ROOT.glob("var-backup-*")) - copies_before):
        shutil.rmtree(folder, ignore_errors=True)
    return {"status": "installed", "previous_mode": var["previous_mode"], "mode": var["mode"], "oobe": var["oobe"],
            "ssid": wifi["ssid"], "services": services_result.get("status"), "setup_skill": bool(beam) and var["oobe"], "beam": bool(beam),
            "check_files": shared}


def edit_healthy(jibo, name, directory, source, edit, keep=True):
    """edit(source) on a partition whose filesystem e2fsck finds right, repairing it first when it isn't. source: a
    whole copy of it, or None to read Jibo. Returns his files that may hold another file's data (see tidy)."""
    import jibo_bench as bench
    try:
        edit(source)
        return []
    except bench.Damaged:  # raised before anything was written
        copy, shared = tidy(jibo, name, directory, source, keep)
        edit(bench.FileSource(copy))
        return shared


def his_files(image, name):
    """{path: everything but its time} of the files a personal backup would save from this partition's image."""
    import jibo_files
    found = {}

    def add(entry, chunks=()):
        digest = hashlib.sha256()
        for chunk in chunks:
            digest.update(chunk)
        found[entry["path"]] = dict(entry, mtime=None, sha256=digest.hexdigest())
    roots = jibo_files.personal_roots()["skills" if name == "skills" else "rootfs"]
    jibo_files.capture(jibo_files.bench.FileSource(image).read, Path(image).stat().st_size, roots, add, log=lambda line: None)
    return found


def tidy(jibo, name, directory, source=None, keep=True):
    """name's filesystem wasn't shut down cleanly (RCM cuts his power) or is damaged (up to BEep 2.3.3, a Mod run after
    one that stopped partway): let e2fsck replay its journal and repair it on a copy, make sure his own files came
    through unchanged (keep), write the blocks that changed and read them back. Returns the tidy copy, which now
    matches Jibo, and those of his files that shared space with another file: they read the same before and after the
    repair, but either file may have been written over the other before it. source: a whole copy, read instead of Jibo."""
    import struct
    import jibo_bench as bench
    import jibo_blocks
    import jibo_images
    device, size = jibo.device(name), jibo.sizes[name]
    raw, copy, step = directory / (name + "-raw.img"), directory / (name + "-tidy.img"), 64 << 20
    size -= size % bench.BLOCK  # the tail after the last whole 4 KiB block isn't part of the filesystem
    say("Jibo's {} partition needs tidying up first, so BEep goes through all of it ({} MiB)…".format(name, size >> 20))
    images = [copy] if source else [raw, copy]
    for image in images:  # both written here: no GNU cp on Windows/macOS
        with image.open("wb") as out:
            bench._sparse(out)  # otherwise Windows gives each of them the partition's full ~11 GB
            out.truncate(size)
    for offset in range(0, size, step):
        chunk = (source or device).read(offset, min(step, size - offset))
        if chunk != bytes(len(chunk)):  # keep the copies sparse
            for image in images:
                with image.open("r+b") as out:
                    out.seek(offset)
                    out.write(chunk)
        say(progress_line("Read", offset + len(chunk), size))
    source = source or bench.FileSource(raw)

    def e2fsck(*options):
        run = subprocess.run([shutil.which("e2fsck"), *options, jibo_images._host_path(copy)], capture_output=True,
                             text=True, errors="replace", timeout=3600)
        return run.returncode, run.stdout
    unreadable = (bench.BenchError, struct.error, IndexError, ValueError, RecursionError)
    e2fsck("-y", "-E", "journal_only")  # his newest changes may still be in the journal; what's left is for the checks below
    try:
        before = his_files(copy, name) if keep else None
    except unreadable as exc:
        raise RuntimeError(UNSAFE_REPAIR + "\n\nDetails: " + str(exc)) from exc
    code, report = e2fsck("-f", "-p")
    if code not in (0, 1):
        code, report = e2fsck("-f", "-y")
    jibo_images._check_ext4(copy)
    if keep and his_files(copy, name) != before:
        raise RuntimeError(UNSAFE_REPAIR)
    shared = sorted({path for path in re.findall(r"^File (/.*?) \(inode #", report, re.M) if path in (before or ())})
    changed, originals = [], {0: source.read(0, bench.BLOCK)}
    with copy.open("rb") as b:
        for offset in range(0, size, step):
            y = b.read(step)
            x = source.read(offset, len(y))
            for i in range(0, len(x), bench.BLOCK) if x != y else ():
                if x[i:i + bench.BLOCK] != y[i:i + bench.BLOCK]:
                    changed.append((offset + i) // bench.BLOCK)
                    originals[changed[-1]] = x[i:i + bench.BLOCK]
    # Jibo must still hold what was read (also lets the mailbox write these blocks)
    if bench._differing(device, originals, originals.__getitem__, say):
        raise RuntimeError("Jibo's {} partition doesn't match what BEep read, so nothing was written. "
                           "Run this step again.".format(name))
    if changed:
        say("Writing the tidied {} KiB…".format(len(changed) * bench.BLOCK >> 10))
        work = directory / ("tidy-" + name)
        work.mkdir(exist_ok=True)
        stream, new = bench._image_units(copy)
        with stream:
            jibo_blocks.replace_blocks(device, changed, originals.__getitem__, new, work, say, name)
            if bench._differing(device, changed, new, say):
                raise RuntimeError("Jibo's {} partition didn't read back as tidied.".format(name))
        jibo_blocks.finished(work)
    raw.unlink(missing_ok=True)
    if shared:
        say("Some of his files shared space with other files, so have a look at them: " + ", ".join(shared))
    return copy, shared


# -- Restoring a personal backup ----------------------------------------------------------------------------

OTHER_ROBOT = ("This backup was made from a different Jibo (or BEep can't tell which Jibo this is), so BEep won't put it "
               "on him. Nothing on Jibo was changed.")
NO_MAILBOX = ("The USB program BEep started on this Jibo can't put files back without rewriting his whole storage, "
              "so BEep won't restore this backup with it. Nothing on Jibo was changed. Update BEep and try again.")


def restore(api, request, jibo=None):
    """Put a personal backup back on the Jibo it was made from (same eMMC CID): his files into their partitions
    (each saved folder recreated exactly as saved, nothing else touched), then var, all as changed blocks checked
    before and read back after. Everything is checked before the first write."""
    import jibo_files
    import jibo_j5b
    reader = jibo_j5b.Reader(request.get("file") or "")
    if not reader.file_sets:
        raise RuntimeError("This is a full backup; restore it with the DFU Mod Toolkit's Restore. Nothing on Jibo was changed.")
    jibo = jibo or FastJibo(api, robot(api))
    if reader.metadata.get("device_tag") != jibo.tag or not jibo.unique():
        raise RuntimeError(OTHER_ROBOT)
    if reader.partitions["var"]["size"] != jibo.sizes.get("var") or \
            any(jibo.device(name) is None for name in reader.file_sets):
        raise RuntimeError(NO_MAILBOX if jibo.device("skills") is None else LAYOUT)
    say("Checking the backup…")
    if not reader.verify("var") or not all(reader.verify_files(name) for name in reader.file_sets):
        raise RuntimeError("This backup is damaged, so BEep won't put it on Jibo. Nothing on Jibo was changed.")
    directory = Path(api._new_operation_dir(None, "restore"))
    edited = directory / "backup-var.img"
    reader.expand("var", edited)
    undo_stopped(api, jibo)
    before = jibo.read_var(directory)
    try:
        for name, file_set in reader.file_sets.items():
            say("Putting his files back on " + name + "…")
            source = None if jibo.slow else jibo.local_copy(name, directory)
            edit_healthy(jibo, name, directory, source, lambda source: jibo_files.restore(
                jibo.device(name), jibo.sizes[name], file_set, reader.file_chunks, directory / name, log=say,
                reference=source), keep=False)  # the backup's files replace his, whatever state they are in
        say("Putting his settings back…")
        jibo.write_var(before, edited, directory)
    except Exception as exc:
        raise RuntimeError("The restore didn't finish. Don't start Jibo yet: put him back in RCM mode and restore again on "
                           "this same computer.\n\nDetails: " + str(exc)) from exc
    shutil.rmtree(directory, ignore_errors=True)
    return {"status": "restored", "file": str(reader.path),
            "files": sum(e["type"] == "file" for s in reader.file_sets.values() for e in s["entries"])}


# -- Slow mode: no RAM loader; raw eMMC through ShofEL's emmc_server while Jibo stays in RCM --------------

def slow_emmc(api):
    import jibo_blocks
    import jibo_updates
    emmc = jibo_blocks.ShofelEmmc(api)
    return emmc, emmc.layout(jibo_updates)


def slow_backup(api, request, emmc=None, layout=None):
    """The same partitions, system first, read straight from eMMC into the same kind of .j5b."""
    if emmc is None:
        emmc, layout = slow_emmc(api)

    def stage(writer, names, work):
        Path(work).mkdir(parents=True, exist_ok=True)
        found = None
        for name in names:
            extent, image = layout[name], Path(work) / (name + ".img")
            emmc.read_to_file(extent["first_lba"], extent["size_bytes"] // 512, image, "Reading {} in slow mode".format(name))
            found = _pack(api, writer, name, image) or found
            image.unlink()
        return found
    names = ("rootfsA", "rootfsB", "services", "var", "skills")
    jibo = SlowJibo(api, emmc, layout)  # his files: only metadata and those files' sectors, straight from eMMC
    return save_backup(api, emmc.device_tag, {name: layout[name] for name in names}, request, stage,
                       lambda name, work: nullcontext(jibo.device(name).read))


def var_edit(api, jibo, change):
    """int-developer's and Wi-Fi's var step: read var, edit a copy, then write only the changed 4 KiB blocks, checked
    first and read back after, so a stop partway is put right by the next try (undo_stopped)."""
    undo_stopped(api, jibo)
    directory = Path(api._new_operation_dir(prefix="var-edit"))
    before, edited = jibo.read_var(directory), directory / "edited-var.img"
    try:
        with readable_settings(api):
            details = change(Path(before), edited, directory)
        result = jibo.write_var(before, edited, directory)
    except Exception as exc:
        drop_working_copies(directory)
        if unfinished(directory):
            raise RuntimeError(SETTINGS_PARTWAY + str(exc)) from exc
        raise
    shutil.rmtree(directory, ignore_errors=True)
    return dict(details, status=result["status"], blocks_written=result["blocks"])


def _int_developer_change(api):
    def change(source, edited, directory):
        mode_image = directory / "mode-var.img"
        previous = api.images.edit_mode(source, mode_image, MODE)["previous_mode"]
        api.images.edit_boot_network_status(mode_image, edited, "install")
        mode_image.unlink()
        return {"previous_mode": previous, "mode": MODE, "wifi_screen": True}
    return change


def _wifi_change(api, wifi):
    def change(source, edited, directory):
        edit = api.images.edit_wifi(source, edited, wifi["ssid"], wifi["password"], wifi["open"], compact=True)
        return {"ssid": wifi["ssid"],
                "startup_fixed": bool(edit["rtm2_wifi_startup_adjusted"] or edit["wifi_server_check_hook_added"])}
    return change


def slow(api, command, request):
    if command == "backup":
        return slow_backup(api, request)
    if command == "int-developer":
        emmc, layout = slow_emmc(api)
        return var_edit(api, SlowJibo(api, emmc, layout), _int_developer_change(api))
    if command == "restore":
        emmc, layout = slow_emmc(api)
        return restore(api, request, SlowJibo(api, emmc, layout))
    wifi = wifi_request(request)
    request.pop("password", None)
    if command == "wifi":
        emmc, layout = slow_emmc(api)
        return var_edit(api, SlowJibo(api, emmc, layout), _wifi_change(api, wifi))
    emmc, layout = slow_emmc(api)  # mod: one chip for the backup and the writes
    system, services = bench_packages(api)
    undo_stopped(api, SlowJibo(api, emmc, layout))
    saved = slow_backup(api, backup_request(request), emmc, layout) if request.get("backup") else None
    if saved and saved["skills"] == "stopped":
        raise RuntimeError("Stopped during the backup of his memories, photos and skills. His system is saved in " +
                           saved["file"] + ". Nothing on Jibo was changed.")
    result = install_5x1(api, SlowJibo(api, emmc, layout), wifi, saved, system, services)
    return dict(result, **backup_summary(saved))


def self_check(api):
    report = {}
    for name, args in (("dfu-util", ("--version",)), ("shofel2_t124", ("--dfu-stage-capability",)),
                       ("debugfs", ("-V",)), ("e2fsck", ("-V",)), ("mke2fs", ("-V",))):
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
    import jibo_bench  # Mod Jibo's USB install of 5x1
    report["mod_jibo"] = jibo_bench.BLOCK == jibo_blocks.BLOCK
    import jibo_images
    report["wifi_screen_files"] = len(jibo_images.boot_network_status_assets())
    import jibo_j5b  # backups
    report["j5b_format"] = jibo_j5b.VERSION[0]
    import jibo_files  # personal backups
    report["personal_backup"] = "skills" in jibo_files.personal_roots()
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
        elif command in ("int-developer", "backup", "wifi", "mod", "restore", "self-check"):
            if usb_helper_needed() and command != "self-check":
                raise RuntimeError("Install the USB driver first.")
            import jibo_dfu as api
            api.calibration_service.CALIBRATION_SHARING_AVAILABLE = False  # BEep never shares robot data
            request = {} if command == "self-check" else json.loads(sys.stdin.readline() or "{}")
            listen_for_stop(sys.stdin)
            if command == "mod":
                make_room(api, request.get("low_space"))
            if request.get("slow"):
                result = slow(api, command, request)
            else:
                result = {"int-developer": int_developer, "backup": backup, "wifi": wifi, "mod": mod, "restore": restore,
                          "self-check": lambda api, request: self_check(api)}[command](api, request)
            result.pop("images", None)
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except LowSpace as exc:
        print("BEEP_RESULT " + json.dumps({"ok": False, "low_space": True, "error": str(exc)}), flush=True)
        return 1
    except LoaderFailed as exc:
        print("BEEP_RESULT " + json.dumps({"ok": False, "slow_mode": True, "error": BACK_PORT + explain(exc)}), flush=True)
        return 1
    except Exception as exc:  # the toolkit's messages are written for people; pass them on
        print("BEEP_RESULT " + json.dumps({"ok": False, "error": explain(exc)}), flush=True)
        return 1
    print("BEEP_RESULT " + json.dumps(dict(result, ok=True)), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
