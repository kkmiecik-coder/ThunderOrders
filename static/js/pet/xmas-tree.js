/**
 * Choinka w domku pupili (spec docs/superpowers/specs/2026-12-23-choinka-pupili-design.md) — czysta logika.
 *
 * Sezon: 1 grudnia – 6 stycznia (czas polski). Stan w localStorage per użytkownik i sezon
 * (`pets_xmas_<rokSezonu>_<userId>`): {b: [12 × (indeks koloru | null)], star: bool}.
 * Klientka wybiera kolor i stuka choinkę: bombka trafia na kolejne wolne miejsce, po 12 — gwiazda.
 *
 * window.PetXmas (w node: module.exports) — bez DOM; rysuje room.js.
 */
(function (root) {
    'use strict';

    // Plik ładuje include towarzysza (czapki) i strona pupili (choinka) — drugi raz nic nie nadpisuje
    if (root && root.PetXmas) return;

    var SLOTS = 12;
    var COLORS = ['czerwona', 'złota', 'fioletowa', 'niebieska', 'srebrna', 'różowa'];
    var PL_PARTS = typeof Intl !== 'undefined' ? new Intl.DateTimeFormat('en-CA', {
        timeZone: 'Europe/Warsaw', year: 'numeric', month: '2-digit', day: '2-digit'
    }) : null;

    /** {y, m, d} daty w czasie polskim. */
    function plDate(date) {
        var d = date || new Date();
        if (!PL_PARTS) return { y: d.getFullYear(), m: d.getMonth() + 1, d: d.getDate() };
        var p = {};
        PL_PARTS.formatToParts(d).forEach(function (x) { p[x.type] = x.value; });
        return { y: parseInt(p.year, 10), m: parseInt(p.month, 10), d: parseInt(p.day, 10) };
    }

    function inSeason(date) {
        var p = plDate(date);
        return p.m === 12 || (p.m === 1 && p.d <= 6);
    }

    /** Rok sezonu: grudzień 2026 i 1–6 stycznia 2027 → 2026. */
    function seasonYear(date) {
        var p = plDate(date);
        return p.m === 1 ? p.y - 1 : p.y;
    }

    function storageKey(userId, date) {
        return 'pets_xmas_' + seasonYear(date) + '_' + userId;
    }

    function empty() {
        var b = [];
        for (var i = 0; i < SLOTS; i++) b.push(null);
        return { b: b, star: false };
    }

    function clean(raw) {
        var s = empty();
        if (!raw || typeof raw !== 'object' || !Array.isArray(raw.b)) return s;
        for (var i = 0; i < SLOTS; i++) {
            var v = raw.b[i];
            s.b[i] = (typeof v === 'number' && v >= 0 && v < COLORS.length && Math.floor(v) === v) ? v : null;
        }
        s.star = raw.star === true;
        return s;
    }

    function storage() {
        // Dostęp do localStorage potrafi rzucić (zablokowane dane strony) — wtedy zapas w pamięci
        try { return typeof localStorage !== 'undefined' ? localStorage : null; } catch (e) { return null; }
    }

    // Zapas w pamięci, gdy localStorage nie działa (prywatne okno) — ubieranie działa w obrębie wizyty
    var memory = {};

    function load(userId, date) {
        var key = storageKey(userId, date);
        var ls = storage();
        var txt = null;
        try { txt = ls ? ls.getItem(key) : null; } catch (e) { txt = null; }
        if (txt == null) txt = memory[key] || null;
        if (!txt) return empty();
        try { return clean(JSON.parse(txt)); } catch (e) { return empty(); }
    }

    function save(userId, date, state) {
        var key = storageKey(userId, date);
        var txt = JSON.stringify(clean(state));
        memory[key] = txt;
        var ls = storage();
        try { if (ls) ls.setItem(key, txt); } catch (e) { /* prywatne okno — zostaje w pamięci */ }
    }

    function filled(state) {
        return state.b.filter(function (v) { return v != null; }).length;
    }

    function isDressed(state) {
        return filled(state) === SLOTS && state.star === true;
    }

    /**
     * Stuk w choinkę z wybranym kolorem: bombka na pierwsze wolne miejsce, po 12 — gwiazda.
     * Zwraca {state, placed: indeks miejsca | 'star' | null (choinka już ubrana)}. Nie zmienia wejścia.
     */
    function hangNext(state, color) {
        var s = clean(state);
        var c = (typeof color === 'number' && color >= 0 && color < COLORS.length) ? Math.floor(color) : 0;
        for (var i = 0; i < SLOTS; i++) {
            if (s.b[i] == null) {
                s.b[i] = c;
                return { state: s, placed: i };
            }
        }
        if (!s.star) {
            s.star = true;
            return { state: s, placed: 'star' };
        }
        return { state: s, placed: null };
    }

    var api = {
        SLOTS: SLOTS, COLORS: COLORS, inSeason: inSeason, seasonYear: seasonYear, storageKey: storageKey,
        empty: empty, load: load, save: save, hangNext: hangNext, isDressed: isDressed, filled: filled
    };
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
    else root.PetXmas = api;
})(typeof window !== 'undefined' ? window : this);
