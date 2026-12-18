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
});

test('the live estimate follows the measured speed across partitions and skills chunks', () => {
    const p = new modflow.Progress(3000 * 1048576);
    assert.strictEqual(p.line('Reading var (1 of 4 partitions)', 0), false);
    p.line('[#####---------------] 25.0% | 250.0/1000.0 MiB | 10.00 MiB/s | 25s', 0);
    assert.strictEqual(p.left(10000), null); // too early to tell
    p.line('[####################] 95.0% | 950.0/1000.0 MiB | 10.00 MiB/s | 95s', 60000);
    p.line('[##------------------] 10.0% | 100.0/1000.0 MiB | 10.00 MiB/s | 10s', 100000); // same size, next partition
    assert.strictEqual(p.done(), 1100 * 1048576);
    assert.strictEqual(Math.round(p.left(110000)), 190); // 1900 MiB left at 10 MiB/s
    p.line('  Progress: 512.0 / 1024.0 MB (50.0%) [500s]', 160000); // slow mode's ShofEL line, new size
    assert.strictEqual(p.done(), (2000 + 512) * 1048576);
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

function fakeIo(results, host) {
    const log = [];
    return {
        log,
        usbRun: (action, input) => { log.push(['usb', action, Object.assign({}, input)]); return Promise.resolve(results.shift()); },
        confirmSlow: () => { log.push(['ask-slow']); return Promise.resolve(true); },
        askHost: result => { log.push(['ask-host', result.ssid]); return Promise.resolve(host); },
        convert: h => { log.push(['convert', h]); return Promise.resolve({ kind: 'converted' }); }
    };
}

test('Mod Jibo: USB step with the answers, then the address, then the same Convert', async () => {
    const answers = { backup: true, ssid: 'Home', password: 'hunter22', open: false };
    const io = fakeIo([{ ok: true, ssid: 'Home' }], '192.168.7.168');
    const outcome = await modflow.runMod(io, answers);
    assert.deepStrictEqual(io.log, [['usb', 'mod', { backup: true, ssid: 'Home', password: 'hunter22', open: false }],
        ['ask-host', 'Home'], ['convert', '192.168.7.168']]);
    assert.strictEqual(outcome.step, 'converted');
    assert.strictEqual(answers.password, ''); // not kept once the USB part is done
});

test('Mod Jibo: slow mode retry, a failure stops before the network part, and closing the address page stops there', async () => {
    let io = fakeIo([{ ok: false, slow_mode: true, error: 'no loader' }, { ok: true, ssid: 'Cafe' }], '10.0.0.5');
    await modflow.runMod(io, { backup: false, ssid: 'Cafe', password: 'x', open: true });
    assert.deepStrictEqual(io.log.map(entry => entry[0] + (entry[2] && entry[2].slow ? '-slow' : '')), ['usb', 'ask-slow', 'usb-slow', 'ask-host', 'convert']);
    assert.strictEqual(io.log[0][2].password, ''); // open networks send no password

    io = fakeIo([{ ok: false, error: 'Jibo was not changed' }]);
    assert.deepStrictEqual(await modflow.runMod(io, { ssid: 'Home', password: 'pw' }), { step: 'failed', error: 'Jibo was not changed' });
    assert.deepStrictEqual(io.log.map(entry => entry[0]), ['usb']);

    io = fakeIo([{ ok: true, ssid: 'Home' }], null);
    assert.strictEqual((await modflow.runMod(io, { ssid: 'Home', password: 'pw' })).step, 'modded');
    assert.deepStrictEqual(io.log.map(entry => entry[0]), ['usb', 'ask-host']);
});
