'use strict';
/* global beetle */

// Your robots (found on the network or added by IP), and the tools (convert, and the USB ones).
// With one robot, opens it straight away once per launch, like BEep.
const LOGO = document.querySelector('.brand svg').innerHTML;
const list = document.getElementById('list'), waiting = document.getElementById('waiting');
const hint = document.getElementById('hint'), address = document.getElementById('address');
const params = new URLSearchParams(location.search);
const HINT = hint.textContent;

function open(robot) {
    sessionStorage.setItem('opened', '1');
    location.href = 'robot.html?' + new URLSearchParams({ name: robot.name, host: robot.host, check: params.get('check') || '' });
}

function show(robots) {
    list.textContent = '';
    robots.forEach(robot => {
        const card = document.createElement('div');
        card.className = 'card glass'; card.tabIndex = 0; card.setAttribute('role', 'button');
        card.innerHTML = '<svg viewBox="0 0 500 500" aria-hidden="true">' + LOGO + '</svg><span class="t"><b></b><small></small></span>' +
            '<button class="forget" title="Forget this robot">Forget</button><span class="chev">›</span>';
        card.querySelector('b').textContent = robot.name;
        card.querySelector('small').textContent = robot.host;
        card.addEventListener('click', () => open(robot));
        card.addEventListener('keydown', e => { if (e.key === 'Enter') open(robot); });
        card.querySelector('.forget').addEventListener('click', e => {
            e.stopPropagation();
            if (confirm('Forget ' + robot.name + '?')) beetle.forget(robot.name);
        });
        list.appendChild(card);
    });
    waiting.hidden = robots.length > 0;
    if (robots.length === 1 && !sessionStorage.getItem('opened') && !params.get('stay')) open(robots[0]);
}

document.getElementById('add').addEventListener('submit', e => {
    e.preventDefault();
    const host = address.value.trim();
    if (!host) return;
    hint.textContent = 'Checking ' + host + '…'; hint.className = 'muted';
    beetle.check(host).then(robot => {
        if (robot) { address.value = ''; hint.textContent = HINT; open(robot); return; }
        hint.textContent = 'No Jibo with BEacon answered at ' + host + '. Check the address and that this computer is on the same network as Jibo.';
        hint.className = 'red';
    });
});
document.getElementById('site').addEventListener('click', () => beetle.openExternal('https://5x1.com'));

// Tools: each opens a pop-up with its fields, a terminal of its output and the result. Convert runs over SSH
// (conversion.js); the USB ones are the DFU Mod Toolkit's own steps (dfu/beep_dfu.py). Mod Jibo slides to its own
// screen: one question, then a personal backup and 5x1 over USB, then how the owner finishes on Jibo himself.
const $ = id => document.getElementById(id);
const dialog = $('tool'), form = $('toolForm'), go = $('toolGo'), closeButton = $('toolClose'), showBackup = $('showBackup');
const toolStatus = $('toolStatus'), modNext = $('modNext'), toolLog = $('toolLog'), usbState = $('usbState'), driver = $('usbDriver'), stopButton = $('toolStop');
const RESET = ' Press the RESET button under the hatch (the upper small button) to restart him.';
const BACK_PORT = 'On a desktop PC, first try a USB port on the back: choose Cancel, move the cable, put Jibo back in RCM mode and start again.\n\n';
const SLOW = "BEep couldn't start its fast USB program on Jibo.\n\n" + BACK_PORT +
    "BEep can also use slow mode: the same step, done straight from RCM mode. " +
    'Slow mode is much slower (a full backup can take several hours), but changing settings stays quick. ' +
    "If Jibo's red light went off, put him back in RCM mode first.\n\nUse slow mode?";
const SLOW_MOD = "Use slow mode?\n\nBEep couldn't start its fast USB program on Jibo.\n\n" + BACK_PORT +
    "Slow mode is a different method that works more reliably, " +
    'but it is much slower: Mod Jibo can take several hours, because it saves a full backup first. ' +
    "If Jibo's red light went off, put him back in RCM mode before you click OK.";
const showEstimates = (ids) => Object.entries(ids).forEach(([scope, id]) => { $(id).textContent = '(' + modflow.backupEstimate(scope, beetle.platform) + ')'; });
const MOD_BUSY = 'Putting 5x1 on Jibo… keep him plugged in.';
const screens = $('screens'), home = $('home'), modScreen = $('modScreen'), modAsk = $('modAsk'), modGo = $('modGo'), modBack = $('modBack');
const modStatus = $('modStatus'), modLog = $('modLog'), modShowBackup = $('modShowBackup');
const TOOLS = {
    convert: {
        title: 'Convert to 5x1', go: 'Convert to 5x1',
        text: 'Installs 5x1 (BEam and BEnch) on a Jibo that has already been modded, over your network, then restarts him. Keep BEep open; it takes several minutes.',
        busy: 'Working on Jibo… keep BEep open.'
    },
    backup: {
        title: 'Back up eMMC', go: 'Back up', usb: true,
        text: 'Saves a backup of Jibo as one file in the Jibo-Backups folder in your home folder. Jibo must be in RCM mode on USB.',
        busy: 'Backing up… keep Jibo plugged in.',
        done: result => (result.scope === 'personal' ? 'Personal backup' : 'Backup') + ' saved to ' + result.file + (result.bytes ? ' (' + modflow.savedSize(result.bytes, result.full_bytes) + ').' : '.') + (
            result.skills === 'stopped' ? ' You stopped before his memories, photos and skills were saved; his system is in the backup.' : '')
    },
    'int-developer': {
        title: 'Enter int-developer', go: 'Enter int-developer', usb: true,
        text: "Switches Jibo to int-developer mode and puts the Wi-Fi/IP status on his boot screen. This doesn't keep a backup of Jibo; use Back up eMMC first if you want one. Jibo must be in RCM mode on USB.",
        busy: 'Switching Jibo to int-developer… keep him plugged in.',
        done: result => (result.previous_mode === 'int-developer' ? 'Jibo was already in int-developer; the Wi-Fi screen is on.'
            : 'Jibo is now in int-developer (was ' + result.previous_mode + ') with the Wi-Fi screen.') + RESET
    },
    wifi: {
        title: 'Set Wi-Fi network', go: 'Save network', usb: true,
        text: "Saves a Wi-Fi network on Jibo over USB, like the DFU Mod Toolkit's Configure Wi-Fi (it also fixes stock Wi-Fi startup when needed). Jibo must be in RCM mode on USB.",
        busy: 'Saving the Wi-Fi network… keep Jibo plugged in.',
        done: result => 'Saved Wi-Fi network “' + result.ssid + '”' + (result.startup_fixed ? " and fixed Jibo's Wi-Fi startup." : '.') + RESET
    }
};
let current = null, running = false, held = false; // held: a step's own message, which the USB poll must not overwrite
let driverError = '';
let progress = null, busyText = '', timed = false; // timed: the top line shows time left

const onMod = () => current === 'mod';
function paint(text, kind) { const status = onMod() ? modStatus : toolStatus; status.textContent = text; status.className = kind || 'muted'; }
function say(text, kind) { held = true; paint(text, kind); }
function showUsbState() { held = false; paint(usbState.textContent, usbState.className.replace('usb-state', '').trim()); }
function lock(on) {
    running = on; go.disabled = closeButton.disabled = modGo.disabled = modBack.disabled = on;
    form.querySelectorAll('input, .link').forEach(input => { input.disabled = on; });
    if (!on) { stopButton.hidden = true; progress = null; }
}
function passwordShown() { return form.kind.value !== 'open'; }
function showPasswords() { form.querySelectorAll('[data-password]').forEach(el => { el.hidden = !el.dataset.for.split(' ').includes(current) || !passwordShown(); }); }
function choice(name) { return form[name] ? form[name].value : ''; }

function showTool(name) {
    current = name;
    const tool = TOOLS[name];
    $('toolTitle').textContent = tool.title; $('toolText').textContent = tool.text; go.textContent = tool.go;
    form.querySelectorAll('[data-for]').forEach(el => { el.hidden = !el.dataset.for.split(' ').includes(name); });
    showPasswords();
}

function openTool(name) {
    if (running) return;
    showTool(name);
    toolLog.textContent = ''; toolLog.hidden = true; showBackup.hidden = true; modNext.hidden = true;
    const tool = TOOLS[name];
    if (tool.usb) showUsbState(); else say('');
    if (name === 'convert' && !$('host').value) beetle.robots().then(robots => { if (robots.length === 1) $('host').value = robots[0].host; });
    if (name === 'backup') showEstimates({ personal: 'estPersonal', full: 'estFull' });
    $('password').value = $('password2').value = '';
    dialog.showModal();
    (form.querySelector('[data-for]:not([hidden]) input:not([type=radio])') || go).focus(); // not the RCM help link
}

document.querySelectorAll('[data-tool]').forEach(button => button.addEventListener('click', () => openTool(button.dataset.tool)));

// Mod Jibo's own screen slides in over the home screen; the one out of view is inert (no focus, no screen reader).
function showMod(on) {
    if (running) return;
    current = on ? 'mod' : null;
    screens.className = on ? 'screens modding' : 'screens';
    home.inert = on; modScreen.inert = !on;
    if (!on) return;
    modAsk.hidden = modGo.hidden = false; modNext.hidden = modShowBackup.hidden = modLog.hidden = true;
    modBack.textContent = 'Cancel'; modLog.textContent = '';
    showUsbState();
    modGo.focus();
}
$('modOpen').addEventListener('click', () => showMod(true));
modBack.addEventListener('click', () => showMod(false));
modShowBackup.addEventListener('click', () => beetle.showBackup());
modGo.addEventListener('click', () => { if (!running) mod(); });
form.addEventListener('change', showPasswords);
closeButton.addEventListener('click', () => dialog.close());
dialog.addEventListener('cancel', e => { if (running) e.preventDefault(); }); // Esc can't close a running step
showBackup.addEventListener('click', () => beetle.showBackup());
stopButton.addEventListener('click', () => { stopButton.hidden = true; say('Stopping… his system is already saved.'); beetle.usbStop(); });
function line(text) {
    if (text === 'BEEP_STAGE skills') { if (running) stopButton.hidden = false; return; }
    if (text === 'BEEP_STAGE install') { if (progress) progress.total = 0; return; } // each step's own time left from here
    if (progress && progress.line(text, Date.now())) {
        const status = progress.status();
        if (status) { say(busyText + ' ' + status); timed = true; }
        return; // the top line shows it; the log keeps the steps
    }
    if (progress) progress.pause();
    if (timed) { say(busyText); timed = false; } // a step that doesn't count bytes: no stale time left
    const log = onMod() ? modLog : toolLog, end = log.scrollTop + log.clientHeight >= log.scrollHeight - 4;
    log.textContent += text + '\n';
    if (end) log.scrollTop = log.scrollHeight;
}
beetle.onConvertLine(line);
beetle.onUsbLine(line);

function begin(text, bytes) {
    const log = onMod() ? modLog : toolLog;
    lock(true); showBackup.hidden = modShowBackup.hidden = modNext.hidden = true; log.textContent = ''; log.hidden = false;
    busyText = text; progress = new modflow.Progress(bytes); timed = false;
    say(text);
}
const usbIo = {
    usbRun: (action, input) => beetle.usbRun(action, input),
    confirmSpace: error => Promise.resolve(confirm('You might not have enough space.\n\n' + error + '\n\nContinue anyway?')),
    confirmSlow: (error, action) => {
        const yes = confirm(action === 'mod' ? SLOW_MOD : SLOW);
        if (yes) say(busyText + ' In slow mode.');
        return Promise.resolve(yes);
    }
};

function wifiInput() {
    const input = { ssid: $('ssid').value, open: !passwordShown(), password: $('password').value };
    if (!input.ssid) return say('Enter the Wi-Fi network name.', 'red');
    if (!input.open && input.password !== $('password2').value) return say("The two passwords don't match. Nothing was changed.", 'red');
    if (!input.open && !input.password) return say('Enter the Wi-Fi password.', 'red');
    return input;
}

form.addEventListener('submit', e => {
    e.preventDefault();
    if (running) return;
    const name = current, tool = TOOLS[name];
    if (name === 'convert' && !$('host').value.trim()) return say("Enter Jibo's IP address (it's on his screen, or in Settings › Wi-Fi).", 'red');
    let input = name === 'backup' ? { personal: choice('scope') !== 'full' } : {};
    if (name === 'wifi') {
        input = wifiInput();
        if (!input) return;
    }
    $('password').value = $('password2').value = '';
    begin(tool.busy, name === 'backup' ? modflow.backupBytes(input.personal ? 'personal' : 'full') : 0);
    const work = name === 'convert' ? beetle.convert($('host').value.trim()) : modflow.withSlowMode(usbIo, name, input);
    input = null;
    work.then(result => {
        lock(false);
        if (name === 'convert') { convertDone(result); usbPoll(); return; }
        if (!result.ok) say('⚠ ' + result.error, 'red');
        else { say('✓ ' + tool.done(result), 'ok'); showBackup.hidden = !result.file; }
        usbPoll();
    });
});

function mod() {
    modAsk.hidden = modGo.hidden = true;
    begin(MOD_BUSY, modflow.backupBytes('personal'));
    modflow.runMod(usbIo).then(outcome => {
        lock(false);
        const failed = outcome.step === 'failed';
        modAsk.hidden = modGo.hidden = !failed; // after an error he can try again (back in RCM mode)
        modBack.textContent = failed ? 'Back' : 'Done';
        if (failed) say('⚠ ' + outcome.error, 'red');
        else {
            const saved = modflow.savedSize(outcome.result.backup_bytes, outcome.result.backup_full_bytes);
            say('✓ Jibo is ready for 5x1.' + (saved ? ' His backup is saved (' + saved + ').' : '') + ' To finish:', 'ok');
            modNext.textContent = outcome.next.map((step, i) => (i + 1) + '. ' + step).join('\n');
            modNext.hidden = false;
            modShowBackup.hidden = !outcome.result.backup_file;
        }
        usbPoll();
    });
}

function convertDone(result) {
    if (result.kind === 'converted') say("✓ Jibo is restarting into 5x1. He'll show up under Your robots in a couple of minutes.", 'ok');
    else if (result.kind === 'updating') say("⟳ Jibo is updating to the final Jibo system first. He'll restart a few times on his own. When the update screens are done, click Convert again to install 5x1.", 'ok');
    else say('⚠ ' + result.message, 'red');
    if (params.get('check') === 'convert') {
        const robot = JSON.parse(sessionStorage.getItem('check') || '{}');
        beetle.checkDone({ ok: result.kind === 'converted' && robot.panel === 'store', robot: robot, convert: result, log: toolLog.textContent.split('\n').slice(-6) });
    }
}

// Jibo on USB: whether one is plugged in (and in which mode), every 3 s.
function usbShow(text, kind) {
    usbState.textContent = text; usbState.className = 'usb-state ' + (kind || 'muted');
    if ((onMod() || (dialog.open && current && TOOLS[current].usb)) && !running && !held) paint(text, kind);
}
function usbPoll() {
    if (running) return;
    beetle.usbStatus().then(status => {
        if (running || status.busy) return;
        driver.hidden = !status.usb_helper_needed;
        const robots = status.robots || [];
        if (!status.ok) usbShow(status.error, 'red');
        else if (status.usb_helper_needed) usbShow(driverError || 'Windows needs a one-time USB driver (UsbDk) before BEep can reach Jibo over USB.', driverError && 'red');
        else if (robots.length > 1) usbShow('More than one Jibo is plugged in. Unplug all but one.', 'red');
        else if (robots.length === 1) usbShow('Jibo found on USB (' + (robots[0].state === 'dfu' ? 'DFU' : 'RCM') + ' mode).', 'ok');
        else usbShow('No Jibo on USB. For the USB tools, put him in RCM mode with the USB cable plugged in.');
    });
}
driver.addEventListener('click', () => {
    driver.disabled = true; usbShow('Installing the USB driver… choose Yes when Windows asks.');
    beetle.usbRun('usb-helper').then(result => { driver.disabled = false; driverError = result.ok ? '' : result.error; usbPoll(); });
});
if (!params.get('check')) { usbPoll(); setInterval(usbPoll, 3000); }

beetle.onRobots(show);
beetle.robots().then(show);
// CI check: add the stand-in robot by IP, which opens it; the robot page comes back with check=convert.
if (params.get('check') === 'convert') { $('host').value = params.get('host') || ''; openTool('convert'); go.click(); }
else if (params.get('check') && !sessionStorage.getItem('opened')) { address.value = '127.0.0.1'; document.querySelector('#add button').click(); }
