/**
 * Pupil przypomina o płatności (spec docs/superpowers/specs/2026-12-23-pupil-przypomina-o-platnosci-design.md).
 *
 * Raz na sesję karty (każde wejście do panelu) pyta /client/pupile/api/przypomnienie-platnosci; gdy jest
 * płatność z terminem ≤ 3 dni albo po terminie, towarzysz mówi o niej w dymku z linkiem do płatności.
 * Nie na stronach płatności i składania zamówienia. Dymek przez PetCompanionApi.say (tylko tryb walk,
 * nieśpiący pupil); gdy pupil zajęty — kilka prób co 3 s.
 */
(function () {
    'use strict';

    if (window.PetPayNudge) return;
    window.PetPayNudge = true;

    if (window.PetCompanionApi) start();
    else document.addEventListener('pets:companion-api', start, { once: true });

    function start() {
        var host = document.getElementById('petCompanion');
        var api = window.PetCompanionApi;
        if (!host || !api || typeof api.say !== 'function') return;
        if (/^\/client\/(payment-confirmations|shop\/checkout)/.test(window.location.pathname)) return;

        var key = 'pets_pay_nudge_' + host.getAttribute('data-user-id');
        try { if (sessionStorage.getItem(key)) return; } catch (e) { /* prywatne okno — pytamy raz na stronę */ }

        var base = host.getAttribute('data-api') || '/client/pupile/api';
        setTimeout(function () {
            fetch(base + '/przypomnienie-platnosci', { credentials: 'same-origin', headers: { 'Accept': 'application/json' } })
                .then(function (r) { return r.ok ? r.json() : null; })
                .then(function (data) {
                    var n = data && data.ok && data.nudge;
                    if (!n || !n.text) {
                        try { sessionStorage.setItem(key, 'none'); } catch (e) { /* jw. */ }
                        return;
                    }
                    var tries = 0;
                    (function attempt() {
                        var shown = api.say(n.text, {
                            topic: 'platnosc:' + n.order_number + ':' + n.stage,
                            link: { href: n.url || '/client/payment-confirmations', label: 'Przejdź do płatności' },
                            ms: 14000
                        });
                        if (shown) {
                            try { sessionStorage.setItem(key, '1'); } catch (e) { /* jw. */ }
                        } else if (++tries < 20) {
                            setTimeout(attempt, 3000);
                        }
                    })();
                })
                .catch(function () { /* towarzysz nie pokazuje błędów */ });
        }, 5000);
    }
})();
