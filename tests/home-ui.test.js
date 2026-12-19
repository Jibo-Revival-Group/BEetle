'use strict';
// home.js in a tiny fake DOM: a failed USB step's error must stay on screen while Jibo's USB state is unchanged.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

function element() {
    const el = { textContent: '', className: '', hidden: false, disabled: false, value: '', innerHTML: '', dataset: {},
        listeners: {}, scrollTop: 0, clientHeight: 0, scrollHeight: 0, open: false,
        addEventListener(type, fn) { (el.listeners[type] = el.listeners[type] || []).push(fn); },
        querySelector: () => element(), querySelectorAll: () => [], appendChild() {}, setAttribute() {}, focus() {},
        showModal() { el.open = true; }, close() { el.open = false; } };
    return el;
}

test('a failed USB step keeps its error instead of the USB poll overwriting it', async () => {
    const els = {};
    const document = { getElementById: id => (els[id] = els[id] || element()), querySelector: () => element(),
        querySelectorAll: () => [], createElement: () => element() };
    els.toolForm = element(); els.toolForm.kind = { value: 'open' };
    let robots = [{ state: 'rcm' }];
    const intervals = [];
    const beetle = {
        usbStatus: () => Promise.resolve({ ok: true, robots }),
        usbRun: () => Promise.resolve({ ok: false, error: 'Backup failed: boom' }),
        onConvertLine() {}, onUsbLine() {}, onRobots() {}, robots: () => Promise.resolve([]), check() {}, forget() {}, openExternal() {}, showBackup() {}
    };
    const context = { document, beetle, location: { search: '' }, URLSearchParams, sessionStorage: { getItem() {}, setItem() {} },
        setInterval: fn => intervals.push(fn), JSON, Promise, console };
    vm.createContext(context);
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../ui/modflow.js'), 'utf8'), context);
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../ui/home.js'), 'utf8'), context);
    const tick = () => new Promise(resolve => setImmediate(resolve));
    await tick();
    document.querySelectorAll = () => [];
    // Open "Back up eMMC" the way its button does, then submit.
    context.openTool = context.openTool || vm.runInNewContext('openTool', context);
    context.openTool('backup');
    els.toolForm.listeners.submit[0]({ preventDefault() {} });
    for (let i = 0; i < 5; i++) await tick();
    assert.strictEqual(els.toolStatus.textContent, '⚠ Backup failed: boom');
    intervals.forEach(fn => fn()); // the 3-second poll, Jibo still plugged in
    for (let i = 0; i < 5; i++) await tick();
    assert.strictEqual(els.toolStatus.textContent, '⚠ Backup failed: boom');
    robots = []; // unplugged: now the status may change
    intervals.forEach(fn => fn());
    for (let i = 0; i < 5; i++) await tick();
    assert.match(els.toolStatus.textContent, /No Jibo on USB/);
});

test("when Jibo's fast USB program won't start, BEep asks, then runs the same step in slow mode", async () => {
    const els = {};
    const document = { getElementById: id => (els[id] = els[id] || element()), querySelector: () => element(),
        querySelectorAll: () => [], createElement: () => element() };
    els.toolForm = element(); els.toolForm.kind = { value: 'open' };
    const runs = [], asked = [];
    const beetle = {
        usbStatus: () => Promise.resolve({ ok: true, robots: [{ state: 'rcm' }] }),
        usbRun: (action, input) => {
            runs.push([action, input]);
            return Promise.resolve(runs.length === 1 ? { ok: false, slow_mode: true, error: 'ShofEL did not confirm the loader launch.' }
                : { ok: true, previous_mode: 'normal' });
        },
        onConvertLine() {}, onUsbLine() {}, onRobots() {}, robots: () => Promise.resolve([]), check() {}, forget() {}, openExternal() {}, showBackup() {}
    };
    const context = { document, beetle, location: { search: '' }, URLSearchParams, sessionStorage: { getItem() {}, setItem() {} },
        setInterval() {}, JSON, Promise, console, confirm: text => { asked.push(text); return true; } };
    vm.createContext(context);
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../ui/modflow.js'), 'utf8'), context);
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../ui/home.js'), 'utf8'), context);
    const tick = () => new Promise(resolve => setImmediate(resolve));
    vm.runInContext('openTool', context)('int-developer');
    els.toolForm.listeners.submit[0]({ preventDefault() {} });
    for (let i = 0; i < 8; i++) await tick();
    assert.deepStrictEqual(JSON.parse(JSON.stringify(runs)), [['int-developer', {}], ['int-developer', { slow: true }]]);
    assert.strictEqual(asked.length, 1);
    assert.match(asked[0], /slow mode/i);
    assert.match(els.toolStatus.textContent, /^✓ Jibo is now in int-developer/);
});

test("Mod Jibo's last screen tells the owner how to finish, in numbered steps", async () => {
    for (const [oobe, expected] of [[false, /open Settings on his screen and run a software update/], [true, /setup screens/]]) {
        const els = {};
        const document = { getElementById: id => (els[id] = els[id] || element()), querySelector: () => element(),
            querySelectorAll: () => [], createElement: () => element() };
        els.toolForm = element(); els.toolForm.kind = { value: 'protected' };
        els.toolForm.modBackup = { value: 'no' };
        const runs = [];
        const beetle = {
            usbStatus: () => Promise.resolve({ ok: true, robots: [{ state: 'rcm' }] }),
            usbRun: (action, input) => { runs.push([action, Object.assign({}, input)]); return Promise.resolve({ ok: true, oobe, ssid: 'Home', backup_folder: null }); },
            wifiSsid: () => Promise.resolve(''),
            onConvertLine() {}, onUsbLine() {}, onRobots() {}, robots: () => Promise.resolve([]), check() {}, forget() {}, openExternal() {}, showBackup() {}
        };
        const context = { document, beetle, location: { search: '' }, URLSearchParams, sessionStorage: { getItem() {}, setItem() {} },
            setInterval() {}, JSON, Promise, console };
        vm.createContext(context);
        vm.runInContext(fs.readFileSync(path.join(__dirname, '../ui/modflow.js'), 'utf8'), context);
        vm.runInContext(fs.readFileSync(path.join(__dirname, '../ui/home.js'), 'utf8'), context);
        const tick = () => new Promise(resolve => setImmediate(resolve));
        vm.runInContext('openTool', context)('mod');
        assert.strictEqual(els.modNext.hidden, true);
        els.ssid.value = 'Home'; els.password.value = els.password2.value = 'hunter22';
        els.toolForm.listeners.submit[0]({ preventDefault() {} });
        for (let i = 0; i < 8; i++) await tick();
        assert.deepStrictEqual(JSON.parse(JSON.stringify(runs)), [['mod', { backup: false, ssid: 'Home', password: 'hunter22', open: false }]]);
        assert.strictEqual(els.toolStatus.textContent, '✓ Jibo is ready for 5x1. To finish:'); // no backup: no size
        assert.strictEqual(els.modNext.hidden, false);
        assert.match(els.modNext.textContent, /^1\. Press the RESET button/);
        assert.match(els.modNext.textContent, expected);
        assert.strictEqual(els.password.value, ''); // the form forgets the password once it's sent
    }
});

test('a finished backup shows its file and how much smaller it is than Jibo\'s eMMC', async () => {
    const els = {};
    const document = { getElementById: id => (els[id] = els[id] || element()), querySelector: () => element(),
        querySelectorAll: () => [], createElement: () => element() };
    els.toolForm = element(); els.toolForm.kind = { value: 'open' }; els.toolForm.scope = { value: 'full' };
    const runs = [];
    const beetle = {
        usbStatus: () => Promise.resolve({ ok: true, robots: [{ state: 'rcm' }] }),
        usbRun: (action, input) => {
            runs.push([action, Object.assign({}, input)]);
            return Promise.resolve({ ok: true, file: '/home/z/Jibo-Backups/Jibo/2026.j5b', folder: '/home/z/Jibo-Backups/Jibo',
                skills: runs.length === 1 ? 'saved' : 'stopped', bytes: 3.14e9, full_bytes: 15.71e9 });
        },
        onConvertLine() {}, onUsbLine() {}, onRobots() {}, robots: () => Promise.resolve([]), check() {}, forget() {}, openExternal() {}, showBackup() {}
    };
    const context = { document, beetle, location: { search: '' }, URLSearchParams, sessionStorage: { getItem() {}, setItem() {} },
        setInterval() {}, JSON, Promise, console };
    vm.createContext(context);
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../ui/modflow.js'), 'utf8'), context);
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../ui/home.js'), 'utf8'), context);
    const tick = () => new Promise(resolve => setImmediate(resolve));
    for (const expected of ['', ' You stopped before his memories, photos and skills were saved; his system is in the backup.']) {
        vm.runInContext('openTool', context)('backup');
        els.toolForm.listeners.submit[0]({ preventDefault() {} });
        for (let i = 0; i < 8; i++) await tick();
        assert.strictEqual(els.toolStatus.textContent, '✓ Backup saved to /home/z/Jibo-Backups/Jibo/2026.j5b (3.1 GB instead of 15.7 GB).' + expected);
        assert.strictEqual(els.showBackup.hidden, false);
    }
    assert.deepStrictEqual(JSON.parse(JSON.stringify(runs[0])), ['backup', { personal: false }]);
});

function page(usbRun) {
    const els = {};
    const document = { getElementById: id => (els[id] = els[id] || element()), querySelector: () => element(),
        querySelectorAll: () => [], createElement: () => element() };
    els.toolForm = element(); els.toolForm.kind = { value: 'protected' };
    const runs = [];
    const beetle = {
        platform: 'linux', usbStatus: () => Promise.resolve({ ok: true, robots: [{ state: 'rcm' }] }), wifiSsid: () => Promise.resolve(''),
        usbRun: (action, input) => { runs.push([action, Object.assign({}, input)]); return Promise.resolve(usbRun(action, input)); },
        onConvertLine() {}, onUsbLine() {}, onRobots() {}, robots: () => Promise.resolve([]), check() {}, forget() {}, openExternal() {}, showBackup() {}
    };
    const context = { document, beetle, location: { search: '' }, URLSearchParams, sessionStorage: { getItem() {}, setItem() {} },
        setInterval() {}, JSON, Promise, console };
    vm.createContext(context);
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../ui/modflow.js'), 'utf8'), context);
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../ui/home.js'), 'utf8'), context);
    const submit = async () => {
        els.toolForm.listeners.submit[0]({ preventDefault() {} });
        for (let i = 0; i < 8; i++) await new Promise(resolve => setImmediate(resolve));
    };
    return { els, runs, open: name => vm.runInContext('openTool', context)(name), submit };
}

test('Back up eMMC: a personal backup unless Full is chosen, each with its estimate', async () => {
    const { els, runs, open, submit } = page(() => ({ ok: true, scope: 'personal', file: '/home/z/Jibo-Backups/Jibo/2026.j5b', bytes: 41e6, full_bytes: null }));
    open('backup');
    assert.strictEqual(els.estFull.textContent, '(about 15.7 GB, about 26 minutes)');
    assert.strictEqual(els.estPersonal.textContent, '(about 21 minutes)'); // today's USB program reads skills whole
    els.toolForm.scope = { value: 'personal' }; // the checked default in home.html
    await submit();
    assert.deepStrictEqual(JSON.parse(JSON.stringify(runs)), [['backup', { personal: true }]]);
    assert.strictEqual(els.toolStatus.textContent, '✓ Personal backup saved to /home/z/Jibo-Backups/Jibo/2026.j5b (41 MB).');
    const html = fs.readFileSync(path.join(__dirname, '../ui/home.html'), 'utf8');
    assert.match(html, /name="scope" value="personal" checked> Personal backup: his memories, photos, recordings, settings and calibration \(smaller and faster\)/);
    assert.match(html, /name="scope" value="full"> Full backup: everything, so Jibo can be put back exactly as he is/);
});

test('Mod Jibo: personal backup by default, full or none when chosen', async () => {
    const html = fs.readFileSync(path.join(__dirname, '../ui/home.html'), 'utf8');
    assert.deepStrictEqual([...html.matchAll(/name="modBackup" value="(\w+)"( checked)?/g)].map(m => m[1] + (m[2] || '')),
        ['personal checked', 'full', 'no']);
    for (const [picked, sent] of [['personal', 'personal'], ['full', 'full'], ['no', false]]) {
        const { els, runs, open, submit } = page(() => ({ ok: true, oobe: false, beam: true, backup_bytes: picked === 'no' ? null : 41e6 }));
        open('mod');
        assert.strictEqual(els.estModPersonal.textContent, '(about 21 minutes)');
        assert.strictEqual(els.estModFull.textContent, '(about 15.7 GB, about 26 minutes)');
        els.toolForm.modBackup = { value: picked };
        els.ssid.value = 'Home'; els.password.value = els.password2.value = 'hunter22';
        await submit();
        assert.strictEqual(runs[0][1].backup, sent);
        assert.strictEqual(els.toolStatus.textContent, '✓ Jibo is ready for 5x1.' + (sent ? ' His backup is saved (41 MB).' : '') + ' To finish:');
    }
});
