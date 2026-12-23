/**
 * Przełącznik „Same POB-y” na podsumowaniu zamkniętej strony exclusive.
 * Zapisuje od razu; przy błędzie wraca do poprzedniego stanu.
 */
(function () {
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

    document.addEventListener('DOMContentLoaded', function () {
        var toggle = document.getElementById('pobOnlySummaryToggle');
        if (!toggle) return;
        var text = toggle.parentNode.querySelector('.pob-only-switch-text');

        function setText(on) {
            if (text) text.textContent = on ? 'Tak' : 'Nie';
        }

        toggle.addEventListener('change', function () {
            var wanted = toggle.checked;
            toggle.disabled = true;
            setText(wanted);
            fetch(toggle.dataset.url, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCsrfToken(),
                    'Accept': 'application/json'
                },
                credentials: 'same-origin',
                body: JSON.stringify({ pob_only: wanted })
            })
                .then(function (r) { return r.json(); })
                .then(function (data) {
                    if (!data || !data.success) throw new Error((data && data.error) || 'Nie udało się zapisać.');
                    toggle.checked = !!data.pob_only;
                    setText(toggle.checked);
                    notify(data.message, 'success');
                })
                .catch(function (err) {
                    toggle.checked = !wanted;
                    setText(!wanted);
                    notify(err.message || 'Nie udało się zapisać.', 'error');
                })
                .then(function () { toggle.disabled = false; });
        });
    });
})();
