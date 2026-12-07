# Narzędzia

| Narzędzie | Rola |
|---|---|
| `szukaj_publikacji(q, rok_od?, rok_do?, limit=25)` | rankowane wyszukiwanie pełnotekstowe publikacji |
| `szukaj_autora(nazwisko)` | znajdź autorów po (bieżącym) nazwisku |
| `publikacje_autora(id_lub_slug, rok_od?, rok_do?, limit=25)` | publikacje autora (ID lub slug) |
| `publikacje_jednostki(id_lub_slug, rok_od?, rok_do?, limit=25)` | publikacje jednostki i pod-jednostek |
| `pobierz_rekord(typ, id, pelne_dane_autorow=False)` | detal rekordu z rozwiniętymi relacjami |
| `lista_publikacji(typ, rok_od?, rok_do?, charakter_formalny?, zmienione_po?, limit=25, offset=0)` | harvest/przyrost listy publikacji |
| `slownik(rodzaj)` | mały słownik referencyjny (tłumaczenie ID↔nazwa) |
| `zapytanie_rekord(q, limit=25, offset=0)` | **wykonaj** DjangoQL po publikacjach (`bpp.Rekord`) — autoryzowane |
| `zapytanie_autor(q, limit=25, offset=0)` | **wykonaj** DjangoQL po autorach (`bpp.Autor`) — autoryzowane |
| `zapytanie_autorzy(q, limit=25, offset=0)` | **wykonaj** DjangoQL po wpisach autorstwa (`bpp.Autorzy`) — autoryzowane |
| `djangoql_schema(model="rekord", sekcje=None)` | schemat DjangoQL-dla-LLM: rdzeń `rekord`/`autor`/`autorzy`, sekcje relacyjne na żądanie |

Powyższe narzędzia są **tylko do odczytu** i od 0.4.2 ogłaszają to klientowi
adnotacjami MCP (`readOnlyHint: true`, `idempotentHint: true`,
`openWorldHint: false`) — klienci pytający o zgodę przed narzędziem
zapisującym (np. ChatGPT) nie muszą potwierdzać każdego wywołania.

## Redagowanie prac (od 0.5.0)

Tworzenie i poprawianie wydawnictw ciągłych i zwartych — np. „wrzuć mi ten
PDF do bazy”. Wymaga instancji BPP z endpointami `/api/v1/redakcja/`,
włączonego tam przełącznika „Pozwól redagować rekordy przez API i asystentów
AI”, konta redaktora (grupa „wprowadzanie danych”) i tokenu z zakresem
`write` (ekran zgody pyta wtedy o „odczyt i zapis”; token sprzed aktualizacji
wymaga ponownego połączenia).

| Narzędzie | Rola |
|---|---|
| `redakcja_pola(typ)` | pola rekordu do ustawienia, z wartościami małych słowników |
| `redakcja_dopasuj(autorzy?, zrodlo?, praca?)` | dopasowanie autorów, czasopisma i duplikatów — bez zapisu |
| `utworz_prace(typ, dane, autorzy?, zatwierdz=False, token?)` | dodaj pracę |
| `zmien_prace(typ, id, zmiany?, autorzy?, zatwierdz=False, token?)` | popraw pola i/lub listę autorów |
| `dolacz_plik(typ, id, sciezka? \| plik_base64? + nazwa_pliku?, rodzaj?, tryb_dostepu?, zatwierdz=False, token?)` | dołącz plik (PDF) do rekordu |
| `analizuj_pdf(sciezka? \| plik_base64? + nazwa_pliku?, dopasuj=True)` | metadane z PDF-a (GROBID) + dopasowanie z bazą — bez zapisu |
| `historia_pracy(typ, id)` | wersje rekordu: kto, kiedy, skąd |
| `przywroc_wersje_pracy(typ, id, wersja, zatwierdz=False, token?)` | cofnij rekord do wcześniejszej wersji |

Każdy zapis ma **dwa kroki**: wywołanie bez `zatwierdz` zwraca podgląd
(rekord, autorzy, opis bibliograficzny, zmiany, błędy, ostrzeżenia
o duplikatach) i `token`; zapis wymaga ponownego wywołania z identycznymi
argumentami, `zatwierdz=true` i tym tokenem. BPP odrzuca zapis bez
podglądu, ze zmienioną treścią albo po równoległej zmianie rekordu.
Każdy zapis trafia do historii rekordu z nazwiskiem użytkownika i nazwą
aplikacji — można go cofnąć narzędziem albo w module redagowania.

`analizuj_pdf` wysyła PDF do usługi GROBID działającej przy BPP i zwraca
tytuł, autorów (z ORCID i afiliacjami), DOI, czasopismo, rok, tom, strony,
streszczenie i słowa kluczowe, a przy `dopasuj=true` od razu kandydatów
autorów, źródła i możliwe duplikaty z bazy. Działa tylko na instalacjach
z włączonym GROBID-em (`DJANGO_BPP_GROBID_URL`); na pozostałych BPP
odpowiada czytelnym błędem, a serwer `/mcp` wbudowany w BPP w ogóle nie
pokazuje tego narzędzia.

`sciezka` w `dolacz_plik` i `analizuj_pdf` działa tylko w lokalnym bpp-mcp (stdio); serwer
hostowany przyjmuje wyłącznie `plik_base64`. Narzędzia zapisujące mają
`readOnlyHint: false`, więc klient może prosić o potwierdzenie wywołania.

!!! warning "Zapytania DjangoQL (`zapytanie_*`) są AUTORYZOWANE"
    Endpointy `/api/v1/zapytanie/{rekord,autor,autorzy}/` wymagają `Bearer` (tryb
    OAuth/HTTP lub logowanie stdio — patrz [Uwierzytelnianie](uwierzytelnianie.md))
    albo sesji, oraz uprawnień redaktora (superuser lub staff w grupie
    „wprowadzanie danych"). Bez tego zwracają czytelny błąd: 401 (token), 403
    (brak uprawnień), 400 (zła składnia/pole, z pozycją do korekty; pola PII jak
    `autor.email` są zablokowane), 503 (timeout — zawęź). Buduj zapytanie z
    `djangoql_schema("rekord")` (patrz [DjangoQL](djangoql.md)); w trybie stdio
    bez tokenu dostaniesz 401/403.

Dodatkowo serwer wystawia **prompt** MCP (nie narzędzie wykonujące):

| Prompt | Rola |
|---|---|
| `zloz_zapytanie_djangoql(opis)` | złóż zapytanie DjangoQL (z opisu po polsku) — wykonasz je `zapytanie_rekord` |

## Wartości parametrów

`typ` w `pobierz_rekord` / `lista_publikacji`: `wydawnictwo_ciagle`,
`wydawnictwo_zwarte`, `patent`, `praca_doktorska`, `praca_habilitacyjna`.

`typ` i `id` do `pobierz_rekord` bierzesz wprost z pozycji wyników
`szukaj_publikacji`, `publikacje_autora`, `publikacje_jednostki` i
`zapytanie_rekord` — każda pozycja ma `typ` oraz `pk` (tekstem). Na starszych
instancjach BPP, których `recent_*` nie zwraca jeszcze `rekord_url`, pozycje
`publikacje_*` mają zamiast `typ` tylko `content_type_id` + `pk`.

`rodzaj` w `slownik`: `charakter_formalny`, `typ_kbn`, `jezyk`,
`dyscyplina_naukowa`, `rodzaj_zrodla`, `poziom_wydawcy`, `funkcja_autora`,
`tytul`, `czas_udostepnienia_openaccess`. Dane wolumenowe
(konferencja/wydawca/nagroda) są odrzucane — to nie słowniki.

## Uwagi

- **`szukaj_publikacji` i `szukaj_autora` wymagają instancji BPP z Fazą 0**
  (rozszerzenie API o wyszukiwanie). Na starszej instancji `szukaj_publikacji`
  zwróci czytelny błąd (404 → komunikat o wymaganej wersji).
- **`zapytanie_rekord/autor/autorzy` wymagają nowszej instancji BPP** (z
  endpointami `/api/v1/zapytanie/*`) **oraz uwierzytelnienia** (Bearer/sesja +
  uprawnienia redaktora) — patrz sekcja wyżej. Pozostałe narzędzia
  (`publikacje_*`, `pobierz_rekord`, `lista_publikacji`, `slownik`) są anonimowe
  i działają na każdej wersji API.
- **`szukaj_autora` — wykrywanie możliwości:** django-filter po cichu ignoruje
  nieznane parametry. Na starej instancji filtr `nazwisko` zostanie zignorowany i
  endpoint zwróci *wszystkich* autorów bez błędu. Narzędzie ustawia wtedy flagę
  `mozliwe_ze_niefiltrowane` (gdy trafień jest podejrzanie dużo). Filtr obejmuje
  wyłącznie bieżące `nazwisko` (nie `poprzednie_nazwiska`).
- **`publikacje_autora` / `publikacje_jednostki`** mają twardy sufit 100 pozycji
  (endpoint `recent_*`). Przy dobiciu do limitu zwracana jest flaga
  `obcieto: true` — pełny harvest per autor rób przez `lista_publikacji` z
  chunkowaniem po latach. Endpoint `recent_*` NIE zwraca łącznej liczby prac
  encji (jego `count` to tylko liczba pozycji po obcięciu), dlatego narzędzie
  eksponuje wyłącznie `zwrocono` (liczba zwróconych) + `obcieto`, bez mylącego
  `count`.
- **`szukaj_publikacji` / `szukaj_autora` / `lista_publikacji`** zwracają
  `laczna_liczba` (serwerowy `count` — realna liczba trafień), `zwrocono` (ile
  faktycznie przyszło) oraz flagę `niepelne`. `niepelne: true` oznacza, że
  auto-follow paginacji przerwał bezpiecznik (sufit liczby stron / zapętlony
  `next`) zanim objął wszystko — wynik może być niekompletny.
