// Offline mit simulierten Browser- und Dateihandles, ohne REW oder Bildschirmzugriff.
// Aufruf aus der Arbeitskopie mit node --test tests/sichtcheck.test.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const {webcrypto, createHash} = require('node:crypto');
const html = fs.readFileSync(path.join(__dirname, '../scripts/REW-Sichtcheck.html'), 'utf8');
const source = html.match(/<script>([\s\S]*?)<\/script>/)[1];

function mock(options = {}) {
    const files = new Map();
    const events = {};
    const timers = new Set();
    const track = {
        readyState: 'live', muted: false, surface: options.surface || 'window',
        getSettings() {return {displaySurface: this.surface};},
        stop() {this.readyState = 'ended';}
    };
    const audio = {stop() {this.stopped = true;}};
    const stream = {
        getVideoTracks: () => [track],
        getTracks: () => options.audio ? [track, audio] : [track]
    };
    const dir = {
        name: options.name || 'Astra-Sichtcheck',
        async getFileHandle(name, mode) {
            if (name === 'sichtziel.txt') {
                assert.equal(mode, undefined);
                return {getFile: () => ({text: () => options.marker || 'Astra-Sichtcheck-v1\n'})};
            }
            assert.equal(mode.create, true);
            return {async createWritable() {
                let buffer;
                return {
                    async write(data) {
                        if (options.denyWrite) throw new Error('Zugriff');
                        if (options.barrier && name === 'Aktuell.png') await options.barrier();
                        buffer = data;
                    },
                    async abort() {buffer = null;},
                    async close() {files.set(name, buffer);}
                };
            }};
        }
    };
    let n = 0;
    class ImageCapture {
        async grabFrame() {
            if (options.badFrame) throw new Error('Kein Bild');
            return {width: 21, height: 9, id: ++n, close() {}};
        }
    }
    function canvas() {
        let frame;
        return {
            getContext: () => ({drawImage: bitmap => {frame = bitmap.id;}}),
            toBlob: (cb, type) => cb(new Blob(['Bild ' + frame], {type}))
        };
    }
    const ui = Object.fromEntries([...html.matchAll(/ id="([^"]+)"/g)]
        .map(match => [match[1], {disabled: true}]));
    Object.assign(ui.preview, canvas());
    const display = async settings => {
        events.settings = settings;
        if (options.cancel) throw new Error('Abbruch');
        return stream;
    };
    const world = {
        ImageCapture, crypto: webcrypto, URL,
        location: {protocol: 'file:', href: 'file:///C:/Test%20Ort/REW-Sichtcheck.html'},
        document: {getElementById: id => ui[id], createElement: canvas},
        navigator: {mediaDevices: {getDisplayMedia: display}},
        window: {
            isSecureContext: !options.insecure, ImageCapture,
            showDirectoryPicker: async () => dir,
            addEventListener: (event, action) => {events[event] = action;}
        },
        setTimeout: (fn, delay) => {
            assert.equal(delay, 5000);
            timers.add(fn);
            return fn;
        },
        clearTimeout: fn => timers.delete(fn)
    };
    vm.runInNewContext(source, world);
    async function tick() {
        assert.equal(timers.size, 1);
        const [fn] = timers;
        timers.delete(fn);
        await fn();
    }
    const status = () => JSON.parse(files.get('Status.json'));
    return {ui, files, status, events, track, audio, timers, tick};
}

test('Ohne sichere Umgebung bleibt alles gesperrt', () => {
    const {ui, files} = mock({insecure: true});
    assert.ok(ui.folder.disabled && ui.pick.disabled && ui.desktop.disabled && ui.start.disabled);
    assert.equal(files.size, 0);
});

for (const invalid of [{name: 'Desktop'}, {marker: 'fremder Ordner'}]) {
    test('Kein Schreiben in falsches Ziel ' + JSON.stringify(invalid), async () => {
        const {ui, files} = mock(invalid);
        await ui.folder.onclick();
        assert.ok(ui.pick.disabled && ui.desktop.disabled);
        assert.equal(files.size, 0);
    });
}

for (const options of [
    {surface: 'browser'}, {surface: 'monitor'}, {surface: 'unbekannt'}, {audio: true},
    {surface: 'window', desktop: true}, {cancel: true}, {badFrame: true}
]) {
    test('Freigabe verweigert ' + JSON.stringify(options), async () => {
        const {ui, files, track, audio} = mock(options);
        await ui.folder.onclick();
        await (options.desktop ? ui.desktop : ui.pick).onclick();
        assert.ok(ui.start.disabled);
        assert.equal(files.size, 0);
        if (!options.cancel) assert.equal(track.readyState, 'ended');
        if (options.audio) assert.ok(audio.stopped);
    });
}

for (const surface of ['window', 'monitor']) {
    test(surface + ' · Vorschau, zwei Bildwechsel, Stopp und Neustart', async () => {
        const {ui, files, events, track, status, tick, timers} = mock({surface});
        assert.equal(ui.path.textContent, 'C:\\Test Ort\\Astra-Sichtcheck');
        assert.ok(ui.pick.disabled && ui.desktop.disabled && ui.start.disabled);
        await ui.folder.onclick();
        const choose = surface === 'window' ? ui.pick : ui.desktop;
        await choose.onclick();
        assert.equal(events.settings.audio, false);
        assert.equal(events.settings.video.displaySurface, surface);
        assert.equal(events.settings.monitorTypeSurfaces, surface === 'window' ? 'exclude' : 'include');
        assert.equal(files.size, 0);
        assert.ok(!ui.start.disabled && !ui.stop.disabled && ui.preview.hidden === false);
        await ui.start.onclick();
        assert.equal(status().state, surface);
        assert.equal(status().frame, 1);
        assert.equal(await files.get('Aktuell.png').text(), 'Bild 2');
        await tick();
        assert.equal(status().frame, 2);
        assert.equal(status().sha256, createHash('sha256').update('Bild 3').digest('hex'));
        assert.equal(files.size, 2);
        await ui.stop.onclick();
        assert.equal(track.readyState, 'ended');
        assert.equal(status().state, 'stopped');
        assert.ok(!choose.disabled && ui.start.disabled && ui.stop.disabled);
        assert.equal(timers.size, 0);
        track.readyState = 'live';
        await choose.onclick();
        assert.equal(status().state, 'stopped');
        await ui.start.onclick();
        assert.equal(status().frame, 1);
        await track.onended();
        assert.equal(status().state, 'stopped');
    });
}

test('Abbruch während des Schreibens lässt keinen aktiven Status zurück', async () => {
    let release, signal;
    const start = new Promise(resolve => {signal = resolve;});
    const {ui, status, track, files, timers} = mock({barrier: () => {
        signal();
        return new Promise(resolve => {release = resolve;});
    }});
    await ui.folder.onclick();
    await ui.pick.onclick();
    const saving = ui.start.onclick();
    await start;
    const stopped = ui.stop.onclick();
    assert.equal(track.readyState, 'ended');
    release();
    await Promise.all([saving, stopped]);
    assert.equal(files.has('Aktuell.png'), false);
    assert.equal(status().state, 'stopped');
    assert.equal(timers.size, 0);
});

test('Schreibfehler beendet die Freigabe', async () => {
    const {ui, track, files} = mock({denyWrite: true});
    await ui.folder.onclick();
    await ui.pick.onclick();
    await ui.start.onclick();
    assert.equal(track.readyState, 'ended');
    assert.ok(ui.start.disabled && ui.pick.disabled);
    assert.equal(files.size, 0);
});

for (const event of ['onmute', 'pagehide', 'sourcechange']) {
    test('Bildquelle geht verloren · ' + event, async () => {
        const {ui, status, timers, track, events, tick} = mock();
        await ui.folder.onclick();
        await ui.pick.onclick();
        await ui.start.onclick();
        if (event === 'pagehide') {
            events.pagehide();
            await new Promise(resolve => setImmediate(resolve));
        } else if (event === 'sourcechange') {
            track.surface = 'monitor';
            await tick();
        } else {
            await track.onmute();
        }
        assert.equal(status().state, 'stopped');
        assert.equal(track.readyState, 'ended');
        assert.equal(timers.size, 0);
    });
}
