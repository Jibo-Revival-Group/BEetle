# BEep for computers

> **Part of [5x1](https://www.5x1.com), the free public Jibo server and the easiest and quickest way for beginners to revive Jibo: unlike other services, there is no account to set up, and no self-hosting.** BEep turns a modded Jibo into a 5x1 Jibo and opens his control panel.
> New to Jibo revival? Start with [How do I revive my Jibo?](https://www.5x1.com/revive-jibo.html) and the [setup guide](https://jibo.guide). See also [Is 5x1 safe?](https://www.5x1.com/is-5x1-safe.html) and the [privacy policy](https://www.5x1.com/privacy.html).
> **Free forever:** 5x1's hosted services will stay free, with every feature included: no subscription, no paid tier and no account. The free AI in Agent Mode has a fair-use limit (50 requests per 30 minutes per robot) so the servers can stay free for everyone.

BEep for Windows, Mac and Linux (called BEetle until 2.1; this repository keeps that name). **Tested and validated on real Jibo robots:** its conversion and USB tools have been run end to end on real robots, not just in the automated tests below. It finds Jibo on your network and opens BEacon, his control panel, in the 5x1 look, with BEep's tabs down the side. It can also turn a modded Jibo into a 5x1 Jibo.

- Finds every Jibo with BEacon on your network by itself, and remembers them.
- With one robot, it opens straight into BEacon.
- Add a robot by IP address if it isn't found (Jibo shows his IP in Settings › Wi-Fi).
- All of BEacon: Status, Screen, Photos, People, Reports, Store, Server and Settings.
- Downloads (like Jibo's photos) ask where to save; uploads use your computer's file picker.
- Convert a Jibo to 5x1: for a Jibo that has already been modded, BEep logs in over SSH and runs the 5x1 install, showing its progress. The install keeps going on Jibo even if BEep closes; opening it again picks up where it left off.
- **Mod Jibo** (home screen) puts 5x1 on Jibo over USB in one go: it opens its own screen that asks one question, then always makes a Personal backup first (with the time left as it goes; the whole run takes up to 20 minutes), then installs 5x1's system and services (whatever system software he had before) and points Jibo at 5x1's update server, keeping his memories, and puts on 5x1's skills. Jibo then starts in 5x1's setup screens, which ask for your Wi-Fi network. Convert, PM and the other buttons are unchanged. Not yet tested on a real robot.
- If BEep can't start its fast USB program on Jibo, it offers **slow mode**: the same USB steps done straight from RCM mode with ShofEL's eMMC payload. Backups are much slower there (hours for everything); settings changes write only the few blocks that change, checked before and read back after. Not yet tested on a real robot. Mod Jibo asks too, and in slow mode makes a Full backup instead (it needs one to put on the setup screens).
- Tools (home screen), each in a pop-up with a terminal of its output: **Convert to 5x1** (over the network, above), and over USB with Jibo in RCM mode: **Back up eMMC** saves one `.j5b` file (Jibo 5x1 Backup) to `Jibo-Backups` in your home folder. A **Personal backup** (the default) holds his memories, photos, recordings, settings and calibration: var whole, plus those files copied one by one from his other partitions. A **Full backup** holds every byte of each partition (empty space stored as a short note, so it is much smaller than Jibo's eMMC): his system first, then his memories, photos and skills (you can stop partway; his system stays saved). The DFU Mod Toolkit restores full `.j5b` files and still restores older backup folders; BEep's helper restores personal backups onto the same Jibo; **Enter int-developer** changes his mode and installs the toolkit's Wi-Fi/IP status on his boot screen, without keeping a backup (it reads Jibo's var once and writes the mode and boot screen together; the var copy made for that write is deleted once it verifies); **Set Wi-Fi network** saves a network the way the toolkit's Configure Wi-Fi does (including its Wi-Fi startup fixes). The USB tools use the [DFU Mod Toolkit](https://github.com/Jibo-Revival-Group/Jibo-DFU-Mod-Toolkit)'s own code, [dfu-util](https://dfu-util.sourceforge.net/), ShofEL and e2fsprogs, built into BEep for each system, so nothing else (like WSL) is needed. Windows asks once to install the signed UsbDk USB driver; Linux asks for your password each time, because USB access needs it.

## Download

Get the file for your computer from the [latest release](https://github.com/Jibo-Revival-Group/BEetle/releases/latest):

- **Windows:** `BEep-…-win-x64.exe` installs BEep; `BEep-…-windows-portable.exe` runs without installing. Windows may say it "protected your PC" because BEep isn't signed: click **More info**, then **Run anyway**.
- **Mac:** `BEep-…-mac-universal.zip` (Apple silicon and Intel). Unzip it and move BEep to Applications. It isn't notarized by Apple, so the first time, open it, then go to **System Settings › Privacy & Security** and choose **Open Anyway**. (Before macOS 15 you can also right-click BEep and choose **Open**.)
- **Linux:** `BEep-…-linux-x86_64.AppImage`. Make it executable (`chmod +x`) and run it.

BEep checks for a newer release when it opens (and every few hours) and offers to update itself: it downloads the same kind of file you have (portable .exe, installer, Mac app or AppImage), swaps it in and reopens. It never interrupts a running tool.

Your computer must be on the same network as Jibo, and Jibo needs BEam with BEacon. Updating from BEetle keeps your saved robots; on Windows and Mac you can delete the old BEetle app afterwards.

## Build

```sh
npm ci
npm start          # run it
npm test           # finder and conversion tests (a stand-in SSH Jibo)
npm run dist       # build for this computer into dist/
```

Every push runs the tests and an app check (the real BEacon page from BEam beta, a stand-in robot, a full conversion), then builds Windows, Mac and Linux files on GitHub. Pushing a `v*` tag publishes a release.

The USB helper is `dfu/beep_dfu.py` (tests: `python3 -m unittest discover -s tests -p "test_*.py"`). `build/dfu.py` checks out the toolkit at its pinned commit, builds libusb, dfu-util 0.11 and ShofEL from pinned sources (cross-compiled with MinGW for Windows; slow mode's `emmc_server.bin` needs `arm-none-eabi-gcc`) and freezes the helper with PyInstaller; CI builds it on each system. The RAM loader's corresponding source is in the toolkit repository.

It uses the phone app's own page scripts: `web/theme.js` (the 5x1 look) and `web/bridge.js` (title, tabs and toolbar buttons). After changing them in BEep, copy them over with `node tools/sync-beep-scripts.js <path to BEep/BEacon.swift>`.

## The old BEetle

Before version 2, this app (then BEetle) was a full USB modding tool built on the DFU Mod Toolkit. That tool has been retired (BEep's USB section reuses its build); its code is kept in the tags `old-beetle-main`, `old-beetle-v2` and `old-beetle-native-windows`.

## License

BEep for computers is free software under the GNU Affero General Public License v3.0, like BEep. See [LICENSE](LICENSE).
