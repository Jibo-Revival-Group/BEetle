#!/usr/bin/env python3
"""Build a 5x1 full-flash package for the DFU toolkit's "Install update package" flow.

Output: out/5x1-<version>/flash_jibo/output/images/{rootfs,services,skills,var}.ext4, compact ext4
prefixes in the stock 13.0.0 format (1 KiB blocks, 128-byte inodes, has_journal dir_index extent
uninit_bg). The robot's own /var/etc/first_boot_resize grows them to the partitions on first boot.

  rootfs   = BEaker's 5x1 os package (bench-os.tar), the os PM installs
  services = BEnch (bench-services.tar)
  skills   = stock /opt layout from the 13.0.0 flash build, with BEam's five skills installed the way
             PM/OTA does (destination tree replaced, BEam postinstall, chmod -R 777 /opt/jibo /opt/tmp)
             and the BEacon flag that makes the 5x1 os flash the body boards once at boot
  var      = the stock fresh var; the toolkit restores this robot's calibration and identity into it

Run as root (ownership and setuid bits must survive extraction). Needs e2fsprogs >= 1.43.
Work folder (argument 2, default: current folder): pkgs/ = BEaker's packages (bench-os, bench-services,
beam-*.tar, from /health + /packages/<sha>/<name>), flash_jibo/output/images/ = the stock images from
PvIndex platformos/builds/sqa-testing/jibo-pvt-flash-build-13.0.0-lastdance-rc2-20190225-prod.tar.bz2.
Then: tar -C out/5x1-<v> -cf - flash_jibo README.txt | xz -T0 -6 > 5x1-flash-<v>.tar.xz
"""
import os, shutil, subprocess, sys, tarfile, tempfile
from pathlib import Path

HERE = Path(sys.argv[2] if len(sys.argv) > 2 else ".").resolve()
PKGS = HERE / "pkgs"
STOCK = HERE / "flash_jibo/output/images"
FEATURES = "none,has_journal,dir_index,extent,uninit_bg"  # exactly the stock 13.0.0 images' set
SKILLS = {  # BEaker package -> destination under /opt (the skills partition)
    "beam-be.tar": "jibo/Jibo/Skills/@be/be",
    "beam-oobe-config.tar": "jibo/Jibo/Skills/oobe-config",
    "beam-jibo-diagnostics.tar": "jibo/Jibo/Skills/jibo-diagnostics",
    "beam-jibo-tbd.tar": "jibo/Jibo/Skills/jibo-tbd",
    "beam-fin-goods-test.tar": "jibo/Jibo/Skills/fin-goods-test",
}
CAPACITY = {"rootfs": 1_048_576_000, "services": 2_097_152_000, "skills": 10_986_944_512}


def run(*argv, **kw):
    return subprocess.run([str(a) for a in argv], check=True, **kw)


def extract_package(package, destination):
    """Unpack a BEaker package's filesystem.tar.bz2 as root, keeping numeric owners and modes.
    Returns the device nodes it holds (containers can't mknod; debugfs adds them later)."""
    destination.mkdir(parents=True, exist_ok=True)
    with tarfile.open(package) as outer:
        inner = outer.extractfile("./filesystem.tar.bz2")
        with tarfile.open(fileobj=inner, mode="r|bz2") as fs:
            devices = []
            for member in fs:
                if member.isdev():
                    devices.append(member)
                    continue
                fs.extract(member, destination, numeric_owner=True, filter="fully_trusted")
    return devices


def used_kib(root):
    out = run("du", "-s", "--apparent-size", "-B1024", root, capture_output=True, text=True).stdout
    return int(out.split()[0])


def count_inodes(root):
    return sum(1 + len(dirs) + len(files) for _, dirs, files in os.walk(root))


def make_ext4(root, image, label, devices=(), capacity=None, inode_ratio=None):
    """Compact ext4 holding root: content + 12% + 16 MiB of 1 KiB blocks, inodes for 30% more files,
    rounded up to a whole 8 MiB so DFU writes whole sectors."""
    blocks = int(used_kib(root) * 1.12) + count_inodes(root) + 16384
    blocks = -(-blocks // 8192) * 8192
    if capacity and blocks * 1024 > capacity:
        sys.exit(f"{label}: {blocks} KiB does not fit the {capacity}-byte partition")
    inodes = ["-i", inode_ratio] if inode_ratio else ["-N", int(count_inodes(root) * 1.3) + 2048]
    image.unlink(missing_ok=True)
    run("mke2fs", "-q", "-F", "-t", "ext4", "-O", FEATURES, "-b", "1024", "-I", "128", *inodes,
        "-m", "5", "-L", label, "-E", "root_owner=0:0", "-d", root, image, blocks)
    run("tune2fs", "-o", "^user_xattr,^acl", image, capture_output=True)  # stock images have no default mount options
    if devices:
        script = []
        for d in devices:
            path = "/" + d.name.lstrip("./")
            kind = "c" if d.ischr() else "b"
            parent, name = path.rsplit("/", 1)
            script += [f"cd {parent or '/'}", f"mknod {name} {kind} {d.devmajor} {d.devminor}",
                       f"sif {path} mode 0{(0o20000 if kind == 'c' else 0o60000) | d.mode:o}",
                       f"sif {path} uid {d.uid}", f"sif {path} gid {d.gid}"]
        with tempfile.NamedTemporaryFile("w", suffix=".debugfs") as f:
            f.write("\n".join(script) + "\n")
            f.flush()
            run("debugfs", "-w", "-f", f.name, image, capture_output=True)
    run("e2fsck", "-f", "-n", image, capture_output=True)
    return blocks


def build(version):
    out = HERE / "out" / f"5x1-{version}" / "flash_jibo/output/images"
    if out.exists():
        shutil.rmtree(out.parents[2])
    out.mkdir(parents=True)
    work = Path(tempfile.mkdtemp(prefix="flash5x1-", dir=HERE))
    try:
        devices = extract_package(PKGS / "bench-os.tar", work / "rootfs")
        print("rootfs", make_ext4(work / "rootfs", out / "rootfs.ext4", "rootfs", devices, CAPACITY["rootfs"]), "KiB")
        extract_package(PKGS / "bench-services.tar", work / "services")
        print("services", make_ext4(work / "services", out / "services.ext4", "services", (), CAPACITY["services"]), "KiB")

        skills = work / "skills"
        skills.mkdir()
        run("debugfs", "-R", f"rdump / {skills}", STOCK / "skills.ext4", capture_output=True)
        for package, destination in SKILLS.items():
            target = skills / destination
            shutil.rmtree(target, ignore_errors=True)  # the updater clears the destination first
            extract_package(PKGS / package, target)
        run("chmod", "-R", "a+rwX", skills / "jibo/Jibo/Skills/@be/be")  # BEam's postinstall
        (skills / "tmp").mkdir(exist_ok=True)
        run("chmod", "-R", "777", skills / "tmp", skills / "jibo")  # PM's last step: Be (uid 2000) needs these
        flag = skills / "jibo/Knowledge/beacon"
        flag.mkdir(parents=True, exist_ok=True)
        (flag / "bbfw-update").write_text("5x1 flash: flash the body boards once\n")
        run("chmod", "-R", "777", flag)
        # One inode per 4 KiB: BEep adds the owner's memories (many small files) and the image grows with the same ratio.
        print("skills", make_ext4(skills, out / "skills.ext4", "skills", (), CAPACITY["skills"], 4096), "KiB")

        shutil.copyfile(STOCK / "var.ext4", out / "var.ext4")
        (out.parents[2] / "README.txt").write_text(
            f"5x1 {version} full flash for Jibo. Install with BEep (USB tools) or the DFU Mod Toolkit's\n"
            "Install update package, keeping this Jibo's calibration. He starts at 5x1's setup screens.\n")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return out


if __name__ == "__main__":
    print(build(sys.argv[1] if len(sys.argv) > 1 else "dev"))
