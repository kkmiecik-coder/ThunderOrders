/**
 * WMS — okienko „Dorzuć zamówienia do paczki” (jedno albo kilka naraz).
 * Spec: docs/superpowers/specs/2026-12-27-wms-dorzuc-zamowienie-design.md
 *
 * Wspólne dla listy zleceń w WMS, sesji na komputerze i telefonu. Strona woła:
 *   WmsDorzuc.open({ url, toast, onDone })
 * url    — GET zwraca kandydatów, POST dorzuca (admin: /admin/orders/shipping-requests/<id>/dorzuc-zamowienie,
 *          telefon: /wms/mobile/<token>/dorzuc-zamowienie/<id>)
 * toast  — function(msg, type) do komunikatów (domyślnie window.showToast)
 * onDone — function(odpowiedz) po udanym dorzuceniu
 */
(function () {
    'use strict';

    var state = { url: null, toast: null, onDone: null, selected: [], ready: [], busy: false };

    function el(id) { return document.getElementById(id); }

    function csrfToken() {
        var meta = document.querySelector('meta[name="csrf-token"]');
        if (meta) return meta.getAttribute('content');
        var m = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/);
        return m ? decodeURIComponent(m[1]) : '';
    }

    function toast(msg, type) {
        if (state.toast) return state.toast(msg, type);
        if (typeof window.showToast === 'function') return window.showToast(msg, type);
        window.alert(msg);
    }

    function formatPln(value) {
        return Number(value || 0).toFixed(2).replace('.', ',') + ' zł';
    }

    function close() {
        var modal = el('dorzucModal');
        if (!modal) return;
        modal.classList.remove('active');
        modal.setAttribute('aria-hidden', 'true');
    }

    function setSubmitEnabled() {
        var btn = el('dorzucSubmit');
        if (btn) btn.disabled = state.busy || !state.selected.length;
    }

    function plural(n) {
        if (n === 1) return 'zamówienie';
        var few = [2, 3, 4].indexOf(n % 10) !== -1 && [12, 13, 14].indexOf(n % 100) === -1;
        return few ? 'zamówienia' : 'zamówień';
    }

    // Jedyne miejsce, które rysuje stan zaznaczenia. Kolejność = kolejność na liście
    // (dopłata trafia na pierwsze zaznaczone zamówienie).
    function setSelected(ids) {
        state.selected = state.ready.filter(function (id) { return ids.indexOf(id) !== -1; });
        var n = state.selected.length;
        el('dorzucList').querySelectorAll('.dorzuc-item').forEach(function (item) {
            var on = state.selected.indexOf(Number(item.getAttribute('data-order-id'))) !== -1;
            item.classList.toggle('is-selected', on);
            item.querySelector('input').checked = on;
        });
        var all = el('dorzucAll');
        all.checked = n > 0 && n === state.ready.length;
        all.indeterminate = n > 0 && n < state.ready.length;
        el('dorzucAllLabel').textContent = 'Zaznacz wszystkie gotowe (' + state.ready.length + ')';
        el('dorzucFields').hidden = n === 0;
        el('dorzucSubmit').textContent = n ? 'Dorzuć ' + n + ' ' + plural(n) : 'Dorzuć do paczki';
        setSubmitEnabled();
    }

    function toggleItem(orderId, on) {
        setSelected(on ? state.selected.concat(orderId)
            : state.selected.filter(function (id) { return id !== orderId; }));
    }

    function clearOrders() {
        el('dorzucList').innerHTML = '';
        el('dorzucAllRow').hidden = true;
        state.ready = [];
        setSelected([]);
    }

    function buildItem(k) {
        var item = document.createElement('label');
        item.className = 'dorzuc-item' + (k.gotowe ? '' : ' is-disabled');
        item.setAttribute('data-order-id', k.id);

        var box = document.createElement('input');
        box.type = 'checkbox';
        box.value = k.id;
        box.disabled = !k.gotowe;
        item.appendChild(box);

        var main = document.createElement('span');
        main.className = 'dorzuc-item-main';
        var number = document.createElement('span');
        number.className = 'dorzuc-item-number';
        number.textContent = k.order_number;
        var meta = document.createElement('span');
        meta.className = 'dorzuc-item-meta';
        meta.textContent = k.status_display_name + ' · ' + k.items_count + ' poz. · ' + formatPln(k.total_amount);
        main.appendChild(number);
        main.appendChild(meta);
        if (k.powod) {
            var reason = document.createElement('span');
            reason.className = 'dorzuc-item-reason';
            reason.textContent = k.powod;
            main.appendChild(reason);
        }
        item.appendChild(main);

        if (k.gotowe) {
            box.addEventListener('change', function () { toggleItem(k.id, box.checked); });
        }
        return item;
    }

    function showInfo(text) {
        var info = el('dorzucInfo');
        info.textContent = text;
        info.hidden = !text;
    }

    // Zamówienia jednej klientki. W paczce zbiorczej woła się po wyborze klientki.
    function renderOrders(klientka) {
        var list = el('dorzucList');
        clearOrders();
        showInfo('');
        if (!klientka) return;

        var kandydaci = klientka.kandydaci || [];
        if (!kandydaci.length) {
            showInfo('Ta klientka nie ma teraz żadnego innego zamówienia, które można dorzucić.');
            return;
        }
        kandydaci.forEach(function (k) { list.appendChild(buildItem(k)); });
        state.ready = kandydaci.filter(function (k) { return k.gotowe; })
            .map(function (k) { return k.id; });
        el('dorzucAllRow').hidden = state.ready.length < 2;
        setSelected(state.ready.length === 1 ? state.ready : []);
    }

    function render(data) {
        // Odpowiedź sprzed paczek zbiorczych nie ma `klientki` — wtedy jedna osoba.
        var klientki = data.klientki ||
            [{ name: data.customer_name, kandydaci: data.kandydaci || [] }];
        var clients = el('dorzucClients');
        var select = el('dorzucClientSelect');
        el('dorzucNumber').textContent = data.request_number || '';
        clients.hidden = true;
        select.innerHTML = '';
        clearOrders();
        showInfo('');

        if (data.blokada) {
            el('dorzucCustomer').textContent = '';
            showInfo(data.blokada);
            return;
        }
        if (klientki.length <= 1) {
            var jedna = klientki[0];
            el('dorzucCustomer').textContent = jedna && jedna.name ? ' · ' + jedna.name : '';
            renderOrders(jedna || { kandydaci: [] });
            return;
        }

        // Kilka klientek: najpierw wybór osoby, potem jej zamówienia.
        el('dorzucCustomer').textContent = ' · paczka zbiorcza';
        var placeholder = document.createElement('option');
        placeholder.value = '';
        placeholder.textContent = 'Wybierz klientkę…';
        select.appendChild(placeholder);
        klientki.forEach(function (k, idx) {
            var opt = document.createElement('option');
            opt.value = String(idx);
            var wolne = (k.kandydaci || []).filter(function (z) { return z.gotowe; }).length;
            opt.textContent = (k.name || 'Klientka') + (k.zlecenie ? ' (' + k.zlecenie + ')' : '') +
                ' — do dorzucenia: ' + wolne;
            select.appendChild(opt);
        });
        select.onchange = function () {
            renderOrders(select.value === '' ? null : klientki[Number(select.value)]);
        };
        clients.hidden = false;
    }

    function open(opts) {
        var modal = el('dorzucModal');
        if (!modal || !opts || !opts.url) return;
        state.url = opts.url;
        state.toast = opts.toast || null;
        state.onDone = opts.onDone || null;
        state.busy = false;

        el('dorzucNumber').textContent = '';
        el('dorzucCustomer').textContent = '';
        clearOrders();
        el('dorzucClients').hidden = true;
        el('dorzucInfo').textContent = 'Wczytuję zamówienia klientki…';
        el('dorzucInfo').hidden = false;
        el('dorzucDoplata').value = '';
        el('dorzucPowiadom').checked = true;

        modal.classList.add('active');
        modal.setAttribute('aria-hidden', 'false');

        fetch(state.url, { credentials: 'same-origin' })
            .then(function (r) { return r.json(); })
            .then(function (data) {
                if (!data.success) throw new Error(data.message || 'Błąd');
                render(data);
            })
            .catch(function () {
                el('dorzucInfo').textContent = 'Nie udało się wczytać zamówień. Spróbuj ponownie.';
                el('dorzucInfo').hidden = false;
            });
    }

    function submit() {
        if (!state.selected.length || state.busy) return;
        state.busy = true;
        setSubmitEnabled();
        fetch(state.url, {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken() },
            body: JSON.stringify({
                order_ids: state.selected,
                doplata: el('dorzucDoplata').value,
                powiadom: el('dorzucPowiadom').checked,
            }),
        })
            .then(function (r) { return r.json(); })
            .then(function (data) {
                state.busy = false;
                if (!data.success) {
                    toast(data.message || 'Nie udało się dorzucić zamówień.', 'error');
                    setSubmitEnabled();
                    return;
                }
                close();
                toast(data.message, 'success');
                if (state.onDone) state.onDone(data);
            })
            .catch(function () {
                state.busy = false;
                setSubmitEnabled();
                toast('Nie udało się dorzucić zamówień — sprawdź połączenie.', 'error');
            });
    }

    document.addEventListener('click', function (e) {
        if (e.target.closest('[data-dorzuc-close]')) { close(); return; }
        if (e.target.id === 'dorzucModal') { close(); return; }
        if (e.target.closest('#dorzucSubmit')) submit();
    });

    document.addEventListener('change', function (e) {
        if (e.target.id === 'dorzucAll') setSelected(e.target.checked ? state.ready : []);
    });

    document.addEventListener('keydown', function (e) {
        var modal = el('dorzucModal');
        if (e.key === 'Escape' && modal && modal.classList.contains('active')) close();
    });

    window.WmsDorzuc = { open: open, close: close };
})();
