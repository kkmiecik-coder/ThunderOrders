/**
 * „Przelicz gratisy” — gratisy dodane do strony po złożeniu części zamówień.
 * Najpierw podgląd (GET), po potwierdzeniu dopisanie (POST).
 */
(function () {
    var canSubmit = false;

    function getCsrfToken() {
        var meta = document.querySelector('meta[name="csrf-token"]');
        if (meta && meta.content) return meta.content;
        var el = document.querySelector('input[name="csrf_token"]');
        return el ? el.value : '';
    }

    function notify(message, type) {
        if (typeof window.showToast === 'function') {
            window.showToast(message, type);
        } else {
            alert(message);
        }
    }

    function el(id) { return document.getElementById(id); }

    function show(id, visible) { el(id).style.display = visible ? '' : 'none'; }

    function setSubmit(enabled, label) {
        var btn = el('bonusRecalcSubmit');
        btn.disabled = !enabled;
        if (label) btn.textContent = label;
    }

    function renderRows(rows) {
        var list = el('bonusRecalcList');
        list.innerHTML = '';
        var toAdd = 0;
        rows.forEach(function (row) {
            var li = document.createElement('li');
            li.className = 'bonus-recalc-row' + (row.skipped ? ' bonus-recalc-row--skipped' : '');

            var who = document.createElement('span');
            who.className = 'bonus-recalc-who';
            who.textContent = row.order_number + ' · ' + row.customer;

            var what = document.createElement('span');
            what.className = 'bonus-recalc-what';
            what.textContent = '+' + row.quantity + ' × ' + row.product_name;

            li.appendChild(who);
            li.appendChild(what);
            if (row.skipped) {
                var why = document.createElement('span');
                why.className = 'bonus-recalc-why';
                why.textContent = 'Pominę: ' + row.skipped;
                li.appendChild(why);
            } else {
                toAdd++;
            }
            list.appendChild(li);
        });
        return toAdd;
    }

    function closeModal() {
        el('bonusRecalcModal').classList.remove('active');
    }

    function openModal() {
        canSubmit = false;
        show('bonusRecalcLoading', true);
        show('bonusRecalcEmpty', false);
        show('bonusRecalcError', false);
        show('bonusRecalcList', false);
        setSubmit(false, 'Dopisz gratisy');
        el('bonusRecalcModal').classList.add('active');

        fetch(window.BONUS_RECALC_URL, { headers: { 'Accept': 'application/json' } })
            .then(function (r) { return r.json(); })
            .then(function (data) {
                show('bonusRecalcLoading', false);
                if (!data.success) {
                    el('bonusRecalcError').textContent = data.message || 'Nie udało się policzyć gratisów.';
                    show('bonusRecalcError', true);
                    return;
                }
                if (!data.rows.length) {
                    show('bonusRecalcEmpty', true);
                    return;
                }
                var toAdd = renderRows(data.rows);
                show('bonusRecalcList', true);
                canSubmit = toAdd > 0;
                setSubmit(canSubmit, 'Dopisz gratisy (' + toAdd + ')');
            })
            .catch(function () {
                show('bonusRecalcLoading', false);
                el('bonusRecalcError').textContent = 'Błąd połączenia. Spróbuj ponownie.';
                show('bonusRecalcError', true);
            });
    }

    function submit() {
        if (!canSubmit) return;
        canSubmit = false;
        setSubmit(false, 'Dopisuję…');

        fetch(window.BONUS_RECALC_URL, {
            method: 'POST',
            headers: { 'X-CSRFToken': getCsrfToken(), 'Accept': 'application/json' }
        })
            .then(function (r) {
                return r.json().then(function (data) { return { ok: r.ok, data: data }; });
            })
            .then(function (res) {
                if (!res.ok || !res.data.success) {
                    el('bonusRecalcError').textContent = (res.data && res.data.message) || 'Nie udało się dopisać gratisów.';
                    show('bonusRecalcError', true);
                    setSubmit(false, 'Dopisz gratisy');
                    return;
                }
                notify(res.data.message, 'success');
                closeModal();
                window.location.reload();
            })
            .catch(function () {
                el('bonusRecalcError').textContent = 'Błąd połączenia. Spróbuj ponownie.';
                show('bonusRecalcError', true);
                setSubmit(false, 'Dopisz gratisy');
            });
    }

    document.addEventListener('DOMContentLoaded', function () {
        var modal = el('bonusRecalcModal');
        var openBtn = el('bonusRecalcBtn');
        if (!modal || !openBtn) return;

        openBtn.addEventListener('click', openModal);
        el('bonusRecalcSubmit').addEventListener('click', submit);
        document.querySelectorAll('[data-close-bonus-recalc]').forEach(function (b) {
            b.addEventListener('click', closeModal);
        });
        modal.addEventListener('click', function (e) {
            if (e.target === modal) closeModal();
        });
        document.addEventListener('keydown', function (e) {
            if (e.key === 'Escape' && modal.classList.contains('active')) closeModal();
        });
    });
})();
