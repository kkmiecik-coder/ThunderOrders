/**
 * Wyszukiwarka paczkomatów w formularzu adresu (krok „Wprowadź dane Paczkomatu®”).
 * Klientka wpisuje miasto / kod pocztowy / kod paczkomatu, klika wynik,
 * a pola kodu, adresu, kodu pocztowego i miasta wypełniają się same.
 * Wyniki wstawiane przez textContent (dane z zewnętrznego API).
 */
(function () {
    var lastQuery = null;

    function el(id) { return document.getElementById(id); }

    function setStatus(text, kind) {
        var box = el('inpostSearchStatus');
        if (!box) return;
        box.textContent = text || '';
        box.className = 'inpost-search-status' + (kind ? ' inpost-search-status--' + kind : '');
    }

    function clearResults() {
        var list = el('inpostSearchResults');
        if (list) list.textContent = '';
    }

    function setField(id, value) {
        var f = el(id);
        if (!f) return;
        f.value = value || '';
        f.dispatchEvent(new Event('input', { bubbles: true }));
    }

    function choose(point, button) {
        setField('inpost_point_id', point.code);
        setField('inpost_address', point.address);
        setField('inpost_postal_code', point.post_code);
        setField('inpost_city', point.city);
        if (typeof window.validateInPostFields === 'function') window.validateInPostFields();
        document.querySelectorAll('.inpost-search-result.is-selected').forEach(function (b) {
            b.classList.remove('is-selected');
        });
        if (button) button.classList.add('is-selected');
        setStatus('Wybrano paczkomat ' + point.code + '. Sprawdź dane poniżej i kliknij „Dalej”.', 'ok');
    }

    function distanceText(m) {
        if (m == null) return '';
        return m < 1000 ? m + ' m' : (m / 1000).toFixed(1).replace('.', ',') + ' km';
    }

    function render(items, tooMany) {
        var list = el('inpostSearchResults');
        clearResults();
        items.forEach(function (p) {
            var li = document.createElement('li');
            var btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'inpost-search-result';

            var top = document.createElement('span');
            top.className = 'inpost-search-result-top';
            var code = document.createElement('span');
            code.className = 'inpost-search-result-code';
            code.textContent = p.code;
            top.appendChild(code);
            if (p.is_pop) {
                var pop = document.createElement('span');
                pop.className = 'inpost-search-result-pop';
                pop.textContent = 'PaczkoPunkt';
                top.appendChild(pop);
            }
            var dist = distanceText(p.distance_m);
            if (dist) {
                var d = document.createElement('span');
                d.className = 'inpost-search-result-distance';
                d.textContent = dist;
                top.appendChild(d);
            }

            var addr = document.createElement('span');
            addr.className = 'inpost-search-result-address';
            addr.textContent = [p.address, [p.post_code, p.city].join(' ').trim()].filter(Boolean).join(', ');

            btn.appendChild(top);
            btn.appendChild(addr);
            if (p.description) {
                var desc = document.createElement('span');
                desc.className = 'inpost-search-result-desc';
                desc.textContent = p.description;
                btn.appendChild(desc);
            }
            btn.addEventListener('click', function () { choose(p, btn); });
            li.appendChild(btn);
            list.appendChild(li);
        });

        if (!items.length) {
            setStatus('Nie znaleziono paczkomatów. Spróbuj kodu pocztowego, np. 41-922.', 'warn');
        } else if (tooMany) {
            setStatus('Pokazuję część wyników — wpisz kod pocztowy, żeby zobaczyć najbliższe paczkomaty.', 'warn');
        } else {
            setStatus('Znaleziono: ' + items.length + '. Kliknij paczkomat, żeby go wybrać.', '');
        }
    }

    function search() {
        var input = el('inpostSearchInput');
        var btn = el('inpostSearchBtn');
        var q = (input.value || '').trim();
        if (q.length < 2) {
            setStatus('Wpisz miasto, kod pocztowy (np. 41-922) albo kod paczkomatu.', 'warn');
            return;
        }
        if (q === lastQuery && el('inpostSearchResults').children.length) return;
        lastQuery = q;
        btn.disabled = true;
        setStatus('Szukam…', '');
        clearResults();
        fetch(window.INPOST_SEARCH_URL + '?q=' + encodeURIComponent(q), {
            headers: { 'Accept': 'application/json' },
            credentials: 'same-origin'
        })
            .then(function (r) {
                return r.json().catch(function () { return { success: false }; });
            })
            .then(function (data) {
                if (!data || !data.success) {
                    lastQuery = null;
                    setStatus((data && data.message) || 'Nie udało się wyszukać. Spróbuj ponownie.', 'error');
                    return;
                }
                render(data.items || [], !!data.too_many);
            })
            .catch(function () {
                lastQuery = null;
                setStatus('Błąd połączenia — spróbuj ponownie.', 'error');
            })
            .then(function () { btn.disabled = false; });
    }

    // --- Mapa InPost (strona w ramce; wybrany punkt przychodzi przez postMessage) ---
    function closeMap() {
        var box = el('inpostMapBox');
        if (!box) return;
        box.hidden = true;
        var frame = box.querySelector('iframe');
        if (frame) frame.remove();
        var btn = el('inpostMapBtn');
        if (btn) btn.hidden = false;
    }

    function openMap() {
        var box = el('inpostMapBox');
        var btn = el('inpostMapBtn');
        if (!box || !btn) return;
        if (!box.querySelector('iframe')) {
            var frame = document.createElement('iframe');
            frame.src = btn.dataset.mapUrl;
            frame.title = 'Mapa paczkomatów InPost';
            frame.className = 'inpost-map-frame';
            frame.setAttribute('loading', 'lazy');
            box.appendChild(frame);
        }
        box.hidden = false;
        btn.hidden = true;
    }

    window.addEventListener('message', function (e) {
        if (e.origin !== window.location.origin) return;
        var data = e.data || {};
        if (data.type !== 'thunder-inpost-point' || !data.point || !data.point.code) return;
        var p = data.point;
        choose({
            code: String(p.code).toUpperCase(),
            address: String(p.address || ''),
            post_code: String(p.post_code || ''),
            city: String(p.city || '')
        }, null);
        closeMap();
    });

    function reset() {
        closeMap();
        lastQuery = null;
        var input = el('inpostSearchInput');
        if (input) input.value = '';
        clearResults();
        setStatus('', '');
    }

    document.addEventListener('DOMContentLoaded', function () {
        var input = el('inpostSearchInput');
        var btn = el('inpostSearchBtn');
        if (!input || !btn) return;
        btn.addEventListener('click', search);
        var mapBtn = el('inpostMapBtn');
        if (mapBtn) mapBtn.addEventListener('click', openMap);
        var mapClose = el('inpostMapClose');
        if (mapClose) mapClose.addEventListener('click', closeMap);
        input.addEventListener('keydown', function (e) {
            if (e.key === 'Enter') {
                e.preventDefault();
                search();
            }
        });
    });

    window.InpostSearch = { reset: reset, choose: choose };
})();
