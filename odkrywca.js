'use strict';

const reportInput = document.querySelector('#report');
const status = document.querySelector('#status');
const results = document.querySelector('#results');
const summary = document.querySelector('#summary');
const search = document.querySelector('#search');
const count = document.querySelector('#count');
const companies = document.querySelector('#companies');
const more = document.querySelector('#more');
const pageSize = 50;
const reasonLabels = {
    in_scope: 'Emitent w katalogu użytkowym',
    match: 'Klasyfikacja spełnia kryterium',
    outside: 'Klasyfikacja poza wybranym zakresem',
    missing: 'Brak znanej klasyfikacji',
    conflict: 'Sprzeczne klasyfikacje powiązanych notowań',
};
const fieldLabels = {sector: 'sektor', industry: 'branża'};
const collator = new Intl.Collator('pl', {numeric: true, sensitivity: 'base'});
let candidates = [];
let matches = [];
let shown = 0;
let upload = 0;

function text(value) {
    return typeof value === 'string' ? value : '';
}

function symbol(row) {
    return text(row.listing_symbol) || text(row.ticker);
}

function listingName(row) {
    return text(row.company_name) || text(row.name) || text(row.security_name);
}

function companyName(issuer) {
    return issuer.listings.map(listingName).find(Boolean) || symbol(issuer.listings[0]);
}

function element(tag, value) {
    const node = document.createElement(tag);
    node.textContent = value;
    return node;
}

function readCandidates(report) {
    if (report?.document_type !== 'odkrywca_screening' || report.schema_version !== 1
        || !Array.isArray(report.issuers) || !['targeted', 'broad'].includes(report.mode)) {
        throw new Error('Wybierz raport przesiewu Odkrywcy w wersji 1.');
    }
    const rows = report.issuers.filter(row => row?.status === 'candidate');
    if (rows.length !== report.summary?.candidate || rows.some(row =>
        !text(row.issuer_id) || !Array.isArray(row.listings) || !row.listings.length
        || row.listings.some(listing => !listing || !symbol(listing) || !text(listing.exchange))
        || !Array.isArray(row.reasons) || row.reasons.some(reason => !reason || !text(reason.code)))) {
        throw new Error('Raport zawiera niekompletne rekordy kandydatów.');
    }
    return rows.map(issuer => ({
        issuer,
        name: companyName(issuer),
        searchable: issuer.listings.flatMap(row => [listingName(row), symbol(row), text(row.ticker)])
            .join(' ').toLocaleLowerCase('pl'),
    })).sort((a, b) => collator.compare(a.name, b.name));
}

function companyCard({issuer, name, margin}) {
    const card = document.createElement('details');
    const heading = element('summary', name);
    heading.append(element('span', ' · ' + [...new Set(issuer.listings.map(symbol))].join(', ')));
    const listings = document.createElement('ul');
    for (const row of issuer.listings) {
        listings.append(element('li', [row.exchange, symbol(row), text(row.industry)].filter(Boolean).join(' · ')));
    }
    const reasons = document.createElement('ul');
    for (const reason of issuer.reasons) {
        const values = Array.isArray(reason.observations) ? reason.observations.filter(Boolean).map(row =>
            [row.exchange, row.listing_symbol, row.value].map(text).filter(Boolean).join(' · ')) : [];
        const field = Object.hasOwn(fieldLabels, reason.field) ? fieldLabels[reason.field] : '';
        const label = Object.hasOwn(reasonLabels, reason.code) ? reasonLabels[reason.code] : reason.code;
        reasons.append(element('li', [label, field, ...values].filter(Boolean).join(' — ')));
    }
    if (margin) {
        const format = new Intl.NumberFormat('pl', {maximumFractionDigits: 2});
        const [latest, previous] = margin.quarters;
        const showQuarter = quarter => `${quarter.date}: ${format.format(quarter.operating_margin_pct)}% marży, przychody ${format.format(quarter.revenue)} ${margin.currency}, wynik operacyjny ${format.format(quarter.operating_income)} ${margin.currency}`;
        heading.append(element('span', ` · ${format.format(margin.change_pp)} pkt proc.`));
        card.append(heading);
        for (const quarter of [previous, latest]) {
            const line = element('p', showQuarter(quarter));
            const href = text(quarter.filing_url);
            if (/^https:\/\//i.test(href)) {
                const link = element('a', 'Sprawozdanie');
                link.href = href;
                link.target = '_blank';
                link.rel = 'noopener noreferrer';
                line.append(' · ', link);
            }
            card.append(line);
        }
    }
    if (!margin) card.append(heading);
    card.append(element('p', 'Identyfikator emitenta: ' + issuer.issuer_id),
        element('h3', 'Notowania'), listings, element('h3', 'Uzasadnienie'), reasons);
    return card;
}

function showMore() {
    const end = Math.min(shown + pageSize, matches.length);
    companies.append(...matches.slice(shown, end).map(companyCard));
    shown = end;
    count.textContent = matches.length ? `Wyświetlono ${shown} z ${matches.length} wyników.` : 'Brak wyników.';
    more.hidden = shown === matches.length;
}

function filter() {
    const query = search.value.trim().toLocaleLowerCase('pl');
    matches = candidates.filter(row => row.searchable.includes(query));
    shown = 0;
    companies.replaceChildren();
    showMore();
}

reportInput.addEventListener('change', async () => {
    const request = ++upload;
    const file = reportInput.files[0];
    results.hidden = true;
    status.classList.remove('error');
    status.textContent = '';
    if (!file) return;
    try {
        if (file.size > 64 * 1024 * 1024) throw new Error('Raport przekracza 64 MB.');
        const contents = await file.text();
        if (request !== upload) return;
        const report = JSON.parse(contents);
        if (report?.margin_ranking) {
            showRanking(report);
            return;
        }
        onlineStatus.textContent = '';
        candidates = readCandidates(report);
        document.querySelector('#unranked').hidden = true;
        document.querySelector('#save-report').hidden = true;
        const mode = report.mode === 'targeted' ? 'Przesiew ukierunkowany' : 'Przesiew szeroki';
        const criteria = ['sector', 'industry'].flatMap(field =>
            Array.isArray(report.criteria?.[field]) ? report.criteria[field].filter(text) : []);
        const date = text(report.sources?.working_catalogue?.snapshot_at).slice(0, 10);
        summary.textContent = [mode, criteria.join(', '), date && 'Migawka: ' + date,
            report.coverage_complete === false && 'Pokrycie niepełne'].filter(Boolean).join(' · ');
        status.textContent = 'Wczytano raport. Kandydaci: ' + candidates.length + '.';
        search.value = '';
        filter();
        results.hidden = false;
    } catch (error) {
        if (request !== upload) return;
        status.classList.add('error');
        status.textContent = error instanceof SyntaxError ? 'Plik nie jest poprawnym JSON-em.' : error.message;
    } finally {
        if (request === upload) reportInput.value = '';
    }
});

search.addEventListener('input', filter);
more.addEventListener('click', showMore);

const online = document.querySelector('#online');
const onlineStatus = document.querySelector('#online-status');
const unranked = document.querySelector('#unranked');
const unrankedList = document.querySelector('#unranked-list');
const unrankedTitle = document.querySelector('#unranked-title');
const saveReport = document.querySelector('#save-report');
let onlineReport;
saveReport.addEventListener('click', () => {
    const url = URL.createObjectURL(new Blob([JSON.stringify(onlineReport)], {type: 'application/json'}));
    const link = document.createElement('a');
    link.href = url;
    link.download = 'odkrywca-ranking-' + onlineReport.margin_ranking.retrieved_at.slice(0, 10) + '.json';
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
});
const unavailable = {
    ambiguous_symbol: 'Kilka symboli FMP',
    missing_symbol: 'Brak symbolu FMP',
    request_limit: 'Limit prób wykorzystany',
    service_stopped: 'Pobieranie przerwane przez dostawcę',
    provider_error: 'Błąd pobierania sprawozdania',
    missing_quarters: 'Brak dwóch kwartałów',
    invalid_quarter_date: 'Nieprawidłowa data kwartału',
    nonconsecutive_quarters: 'Kwartały nie są kolejne',
    inconsistent_currency: 'Różne waluty',
    missing_financials: 'Brak danych finansowych',
    nonpositive_revenue: 'Brak dodatnich przychodów',
};

const fieldSelect = document.querySelector('#field');
const labelInput = document.querySelector('#label');
const labels = document.querySelector('#labels');
let savedLabels;

async function showLabels() {
    try {
        if (!savedLabels) {
            const response = await fetch('/odkrywca/classifications', {headers: {'X-Dziki-Request': 'Odkrywca'}});
            if (!response.ok) return;
            savedLabels = await response.json();
        }
        labels.replaceChildren(...savedLabels[fieldSelect.value].map(value => {
            const option = document.createElement('option');
            option.value = value;
            return option;
        }));
    } catch {
        labels.replaceChildren();
    }
}

labelInput.addEventListener('focus', showLabels);
fieldSelect.addEventListener('change', () => {
    labelInput.value = fieldSelect.value === 'sector' ? '' : 'Biotechnology';
    showLabels();
});

function showRanking(report) {
    const indexed = new Map(readCandidates(report).map(row => [row.issuer.issuer_id, row]));
    const ranking = report.margin_ranking;
    onlineReport = report;
    saveReport.hidden = false;
    candidates = ranking.ranked.map(margin => ({...indexed.get(margin.issuer_id), margin}));
    unrankedList.replaceChildren(...ranking.needs_data.map(row =>
        element('li', `${indexed.get(row.issuer_id).name} — ${unavailable[row.reason] || row.reason}`)));
    unrankedTitle.textContent = `Poza rankingiem (${ranking.needs_data.length})`;
    unranked.hidden = !ranking.needs_data.length;
    status.textContent = '';
    search.value = '';
    filter();
    const snapshot = report.sources.working_catalogue.snapshot_at.slice(0, 10);
    summary.textContent = `Ranking zmiany marży operacyjnej · Migawka katalogu: ${snapshot} · Sprawozdania pobrane: ${ranking.retrieved_at.slice(0, 10)} · Pokrycie niepełne`;
    onlineStatus.textContent = `W rankingu: ${candidates.length} z ${indexed.size}. Próby: ${ranking.catalogue_attempts + ranking.attempted}/${ranking.request_limit}.`;
    results.hidden = false;
}

online.addEventListener('submit', async event => {
    event.preventDefault();
    const button = online.querySelector('button');
    const limit = document.querySelector('#limit').valueAsNumber;
    button.disabled = true;
    reportInput.disabled = true;
    ++upload;
    onlineStatus.textContent = 'Pobieranie katalogu i sprawozdań…';
    try {
        const response = await fetch('/odkrywca/online', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({limit, field: document.querySelector('#field').value,
                label: document.querySelector('#label').value}),
        }).catch(() => {
            throw new Error('Brak połączenia z lokalnym Odkrywcą. Uruchom ponownie Otworz-Odkrywce.cmd i użyj nowej karty.');
        });
        const report = await response.json();
        if (!response.ok) throw new Error(report.error || 'Przesiew online nie powiódł się.');
        showRanking(report);
    } catch (error) {
        onlineStatus.textContent = error.message + (results.hidden ? '' : ' Poniżej pozostaje poprzedni wynik.');
    } finally {
        button.disabled = false;
        reportInput.disabled = false;
    }
});
