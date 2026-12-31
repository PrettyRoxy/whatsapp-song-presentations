'use strict';

// Local linked-device intake. Never sends or forwards messages. It reads the
// selected group's recent history only when a backfill is requested (for
// example after a trigger word is added), and even then only messages posted
// since the group was selected. Authentication and browser history are private.
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const { spawnSync } = require('node:child_process');

const ROOT = path.resolve(__dirname, '..', '..');

// Pure platform decisions, exported for tests. Windows keeps its original
// behaviour; Linux (e.g. a headless Docker container) gets container-safe
// Chromium flags and a terminal QR for pairing.
function stateDir(env, root = ROOT) {
    return env.SONG_RUNTIME_DIR ? path.join(env.SONG_RUNTIME_DIR, 'whatsapp') : path.join(root, 'runtime', 'whatsapp');
}

function pythonExecutable(platform, env, existsSync, root = ROOT) {
    if (env.SONG_PYTHON) return env.SONG_PYTHON;
    if (platform === 'win32') return path.join(root, '.venv', 'Scripts', 'python.exe');
    const venv = path.join(root, '.venv', 'bin', 'python');
    return existsSync(venv) ? venv : 'python3';
}

function headlessPairing(platform, env) {
    return env.WHATSAPP_HEADLESS_PAIR === '1' || (platform === 'linux' && !env.DISPLAY);
}

const LINUX_CHROMIUM_ARGS = [
    '--no-sandbox', '--disable-setuid-sandbox', '--disable-dev-shm-usage',
    '--disable-gpu', '--no-zygote', '--no-first-run', '--no-default-browser-check',
    '--disable-extensions', '--disable-background-networking', '--disable-default-apps',
    '--disable-sync', '--disable-component-update', '--disable-breakpad', '--mute-audio',
    '--renderer-process-limit=1', '--js-flags=--max-old-space-size=384',
];

function puppeteerOptions(platform, env, headless) {
    const options = { headless };
    if (env.PUPPETEER_EXECUTABLE_PATH) options.executablePath = env.PUPPETEER_EXECUTABLE_PATH;
    // Container (non-root, default seccomp, small /dev/shm, no GPU, ~1 GB RAM):
    // no sandbox/zygote, /tmp instead of /dev/shm, and fewer background processes.
    if (platform === 'linux') options.args = LINUX_CHROMIUM_ARGS.slice();
    return options;
}

const STATE = stateDir(process.env);
const CONFIG = path.join(STATE, 'config.json');
const GROUPS = path.join(STATE, 'groups.json');
const QR = path.join(STATE, 'pairing-qr.png');
const HEALTH = path.join(STATE, 'health.json');
const RELINK = path.join(STATE, 'needs-pairing');
const SPOOL = path.join(STATE, 'pending');
const BACKFILL_REQUEST = path.join(STATE, 'backfill-request.json');
const BACKFILL_RESULT = path.join(STATE, 'backfill-result.json');
const BACKFILL_LIMIT = 1000;
const BACKFILL_POLL_MS = 15000;
const CONNECTION_POLL_MS = 60000;
const READY = 'Receiving post-activation text from the selected group only.';

function writeJson(filename, value) {
    fs.mkdirSync(path.dirname(filename), { recursive: true });
    const temporary = `${filename}.${crypto.randomUUID()}.tmp`;
    const fd = fs.openSync(temporary, 'wx', 0o600);
    try {
        fs.writeFileSync(fd, JSON.stringify(value, null, 2), 'utf8');
        fs.fsyncSync(fd);
    } finally {
        fs.closeSync(fd);
    }
    try {
        fs.renameSync(temporary, filename);
    } finally {
        fs.rmSync(temporary, { force: true });
    }
}

function readConfig() {
    const config = JSON.parse(fs.readFileSync(CONFIG, 'utf8'));
    if (typeof config.group_id !== 'string' || !config.group_id.endsWith('@g.us') ||
        !Number.isFinite(config.activated_at) || config.activated_at <= 0) {
        throw new Error('Invalid group configuration. Pair, list groups, and select the intended group first.');
    }
    return config;
}

function messageForIntake(message, config) {
    // Include qualifying posts made from the linked phone as well as other members.
    const group = message.fromMe ? message.to : message.from;
    if (group !== config.group_id || message.type !== 'chat' ||
        typeof message.body !== 'string' || !message.body.trim() ||
        !Number.isFinite(message.timestamp) || message.timestamp < config.activated_at ||
        typeof message.id?._serialized !== 'string' || !message.id._serialized.trim()) {
        return null;
    }
    return {
        source_id: `whatsapp:${message.id._serialized}`,
        group_id: group,
        timestamp: message.timestamp,
        message: message.body,
    };
}

function spoolMessage(envelope) {
    fs.mkdirSync(SPOOL, { recursive: true });
    const key = crypto.createHash('sha256').update(envelope.source_id).digest('hex');
    const filename = path.join(SPOOL, `${key}.json`);
    // A replay must not replace a previously persisted original event.
    if (!fs.existsSync(filename)) writeJson(filename, envelope);
}

function drainSpool(config) {
    const counts = { queued: 0, already_queued: 0, ignored: 0 };
    fs.mkdirSync(SPOOL, { recursive: true });
    const pending = fs.readdirSync(SPOOL).filter(name => name.endsWith('.json')).map(name => {
        const filename = path.join(SPOOL, name);
        return { filename, envelope: JSON.parse(fs.readFileSync(filename, 'utf8')) };
    });
    pending.sort((a, b) => a.envelope.timestamp - b.envelope.timestamp ||
        a.envelope.source_id.localeCompare(b.envelope.source_id));
    for (const { filename, envelope } of pending) {
        if (envelope.group_id !== config.group_id || typeof envelope.message !== 'string' ||
            typeof envelope.source_id !== 'string' || !envelope.source_id.startsWith('whatsapp:')) {
            throw new Error('Pending intake does not match the configured group; inspect private pending files before switching groups.');
        }
        const response = spawnSync(pythonExecutable(process.platform, process.env, fs.existsSync), [
            '-B', '-m', 'app.background_processing.unattended', 'enqueue', '--keyword-only',
            '--source-id', envelope.source_id, '--posted-at', String(envelope.timestamp),
        ], {
            cwd: ROOT, input: envelope.message, encoding: 'utf8', windowsHide: true,
            timeout: 60000, env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
        });
        if (response.error || response.status !== 0) {
            throw new Error('Durable queue handoff failed; the message remains in the private pending folder.');
        }
        let result;
        try { result = JSON.parse(response.stdout); }
        catch { throw new Error('Unexpected queue response; pending intake retained for safe replay.'); }
        if (!result || typeof result !== 'object' ||
            !(Number.isInteger(result.job_id) || result.status === 'ignored')) {
            throw new Error('Queue did not acknowledge intake; pending message retained.');
        }
        // SQLite owns the ID/job atomically. A crash before deletion safely replays.
        fs.unlinkSync(filename);
        if (!result.job_id) counts.ignored += 1;
        else if (result.status === 'pending') counts.queued += 1;
        else counts.already_queued += 1;
        console.log(result.job_id ? `Queue job ${result.job_id}: ${result.status}` : 'Non-keyword group text ignored');
    }
    return counts;
}

// Re-read the selected group's recent messages and hand any that now match a
// trigger word to the queue. Queue source IDs make this safe to repeat: messages
// already queued return their original job instead of creating a duplicate.
function backfillEnvelopes(messages, config) {
    const envelopes = [];
    for (const message of messages) {
        const envelope = messageForIntake(message, config);
        if (envelope) envelopes.push(envelope);
    }
    return envelopes;
}

// Whether WhatsApp is still connected: it can drop, or its browser can freeze,
// without a "disconnected" event. Returns the [state, detail] to record.
async function connectionHealth(getState, waitMs = 20000) {
    let timer;
    const late = new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error('no answer from the WhatsApp page')), waitMs);
    });
    try {
        const state = await Promise.race([getState(), late]);
        return state === 'CONNECTED' ? ['ready', READY] : ['disconnected', `WhatsApp connection state: ${state}`];
    } catch (error) {
        return ['disconnected', `Could not check WhatsApp: ${error?.name || 'Error'}`];
    } finally {
        clearTimeout(timer);
    }
}

async function runBackfill(client, config) {
    let request;
    try { request = JSON.parse(fs.readFileSync(BACKFILL_REQUEST, 'utf8')); }
    catch (error) { if (error.code === 'ENOENT') return; request = {}; }
    console.log('Backfill: reading recent messages from the selected group');
    const chat = await client.getChatById(config.group_id);
    const messages = await chat.fetchMessages({ limit: BACKFILL_LIMIT });
    const envelopes = backfillEnvelopes(messages, config);
    for (const envelope of envelopes) spoolMessage(envelope);
    const counts = drainSpool(config);
    const result = {
        requested_at: request.requested_at ?? null, reason: request.reason ?? null,
        finished_at: new Date().toISOString(), scanned: messages.length,
        eligible: envelopes.length, ...counts,
    };
    writeJson(BACKFILL_RESULT, result);
    fs.rmSync(BACKFILL_REQUEST, { force: true });
    console.log(`Backfill: scanned ${result.scanned}, eligible ${result.eligible}, newly queued ${result.queued}, ` +
        `already queued ${result.already_queued}, no trigger word ${result.ignored}`);
}

function health(state, detail) {
    writeJson(HEALTH, { state, detail, updated_at: new Date().toISOString(), pid: process.pid });
}

function selectGroup(groupId) {
    if (!groupId) throw new Error('Usage: select GROUP_ID (use the exact ID returned by groups).');
    const groups = JSON.parse(fs.readFileSync(GROUPS, 'utf8'));
    const group = groups.find(item => item.id === groupId);
    if (!group) throw new Error('Group ID not found in the last linked-account group list. Run groups first.');
    if (fs.existsSync(SPOOL) && fs.readdirSync(SPOOL).some(name => name.endsWith('.json'))) {
        throw new Error('Pending intake must be processed or reviewed before changing the selected group.');
    }
    let old;
    try { old = readConfig(); }
    catch (error) { if (error.code !== 'ENOENT') throw error; }
    const config = {
        group_id: group.id, group_name: group.name,
        activated_at: old?.group_id === group.id ? old.activated_at : Math.floor(Date.now() / 1000) + 1,
        node_executable: process.execPath,
    };
    writeJson(CONFIG, config);
    console.log(JSON.stringify({ status: 'selected', ...config }, null, 2));
}

async function connect(mode) {
    if (!['pair', 'groups', 'run'].includes(mode)) throw new Error('Use pair, groups, select GROUP_ID, run, or status.');
    const config = mode === 'run' ? readConfig() : null;
    if (mode !== 'pair' && fs.existsSync(RELINK)) {
        throw new Error('WhatsApp needs interactive pairing again. Stop the listener and run pair.');
    }
    if (mode !== 'pair' && !fs.existsSync(path.join(STATE, 'auth', 'session-church-songs'))) {
        throw new Error('No saved WhatsApp session. Run pair first.');
    }
    const terminalQr = mode === 'pair' && headlessPairing(process.platform, process.env);
    const { Client, LocalAuth } = require('whatsapp-web.js');
    const client = new Client({
        authStrategy: new LocalAuth({ clientId: 'church-songs', dataPath: path.join(STATE, 'auth') }),
        puppeteer: puppeteerOptions(process.platform, process.env, mode !== 'pair' || terminalQr),
        webVersionCache: { type: 'none' },
        // Small cloud VMs can take well over the 30 s default to load WhatsApp Web.
        authTimeoutMs: process.platform === 'linux' ? 180000 : 0,
        deviceName: 'Church Song Script',
    });
    let stopping = false;
    let ready = false;
    let intake = Promise.resolve();
    let qrWork = Promise.resolve();
    const timeout = setTimeout(() => stop(1, 'Connection timed out; check connectivity or pair interactively.'),
        mode === 'pair' ? 15 * 60 * 1000 : 3 * 60 * 1000);
    async function stop(code, detail) {
        if (stopping) return;
        stopping = true;
        clearTimeout(timeout);
        health(code ? 'attention_required' : (mode === 'run' ? 'stopped' : 'paired'), detail);
        console.log(detail);
        const forceExit = setTimeout(() => process.exit(code), 8000);
        try { await client.destroy(); } catch { /* browser may already be closed */ }
        clearTimeout(forceExit);
        fs.rmSync(QR, { force: true });
        process.exit(code);
    }
    process.on('SIGINT', () => stop(0, 'Listener stopped'));
    process.on('SIGTERM', () => stop(0, 'Listener stopped'));
    process.on('uncaughtException', error => {
        console.error('Listener exception:', error.name || 'Error', error.message || 'Unknown error');
        void stop(1, 'Listener failed unexpectedly; inspect the private log and reconnect.');
    });
    process.on('unhandledRejection', error => {
        console.error('Listener operation error:', error?.name || 'Error', error?.message || String(error));
        void stop(1, 'Listener operation failed; inspect the private log. Pending intake is retained.');
    });
    client.on('qr', qr => {
        if (mode !== 'pair') {
            fs.writeFileSync(RELINK, 'Interactive pairing required\n', { mode: 0o600 });
            void stop(1, 'WhatsApp authorization expired. Stop the listener and run pair.');
            return;
        }
        qrWork = qrWork.then(async () => {
            if (stopping || ready) return;
            await require('qrcode').toFile(QR, qr, { width: 420, margin: 2 });
            if (terminalQr) {
                const art = await require('qrcode').toString(qr, { type: 'terminal', small: true });
                health('awaiting_scan', 'Scan the current terminal QR using WhatsApp > Linked devices > Link a device.');
                console.log(art);
                console.log(`Scan this QR with WhatsApp > Linked devices > Link a device (image also saved at ${QR}). A new QR is printed when it refreshes.`);
                return;
            }
            await client.pupPage.bringToFront();
            health('awaiting_scan', 'Scan the current QR in the pairing browser window using WhatsApp Linked devices.');
            console.log(`Scan the WhatsApp pairing QR in the browser window (image also saved at ${QR})`);
        }).catch(() => stop(1, 'Cannot write the private pairing QR image.'));
    });
    client.on('auth_failure', () => {
        fs.writeFileSync(RELINK, 'Authentication failed\n', { mode: 0o600 });
        void stop(1, 'WhatsApp authentication failed. Run pair interactively.');
    });
    client.on('disconnected', reason => {
        if (String(reason).toUpperCase().includes('LOGOUT')) {
            fs.writeFileSync(RELINK, 'Session logged out\n', { mode: 0o600 });
        }
        void stop(1, 'WhatsApp disconnected; the service supervisor can restart it. A revoked session requires pairing.');
    });
    if (mode === 'run') {
        // One event stream: message_create includes incoming and own-phone posts.
        client.on('message_create', message => {
            if (stopping) return;
            const envelope = messageForIntake(message, config);
            if (!envelope) return;
            try { spoolMessage(envelope); }
            catch { void stop(1, 'Cannot persist group intake; check disk space and private folder access.'); return; }
            intake = intake.then(() => drainSpool(config)).catch(() => stop(1, 'Queue handoff failed; pending intake is retained for restart.'));
        });
    }
    client.on('ready', () => {
        void (async () => {
            ready = true;
            clearTimeout(timeout);
            await qrWork;
            fs.rmSync(QR, { force: true });
            if (mode === 'pair') fs.rmSync(RELINK, { force: true });
            const groups = (await client.getChats()).filter(chat => chat.isGroup)
                .map(chat => ({ id: chat.id._serialized, name: chat.name }))
                .sort((a, b) => a.name.localeCompare(b.name));
            writeJson(GROUPS, groups);
            if (mode !== 'run') {
                console.log(JSON.stringify({ status: 'linked', groups }, null, 2));
                await stop(0, 'WhatsApp linked; select the intended group before starting unattended intake.');
                return;
            }
            if (!groups.some(group => group.id === config.group_id)) {
                await stop(1, 'Selected group is not available to the linked account. Stop and select the correct group.');
                return;
            }
            drainSpool(config);
            health('ready', READY);
            let checking = false;
            setInterval(async () => {
                if (stopping || checking) return;
                checking = true;
                const [state, detail] = await connectionHealth(() => client.getState());
                checking = false;
                if (stopping) return;
                if (state !== 'ready') console.error(detail);
                try { health(state, detail); } catch { console.error('Could not record the WhatsApp state'); }
            }, CONNECTION_POLL_MS).unref();
            console.log('WhatsApp listener ready for the selected group');
            const checkBackfill = () => {
                if (stopping) return;
                intake = intake.then(() => runBackfill(client, config))
                    .catch(error => {
                        // Live intake keeps running; record the failure instead of retrying forever.
                        const detail = `${error?.name || 'Error'}: ${error?.message || String(error)}`;
                        console.error('Backfill failed:', detail);
                        try {
                            writeJson(BACKFILL_RESULT, { finished_at: new Date().toISOString(), error: detail });
                            fs.rmSync(BACKFILL_REQUEST, { force: true });
                        } catch { /* reported in the log above */ }
                    });
            };
            checkBackfill();
            setInterval(checkBackfill, BACKFILL_POLL_MS).unref();
        })().catch(error => {
            console.error('WhatsApp startup failed:', error.name || 'Error', error.message || 'Unknown error');
            return stop(1, 'Could not finish WhatsApp startup; check the linked account and selected group.');
        });
    });
    health('connecting', 'Opening the local WhatsApp linked-device session.');
    if (mode === 'run') drainSpool(config);
    await client.initialize();
}

async function main() {
    fs.mkdirSync(STATE, { recursive: true });
    const [mode, groupId] = process.argv.slice(2);
    if (mode === 'select') return selectGroup(groupId);
    if (mode === 'status') {
        let config = null;
        let state = { state: 'not_paired' };
        if (fs.existsSync(CONFIG)) config = readConfig();
        if (fs.existsSync(HEALTH)) state = JSON.parse(fs.readFileSync(HEALTH, 'utf8'));
        console.log(JSON.stringify({ ...state, group_id: config?.group_id,
            group_name: config?.group_name, activated_at: config?.activated_at,
            pairing_required: fs.existsSync(RELINK),
            pending_handoffs: fs.existsSync(SPOOL) ? fs.readdirSync(SPOOL).filter(name => name.endsWith('.json')).length : 0,
            backfill_requested: fs.existsSync(BACKFILL_REQUEST),
            last_backfill: fs.existsSync(BACKFILL_RESULT) ? JSON.parse(fs.readFileSync(BACKFILL_RESULT, 'utf8')) : null,
            note: 'Last recorded listener state; check the service supervisor (scheduled task or container) to confirm the process is running.' }, null, 2));
        return;
    }
    await connect(mode);
}

module.exports = { messageForIntake, backfillEnvelopes, connectionHealth, stateDir, pythonExecutable, headlessPairing, puppeteerOptions, LINUX_CHROMIUM_ARGS };
if (require.main === module) main().catch(error => {
    console.error(error.message);
    process.exit(1);
});
