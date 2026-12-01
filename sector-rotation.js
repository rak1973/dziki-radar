'use strict';

(() => {
    const model = RotationModel;
    const element = id => document.getElementById(id);
    const number = new Intl.NumberFormat('pl-PL', {
        maximumFractionDigits: 2, minimumFractionDigits: 2, signDisplay: 'exceptZero',
    });
    const dateFormat = new Intl.DateTimeFormat('pl-PL', {dateStyle: 'long', timeZone: 'UTC'});
    let snapshot = null;
    let selectedId = null;
    let isDemo = false;
    let requestId = 0;

    // Interfejs w tej samej stronie. Zwraca kopię samych identyfikatorów i metadanych.
    window.DzikiRadarRotation = Object.freeze({
        getExplorerContext: () => model.explorerContext(isDemo ? null : snapshot),
    });

    function create(tag, text, className) {
        const node = document.createElement(tag);
        if (text !== undefined) node.textContent = text;
        if (className) node.className = className;
        return node;
    }

    function valueText(value) {
        return Number.isFinite(value) ? number.format(value) : '—';
    }

    function applyColor(node, config) {
        node.style.setProperty('--tile', config.color);
        node.style.setProperty('--tile-ink', config.ink);
    }

    function feedback(kind, text) {
        element('feedback').hidden = !text;
        element('feedback').dataset.kind = kind;
        element('feedback-text').textContent = text;
    }

    function focusSector(id) {
        selectedId = id;
        for (const row of element('sectors').rows) {
            const selected = row.dataset.sectorId === id;
            row.classList.toggle('selected', selected);
            for (const button of row.querySelectorAll('button')) {
                button.setAttribute('aria-pressed', String(selected));
            }
        }
        renderDetails();
        if (matchMedia('(max-width: 900px)').matches) {
            element('sector-title').focus();
        }
    }

    function sectorButton(row, className, name) {
        const button = create('button', undefined, className);
        button.type = 'button';
        button.setAttribute('aria-label', name);
        button.setAttribute('aria-controls', 'detail');
        button.addEventListener('click', () => focusSector(row.sector_id));
        return button;
    }

    function renderMap() {
        const rows = (snapshot?.rows ?? model.sectors).map(row => {
            const tr = create('tr');
            tr.dataset.sectorId = row.sector_id;
            tr.classList.toggle('selected', selectedId === row.sector_id);
            const th = create('th');
            th.scope = 'row';
            const title = sectorButton(row, 'sector-button', `Szczegóły: ${row.name}, ${row.ticker}`);
            title.append(create('strong', row.ticker), document.createTextNode(row.name));
            th.append(title);
            tr.append(th);
            for (const window of model.windows) {
                const relative = row.windows?.[window].relative_strength_pp;
                const config = model.temperature(relative);
                const td = create('td');
                const cell = sectorButton(row, 'heat-cell',
                    `${row.name}, ${window} sesji: ${relative == null ? 'brak danych' : valueText(relative) + ' p.p.'}`);
                cell.textContent = valueText(relative);
                cell.title = config.label;
                applyColor(cell, config);
                td.append(cell);
                tr.append(td);
            }
            for (const button of tr.querySelectorAll('button')) {
                button.setAttribute('aria-pressed', String(selectedId === row.sector_id));
            }
            return tr;
        });
        element('sectors').replaceChildren(...rows);
    }

    function renderLegend() {
        element('legend').replaceChildren(...[...model.temperatures, model.missing].map((config, index) => {
            const item = create('li');
            const swatch = create('span', undefined, 'swatch');
            swatch.setAttribute('aria-hidden', 'true');
            applyColor(swatch, config);
            const threshold = config === model.missing ? '' : ` ${model.thresholdLabel(index)}`;
            item.append(swatch, document.createTextNode(config.label + threshold));
            return item;
        }));
    }

    function renderRanking(id, ids) {
        const section = element(id);
        if (!snapshot?.rankingReady || ids.length === 0) {
            section.replaceChildren(create('p', snapshot?.rankingReady ? 'Brak zakwalifikowanych sektorów.' : 'Ranking niedostępny.'));
            return;
        }
        const list = create('ol');
        for (const sectorId of ids) {
            const row = snapshot.rows.find(sector => sector.sector_id === sectorId);
            const item = create('li');
            const button = sectorButton(row, 'rank-entry', `Szczegóły: ${row.name}, ${row.ticker}`);
            button.append(create('strong', row.ticker), document.createTextNode(row.name));
            item.append(button);
            list.append(item);
        }
        section.replaceChildren(list);
    }

    function renderDetails() {
        const detail = element('sector-detail');
        const row = (snapshot?.rows ?? model.sectors).find(sector => sector.sector_id === selectedId);
        const title = element('sector-title');
        title.textContent = row ? `${row.ticker} · ${row.name}` : 'Szczegóły sektora';
        detail.replaceChildren();
        if (!row?.windows) {
            detail.append(create('p', row ? 'Brak danych dla tego sektora.' : 'Wybierz sektor na mapie.'));
            return;
        }

        const table = create('table', undefined, 'details-table');
        table.setAttribute('aria-label', 'Zwrot z ceny, siła względna i zmiana wolumenu');
        const head = table.createTHead().insertRow();
        for (const label of ['Sesje', 'Zwrot %', 'RS p.p.', 'Wolumen %']) {
            const th = create('th', label);
            th.scope = 'col';
            head.append(th);
        }
        const body = table.createTBody();
        for (const window of model.windows) {
            const values = row.windows[window];
            const line = body.insertRow();
            const th = create('th', window);
            th.scope = 'row';
            line.append(th);
            for (const key of ['return_pct', 'relative_strength_pp', 'volume_change_pct']) {
                line.insertCell().textContent = valueText(values[key]);
            }
        }
        detail.append(table, create('p', row.acceleration_a5_pp === null
            ? 'Przyspieszenie A5: brak danych' : `Przyspieszenie A5: ${valueText(row.acceleration_a5_pp)} p.p.`));
    }

    function render() {
        element('session').textContent = snapshot?.date ? dateFormat.format(new Date(snapshot.date)) : '—';
        element('coverage').textContent = snapshot
            ? `${snapshot.comparable}/11 RS · ${snapshot.volumeReady}/11 wolumen` : '—';
        element('freshness').textContent = isDemo ? 'Dane syntetyczne'
            : snapshot ? model.freshness(snapshot.date).text : 'Brak migawki';
        renderMap();
        renderRanking('dominant', snapshot?.dominant ?? []);
        renderRanking('emerging', snapshot?.emerging ?? []);
        renderDetails();
    }

    function showSnapshot(data, demo) {
        snapshot = data;
        selectedId = null;
        isDemo = demo;
        render();
        if (demo) {
            feedback('info', 'Przykład syntetyczny. Wczytaj własny plik, aby zobaczyć prywatne wyniki.');
        } else if (!data.complete) {
            feedback('attention', 'Migawka jest niekompletna. Sprawdź dane SPY i pokrycie sektorów lub wczytaj nowszy plik.');
        } else if (model.freshness(data.date).attention) {
            feedback('attention', 'Sprawdź datę migawki i w razie potrzeby wczytaj nowszy plik.');
        } else {
            feedback('info', 'Wczytano kompletną migawkę. Plik pozostaje w przeglądarce.');
        }
    }

    async function load(read) {
        const current = ++requestId;
        snapshot = null;
        selectedId = null;
        isDemo = false;
        render();
        element('rotation-content').setAttribute('aria-busy', 'true');
        feedback('info', 'Odczyt i sprawdzanie lokalnego pliku…');
        try {
            const data = await read();
            if (current === requestId) showSnapshot(data, false);
        } catch (error) {
            if (current === requestId) feedback('attention', error.message);
        } finally {
            if (current === requestId) element('rotation-content').setAttribute('aria-busy', 'false');
        }
    }

    element('snapshot').addEventListener('change', event => {
        const [file] = event.target.files;
        event.target.value = '';
        if (file) void load(() => model.readSnapshot(file));
    });
    element('demo').addEventListener('click', () => {
        ++requestId;
        element('rotation-content').setAttribute('aria-busy', 'false');
        showSnapshot(model.demoSnapshot(), true);
    });
    renderLegend();
    render();

    const local = /^#local=([A-Za-z0-9_-]{43})$/.exec(location.hash);
    if (location.protocol === 'http:' && location.hostname === '127.0.0.1' && local) {
        history.replaceState(null, '', location.pathname + location.search);
        void load(async () => {
            let response;
            try {
                response = await fetch('/private-snapshot', {
                    headers: {'X-Dziki-Token': local[1]}, cache: 'no-store', credentials: 'omit',
                });
            } catch {
                throw new Error('Nie można odczytać lokalnej migawki. Wybierz JSON ręcznie.');
            }
            if (!response.ok) {
                throw new Error('Brak dostępnej migawki. Użyj Aktualizuj Radar lub wybierz JSON ręcznie.');
            }
            return model.readSnapshot(await response.blob());
        });
    }
})();
