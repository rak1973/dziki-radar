'use strict';

const RotationModel = (() => {
    const windows = ['5', '10', '20'];
    const sectors = [
        ['10', 'XLE', 'Energia'], ['15', 'XLB', 'Materiały'],
        ['20', 'XLI', 'Przemysł'], ['25', 'XLY', 'Dobra konsumpcyjne uznaniowe'],
        ['30', 'XLP', 'Dobra konsumpcyjne podstawowe'], ['35', 'XLV', 'Ochrona zdrowia'],
        ['40', 'XLF', 'Finanse'], ['45', 'XLK', 'Technologie informacyjne'],
        ['50', 'XLC', 'Usługi komunikacyjne'], ['55', 'XLU', 'Usługi użyteczności publicznej'],
        ['60', 'XLRE', 'Nieruchomości'],
    ].map(([sector_id, ticker, name]) => ({sector_id, ticker, name}));

    // Kolejność od najwyższego progu. Brak inclusive oznacza próg otwarty.
    const temperatures = [
        {label: 'Gorący', color: '#DC3038', ink: '#120607', minimum: 3, inclusive: true},
        {label: 'Rozgrzany', color: '#F48A27', ink: '#241204', minimum: 1.5, inclusive: true},
        {label: 'Ciepły', color: '#F5CC36', ink: '#211800', minimum: 0.5},
        {label: 'Neutralny', color: '#E8DDBE', ink: '#221d16', minimum: -0.5, inclusive: true},
        {label: 'Chłodny', color: '#9162CB', ink: '#10071c', minimum: -2, inclusive: true},
        {label: 'Zimny', color: '#502080', ink: '#ffffff', minimum: -Infinity},
    ];
    const missing = {label: 'Brak danych', color: '#3e4655', ink: '#ffffff'};
    const number = new Intl.NumberFormat('pl-PL', {maximumFractionDigits: 2});
    const temperature = value => Number.isFinite(value)
        ? temperatures.find(({minimum, inclusive}) => value > minimum || (inclusive && value === minimum))
        : missing;

    function thresholdLabel(index) {
        const {minimum, inclusive} = temperatures[index];
        const upper = temperatures[index - 1];
        const start = minimum === -Infinity ? '' : `${inclusive ? '≥' : '>'} ${number.format(minimum)}`;
        const end = upper ? `${upper.inclusive ? '<' : '≤'} ${number.format(upper.minimum)}` : '';
        return [start, end].filter(Boolean).join(' i ');
    }

    const record = value => value !== null && typeof value === 'object' && !Array.isArray(value);
    const metric = value => value === null || Number.isFinite(value);
    function validDate(value) {
        if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
        const date = new Date(value);
        return Number.isFinite(+date) && date.toISOString().slice(0, 10) === value;
    }
    function check(condition, message = 'Dane nie odpowiadają schematowi migawki.') {
        if (!condition) throw new Error(message);
    }

    function parseSnapshot(text) {
        let data;
        try {
            data = JSON.parse(text);
        } catch {
            throw new Error('Plik nie jest poprawnym JSON-em.');
        }
        check(record(data));
        check(data.schema_version === 1 && data.methodology_version === 2,
            'Wymagany jest schemat 1 i metodologia 2. Wygeneruj migawkę aktualnym generatorem.');
        check(data.sector_taxonomy === 'GICS' && Array.isArray(data.windows_sessions) && data.windows_sessions.length === 3
            && windows.every((window, index) => data.windows_sessions[index] === Number(window)));
        check(['split_adjusted_close', 'split_and_dividend_adjusted_close'].includes(data.price_basis)
            && data.volume_measure === 'traded_shares');
        check(data.as_of_session === null || validDate(data.as_of_session), 'Data sesji jest nieprawidłowa.');
        check(record(data.benchmark) && data.benchmark.ticker === 'SPY' && record(data.benchmark.windows));
        check(record(data.coverage) && typeof data.coverage.ranking_ready === 'boolean');
        check(Number.isInteger(data.coverage.sessions_considered) && data.coverage.sessions_considered >= 0
            && data.coverage.sessions_considered <= 40
            && (data.as_of_session !== null) === (data.coverage.sessions_considered > 0));
        check(Array.isArray(data.sectors) && data.sectors.length <= sectors.length);

        const byId = new Map();
        for (const row of data.sectors) {
            check(record(row));
            const sector = sectors.find(item => item.sector_id === row.sector_id);
            check(sector && sector.ticker === row.ticker && !byId.has(row.sector_id));
            check(record(row.windows) && metric(row.acceleration_a5_pp));
            for (const window of windows) {
                const values = row.windows[window];
                check(record(values) && ['return_pct', 'relative_strength_pp', 'volume_change_pct']
                    .every(key => metric(values[key])));
            }
            check(record(row.classification) && ['dominant', 'emerging', 'unranked', 'unclassified']
                .includes(row.classification.status));
            byId.set(row.sector_id, {...sector, windows: row.windows,
                acceleration_a5_pp: row.acceleration_a5_pp, classification: row.classification});
        }
        check(windows.every(window => {
            const values = data.benchmark.windows[window];
            return record(values) && metric(values.return_pct) && metric(values.volume_change_pct);
        }));
        const comparable = [...byId.values()].filter(row => row.acceleration_a5_pp !== null
            && windows.every(window => row.windows[window].relative_strength_pp !== null)).length;
        const volumeReady = [...byId.values()].filter(row => windows.every(window =>
            row.windows[window].volume_change_pct !== null)).length;
        const benchmarkReady = windows.every(window => data.benchmark.windows[window].return_pct !== null);
        const rankingReady = data.coverage.ranking_ready;
        check(!rankingReady || (benchmarkReady && comparable === sectors.length),
            'Ranking wymaga porównywalnych danych SPY i wszystkich 11 sektorów.');

        const used = new Set();
        function ranking(ids, limit, classification) {
            check(Array.isArray(ids) && ids.length <= limit && (rankingReady || ids.length === 0),
                'Ranking w pliku jest nieprawidłowy.');
            return ids.map((id, index) => {
                const row = byId.get(id);
                check(row && !used.has(id) && row.classification.status === classification
                    && row.classification.rank === index + 1, 'Ranking w pliku jest nieprawidłowy.');
                used.add(id);
                return id;
            });
        }
        const dominant = ranking(data.dominant_sector_ids, 3, 'dominant');
        const emerging = ranking(data.emerging_sector_ids, 2, 'emerging');
        check([...byId.values()].every(row =>
            used.has(row.sector_id) === ['dominant', 'emerging'].includes(row.classification.status)),
            'Klasyfikacja sektorów jest niespójna z rankingiem.');

        return {
            date: data.as_of_session, rows: sectors.map(sector => byId.get(sector.sector_id) || sector),
            comparable, volumeReady, benchmarkReady, rankingReady, dominant, emerging,
            complete: rankingReady && windows.every(window => data.benchmark.windows[window].volume_change_pct !== null)
                && volumeReady === sectors.length && data.coverage.sessions_considered === 40,
        };
    }

    async function readSnapshot(file) {
        check(file && typeof file.text === 'function', 'Wybierz plik sector_rotation.json.');
        check(file.size <= 1024 * 1024, 'Plik jest za duży. Wybierz migawkę o rozmiarze do 1 MB.');
        let text;
        try {
            text = await file.text();
        } catch {
            throw new Error('Nie udało się odczytać pliku. Spróbuj wybrać go ponownie.');
        }
        return parseSnapshot(text);
    }

    function freshness(date, now = new Date()) {
        if (date === null) return {text: 'Brak daty sesji', attention: true};
        const parts = new Intl.DateTimeFormat('en-CA', {
            timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit',
        }).formatToParts(now);
        const part = name => parts.find(item => item.type === name).value;
        const marketDate = `${part('year')}-${part('month')}-${part('day')}`;
        const age = (Date.parse(marketDate) - Date.parse(date)) / 86400000;
        if (age < 0) return {text: 'Data w przyszłości', attention: true};
        if (age === 0) return {text: 'Data zgodna z dzisiejszą datą w Nowym Jorku', attention: false};
        return {text: `Wiek migawki: ${age} dni kalendarzowych`, attention: age > 4};
    }

    function explorerContext(snapshot) {
        return {
            schema_version: 1, as_of_session: snapshot?.date ?? null,
            ranking_ready: snapshot?.rankingReady ?? false,
            sector_taxonomy: 'GICS',
            dominant_sector_ids: [...(snapshot?.dominant ?? [])],
            emerging_sector_ids: [...(snapshot?.emerging ?? [])],
        };
    }

    function demoSnapshot() {
        const values = [
            [2.4, 4.1, 5.3], [0.2, -0.8, -1.6], [1.1, 0.7, 0.3],
            [2, -0.2, -0.5], [-0.8, -1.9, -2.6], [0.1, 0.3, 0.2],
            [0.7, 1.8, 2.3], [4.1, 3.2, 4.8], [-0.2, 0.6, 1.1],
            [-1.6, -2.2, -3.1], [1.7, -0.5, -0.7],
        ];
        const dominant = ['10', '45', '40'];
        const emerging = ['25', '60'];
        return parseSnapshot(JSON.stringify({
            schema_version: 1, methodology_version: 2, sector_taxonomy: 'GICS', windows_sessions: [5, 10, 20],
            price_basis: 'split_adjusted_close', volume_measure: 'traded_shares',
            as_of_session: '2026-11-27', benchmark: {ticker: 'SPY', windows: Object.fromEntries(
                windows.map(window => [window, {return_pct: 0.4, volume_change_pct: 2}]))},
            coverage: {ranking_ready: true, sessions_considered: 40},
            dominant_sector_ids: dominant, emerging_sector_ids: emerging,
            sectors: sectors.map((sector, i) => {
                const dominantRank = dominant.indexOf(sector.sector_id) + 1;
                const emergingRank = emerging.indexOf(sector.sector_id) + 1;
                return {...sector, acceleration_a5_pp: i % 4 - 0.5,
                    classification: {status: dominantRank ? 'dominant' : emergingRank ? 'emerging' : 'unranked',
                        rank: dominantRank || emergingRank || null},
                    windows: Object.fromEntries(windows.map((window, j) => [window, {
                        relative_strength_pp: values[i][j], return_pct: values[i][j] + 0.4,
                        volume_change_pct: 16 - 4 * i + j * 2,
                    }]))};
            }),
        }));
    }

    return {windows, sectors, temperatures, missing, temperature, thresholdLabel, parseSnapshot,
        readSnapshot, freshness, explorerContext, demoSnapshot};
})();

if (typeof module !== 'undefined') module.exports = RotationModel;
