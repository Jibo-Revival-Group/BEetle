"""BEep's USB helper: the DFU Mod Toolkit's own code (copied into dfu/toolkit at build time),
run as a separate program so the app itself never needs administrator rights.

  beep_dfu.py status          one JSON line: {"robots": [{"port", "state"}], "usb_helper_needed": bool}
  beep_dfu.py int-developer   RCM -> DFU if needed, set int-developer and install the boot-screen Wi-Fi/IP
                              status. No backup is kept (a var copy made for the write is deleted after it verifies).
  beep_dfu.py backup          RCM -> DFU if needed, then back up every partition to ~/Jibo-Backups.
  beep_dfu.py wifi            RCM -> DFU if needed, then save a Wi-Fi network like the toolkit's Configure Wi-Fi.
                              Reads {"ssid", "password", "open"} as JSON on stdin (never on the command line).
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
from pathlib import Path

HERE = Path(getattr(sys, "_MEIPASS", None) or Path(__file__).resolve().parent / "toolkit")
EXE = ".exe" if sys.platform == "win32" else ""
LIBUSB = HERE / "lib" / {"win32": "libusb-1.0.dll", "darwin": "libusb-1.0.dylib"}.get(sys.platform, "libusb-1.0.so.0")
USBDK_MSI = HERE / "windows" / "UsbDk_x64.msi"
MODE = "int-developer"


def configure():
    sys.path.insert(0, str(HERE))
    os.environ["PATH"] = str(HERE / "tools") + os.pathsep + os.environ.get("PATH", "")
    if LIBUSB.is_file():
        os.environ["JIBO_LIBUSB"] = str(LIBUSB)
    if sys.platform == "win32":
        os.environ.setdefault("CYGWIN", "nodosfilewarning")  # the bundled Cygwin debugfs/e2fsck
        # keep dfu-util, ShofEL and debugfs from flashing console windows
        original = subprocess.Popen.__init__

        def init(self, *args, **kwargs):
            kwargs.setdefault("creationflags", 0x08000000)  # CREATE_NO_WINDOW
            original(self, *args, **kwargs)
        subprocess.Popen.__init__ = init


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
    return api.enter_shofel_dfu(found[0]["port"], confirm_meerkat_rev02=True)["port"]


def int_developer(api):
    """int-developer plus the boot-screen Wi-Fi/IP status with one var read, one write and one readback.
    The status needs a whole-var edit anyway, so var is read first, before any other request in this DFU
    session: after the old quick mode write (a file request) Jibo's loader could stall reading var."""
    port, images, yes = robot(api), api.images, lambda plan: True
    dfu_util = api.tool("dfu-util")
    _, _, device_tag = api._dfu_context(port, dfu_util)
    copies_before = set(api.BACKUP_ROOT.glob("var-backup-*")) if api.BACKUP_ROOT.is_dir() else set()
    directory, state = api._new_operation_dir(None, "int-developer"), None
    operation = "set mode to " + MODE + " and install the boot-screen Wi-Fi/IP status"
    try:
        state = api._prepare_current_and_baseline(dfu_util, port, device_tag, directory)
        mode_image = directory / "mode-var.img"
        previous = images.edit_mode(state["before"], mode_image, MODE)["previous_mode"]
        print("Mode change: " + previous + " → " + MODE, flush=True)
        print("Adding the Wi-Fi/IP status to Jibo's boot screen…", flush=True)
        images.edit_boot_network_status(mode_image, directory / "edited-var.img", "install")
        mode_image.unlink()
        result = api._write_candidate(directory / "edited-var.img", state["before"], directory, port, dfu_util,
                                      yes, operation, state["baseline"], state["before_sha256"],
                                      state["baseline_sha256"])
    except (api.DfuError, images.ImageError) as exc:
        api._raise_live_operation_error(directory, operation, state, exc)
    if result.get("status") not in ("verified", "unchanged"):
        raise RuntimeError("Jibo was not changed: " + str(result.get("status")))
    # Verified: drop what the write left behind, including the var copy made just for it.
    for folder in [directory] + sorted(set(api.BACKUP_ROOT.glob("var-backup-*")) - copies_before):
        shutil.rmtree(folder, ignore_errors=True)
    return {"status": result["status"], "previous_mode": previous, "mode": MODE, "wifi_screen": True}


def wifi(api, request):
    """The toolkit menu's Configure Wi-Fi: the quick file write (which also applies its Wi-Fi startup fixes),
    or its whole-var write when the loader can't edit this robot's files (that one saves a var backup first)."""
    ssid, open_network = str(request.get("ssid") or ""), bool(request.get("open"))
    password = None if open_network else str(request.get("password") or "")
    port, yes = robot(api), lambda plan: True
    try:
        try:
            result = api.configure_wifi_file_live(ssid, password, open_network, port=port, confirmation=yes, guided=True)
        except api.FileRpcStatusError as exc:
            if exc.status not in (2, 3, 4):  # 2: no wpa_supplicant.conf yet, which only the whole-var write can create
                raise
            print("The quick file write can't edit this robot's Wi-Fi files; using the whole-var write "
                  "(it saves a backup of var first).", flush=True)
            result = api.configure_wifi_live(ssid, password, open_network, port=port, confirmation=yes)
    finally:
        password = request = None
    if result.get("status") not in ("verified", "already current", "unchanged"):
        raise RuntimeError("Wi-Fi was not saved: " + str(result.get("status")))
    return {"status": result["status"], "ssid": ssid,
            "startup_fixed": bool(result.get("rtm2_wifi_startup_adjusted") or result.get("wifi_server_check_hook_added"))}


def backup(api):
    port = robot(api)
    _, _, available = api.available_backup_partitions(port)
    result = api.backup_partitions(tuple(available), port)
    if result.get("status") != "backup complete":
        raise RuntimeError("The backup did not finish: " + str(result.get("message") or result.get("status")))
    return {"status": result["status"], "folder": str(Path(result["manifest"]).parent)}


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
        elif command in ("int-developer", "backup", "wifi", "self-check"):
            if usb_helper_needed() and command != "self-check":
                raise RuntimeError("Install the USB driver first.")
            import jibo_dfu as api
            api.calibration_service.CALIBRATION_SHARING_AVAILABLE = False  # BEep never shares robot data
            if command == "wifi":
                result = wifi(api, json.loads(sys.stdin.readline() or "{}"))
            else:
                result = {"int-developer": int_developer, "backup": backup, "self-check": self_check}[command](api)
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except Exception as exc:  # the toolkit's messages are written for people; pass them on
        print("BEEP_RESULT " + json.dumps({"ok": False, "error": explain(exc)}), flush=True)
        return 1
    print("BEEP_RESULT " + json.dumps(dict(result, ok=True)), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
