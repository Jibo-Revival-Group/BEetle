'use strict';
// Mod Jibo's steps and time estimates, kept apart from the page so they run in tests with fakes.
// Loaded by ui/home.html as a plain script (window.modflow) and by Node tests (module.exports).
(function (root) {
    // Partition sizes in bytes: rootfsA + rootfsB + services + var (the toolkit's known sizes), and skills as a
    // real robot reports it (it can differ a little between robots); var and one root slot on their own.
    const SIZES = { system: 4718592000, skills: 10991139328, var: 524288000, rootfs: 1048576000 };
    // Estimates, not measurements on this computer: the fast USB read/write, ~30 MB/s on a robot from Linux and
    // Windows alike (cand4 loader), and ShofEL emmc_server's own read-speed note for slow mode.
    const RATES = { linux: 30e6, other: 30e6, slow: 1.1e6 };

    function rate(platform, slow) { return slow ? RATES.slow : platform === 'linux' ? RATES.linux : RATES.other; }

    function duration(seconds) {
        const minutes = Math.max(1, Math.round(seconds / 60));
        if (minutes < 90) return 'about ' + minutes + (minutes === 1 ? ' minute' : ' minutes');
        const rounded = Math.round(minutes / 5) * 5, hours = Math.floor(rounded / 60), rest = rounded % 60;
        return 'about ' + hours + (hours === 1 ? ' hour' : ' hours') + (rest ? ' ' + rest + ' minutes' : '');
    }

    function estimate(bytes, platform, slow) { return duration(bytes / rate(platform, slow)); }

    // What a backup reads from Jibo. Full: every partition. Personal: today's USB program reads whole partitions, so
    // BEep reads var, one root slot (touchscreen calibration) and all of skills, and keeps only his files.
    // shortcut: assumes the USB program without the block mailbox; once that ships, personal reads var plus his files.
    function backupBytes(scope) { return scope === 'full' ? SIZES.system + SIZES.skills : SIZES.var + SIZES.rootfs + SIZES.skills; }
    function backupEstimate(scope, platform) {
        return (scope === 'full' ? 'about ' + size(backupBytes(scope)) + ', ' : '') + estimate(backupBytes(scope), platform);
    }

    // A backup file's size next to the size of what it holds (empty space takes almost nothing in a .j5b).
    function size(bytes) { return bytes >= 1e9 ? (bytes / 1e9).toFixed(1) + ' GB' : Math.max(1, Math.round(bytes / 1e6)) + ' MB'; }
    function savedSize(bytes, full) { return bytes && full ? size(bytes) + ' instead of ' + size(full) : bytes ? size(bytes) : ''; }

    // Live time left and speed from the helper's progress lines, about one a second ("Wrote 225.0/500.0 MiB",
    // the toolkit's "… | 225.0/500.0 MiB | 9.60 MiB/s | …" or ShofEL's "Progress: 12.3 / 500.0 MB"). A transfer is
    // done when the next line starts over. Speed is smoothed over about 10 s; time left is what remains of the
    // whole total (a backup's) or of the current transfer, whichever is more, at that speed.
    class Progress {
        constructor(total) { this.total = total || 0; this.finished = 0; this.current = null; this.pause(); }
        line(text, now) {
            const m = /([\d.]+)\s*\/\s*([\d.]+)\s*MiB/.exec(text) || /Progress:\s*([\d.]+)\s*\/\s*([\d.]+)\s*MB/.exec(text);
            if (!m) return false;
            const done = Number(m[1]) * 1048576, size = Number(m[2]) * 1048576;
            if (this.current && (size !== this.current.size || done < this.current.done)) this.finished += this.current.size;
            this.current = { done, size };
            if (this.at && now > this.at.time) {
                const seconds = (now - this.at.time) / 1000, rate = Math.max(0, this.done() - this.at.done) / seconds;
                this.speed = this.speed === null ? rate : this.speed + (1 - Math.exp(-seconds / 10)) * (rate - this.speed);
            }
            this.at = { time: now, done: this.done() };
            return true;
        }
        pause() { this.at = null; this.speed = null; } // a step without progress lines: the next transfer starts afresh
        done() { return this.finished + (this.current ? this.current.done : 0); }
        whole() { return this.total - this.done() >= this.current.size - this.current.done; } // left counts the whole total
        left() {
            if (!this.speed) return null; // too early to tell
            return Math.max(this.total - this.done(), this.current.size - this.current.done) / this.speed;
        }
        // "12:34 left · 23 MB/s", or "… left in this step" past the known total (h:mm:ss past an hour; MB = 1,000,000
        // bytes, like the sizes BEep shows).
        status() {
            const left = this.left();
            if (left === null) return null;
            const s = Math.round(left), pad = n => String(n).padStart(2, '0'), mb = this.speed / 1e6;
            const time = s >= 3600 ? Math.floor(s / 3600) + ':' + pad(Math.floor(s % 3600 / 60)) + ':' + pad(s % 60) : Math.floor(s / 60) + ':' + pad(s % 60);
            return time + (this.whole() ? ' left · ' : ' left in this step · ') + (mb >= 10 ? Math.round(mb) : mb.toFixed(1)) + ' MB/s';
        }
    }

    // A USB step, and if Jibo's fast USB program wouldn't start, the same step in slow mode when the user agrees.
    async function withSlowMode(io, action, input) {
        const result = await io.usbRun(action, input);
        if (result.ok || !result.slow_mode || !(await io.confirmSlow(result.error))) return result;
        return io.usbRun(action, Object.assign({}, input, { slow: true }));
    }

    // What the owner does after Mod Jibo: BEep's last screen. All of 5x1 is on him and he is left in setup mode, so
    // there is nothing to install over the network: he starts in 5x1's setup screens.
    function nextSteps(result) {
        const check = result && result.check_files || [];
        return [
            ...(check.length ? ["BEep repaired Jibo's storage first. These files of his shared space with other files, so check that they're right, " +
                'and keep your older backups in case one is not: ' + check.join(', ')] : []),
            'Unplug the USB cable, then press the RESET button under the hatch (the upper small button) to restart Jibo.',
            "He starts in 5x1's setup screens with 5x1 already on him: nothing else to install. Follow them on his screen.",
            'Keep him plugged in to power until he shows his setup screen. The first start can take 15 minutes or more.'
        ];
    }

    // Mod Jibo: everything happens over USB (a personal backup, 5x1's system and the update server), then the owner
    // finishes on Jibo himself. No Wi-Fi: his setup screens ask for it. If the fast USB program won't start, the owner
    // may pick slow mode, which takes a full backup: it can only put on the setup screens from one made in the same run.
    async function runMod(io) {
        let result = await io.usbRun('mod', { backup: 'personal' }), space = {};
        if (!result.ok && result.low_space && await io.confirmSpace(result.error)) {
            space = { low_space: true };
            result = await io.usbRun('mod', Object.assign({ backup: 'personal' }, space));
        }
        if (!result.ok && result.slow_mode && await io.confirmSlow(result.error, 'mod')) result = await io.usbRun('mod', Object.assign({ backup: 'full', slow: true }, space));
        if (!result.ok) return { step: 'failed', error: result.error };
        return { step: 'installed', result, next: nextSteps(result) };
    }

    const api = { SIZES, RATES, rate, duration, estimate, backupBytes, backupEstimate, size, savedSize, Progress, withSlowMode, nextSteps, runMod };
    if (typeof module === 'object' && module.exports) module.exports = api; else root.modflow = api;
})(this);
