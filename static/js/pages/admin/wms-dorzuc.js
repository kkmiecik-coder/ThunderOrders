/**
 * WMS — okienko „Dorzuć zamówienie do paczki”.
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

    var state = { url: null, toast: null, onDone: null, selected: null, busy: false };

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
        if (btn) btn.disabled = state.busy || !state.selected;
    }

    function selectItem(orderId) {
        state.selected = orderId;
        el('dorzucList').querySelectorAll('.dorzuc-item').forEach(function (item) {
            var on = Number(item.getAttribute('data-order-id')) === orderId;
            item.classList.toggle('is-selected', on);
            var radio = item.querySelector('input');
            if (radio) radio.checked = on;
        });
        el('dorzucFields').hidden = false;
        setSubmitEnabled();
    }

    function buildItem(k) {
        var item = document.createElement('label');
        item.className = 'dorzuc-item' + (k.gotowe ? '' : ' is-disabled');
        item.setAttribute('data-order-id', k.id);

        var radio = document.createElement('input');
        radio.type = 'radio';
        radio.name = 'dorzucOrder';
        radio.value = k.id;
        radio.disabled = !k.gotowe;
        item.appendChild(radio);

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
            radio.addEventListener('change', function () { selectItem(k.id); });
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
        list.innerHTML = '';
        state.selected = null;
        el('dorzucFields').hidden = true;
        setSubmitEnabled();
        showInfo('');
        if (!klientka) return;

        var kandydaci = klientka.kandydaci || [];
        if (!kandydaci.length) {
            showInfo('Ta klientka nie ma teraz żadnego innego zamówienia, które można dorzucić.');
            return;
        }
        kandydaci.forEach(function (k) { list.appendChild(buildItem(k)); });
        var gotowe = kandydaci.filter(function (k) { return k.gotowe; });
        if (gotowe.length === 1) selectItem(gotowe[0].id);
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
        el('dorzucList').innerHTML = '';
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

        // Kilka klientek: najpierw wybór osoby, potem jej zamówienie.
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
        state.selected = null;
        state.busy = false;

        el('dorzucNumber').textContent = '';
        el('dorzucCustomer').textContent = '';
        el('dorzucList').innerHTML = '';
        el('dorzucClients').hidden = true;
        el('dorzucInfo').textContent = 'Wczytuję zamówienia klientki…';
        el('dorzucInfo').hidden = false;
        el('dorzucFields').hidden = true;
        el('dorzucDoplata').value = '';
        el('dorzucPowiadom').checked = true;
        setSubmitEnabled();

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
        if (!state.selected || state.busy) return;
        state.busy = true;
        setSubmitEnabled();
        fetch(state.url, {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken() },
            body: JSON.stringify({
                order_id: state.selected,
                doplata: el('dorzucDoplata').value,
                powiadom: el('dorzucPowiadom').checked,
            }),
        })
            .then(function (r) { return r.json(); })
            .then(function (data) {
                state.busy = false;
                if (!data.success) {
                    toast(data.message || 'Nie udało się dorzucić zamówienia.', 'error');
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
                toast('Nie udało się dorzucić zamówienia — sprawdź połączenie.', 'error');
            });
    }

    document.addEventListener('click', function (e) {
        if (e.target.closest('[data-dorzuc-close]')) { close(); return; }
        if (e.target.id === 'dorzucModal') { close(); return; }
        if (e.target.closest('#dorzucSubmit')) submit();
    });

    document.addEventListener('keydown', function (e) {
        var modal = el('dorzucModal');
        if (e.key === 'Escape' && modal && modal.classList.contains('active')) close();
    });

    window.WmsDorzuc = { open: open, close: close };
})();
