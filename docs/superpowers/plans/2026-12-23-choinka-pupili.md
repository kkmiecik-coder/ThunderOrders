# Choinka w domku pupili — plan wdrożenia

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Choinka z lampkami w domku pupili, którą klientka ubiera od razu (12 bombek + gwiazda), z przyciskiem „Od nowa”.
**Architecture:** Czysta logika w `static/js/pet/xmas-tree.js` (`window.PetXmas`, + `module.exports` dla testu w node). `room.js` w pełnym pokoju (nie compact) i tylko w sezonie dokłada SVG choinki i warstwę przycisków; stan w localStorage.
**Tech Stack:** vanilla JS (ES5 jak reszta świata pupili), SVG, CSS; test: pytest uruchamiający node.
**Spec:** `docs/superpowers/specs/2026-12-23-choinka-pupili-design.md`

## Global Constraints
- Sezon: od 1 grudnia do 6 stycznia włącznie, czas polski (Europe/Warsaw).
- 12 miejsc na bombki + gwiazda; kolory w kółko: czerwona, złota, fioletowa, niebieska, srebrna, różowa.
- Klucz localStorage: `pets_xmas_<rokSezonu>_<userId>` (grudzień 2026 i styczeń 2027 → 2026); odczyt/zapis w try/catch.
- Bez zmian w bazie/serwerze. Kolory pupili bez zmian. Przyciski ≥ 44 px. Jasny + ciemny motyw, wąski układ.
- prefers-reduced-motion / `html.pet-rig-rm`: lampki bez migania.
- Klik w choinkę nie zamyka okna pupila (stopPropagation) i nie przechwytuje kliknięć pupili poza obszarem choinki.
- Teksty: „Choinka ubrana!”, „Od nowa”.

## Review Focus
1. Uszkodzony / obcy JSON w localStorage → choinka pusta, bez błędu (test w Task 1).
2. Prywatne okno (localStorage rzuca) → ubieranie działa w sesji, bez błędu (test w Task 1).
3. 6 stycznia 23:59 PL widoczna, 7 stycznia 00:00 PL nie; 30 listopada nie (test w Task 1).
4. Widget dashboardu (compact) nie dostaje choinki (test w Task 2 — markup compact bez `pet-room__xmas`).
5. Pupil stojący przed choinką nadal klikalny — przyciski choinki tylko w jej obrysie (sprawdzenie ręczne/screenshot).

---

### Task 1: Logika `PetXmas`
**Files:** Create `static/js/pet/xmas-tree.js`, `tests/js/xmas_tree.js`, `tests/test_choinka_pupili.py`
**Interfaces (Produces):** `PetXmas.SLOTS = 12`, `PetXmas.COLORS` (6 nazw), `inSeason(date) -> bool`, `seasonYear(date) -> int`, `storageKey(userId, date) -> str`, `load(userId, date) -> {b: (int|null)[12], star: bool}`, `save(userId, date, state)`, `tapSlot(state, i) -> state` (null→0, k→(k+1)%6), `tapStar(state) -> state`, `isDressed(state) -> bool`, `empty() -> state`.
- [ ] Testy (node przez pytest): sezon (30.11 23:59 PL = false, 1.12 00:00 PL = true, 6.01 23:59 PL = true, 7.01 00:00 PL = false); `seasonYear` dla 15.01.2027 = 2026; `tapSlot` cykl kolorów; `isDressed` tylko przy 12 bombkach + gwieździe; `load` z zepsutym JSON / brakiem localStorage = `empty()`.
- [ ] Implementacja; czas polski przez `Intl.DateTimeFormat('en-CA', {timeZone: 'Europe/Warsaw'})`.
- [ ] Testy przechodzą; commit.

### Task 2: Choinka w pokoju
**Files:** Modify `static/js/pet/world/room.js`, `static/css/components/pet-room.css`, `templates/client/pets/home.html` (skrypt `xmas-tree.js` przed `room.js`); Test: `tests/test_choinka_pupili.py`
**Interfaces (Consumes):** `PetXmas.*`; `opts.userId` przekazywane z `house.js` przy `PetRoom.mount` (z `#petsApp`/companion `data-user-id`).
- [ ] Test: `home.html` ładuje `js/pet/xmas-tree.js` przed `room.js`; node: `sceneMarkup(true)` (compact) bez `pet-room__xmas`.
- [ ] SVG choinki (`.pet-room__xmas`, szeroki: left 25.5%, bottom 28.5%, width 11%; wąski: left 28.5%, bottom 41.5%, width 11%), lampki (`.pf-xmas-light`, animacja migania, mocniejsze w nocy/ciemnym), pudełko z ozdobami obok.
- [ ] Warstwa przycisków `.pet-room__xmas-hit` (pointer-events: auto) nad choinką: 12 slotów + czubek + „Od nowa”; klik → `tapSlot/tapStar/empty` → `save` → przerysowanie; `e.stopPropagation()`.
- [ ] Ubrana → dymek „Choinka ubrana!” na 4 s + krótki podskok pupili (klasa `is-hopping` na ~0,6 s, bez zmiany pozycji).
- [ ] `node --check`, testy, commit; CACHE_VERSION v58 osobnym commitem.

### Task 3: Pupil zanosi bombkę (dopisane 23.12 na prośbę Karoliny)
**Files:** Modify `static/js/pet/world/room.js`, `static/css/components/pet-room.css`
- [ ] Stuk w puste miejsce: wybierz pupila w pokoju (nie śpi, nie chory/krytyczny, nie na kanapie; najbliższy choince) → bombka nad jego głową (`.pet-room__carry` w `entry.el`) → `place(...run)` pod choinkę → `place(...hop)` → bombka na miejscu, pupil wraca do spaceru.
- [ ] Brak pupila / reduced motion / noc → bombka od razu. Podczas niesienia przyciski choinki zablokowane (max ~3 s, z bezpiecznikiem czasowym).
- [ ] Zmiana koloru wiszącej bombki i gwiazda — od razu.

### Task 4: Czapki mikołajowe (dodatek do spec)
**Files:** Modify `static/js/components/pet-rig.js`, `static/css/components/pet-rig.css`, `templates/components/pet_companion.html` (`xmas-tree.js` przed `pet-rig.js`), `static/js/pet/xmas-tree.js` (guard idempotencji); Test: `tests/test_choinka_pupili.py`
- [ ] Test: include towarzysza ładuje `js/pet/xmas-tree.js` przed `pet-rig.js`; node: `PetXmas` ładowany dwa razy nie gubi stanu w pamięci.
- [ ] `render()` w `mount`: w sezonie (`window.PetXmas.inSeason(new Date())`) wstawia SVG czapki do `.rig-accessories` (głowa: elipsa cx100 cy88 rx51 ry44, czubek ≈ y44); `mountMemorial` bez czapki.
- [ ] CSS czapki (jasny i ciemny motyw identycznie — czapka ma własne kolory), podgląd kilku gatunków w szerokim i wąskim pokoju.
