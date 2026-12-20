'use strict';
// Mod Jibo's flow and time estimates (ui/modflow.js) with fake USB, prompts and convert.
const test = require('node:test');
const assert = require('node:assert');
const modflow = require('../ui/modflow');

test('estimates come from the partition sizes and the transport speed, worded for people', () => {
    assert.strictEqual(modflow.duration(30), 'about 1 minute');
    assert.strictEqual(modflow.duration(45 * 60), 'about 45 minutes');
    assert.strictEqual(modflow.duration(4 * 3600 + 7 * 60), 'about 4 hours 5 minutes');
    assert.strictEqual(modflow.duration(3 * 3600 + 58 * 60), 'about 4 hours');
    const all = modflow.SIZES.system + modflow.SIZES.skills;
    assert.strictEqual(modflow.estimate(all, 'linux'), 'about 26 minutes');
    assert.strictEqual(modflow.estimate(all, 'win32'), 'about 58 minutes');
    assert.strictEqual(modflow.estimate(all, 'darwin', true), 'about 4 hours');
    assert.strictEqual(modflow.estimate(modflow.SIZES.system, 'linux'), 'about 8 minutes');
    assert.strictEqual(modflow.backupEstimate('full', 'linux'), 'about 15.7 GB, about 26 minutes');
    assert.strictEqual(modflow.backupEstimate('personal', 'linux'), 'about 21 minutes');
    assert.strictEqual(modflow.backupEstimate('personal', 'win32'), 'about 47 minutes');
});

test('time left and speed follow the measured speed across partitions, smoothed over about 10 s', () => {
    const MiB = 1048576, p = new modflow.Progress(3000 * MiB);
    assert.strictEqual(p.line('Reading var…', 0), false);
    p.line('[#####---------------] 25.0% | 250.0/1000.0 MiB | 10.00 MiB/s | 25s', 0);
    assert.strictEqual(p.status(), null); // too early to tell
    for (let s = 1; s <= 70; s++) p.line('Read ' + (250 + 10 * s) + '.0/1000.0 MiB', s * 1000); // 10 MiB/s
    assert.strictEqual(Math.round(p.speed / MiB), 10);
    assert.strictEqual(p.status(), '3:25 left · 10 MB/s'); // 2050 MiB of the backup left at 10 MiB/s (10.5 MB/s)
    p.line('Read 30.0/1000.0 MiB', 71000); // same size, next partition: 50 + 30 MiB in 1 s
    assert.strictEqual(p.done(), 1030 * MiB);
    for (let s = 1; s <= 10; s++) p.line('Read ' + (30 + 30 * s) + '.0/1000.0 MiB', 71000 + s * 1000); // now 30 MiB/s
    const mid = p.speed / MiB;
    assert.ok(mid > 20 && mid < 30, 'smoothed, not jumping: ' + mid);
    p.pause(); // a step without byte counts in between
    p.line('  Progress: 512.0 / 1024.0 MB (50.0%) [500s]', 200000); // slow mode's ShofEL line, new size
    assert.strictEqual(p.done(), (2000 + 512) * MiB);
    assert.strictEqual(p.status(), null); // the speed starts afresh
});

test('past the known total, time left is the current step\'s, in h:mm:ss past an hour', () => {
    const MiB = 1048576, p = new modflow.Progress(0);
    p.line('Wrote 0.0/40000.0 MiB', 0);
    p.line('Wrote 1.0/40000.0 MiB', 1000);
    assert.strictEqual(p.status(), '11:06:39 left in this step · 1.0 MB/s'); // 39999 MiB at 1 MiB/s
    p.line('Wrote 39990.0/40000.0 MiB', 2000);
    assert.ok(/^0:0\d left in this step · \d+ MB\/s$/.test(p.status()), p.status());
});

test('slow mode is offered only when the fast USB program would not start, and only used when the user agrees', async () => {
    for (const [answer, expected] of [[true, [['int-developer', {}], ['int-developer', { slow: true }]]], [false, [['int-developer', {}]]]]) {
        const calls = [], asked = [];
        const io = {
            usbRun: (action, input) => { calls.push([action, input]); return Promise.resolve(calls.length === 1 ? { ok: false, slow_mode: true, error: 'no loader' } : { ok: true }); },
            confirmSlow: error => { asked.push(error); return Promise.resolve(answer); }
        };
        const result = await modflow.withSlowMode(io, 'int-developer', {});
        assert.deepStrictEqual(calls, expected);
        assert.deepStrictEqual(asked, ['no loader']);
        assert.strictEqual(result.ok, answer);
    }
    const io = { usbRun: () => Promise.resolve({ ok: false, error: 'No Jibo' }), confirmSlow: () => assert.fail('not a loader failure') };
    assert.strictEqual((await modflow.withSlowMode(io, 'backup', {})).error, 'No Jibo');
});

function fakeIo(results) {
    const log = [];
    return {
        log,
        usbRun: (action, input) => { log.push(['usb', action, Object.assign({}, input)]); return Promise.resolve(results.shift()); },
        confirmSlow: () => { log.push(['ask-slow']); return Promise.resolve(true); }
    };
}

test('Mod Jibo: one USB step with the answers, then what the owner does next (no network part)', async () => {
    const answers = { backup: true, ssid: 'Home', password: 'hunter22', open: false };
    const io = fakeIo([{ ok: true, ssid: 'Home', mode: 'oobe', oobe: true, beam: true }]);
    const outcome = await modflow.runMod(io, answers);
    assert.deepStrictEqual(io.log, [['usb', 'mod', { backup: true, ssid: 'Home', password: 'hunter22', open: false }]]);
    assert.strictEqual(outcome.step, 'installed');
    assert.strictEqual(answers.password, ''); // not kept once the USB part is done
    assert.match(outcome.next[0], /Unplug the USB cable, then press the RESET button/);
    assert.match(outcome.next[1], /setup screens/);
    assert.doesNotMatch(outcome.next.join(' '), /software update|Settings|Convert/); // nothing over the network
    assert.doesNotMatch(outcome.next.join(' '), /BEnch|BEaker|joap|partition|DFU|OTA/); // plain words for owners
});

test('Mod Jibo: slow mode retry, and a failure is passed on', async () => {
    let io = fakeIo([{ ok: false, slow_mode: true, error: 'no loader' }, { ok: true, oobe: false }]);
    assert.strictEqual((await modflow.runMod(io, { backup: false, ssid: 'Cafe', password: 'x', open: true })).step, 'installed');
    assert.deepStrictEqual(io.log.map(entry => entry[0] + (entry[2] && entry[2].slow ? '-slow' : '')), ['usb', 'ask-slow', 'usb-slow']);
    assert.strictEqual(io.log[0][2].password, ''); // open networks send no password

    io = fakeIo([{ ok: false, error: 'Nothing on Jibo was changed' }]);
    assert.deepStrictEqual(await modflow.runMod(io, { ssid: 'Home', password: 'pw' }), { step: 'failed', error: 'Nothing on Jibo was changed' });
});

test('a backup file size is shown next to the size of what it holds', () => {
    assert.strictEqual(modflow.savedSize(3.14e9, 15.71e9), '3.1 GB instead of 15.7 GB');
    assert.strictEqual(modflow.savedSize(412e6, 4.7e9), '412 MB instead of 4.7 GB');
    assert.strictEqual(modflow.savedSize(null, null), ''); // no backup this time
    assert.strictEqual(modflow.savedSize(41e6, null), '41 MB'); // a personal backup holds files, not whole partitions
});
