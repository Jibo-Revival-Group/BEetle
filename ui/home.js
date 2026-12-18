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
// (conversion.js); the USB ones are the DFU Mod Toolkit's own steps (dfu/beep_dfu.py). Mod Jibo runs the USB
// part (backup, int-developer and Wi-Fi), then asks for Jibo's address and does exactly what Convert does.
const $ = id => document.getElementById(id);
const dialog = $('tool'), form = $('toolForm'), go = $('toolGo'), closeButton = $('toolClose'), showBackup = $('showBackup');
const toolStatus = $('toolStatus'), toolLog = $('toolLog'), usbState = $('usbState'), driver = $('usbDriver'), stopButton = $('toolStop');
const RESET = ' Press the RESET button under the hatch (the upper small button) to restart him.';
const SLOW = "BEep couldn't start its fast USB program on Jibo.\n\nIt can use slow mode instead: the same step, done straight from RCM mode. " +
    'Slow mode is much slower (a full backup can take several hours), but changing settings stays quick. ' +
    "If Jibo's red light went off, put him back in RCM mode first.\n\nUse slow mode?";
const { SIZES } = modflow;
const est = (bytes, slow) => modflow.estimate(bytes, beetle.platform, slow);
const TOOLS = {
    mod: {
        title: 'Mod Jibo', go: 'Mod Jibo', usb: true,
        text: 'Gets Jibo ready for 5x1 in one go: an optional backup, then int-developer mode and your Wi-Fi network over USB, then Convert to 5x1 over your network. Jibo must be in RCM mode on USB.',
        busy: 'Modding Jibo… keep him plugged in.'
    },
    'mod-ip': {
        title: 'Mod Jibo', go: 'Convert to 5x1',
        text: "Next, BEep converts Jibo to 5x1 over your network.",
        busy: 'Working on Jibo… keep BEep open.'
    },
    convert: {
        title: 'Convert to 5x1', go: 'Convert to 5x1',
        text: 'Installs 5x1 (BEam and BEnch) on a Jibo that has already been modded, over your network, then restarts him. Keep BEep open; it takes several minutes.',
        busy: 'Working on Jibo… keep BEep open.'
    },
    backup: {
        title: 'Back up eMMC', go: 'Back up', usb: true,
        text: "Saves Jibo's eMMC to the Jibo-Backups folder in your home folder: the system first, then the large skills partition, which takes most of the time. Jibo must be in RCM mode on USB.",
        busy: 'Backing up… keep Jibo plugged in.',
        done: result => 'Backup saved to ' + result.folder + '.' + (
            result.skills === 'saved' ? ' The skills partition is in its own folder next to it.'
                : result.skills === 'stopped' ? ' You stopped the skills partition; the system backup is complete.' : '')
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
let current = null, running = false, usbResultFor = null; // a finished USB step's message stays until Jibo's USB state changes
let progress = null, busyText = '', hostWaiter = null;

function say(text, kind) { toolStatus.textContent = text; toolStatus.className = kind || 'muted'; }
function lock(on) {
    running = on; go.disabled = closeButton.disabled = on;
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
    if (hostWaiter) { hostWaiter(null); hostWaiter = null; }
    showTool(name);
    toolLog.textContent = ''; toolLog.hidden = true; showBackup.hidden = true;
    const tool = TOOLS[name];
    say(tool.usb ? usbState.textContent : '', tool.usb ? usbState.className.replace('usb-state', '').trim() : 'muted');
    if (name === 'convert' && !$('host').value) beetle.robots().then(robots => { if (robots.length === 1) $('host').value = robots[0].host; });
    if (name === 'backup') { $('estAll').textContent = '(' + est(SIZES.system + SIZES.skills) + ')'; $('estSystem').textContent = '(' + est(SIZES.system) + ')'; }
    if (name === 'mod') {
        $('estMod').textContent = '(' + est(SIZES.system + SIZES.skills) + ')';
        if (!$('ssid').value) beetle.wifiSsid().then(ssid => { if (ssid && !$('ssid').value) $('ssid').value = ssid; });
    }
    $('password').value = $('password2').value = '';
    dialog.showModal();
    (form.querySelector('[data-for]:not([hidden]) input:not([type=radio])') || go).focus(); // not the RCM help link
}

document.querySelectorAll('[data-tool]').forEach(button => button.addEventListener('click', () => openTool(button.dataset.tool)));
form.addEventListener('change', showPasswords);
closeButton.addEventListener('click', () => { dialog.close(); if (hostWaiter) { hostWaiter(null); hostWaiter = null; } });
dialog.addEventListener('cancel', e => { if (running) e.preventDefault(); }); // Esc can't close a running step
showBackup.addEventListener('click', () => beetle.showBackup());
stopButton.addEventListener('click', () => { stopButton.hidden = true; say('Stopping the skills backup… the system backup is already saved.'); beetle.usbStop(); });
// Only when the user asks: the password this computer saved for the network (the OS may ask first).
$('fillPassword').addEventListener('click', () => {
    const ssid = $('ssid').value;
    if (!ssid) return say('Enter the Wi-Fi network name first.', 'red');
    say('Asking this computer for the password of “' + ssid + '”…');
    beetle.wifiPassword(ssid).then(password => {
        if (!password) return say("BEep couldn't get a saved password for “" + ssid + '”. Type it in instead.', 'red');
        $('password').value = $('password2').value = password;
        say('Filled in the password this computer saved for “' + ssid + '”.', 'ok');
    });
});
$('lookAgain').addEventListener('click', () => {
    say('Looking for Jibo on this network…');
    beetle.findJibo().then(hosts => fillHost(hosts));
});
// While the address page is open and empty, look for him every 15 seconds (he needs a minute or two to restart).
function watchForJibo() {
    setTimeout(() => {
        if (current !== 'mod-ip' || !hostWaiter || running || $('host').value) return;
        beetle.findJibo().then(hosts => {
            if (current === 'mod-ip' && hostWaiter && !running && !$('host').value && hosts.length === 1) fillHost(hosts);
            else watchForJibo();
        });
    }, 15000);
}
function fillHost(hosts) {
    if (hosts.length === 1) { $('host').value = hosts[0]; say('Found Jibo at ' + hosts[0] + '. Check it matches his screen, then convert.', 'ok'); }
    else say(hosts.length ? 'Found more than one Jibo: ' + hosts.join(', ') + ". Enter the one on his screen." : "BEep didn't find him yet. Enter the IP address on his screen.");
}
function line(text) {
    if (text === 'BEEP_STAGE skills') { if (running) stopButton.hidden = false; return; }
    if (progress && progress.line(text, Date.now())) {
        const left = progress.left(Date.now());
        if (left !== null) say(busyText + ' ' + modflow.duration(left).replace('about', 'About') + ' left (estimate).');
    }
    const end = toolLog.scrollTop + toolLog.clientHeight >= toolLog.scrollHeight - 4;
    toolLog.textContent += text + '\n';
    if (end) toolLog.scrollTop = toolLog.scrollHeight;
}
beetle.onConvertLine(line);
beetle.onUsbLine(line);

function begin(text, bytes) {
    lock(true); showBackup.hidden = true; toolLog.textContent = ''; toolLog.hidden = false;
    busyText = text; progress = bytes ? new modflow.Progress(bytes) : null;
    say(text + (bytes ? ' ' + est(bytes).replace('about', 'About') + ' (estimate).' : ''));
}
function usbFinished() {
    // Keep the result (an error too) until Jibo's USB state changes; polling straight away overwrote it.
    beetle.usbStatus().then(status => { usbResultFor = JSON.stringify(status.robots || []); usbPoll(); });
}
const usbIo = {
    usbRun: (action, input) => beetle.usbRun(action, input),
    confirmSlow: () => {
        const yes = confirm(SLOW);
        if (yes) say(busyText + (progress ? ' In slow mode: ' + est(progress.total, true) + ' (estimate).' : ''));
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
    if ((name === 'convert' || name === 'mod-ip') && !$('host').value.trim()) return say("Enter Jibo's IP address (it's on his screen, or in Settings › Wi-Fi).", 'red');
    if (name === 'mod-ip') { const resolve = hostWaiter; hostWaiter = null; if (resolve) resolve($('host').value.trim()); return; }
    let input = name === 'backup' ? { skills: choice('scope') !== 'system' } : {};
    if (name === 'wifi' || name === 'mod') {
        input = wifiInput();
        if (!input) return;
        if (name === 'mod') input.backup = choice('modBackup') !== 'no';
    }
    $('password').value = $('password2').value = '';
    if (name === 'mod') return mod(input);
    begin(tool.busy, name === 'backup' ? SIZES.system + (input.skills ? SIZES.skills : 0) : 0);
    const work = name === 'convert' ? beetle.convert($('host').value.trim()) : modflow.withSlowMode(usbIo, name, input);
    input = null;
    work.then(result => {
        lock(false);
        if (name === 'convert') { convertDone(result); usbPoll(); return; }
        if (!result.ok) say('⚠ ' + result.error, 'red');
        else { say('✓ ' + tool.done(result), 'ok'); showBackup.hidden = !result.folder; }
        usbFinished();
    });
});

function mod(answers) {
    begin(TOOLS.mod.busy, answers.backup ? SIZES.system + SIZES.skills : 0);
    modflow.runMod(Object.assign({}, usbIo, {
        // The USB part is done: Jibo restarts into int-developer on Wi-Fi, then BEep needs his address.
        askHost: result => {
            lock(false); usbFinished();
            showTool('mod-ip');
            showBackup.hidden = !result.backup_folder;
            say('✓ Jibo is in int-developer and knows the Wi-Fi network “' + result.ssid + '”.' + RESET +
                ' When his screen shows his IP address, enter it here. BEep also looks for him on this network.', 'ok');
            $('host').value = '';
            $('host').focus();
            watchForJibo();
            return new Promise(resolve => { hostWaiter = resolve; });
        },
        convert: host => { begin(TOOLS.convert.busy, 0); return beetle.convert(host); }
    }), answers).then(outcome => {
        lock(false);
        if (outcome.step === 'failed') { say('⚠ ' + outcome.error, 'red'); usbFinished(); }
        else if (outcome.step === 'converted') { convertDone(outcome.convert); usbPoll(); }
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
    if (dialog.open && current && TOOLS[current].usb && !running && usbResultFor === null) say(text, kind);
}
function usbPoll() {
    if (running) return;
    beetle.usbStatus().then(status => {
        if (running || status.busy) return;
        driver.hidden = !status.usb_helper_needed;
        const robots = status.robots || [], key = JSON.stringify(robots);
        if (usbResultFor === key) return;
        usbResultFor = null;
        if (!status.ok) usbShow(status.error, 'red');
        else if (status.usb_helper_needed) usbShow('Windows needs a one-time USB driver (UsbDk) before BEep can reach Jibo over USB.');
        else if (robots.length > 1) usbShow('More than one Jibo is plugged in. Unplug all but one.', 'red');
        else if (robots.length === 1) usbShow('Jibo found on USB (' + (robots[0].state === 'dfu' ? 'DFU' : 'RCM') + ' mode).', 'ok');
        else usbShow('No Jibo on USB. For the USB tools, put him in RCM mode with the USB cable plugged in.');
    });
}
driver.addEventListener('click', () => {
    driver.disabled = true; usbShow('Installing the USB driver… choose Yes when Windows asks.');
    beetle.usbRun('usb-helper').then(result => { driver.disabled = false; if (!result.ok) usbShow(result.error, 'red'); usbPoll(); });
});
if (!params.get('check')) { usbPoll(); setInterval(usbPoll, 3000); }

beetle.onRobots(show);
beetle.robots().then(show);
// CI check: add the stand-in robot by IP, which opens it; the robot page comes back with check=convert.
if (params.get('check') === 'convert') { $('host').value = params.get('host') || ''; openTool('convert'); go.click(); }
else if (params.get('check') && !sessionStorage.getItem('opened')) { address.value = '127.0.0.1'; document.querySelector('#add button').click(); }
