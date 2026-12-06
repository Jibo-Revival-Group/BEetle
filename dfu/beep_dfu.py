"""BEep's USB helper: the DFU Mod Toolkit's own code (copied into dfu/toolkit at build time),
run as a separate program so the app itself never needs administrator rights.

  beep_dfu.py status          one JSON line: {"robots": [{"port", "state"}], "usb_helper_needed": bool}
  beep_dfu.py int-developer   RCM -> DFU if needed, set int-developer and install the boot-screen Wi-Fi/IP
                              status. No backup is kept (a var copy made for the write is deleted after it verifies).
  beep_dfu.py backup          RCM -> DFU if needed, then back up every partition to ~/Jibo-Backups.
  beep_dfu.py wifi            RCM -> DFU if needed, then save a Wi-Fi network like the toolkit's Configure Wi-Fi.
                              Reads {"ssid", "password", "open"} as JSON on stdin (never on the command line).
  beep_dfu.py install-5x1     Back up var and /opt, then flash 5x1 (both system slots, /usr/local, /opt, fresh var
                              with his calibration), keeping his Wi-Fi, loop, memories and photos.
                              Reads {"url", "sha256"} of the 5x1 image on stdin.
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
import tempfile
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
            if exc.status not in (3, 4):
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


USER_DATA = ("/jibo/Knowledge", "/jibo/Photos", "/jibo/Recordings")  # his loop, memories, photos (on /opt)


def fetch_package(request):
    """The 5x1 flash package (~900 MB), downloaded once into Jibo-Backups and checked against its SHA-256."""
    import hashlib
    import ssl
    import urllib.request
    import certifi  # the frozen helper has no system CA store on Windows/macOS; without this every https download fails
    import jibo_dfu as api
    url, sha = str(request.get("url") or ""), str(request.get("sha256") or "").lower()
    if not url.startswith("https://") or len(sha) != 64:
        raise RuntimeError("BEep doesn't know where the 5x1 image is. Update BEep and try again.")
    folder = api.BACKUP_ROOT / "5x1-images"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / url.rsplit("/", 1)[-1]

    def digest(path):
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        return h.hexdigest()
    if target.is_file() and digest(target) == sha:
        return target
    partial = target.with_name(target.name + ".part")
    with urllib.request.urlopen(url, timeout=60, context=ssl.create_default_context(cafile=certifi.where())) as response, open(partial, "wb") as out:
        total, done, shown = int(response.headers.get("Content-Length") or 0), 0, -1
        for block in iter(lambda: response.read(1 << 20), b""):
            out.write(block)
            done += len(block)
            if total and done * 20 // total != shown:
                shown = done * 20 // total
                print("Downloading 5x1: {}%".format(shown * 5), flush=True)
    if digest(partial) != sha:
        partial.unlink()
        raise RuntimeError("The 5x1 image didn't download correctly. Check your internet and try again.")
    partial.replace(target)
    return target


def _tool(name):
    found = shutil.which(name)
    if not found:
        raise RuntimeError("BEep is missing its " + name + " tool. Reinstall BEep and try again.")
    return found


def _debugfs_script(image, lines):
    """Run many debugfs commands in one go (one process for thousands of files)."""
    import jibo_images as images
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    try:
        run = subprocess.run([_tool("debugfs"), "-w", "-f", images._host_path(f.name), images._host_path(image)],
                             capture_output=True, text=True, timeout=3600)
    finally:
        os.unlink(f.name)
    if run.returncode:
        raise RuntimeError("Couldn't edit the 5x1 image: " + (run.stderr or run.stdout)[-400:])


def _quoted(path):
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"') + '"'


def carry_over(old_var, old_skills, images_dir, work):
    """Put this Jibo's Wi-Fi (var) and his loop, memories and photos (/opt) into the 5x1 images before flashing."""
    import jibo_images as images
    images_dir, work = Path(images_dir), Path(work)
    wifi = images._extract(old_var, "/etc/wpa_supplicant.conf", work / "wpa_supplicant.conf", optional=True)
    if wifi:
        images._put_factory_file(images_dir / "var.ext4", "/etc/wpa_supplicant.conf", wifi, work, 0o600)
        print("Kept his Wi-Fi networks.", flush=True)
    dump = work / "opt"
    dump.mkdir()
    for path in USER_DATA:
        images._run_debugfs(old_skills, "rdump " + path + " " + images._debugfs_arg(dump), allow_missing=True)
    entries = [(Path(root), dirs, files) for root, dirs, files in os.walk(dump)]
    size = sum((root / name).stat().st_size for root, _, files in entries for name in files if not (root / name).is_symlink())
    count = sum(len(dirs) + len(files) for _, dirs, files in entries)
    if not count:
        return {"wifi": bool(wifi), "files": 0}
    print("Keeping his memories and photos ({} files, {:.0f} MB)…".format(count, size / 1e6), flush=True)
    skills = images_dir / "skills.ext4"
    # The 5x1 image has one inode per 4 KiB, so 5 KiB per file covers its inode as well as small files.
    blocks = skills.stat().st_size // 1024 + int(size * 1.15 / 1024) + count * 5 + 16384
    blocks = -(-blocks // 8192) * 8192  # whole 8 MiB, so the DFU write stays in whole sectors
    with open(skills, "r+b") as f:
        f.truncate(blocks * 1024)
    grow = subprocess.run([_tool("resize2fs"), "-f", images._host_path(skills), str(blocks)],
                          capture_output=True, text=True, timeout=1800)
    if grow.returncode:
        raise RuntimeError("Couldn't make room in the 5x1 image: " + (grow.stderr or grow.stdout)[-400:])
    lines = []
    for root, dirs, files in entries:
        inside = "/jibo/" + root.relative_to(dump).as_posix() if root != dump else "/jibo"
        for name in dirs:
            target = inside + "/" + name
            lines += ["mkdir " + _quoted(target), "sif " + _quoted(target) + " mode 040777"]
        for name in files:
            source, target = root / name, inside + "/" + name
            lines.append("rm " + _quoted(target))  # his copy wins over the image's (missing is fine)
            if source.is_symlink():
                lines.append("symlink " + _quoted(target) + " " + _quoted(os.readlink(source)))
                continue
            lines += ["write " + images._debugfs_arg(source) + " " + _quoted(target),
                      "sif " + _quoted(target) + " mode 0100777"]  # like PM's chmod -R 777 /opt/jibo
    _debugfs_script(skills, lines)
    images._check_ext4(skills)
    return {"wifi": bool(wifi), "files": count, "bytes": size}


def install_5x1(api, request):
    """Full flash of 5x1 (both system slots, /usr/local, /opt and a fresh var with his calibration), keeping
    his Wi-Fi, loop, memories and photos. Var and /opt are backed up to Jibo-Backups first."""
    import lzma  # noqa: F401  (tarfile loads it lazily; importing it here makes PyInstaller bundle it)
    import tarfile
    if not (HERE / "tools" / ("dumpe2fs" + EXE)).is_file():
        raise RuntimeError("BEep is missing its bundled dumpe2fs tool for checking the 5x1 image.")
    package = fetch_package(request)
    port = robot(api)
    print("Backing up Jibo first (his settings and /opt)…", flush=True)
    saved = api.backup_partitions(("var", "skills"), port)
    if saved.get("status") != "backup complete":
        raise RuntimeError("The backup did not finish: " + str(saved.get("message") or saved.get("status")))
    parts = {p["name"]: p["image"] for p in saved["partitions"]}
    work = Path(tempfile.mkdtemp(prefix="5x1-flash-", dir=str(api.BACKUP_ROOT)))
    try:
        print("Unpacking 5x1…", flush=True)
        with tarfile.open(package) as archive:
            members = [m for m in archive.getmembers()
                       if m.isfile() and m.name.startswith("flash_jibo/output/images/") and m.name.endswith(".ext4")]
            archive.extractall(work, members=members, filter="data")
        images_dir = work / "flash_jibo/output/images"
        (work / "edit").mkdir()
        kept = carry_over(parts["var"], parts["skills"], images_dir, work / "edit")
        result = api.flash_update(str(work), var_policy="keep-calibration", port=port, confirmation=lambda plan: True)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if not str(result.get("status")).startswith(("transferred", "verified")):
        raise RuntimeError("5x1 was not installed: " + str(result.get("status")))
    return {"status": result["status"], "kept": kept, "folder": str(Path(saved["manifest"]).parent)}


def self_check(api):
    report = {}
    for name, args in (("dfu-util", ("--version",)), ("shofel2_t124", ("--dfu-stage-capability",)),
                       ("debugfs", ("-V",)), ("e2fsck", ("-V",)), ("resize2fs", ()),
                       ("dumpe2fs", ("-V",))):
        run = subprocess.run([str(HERE / "tools" / (name + EXE)), *args], capture_output=True, text=True, timeout=30)
        output = (run.stdout + run.stderr).strip()
        if (run.returncode and name != "resize2fs") or (name == "shofel2_t124" and output != "dfu-stage-launch=1") \
                or (name == "resize2fs" and not output.startswith("resize2fs 1.")):  # no arguments: version + usage, exit 1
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
        elif command in ("int-developer", "backup", "wifi", "install-5x1", "self-check"):
            if usb_helper_needed() and command != "self-check":
                raise RuntimeError("Install the USB driver first.")
            import jibo_dfu as api
            api.calibration_service.CALIBRATION_SHARING_AVAILABLE = False  # BEep never shares robot data
            if command == "wifi":
                result = wifi(api, json.loads(sys.stdin.readline() or "{}"))
            elif command == "install-5x1":
                result = install_5x1(api, json.loads(sys.stdin.readline() or "{}"))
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
