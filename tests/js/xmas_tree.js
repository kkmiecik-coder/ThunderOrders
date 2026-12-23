// Test logiki choinki (static/js/pet/xmas-tree.js) — wypisuje JSON z wynikami dla pytest.
const path = require('path');
const X = require(path.join(__dirname, '../../static/js/pet/xmas-tree.js'));

const out = {};
const pl = (iso) => new Date(iso);  // daty z jawną strefą
out.season = {
    nov30_2359: X.inSeason(pl('2026-11-30T23:59:00+01:00')),
    dec1_0000: X.inSeason(pl('2026-12-01T00:00:00+01:00')),
    jan6_2359: X.inSeason(pl('2027-01-06T23:59:00+01:00')),
    jan7_0000: X.inSeason(pl('2027-01-07T00:00:00+01:00')),
    // 30.11 23:30 UTC = 1.12 00:30 PL
    utc_edge: X.inSeason(pl('2026-11-30T23:30:00Z')),
};
out.seasonYear = X.seasonYear(pl('2027-01-05T12:00:00+01:00'));
out.key = X.storageKey(7, pl('2027-01-05T12:00:00+01:00'));

let s = X.empty();
const placed = [];
for (let i = 0; i < 14; i++) {
    const r = X.hangNext(s, i % 6);
    placed.push(r.placed);
    s = r.state;
    if (i === 11) out.dressedBeforeStar = X.isDressed(s);
}
out.placed = placed;
out.dressed = X.isDressed(s);
out.colors = s.b;
out.badColor = X.hangNext(X.empty(), 99).state.b[0];
out.noMutate = (() => { const e = X.empty(); X.hangNext(e, 1); return e.b[0]; })();

// localStorage: brak (node) — zapis i odczyt z pamięci
X.save(5, new Date('2026-12-23T12:00:00+01:00'), { b: [2, null, 1], star: false });
out.memory = X.load(5, new Date('2026-12-24T12:00:00+01:00')).b.slice(0, 3);
// zepsuty stan
global.localStorage = { getItem: () => '{zly json', setItem: () => {} };
out.broken = X.load(9, new Date()).b.every(v => v === null);
global.localStorage = { getItem: () => JSON.stringify({ b: ['x', 3, -1, 1.5, 7], star: 'tak' }), setItem: () => {} };
const c = X.load(9, new Date());
out.cleaned = [c.b.slice(0, 5), c.star];
global.localStorage = { getItem: () => { throw new Error('blocked'); }, setItem: () => { throw new Error('blocked'); } };
X.save(11, new Date('2026-12-23T12:00:00+01:00'), { b: [4], star: false });
out.blocked = X.load(11, new Date('2026-12-23T12:00:00+01:00')).b[0];
process.stdout.write(JSON.stringify(out));
