'use strict';
// Reading this computer's Wi-Fi name and (when asked) its saved password on each OS, and finding a Jibo
// that isn't on 5x1 yet in the ARP table. Sample outputs, fake commands: nothing runs for real.
const test = require('node:test');
const assert = require('node:assert');
const wifi = require('../wifi');
const finder = require('../finder');

const NETSH = `
There is 1 interface on the system:

    Name                   : Wi-Fi
    Description            : Intel(R) Wi-Fi 6 AX201 160MHz
    State                  : connected
    SSID                   : Home Net 5G
    AP BSSID               : 11:22:33:44:55:66
    BSSID                  : 11:22:33:44:55:66
    Network type           : Infrastructure
`;
const PROFILE = `
Security settings
-----------------
    Authentication         : WPA2-Personal
    Key Content            : correct horse
`;
const PORTS = 'Hardware Port: Ethernet\nDevice: en1\nEthernet Address: aa\n\nHardware Port: Wi-Fi\nDevice: en0\nEthernet Address: bb\n';
const SUMMARY = '<dictionary> {\n  BSSID : 11:22:33:44:55:66\n  InterfaceType : WiFi\n  SSID : Home Net 5G\n}';

function fake(outputs) {
    const calls = [];
    return { calls, exec: (command, args) => { calls.push([command].concat(args)); return Promise.resolve(outputs[command + ' ' + args[0]] || ''); } };
}

test('the network name on Windows, Mac and Linux', async () => {
    let f = fake({ 'netsh wlan': NETSH });
    assert.strictEqual(await wifi.currentSsid('win32', f.exec), 'Home Net 5G');
    f = fake({ 'networksetup -listallhardwareports': PORTS, 'ipconfig getsummary': SUMMARY });
    assert.strictEqual(await wifi.currentSsid('darwin', f.exec), 'Home Net 5G');
    assert.deepStrictEqual(f.calls[1], ['ipconfig', 'getsummary', 'en0']);
    // newer macOS hides the name from ipconfig: fall back to networksetup
    f = fake({ 'networksetup -listallhardwareports': PORTS, 'ipconfig getsummary': SUMMARY.replace('SSID : Home Net 5G', 'SSID : <redacted>'),
        'networksetup -getairportnetwork': 'Current Wi-Fi Network: Home Net 5G\n' });
    assert.strictEqual(await wifi.currentSsid('darwin', f.exec), 'Home Net 5G');
    f = fake({ 'nmcli -t': 'no:Neighbour\nyes:Cafe\\: Free\nno:\n' });
    assert.strictEqual(await wifi.currentSsid('linux', f.exec), 'Cafe: Free');
    assert.strictEqual(await wifi.currentSsid('linux', fake({}).exec), ''); // no Wi-Fi tools: nothing filled in
});

test('the saved password only for the named network, as one argument each (no shell)', async () => {
    let f = fake({ 'netsh wlan': PROFILE });
    assert.strictEqual(await wifi.savedPassword('Home Net 5G', 'win32', f.exec), 'correct horse');
    assert.deepStrictEqual(f.calls, [['netsh', 'wlan', 'show', 'profile', 'name=Home Net 5G', 'key=clear']]);
    f = fake({ 'security find-generic-password': 'correct horse\n' });
    assert.strictEqual(await wifi.savedPassword('Home"; rm -rf ~', 'darwin', f.exec), 'correct horse');
    assert.deepStrictEqual(f.calls, [['security', 'find-generic-password', '-D', 'AirPort network password', '-a', 'Home"; rm -rf ~', '-w']]);
    f = fake({ 'nmcli -s': 'correct horse\n' });
    assert.strictEqual(await wifi.savedPassword('Home', 'linux', f.exec), 'correct horse');
    assert.strictEqual(await wifi.savedPassword('', 'linux', f.exec), '');
    assert.strictEqual(await wifi.savedPassword('Home', 'win32', fake({}).exec), ''); // refused or not saved
});

test('a Jibo not on 5x1 yet is found by his 88:4a:ea address in arp -a on each OS', () => {
    const table = [
        '? (192.168.7.168) at 88:4a:ea:12:34:56 on en0 ifscope [ethernet]', // Mac
        '  192.168.7.20          88-4a-ea-01-02-03     dynamic', // Windows
        '192.168.7.30     0x1   0x2   88:4a:ea:aa:bb:cc   *   wlan0', // /proc/net/arp
        '? (192.168.7.1) at aa:bb:cc:dd:ee:ff [ether] on wlan0', // the router
        '? (192.168.7.9) at 88:4a:ea:0:1:2 on en0 ifscope [ethernet]' // Mac drops leading zeros
    ].join('\n');
    assert.deepStrictEqual(finder.arpJibos(table), ['192.168.7.168', '192.168.7.20', '192.168.7.30', '192.168.7.9']);
    assert.deepStrictEqual(finder.arpJibos(''), []);
});
