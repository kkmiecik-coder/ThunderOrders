# Filtr cła w zakładkach Polska i Archiwum — projekt (mała zmiana)

## Po co
Karolina: „potrzebuje zobaczyć właśnie gdzie nie wpisałam cła”. Chce jednym
kliknięciem wyłapać partie (PolandOrder), którym trzeba jeszcze dopisać cło.

## Zakres (wybrany przez Karolinę: wariant A)
- Strona Magazyn → Zamówienia produktów, zakładki **Polska** i **Archiwum**.
- Nad tabelą przyciski z liczbami:
  `Wszystkie N` · `Bez cła N` · `Bez podatku 0% N` · `Z cłem N`.
- Przy numerze partii plakietka: `BRAK CŁA` (nic nie wpisane) albo
  `CŁO x/y` (wpisane przy x z y produktów).

## Stan cła partii (z pozycji `PolandOrderItem.customs_vat_percentage`)
| Stan | Warunek | Przycisk |
|---|---|---|
| brak | co najmniej jedna pozycja NULL (w tym „częściowo”) | Bez cła |
| zero | brak NULL, wszystkie = 0 | Bez podatku 0% |
| naliczone | brak NULL, co najmniej jedna > 0 | Z cłem |

„Bez cła” celowo obejmuje partie częściowo uzupełnione (np. ANITEEZ PRX/PL/55).

## Podejścia rozważone
- **A — przyciski z liczbami + plakietka (wybrane)**: jeden klik, od razu widać ile do zrobienia.
- B — lista rozwijana w pasku filtrów: dwa kliknięcia, bez liczb.
- C — A + „naliczone, klientki nie zapłaciły”: więcej pracy, częściowo dubluje filtr E3 na liście zamówień klientek.

## Decyzje wykonawcy (do sprawdzenia przez Karolinę)
- Parametr w adresie: `customs=brak|zero|naliczone`; łączy się z pozostałymi filtrami
  (numer, Kfriday RS, daty, status) i sortowaniem; zmiana przycisku wraca na stronę 1.
- Liczby na przyciskach uwzględniają pozostałe aktywne filtry (żeby zgadzały się z tym, co widać po kliknięciu).
- Partie **anulowane** nie wpadają do żadnego z trzech stanów cła (nie trzeba im dopisywać cła) i nie dostają plakietki; widać je tylko w „Wszystkie”.
- Partia bez żadnych pozycji nie ma stanu cła (tylko „Wszystkie”).
- Plakietka tylko dla stanu „brak”; partie z wpisanym cłem nie dostają plakietki (żeby nie zaśmiecać listy).
- Filtrowanie w zapytaniu SQL (podzapytanie z agregacją po pozycjach), bo lista jest stronicowana.
- CSS w wersji jasnej i ciemnej, przyciski min. 44 px wysokości.
