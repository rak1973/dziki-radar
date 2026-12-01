'use strict';

const assert = require('node:assert/strict');
const {test} = require('node:test');
const {execFileSync} = require('node:child_process');
const {mkdtemp, readFile, rm, writeFile} = require('node:fs/promises');
const {tmpdir} = require('node:os');
const path = require('node:path');
const model = require('./rotation-model');

function syntheticSnapshot() {
    // Korzystamy z prawdziwego kontraktu producenta i wyłącznie notowań testowych.
    return execFileSync(process.env.PYTHON || 'python3', ['-B', '-c', `
import json
from test_sector_rotation import SectorRotationTests
fixture = SectorRotationTests()
fixture.setUp()
for ticker in ("XLE", "XLB", "XLI", "XLY"):
    fixture.set_close(ticker, 0, 120)
for ticker in ("XLF", "XLC", "XLV"):
    fixture.set_close(ticker, 10, 110)
    fixture.set_close(ticker, 20, 120)
    fixture.set_close(ticker, 0, 105)
print(json.dumps(fixture.snapshot(), allow_nan=False))
`], {cwd: __dirname, encoding: 'utf8'});
}

test('progi kolorów, krawędzie przedziałów i osobny kolor dla braków', () => {
    for (const [value, color] of [
        [3, '#DC3038'], [2.999, '#F48A27'], [1.5, '#F48A27'], [1.499, '#F5CC36'],
        [0.501, '#F5CC36'], [0.5, '#E8DDBE'], [0, '#E8DDBE'], [-0.5, '#E8DDBE'],
        [-0.501, '#9162CB'], [-2, '#9162CB'], [-2.001, '#502080'],
        [null, '#3e4655'], [undefined, '#3e4655'], [NaN, '#3e4655'],
    ]) assert.equal(model.temperature(value).color, color, String(value));
    assert.equal(model.thresholdLabel(3), '≥ -0,5 i ≤ 0,5');
});

test('ranking odczytuje kolejność generatora i przekazuje kopię identyfikatorów', () => {
    const snapshot = model.parseSnapshot(syntheticSnapshot());
    assert.equal(snapshot.complete, true);
    assert.deepEqual(snapshot.dominant, ['15', '10', '20']);
    assert.deepEqual(snapshot.emerging, ['25', '50']);
    const context = model.explorerContext(snapshot);
    assert.deepEqual(context, {
        schema_version: 1, sector_taxonomy: 'GICS', as_of_session: snapshot.date, ranking_ready: true,
        dominant_sector_ids: ['15', '10', '20'], emerging_sector_ids: ['25', '50'],
    });
    context.dominant_sector_ids.pop();
    assert.equal(snapshot.dominant.length, 3);
    const raw = JSON.parse(syntheticSnapshot());
    raw.emerging_sector_ids[0] = raw.dominant_sector_ids[0];
    assert.throws(() => model.parseSnapshot(JSON.stringify(raw)), /Ranking/);
});

function incomplete(text) {
    const raw = JSON.parse(text);
    raw.sectors.pop();
    raw.sectors[0].windows['5'].relative_strength_pp = null;
    raw.sectors[0].windows['10'].volume_change_pct = null;
    raw.coverage.ranking_ready = false;
    raw.dominant_sector_ids = [];
    raw.emerging_sector_ids = [];
    for (const row of raw.sectors) row.classification = {status: 'unclassified', rank: null};
    return JSON.stringify(raw);
}

test('częściowa migawka zachowuje 11 wierszy bez wypełniania braków zerami', () => {
    const snapshot = model.parseSnapshot(incomplete(syntheticSnapshot()));
    assert.equal(snapshot.rows.length, 11);
    assert.equal(snapshot.rows[10].ticker, 'XLRE');
    assert.equal(snapshot.rows[10].windows, undefined);
    assert.equal(snapshot.rows[0].windows['5'].relative_strength_pp, null);
    assert.equal(snapshot.comparable, 9);
    assert.equal(snapshot.volumeReady, 9);
    assert.equal(snapshot.complete, false);
    assert.deepEqual(snapshot.dominant, []);
});

test('lokalny odczyt odrzuca zły JSON, wersję, datę, zbyt duży plik i błąd odczytu', async () => {
    const file = (text, size = 10) => ({size, text: async () => text});
    const good = syntheticSnapshot();
    assert.equal((await model.readSnapshot(file(good))).complete, true);
    await assert.rejects(() => model.readSnapshot(file('{')), /poprawnym JSON/);
    await assert.rejects(() => model.readSnapshot(file(good, 1048577)), /za duży/);
    await assert.rejects(() => model.readSnapshot({
        size: 10, text: async () => { throw new Error('test'); },
    }), /odczytać pliku/);
    const raw = JSON.parse(good);
    raw.schema_version = 999;
    await assert.rejects(() => model.readSnapshot(file(JSON.stringify(raw))), /schemat 1/);
    raw.schema_version = 1;
    raw.as_of_session = '2026-02-31';
    await assert.rejects(() => model.readSnapshot(file(JSON.stringify(raw))), /Data sesji/);
});

test('aktualność odnosi się do daty w Nowym Jorku', () => {
    const now = new Date('2026-12-01T02:00:00Z');
    assert.equal(model.freshness('2026-11-30', now).attention, false);
    assert.equal(model.freshness('2026-11-25', now).attention, true);
    assert.equal(model.freshness('2026-12-01', now).text, 'Data w przyszłości');
});

test('Chromium: lokalny plik, mapa, ranking, szczegóły i obsługa błędu bez sieci', async () => {
    const {chromium} = require('playwright');
    const browser = await chromium.launch({
        executablePath: process.env.CHROMIUM || undefined,
    });
    try {
        const page = await browser.newPage({viewport: {width: 1280, height: 900}, offline: true});
        const external = [];
        const errors = [];
        page.on('request', request => {
            if (!request.url().startsWith('http://127.0.0.1:8123/')) external.push(request.url());
        });
        page.on('pageerror', error => errors.push(error.message));
        const contentTypes = new Map([
            ['sector-rotation.html', 'text/html'], ['sector-rotation.css', 'text/css'],
            ['rotation-model.js', 'text/javascript'], ['sector-rotation.js', 'text/javascript'],
        ]);
        await page.route('**/*', async route => {
            const url = new URL(route.request().url());
            const file = url.pathname.slice(1);
            if (url.origin !== 'http://127.0.0.1:8123' || !contentTypes.has(file)) {
                await route.abort();
                return;
            }
            await route.fulfill({contentType: contentTypes.get(file), body: await readFile(path.join(__dirname, file))});
        });
        await page.goto('http://127.0.0.1:8123/sector-rotation.html');
        await page.getByRole('button', {name: 'Pokaż przykład'}).click();
        assert.equal(await page.locator('#sectors tr').count(), 11);
        assert.equal(await page.locator('#dominant li').count(), 3);
        assert.equal(await page.locator('#emerging li').count(), 2);
        assert.match(await page.locator('#freshness').innerText(), /syntetyczne/);
        assert.equal(await page.locator('#sectors tr').first().locator('.heat-cell').first()
            .evaluate(cell => getComputedStyle(cell).backgroundColor), 'rgb(244, 138, 39)');
        assert.deepEqual(await page.evaluate(() => window.DzikiRadarRotation.getExplorerContext().dominant_sector_ids), []);

        const content = syntheticSnapshot();
        const snapshot = JSON.parse(content);
        const load = buffer => page.locator('#snapshot').setInputFiles({
            name: 'sector_rotation.json', mimeType: 'application/json', buffer: Buffer.from(buffer),
        });
        await load(content);
        await page.waitForFunction(() => document.getElementById('coverage').textContent === '11/11 RS · 11/11 wolumen');
        assert.deepEqual(await page.locator('#dominant strong').allTextContents(), ['XLB', 'XLE', 'XLI']);
        assert.deepEqual(await page.evaluate(() => window.DzikiRadarRotation.getExplorerContext().emerging_sector_ids),
            snapshot.emerging_sector_ids);
        await page.setViewportSize({width: 390, height: 844});
        await page.getByRole('button', {name: 'Szczegóły: Energia, XLE'}).first().click();
        assert.match(await page.locator('#sector-detail').innerText(), /Przyspieszenie A5/);
        assert.equal(await page.evaluate(() => document.activeElement.id), 'sector-title');
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);

        await load(incomplete(content));
        await page.waitForFunction(() => document.getElementById('coverage').textContent === '9/11 RS · 9/11 wolumen');
        assert.match(await page.locator('#feedback').innerText(), /niekompletna/);
        assert.match(await page.locator('#dominant').innerText(), /niedostępny/);
        await page.locator('[data-sector-id="60"] .sector-button').click();
        assert.match(await page.locator('#sector-detail').innerText(), /Brak danych/);

        await page.evaluate(() => {
            const read = File.prototype.text;
            File.prototype.text = function () {
                return new Promise(resolve => { window.finishRead = () => resolve(read.call(this)); });
            };
        });
        await load('{');
        await page.waitForSelector('#rotation-content[aria-busy="true"]');
        assert.equal(await page.locator('.heat-cell').first().evaluate(cell => getComputedStyle(cell).animationName), 'shimmer');
        await page.evaluate(() => window.finishRead());
        await page.waitForFunction(() => document.getElementById('feedback-text').textContent.includes('JSON-em'));
        assert.equal(await page.locator('#rotation-content').getAttribute('aria-busy'), 'false');
        assert.equal(await page.locator('.rooster').isVisible(), true);
        assert.deepEqual(errors, []);
        assert.deepEqual(external, []);
    } finally {
        await browser.close();
    }
});

test('Chromium: skrót automatycznie czyta prywatną migawkę przez localhost', {timeout: 20000}, async () => {
    const {chromium} = require('playwright');
    const {spawn} = require('node:child_process');
    const {once} = require('node:events');
    const {createInterface} = require('node:readline');
    const directory = await mkdtemp(path.join(tmpdir(), 'dziki-radar-test-'));
    let browser;
    let server;
    let closed;
    try {
        await writeFile(path.join(directory, 'sector_rotation.json'), syntheticSnapshot());
        server = spawn(process.env.PYTHON || 'python3', ['-B', '-u', '-c', `
import sys
from pathlib import Path
from radar_local import _Viewer
with _Viewer(Path(sys.argv[1])) as server:
    print(f'{server.origin}/sector-rotation.html#local={server.token}', flush=True)
    server.serve_forever()
`, directory], {cwd: __dirname});
        const lines = createInterface({input: server.stdout});
        closed = once(server, 'close');
        const [url] = await Promise.race([
            once(lines, 'line'),
            closed.then(() => { throw new Error('Lokalny serwer testowy zakończył pracę.'); }),
        ]);
        browser = await chromium.launch({executablePath: process.env.CHROMIUM || undefined});
        const page = await browser.newPage();
        const origin = new URL(url).origin;
        const external = [];
        await page.route('**/*', route => {
            if (new URL(route.request().url()).origin === origin) return route.continue();
            external.push(route.request().url());
            return route.abort();
        });
        await page.goto(url);
        await page.waitForFunction(() => document.getElementById('coverage').textContent === '11/11 RS · 11/11 wolumen');
        assert.equal(new URL(page.url()).hash, '');
        assert.deepEqual(await page.locator('#dominant strong').allTextContents(), ['XLB', 'XLE', 'XLI']);
        assert.equal(await page.evaluate(async () => (await fetch('/private-snapshot')).status), 403);
        assert.deepEqual(external, []);
    } finally {
        if (browser) await browser.close();
        if (server) {
            server.kill();
            await closed;
        }
        await rm(directory, {recursive: true, force: true});
    }
});
