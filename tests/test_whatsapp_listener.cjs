'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { messageForIntake, backfillEnvelopes, stateDir, pythonExecutable, headlessPairing, puppeteerOptions, LINUX_CHROMIUM_ARGS, connectionHealth } =
    require('../app/whatsapp_group/whatsapp_listener.cjs');

const config = { group_id: 'chosen@g.us', activated_at: 1000 };
function message(overrides = {}) {
    return { from: 'chosen@g.us', to: 'linked@c.us', fromMe: false,
        type: 'chat', body: 'Sunday Song List\nPraise\nOriginal supplied text (3x)',
        timestamp: 1001, id: { _serialized: 'incoming-message-1' }, ...overrides };
}

test('only the configured group is eligible, not direct or other-group messages', () => {
    assert.equal(messageForIntake(message({ from: 'another@g.us' }), config), null);
    assert.equal(messageForIntake(message({ from: 'member@c.us' }), config), null);
    assert.equal(messageForIntake(message({ from: 'status@broadcast' }), config), null);
    const accepted = messageForIntake(message(), config);
    assert.equal(accepted.group_id, 'chosen@g.us');
    assert.equal(accepted.source_id, 'whatsapp:incoming-message-1');
});

test('own-phone posts use destination group and do not admit own direct messages', () => {
    const own = message({ fromMe: true, from: 'linked@c.us', to: 'chosen@g.us' });
    assert.equal(messageForIntake(own, config).group_id, 'chosen@g.us');
    assert.equal(messageForIntake({ ...own, to: 'member@c.us' }, config), null);
});

test('old history is excluded while post-activation offline delivery remains eligible', () => {
    assert.equal(messageForIntake(message({ timestamp: 999 }), config), null);
    assert.equal(messageForIntake(message({ timestamp: 1000 }), config).timestamp, 1000);
    assert.equal(messageForIntake(message({ timestamp: 1002 }), config).timestamp, 1002);
    assert.equal(messageForIntake(message({ timestamp: NaN }), config), null);
});

test('captions and WhatsApp events are not treated as plain text song lists', () => {
    for (const type of ['image', 'video', 'audio', 'document', 'poll_creation', 'gp2']) {
        assert.equal(messageForIntake(message({ type }), config), null);
    }
    assert.equal(messageForIntake(message({ body: ' \n ' }), config), null);
});

test('acceptance preserves source wording and distinct message identities', () => {
    const first = messageForIntake(message(), config);
    const second = messageForIntake(message({ id: { _serialized: 'incoming-message-2' } }), config);
    assert.equal(first.message, 'Sunday Song List\nPraise\nOriginal supplied text (3x)');
    assert.equal(first.message, second.message);
    assert.notEqual(first.source_id, second.source_id);
    assert.equal(messageForIntake(message({ id: {} }), config), null);
});

test('backfill keeps only post-activation text from the selected group', () => {
    const history = [
        message({ timestamp: 900, id: { _serialized: 'before-activation' } }),
        message({ from: 'another@g.us', id: { _serialized: 'other-group' } }),
        message({ type: 'image', id: { _serialized: 'photo' } }),
        message({ body: 'Sunday service songs', id: { _serialized: 'after-1' } }),
        message({ fromMe: true, from: 'linked@c.us', to: 'chosen@g.us', id: { _serialized: 'own-post' } }),
    ];
    assert.deepEqual(backfillEnvelopes(history, config).map(e => e.source_id),
        ['whatsapp:after-1', 'whatsapp:own-post']);
});

const root = path.resolve('/project');
const never = () => false;
const always = () => true;

test('python: SONG_PYTHON wins on every platform', () => {
    for (const platform of ['win32', 'linux', 'darwin']) {
        assert.equal(pythonExecutable(platform, { SONG_PYTHON: '/opt/py' }, always, root), '/opt/py');
    }
});

test('python: Windows keeps the project venv executable', () => {
    assert.equal(pythonExecutable('win32', {}, never, root), path.join(root, '.venv', 'Scripts', 'python.exe'));
});

test('python: Linux uses venv if present, else python3', () => {
    const venv = path.join(root, '.venv', 'bin', 'python');
    const seen = [];
    assert.equal(pythonExecutable('linux', {}, p => { seen.push(p); return true; }, root), venv);
    assert.deepEqual(seen, [venv]);
    assert.equal(pythonExecutable('linux', {}, never, root), 'python3');
    assert.equal(pythonExecutable('linux', { SONG_PYTHON: '' }, never, root), 'python3');
});

test('state dir honours SONG_RUNTIME_DIR', () => {
    assert.equal(stateDir({}, root), path.join(root, 'runtime', 'whatsapp'));
    assert.equal(stateDir({ SONG_RUNTIME_DIR: '/data' }, root), path.join('/data', 'whatsapp'));
});

test('puppeteer: Windows options unchanged unless executable overridden', () => {
    assert.deepEqual(puppeteerOptions('win32', {}, false), { headless: false });
    assert.deepEqual(puppeteerOptions('win32', {}, true), { headless: true });
    assert.deepEqual(puppeteerOptions('win32', { PUPPETEER_EXECUTABLE_PATH: 'C:/chrome.exe' }, true),
        { headless: true, executablePath: 'C:/chrome.exe' });
});

test('puppeteer: Linux adds container flags and system Chromium', () => {
    assert.deepEqual(puppeteerOptions('linux', { PUPPETEER_EXECUTABLE_PATH: '/usr/bin/chromium' }, true), {
        headless: true, executablePath: '/usr/bin/chromium',
        args: LINUX_CHROMIUM_ARGS,
    });
    for (const flag of ['--no-sandbox', '--disable-setuid-sandbox', '--disable-dev-shm-usage', '--disable-gpu', '--no-zygote']) {
        assert.ok(LINUX_CHROMIUM_ARGS.includes(flag), flag);
    }
    assert.equal(puppeteerOptions('linux', {}, true).executablePath, undefined);
});

test('headless pairing: Linux without DISPLAY or explicit opt-in only', () => {
    assert.equal(headlessPairing('linux', {}), true);
    assert.equal(headlessPairing('linux', { DISPLAY: ':0' }), false);
    assert.equal(headlessPairing('linux', { DISPLAY: ':0', WHATSAPP_HEADLESS_PAIR: '1' }), true);
    assert.equal(headlessPairing('win32', {}), false);
    assert.equal(headlessPairing('win32', { WHATSAPP_HEADLESS_PAIR: '1' }), true);
    assert.equal(headlessPairing('win32', { WHATSAPP_HEADLESS_PAIR: '0' }), false);
    assert.equal(headlessPairing('darwin', {}), false);
});

test('connection check: only a connected WhatsApp is ready', async () => {
    assert.equal((await connectionHealth(async () => 'CONNECTED'))[0], 'ready');
    assert.deepEqual(await connectionHealth(async () => 'TIMEOUT'), ['disconnected', 'WhatsApp connection state: TIMEOUT']);
    assert.equal((await connectionHealth(async () => null))[0], 'disconnected');
    assert.equal((await connectionHealth(async () => { throw new Error('page closed'); }))[0], 'disconnected');
    assert.equal((await connectionHealth(() => new Promise(() => {}), 20))[0], 'disconnected');
});
