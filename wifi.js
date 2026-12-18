'use strict';

// This computer's Wi-Fi, so Mod Jibo can fill in the network name, and (only when the user clicks to allow it)
// the saved password for it. The password goes straight to the form: it is never logged or saved.
const { execFile } = require('child_process');

function run(command, args) {
    return new Promise(resolve => execFile(command, args, { timeout: 20000, windowsHide: true, maxBuffer: 1 << 20 },
        (error, stdout) => resolve(error ? '' : String(stdout))));
}

const line = (text, pattern) => { const m = pattern.exec(text); return m ? m[1].trim() : ''; };

// shortcut: netsh labels are English; on other Windows languages the name just isn't filled in.
const parse = {
    netshSsid: text => line(text, /^\s*SSID\s*:\s*(.+)$/m),
    netshKey: text => line(text, /^\s*Key Content\s*:\s*(.+)$/m),
    macDevice: text => line(text, /Hardware Port: (?:Wi-Fi|AirPort)\s*\r?\nDevice:\s*(\S+)/),
    macAirport: text => line(text, /^Current Wi-Fi Network:\s*(.+)$/m),
    macSummary: text => { const ssid = line(text, /^\s*SSID\s*:\s*(.+)$/m); return ssid === '<redacted>' ? '' : ssid; },
    // nmcli -t escapes ':' in values as '\:'
    nmcliActive: text => {
        for (const row of text.split(/\r?\n/)) {
            const m = /^yes:(.*)$/.exec(row);
            if (m && m[1]) return m[1].replace(/\\:/g, ':').replace(/\\\\/g, '\\');
        }
        return '';
    },
    nmcliPsk: text => text.split(/\r?\n/)[0].trim()
};

async function currentSsid(platform = process.platform, exec = run) {
    if (platform === 'win32') return parse.netshSsid(await exec('netsh', ['wlan', 'show', 'interfaces']));
    if (platform === 'darwin') {
        const device = parse.macDevice(await exec('networksetup', ['-listallhardwareports'])) || 'en0';
        return parse.macSummary(await exec('ipconfig', ['getsummary', device])) ||
            parse.macAirport(await exec('networksetup', ['-getairportnetwork', device]));
    }
    return parse.nmcliActive(await exec('nmcli', ['-t', '-f', 'active,ssid', 'dev', 'wifi']));
}

// macOS asks the user before handing over a keychain password; Linux may ask for an administrator.
async function savedPassword(ssid, platform = process.platform, exec = run) {
    if (!ssid) return '';
    if (platform === 'win32') return parse.netshKey(await exec('netsh', ['wlan', 'show', 'profile', 'name=' + ssid, 'key=clear']));
    if (platform === 'darwin') return (await exec('security', ['find-generic-password', '-D', 'AirPort network password', '-a', ssid, '-w'])).trim();
    // shortcut: finds NetworkManager connections named after their network (the default); others aren't filled in.
    return parse.nmcliPsk(await exec('nmcli', ['-s', '-g', '802-11-wireless-security.psk', 'connection', 'show', 'id', ssid]));
}

module.exports = { currentSsid, savedPassword, parse };
