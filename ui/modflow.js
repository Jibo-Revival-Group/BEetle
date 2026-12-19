'use strict';
// Mod Jibo's steps and time estimates, kept apart from the page so they run in tests with fakes.
// Loaded by ui/home.html as a plain script (window.modflow) and by Node tests (module.exports).
(function (root) {
    // Partition sizes in bytes: rootfsA + rootfsB + services + var (the toolkit's known sizes), and skills as a
    // real robot reports it (it can differ a little between robots); var and one root slot on their own.
    const SIZES = { system: 4718592000, skills: 10991139328, var: 524288000, rootfs: 1048576000 };
    // Estimates, not measurements on this computer: the toolkit README's 500 MiB var read (52 s queued on Linux,
    // 115 s with dfu-util) and ShofEL emmc_server's own read-speed note for slow mode.
    const RATES = { linux: 10e6, other: 4.5e6, slow: 1.1e6 };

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

    // Live estimate from the helper's progress lines ("… | 225.0/500.0 MiB | 9.60 MiB/s | …" every few seconds,
    // or ShofEL's "Progress: 12.3 / 500.0 MB"). A partition (or skills chunk) is done when the next line starts
    // over; the rate is everything read so far over the time since the first line.
    class Progress {
        constructor(total) { this.total = total; this.finished = 0; this.current = null; this.started = null; }
        line(text, now) {
            const m = /([\d.]+)\s*\/\s*([\d.]+)\s*MiB/.exec(text) || /Progress:\s*([\d.]+)\s*\/\s*([\d.]+)\s*MB/.exec(text);
            if (!m) return false;
            const done = Number(m[1]) * 1048576, size = Number(m[2]) * 1048576;
            if (this.started === null) this.started = now;
            if (this.current && (size !== this.current.size || done < this.current.done)) this.finished += this.current.size;
            this.current = { done, size };
            return true;
        }
        done() { return this.finished + (this.current ? this.current.done : 0); }
        left(now) {
            const seconds = (now - this.started) / 1000, done = this.done();
            if (this.started === null || seconds < 20 || done <= 0) return null; // too early to tell
            return Math.max(0, (this.total - done) / (done / seconds));
        }
    }

    // A USB step, and if Jibo's fast USB program wouldn't start, the same step in slow mode when the user agrees.
    async function withSlowMode(io, action, input) {
        const result = await io.usbRun(action, input);
        if (result.ok || !result.slow_mode || !(await io.confirmSlow(result.error))) return result;
        return io.usbRun(action, Object.assign({}, input, { slow: true }));
    }

    // What the owner does after Mod Jibo: BEep's last screen. Without BEam written over USB, the rest comes as a software update.
    function nextSteps(result) {
        return [
            'Press the RESET button under the hatch (the upper small button) to restart Jibo.',
            result.oobe
                ? 'He starts in his setup screens. Follow them on his screen: he joins your Wi-Fi network, downloads the rest of 5x1 and restarts a few times by himself.'
                : result.beam
                    ? "He starts with 5x1 already on him: nothing else to install."
                    : "When he's awake, open Settings on his screen and run a software update. He downloads the rest of 5x1 and restarts a few times by himself.",
            'Keep him plugged in to power until he shows his eye again. This can take 15 minutes or more.'
        ];
    }

    // Mod Jibo: everything happens over USB (optional backup, 5x1's system, Wi-Fi and the update server), then the
    // owner finishes on Jibo himself. answers: { backup: 'personal' | 'full' | false, ssid, password, open }.
    async function runMod(io, answers) {
        const input = { backup: answers.backup || false, ssid: answers.ssid, password: answers.open ? '' : answers.password, open: Boolean(answers.open) };
        let result;
        try { result = await withSlowMode(io, 'mod', input); } finally { input.password = answers.password = ''; }
        if (!result.ok) return { step: 'failed', error: result.error };
        return { step: 'installed', result, next: nextSteps(result) };
    }

    const api = { SIZES, RATES, rate, duration, estimate, backupBytes, backupEstimate, size, savedSize, Progress, withSlowMode, nextSteps, runMod };
    if (typeof module === 'object' && module.exports) module.exports = api; else root.modflow = api;
})(this);
