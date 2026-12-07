"""Serwer MCPServer: lifespan zakłada współdzielony :class:`BppClient`, a każde
z narzędzi deleguje do czystej logiki w :mod:`bpp_mcp.tools`.

Uwaga o czasie życia (SDK 2.0): lifespan jest wchodzony RAZ, przy starcie
menedżera sesji, a jego wynik dzielą wszystkie sesje i żądania — wcześniej
wchodził per sesja. Klient BPP i tak był pomyślany jako współdzielony, ale
izolacja tokenu między równoległymi użytkownikami stoi teraz wyłącznie na
ContextVarze ustawianym w :func:`_client`; patrz test
``test_bearer_izolowany_miedzy_rownoleglymi_zadaniami``.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from typing import Any

import httpx
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations

from . import __version__, oauth_client, token_store, tools
from .auth import WhoamiTokenVerifier, bearer_from_request, set_current_bearer
from .client import BppClient
from .config import BrakKonfiguracji, Config
from .login_state import TokenProvider


@dataclass
class KontekstApp:
    """Zawartość lifespan-context serwera — współdzielony klient HTTP oraz
    (w trybie stdio) provider tokenu OAuth z lokalnego cache.

    Publiczne, bo to kontrakt lifespanu: host wołający :func:`register_tools`
    na własnej instancji ``MCPServer`` musi oddać z lifespanu właśnie taki
    obiekt — wrappery narzędzi czytają z niego ``client`` przy każdym
    wywołaniu."""

    client: BppClient
    bearer_provider: TokenProvider | None = None


async def _client(ctx: Context) -> BppClient:
    """Zwróć współdzielony klient i ustaw token bieżącego żądania.

    Kolejność: token z nagłówka bieżącego requestu (tryb http, K1) wygrywa;
    w stdio, gdy go brak, sięgamy do lokalnego cache przez ``bearer_provider``
    (może odświeżyć token). Brak obu → anonimowo (``None``)."""
    request = getattr(ctx.request_context, "request", None)
    bearer = bearer_from_request(request)
    kctx = ctx.request_context.lifespan_context
    if bearer is None and kctx.bearer_provider is not None:
        bearer = await kctx.bearer_provider.bearer()
    set_current_bearer(bearer)
    return kctx.client


async def szukaj_publikacji(
    ctx: Context,
    q: str,
    rok_od: int | None = None,
    rok_do: int | None = None,
    limit: int = 25,
) -> dict[str, Any]:
    """Rankowane wyszukiwanie pełnotekstowe publikacji w BPP (endpoint
    /szukaj/). Wymaga instancji BPP z Fazą 0 — inaczej zwraca czytelny błąd."""
    return await tools.szukaj_publikacji(await _client(ctx), q, rok_od, rok_do, limit)


async def szukaj_autora(ctx: Context, nazwisko: str) -> dict[str, Any]:
    """Znajdź autorów po (bieżącym) nazwisku — zwraca ID/slug/jednostkę."""
    return await tools.szukaj_autora(await _client(ctx), nazwisko)


async def publikacje_autora(
    ctx: Context,
    id_lub_slug: str,
    rok_od: int | None = None,
    rok_do: int | None = None,
    limit: int = 25,
) -> dict[str, Any]:
    """Publiczne publikacje autora (po ID lub slug). Sufit 100 → flaga obcieto.
    Pozycje mają ``typ`` + ``pk`` do ``pobierz_rekord``."""
    return await tools.publikacje_autora(
        await _client(ctx), id_lub_slug, rok_od, rok_do, limit
    )


async def publikacje_jednostki(
    ctx: Context,
    id_lub_slug: str,
    rok_od: int | None = None,
    rok_do: int | None = None,
    limit: int = 25,
) -> dict[str, Any]:
    """Publiczne publikacje jednostki i jej pod-jednostek (po ID lub slug).
    Pozycje mają ``typ`` + ``pk`` do ``pobierz_rekord``."""
    return await tools.publikacje_jednostki(
        await _client(ctx), id_lub_slug, rok_od, rok_do, limit
    )


async def pobierz_rekord(
    ctx: Context,
    typ: str,
    id: str,
    pelne_dane_autorow: bool = False,
) -> dict[str, Any]:
    """Pobierz rekord (typ: wydawnictwo_ciagle/wydawnictwo_zwarte/patent/
    praca_doktorska/praca_habilitacyjna) z rozwiniętymi hyperlinkami —
    autorami, źródłem, streszczeniami — jako jeden zagnieżdżony obiekt.
    ``typ`` i ``id`` (= ``pk``) weź z pozycji szukaj_publikacji,
    publikacje_autora, publikacje_jednostki albo zapytanie_rekord."""
    return await tools.pobierz_rekord(await _client(ctx), typ, id, pelne_dane_autorow)


async def lista_publikacji(
    ctx: Context,
    typ: str,
    rok_od: int | None = None,
    rok_do: int | None = None,
    charakter_formalny: str | None = None,
    zmienione_po: str | None = None,
    limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Harvest/przyrost listy publikacji danego typu z filtrami (rok, charakter
    formalny, ostatnio zmienione). Auto-follow paginacji do limitu."""
    return await tools.lista_publikacji(
        await _client(ctx),
        typ,
        rok_od,
        rok_do,
        charakter_formalny,
        zmienione_po,
        limit,
        offset,
    )


async def slownik(ctx: Context, rodzaj: str) -> dict[str, Any]:
    """Pobierz mały słownik referencyjny (charakter_formalny/jezyk/
    dyscyplina_naukowa/…) jednym żądaniem. Odrzuca dane wolumenowe."""
    return await tools.slownik(await _client(ctx), rodzaj)


async def zapytanie_rekord(
    ctx: Context, q: str, limit: int = 25, offset: int = 0
) -> dict[str, Any]:
    """Wykonaj precyzyjne zapytanie DjangoQL po PUBLIKACJACH (bpp.Rekord) —
    autoryzowany endpoint /api/v1/zapytanie/rekord/. Zwraca płaskie rekordy
    w kopercie z laczna_liczba. Pola/operatory/słowniki: najpierw pobierz
    djangoql_schema("rekord"). Wymaga zalogowania (Bearer OAuth albo sesja +
    uprawnienia: superuser lub staff „wprowadzanie danych"). Błędy: 400 zła
    składnia/pole (z pozycją) → popraw q; 401 token; 403 brak uprawnień;
    503 timeout → zawęź."""
    return await tools.zapytanie_rekord(await _client(ctx), q, limit, offset)


async def zapytanie_autor(
    ctx: Context, q: str, limit: int = 25, offset: int = 0
) -> dict[str, Any]:
    """Wykonaj precyzyjne zapytanie DjangoQL po AUTORACH (bpp.Autor) —
    autoryzowany endpoint /api/v1/zapytanie/autor/. Filtruj m.in. po nazwisko,
    imiona, orcid, poprzednie_nazwiska, tytul.skrot, aktualna_jednostka.nazwa,
    pbn_uid.pbnId. Pola PII (email/adnotacje/opis) są zablokowane → 400.
    Auth i błędy jak w zapytanie_rekord."""
    return await tools.zapytanie_autor(await _client(ctx), q, limit, offset)


async def zapytanie_autorzy(
    ctx: Context, q: str, limit: int = 25, offset: int = 0
) -> dict[str, Any]:
    """Wykonaj precyzyjne zapytanie DjangoQL po WPISACH AUTORSTWA (bpp.Autorzy,
    autor-na-rekordzie) — autoryzowany endpoint /api/v1/zapytanie/autorzy/.
    Filtruj m.in. po zapisany_jako, kolejnosc, afiliuje, zatrudniony,
    typ_odpowiedzialnosci.skrot, jednostka.nazwa, dyscyplina_naukowa.nazwa oraz
    trawersacje rekord.… (rekord.rok) i autor.… (autor.nazwisko). Auth i błędy
    jak w zapytanie_rekord."""
    return await tools.zapytanie_autorzy(await _client(ctx), q, limit, offset)


async def djangoql_schema(
    model: str = "rekord", sekcje: list[str] | None = None
) -> dict[str, Any]:
    """Zwróć porcję schematu DjangoQL-dla-LLM danego korzenia (``model``:
    ``rekord`` = bpp.Rekord, ``autor`` = bpp.Autor, ``autorzy`` = bpp.Autorzy —
    po jednym na endpoint /api/v1/zapytanie/*). Służy do KONSTRUKCJI
    precyzyjnych zapytań; wersja schematu jest w nagłówku (``# BPP <wersja>``).

    BEZ parametru ``sekcje`` dostajesz RDZEŃ: reguły języka DjangoQL
    (operatory per typ, negacja, trawersowanie relacji) + pola modelu-korzenia
    z typami + CAŁĄ sekcję ``dictionaries`` z dozwolonymi wartościami
    bezpiecznych słowników zamkniętych (ZERO danych osób/instytucji).

    Pól modeli relacyjnych (bpp.zrodlo, bpp.jednostka, pbn_api.publication…) w
    rdzeniu NIE ma — cały snapshot ma ~74 kB i przebija sufit wyniku narzędzia
    MCP, rdzeń to 20–25% tej objętości. Nazwy sekcji widać w blokach relacji
    modelu-korzenia (zapis ``zrodlo -> bpp.zrodlo``) oraz w polu zwrotu
    ``sekcje_dostepne``. Dobierz je parametrem ``sekcje``, np.
    ``sekcje=["bpp.zrodlo", "bpp.jednostka"]`` — wynik zawiera wtedy WYŁĄCZNIE
    wskazane bloki (bez preambuły i słowników), sklejone w kolejności z pliku.

    Typowy przepływ: jedno wywołanie po rdzeń, a gdy zapytanie trawersuje
    relacje — jedno po komplet potrzebnych sekcji naraz.

    To narzędzie tylko BUDUJE zapytanie. Aby je WYKONAĆ, użyj narzędzi
    zapytanie_rekord / zapytanie_autor / zapytanie_autorzy — wymagają
    zalogowania (Bearer OAuth albo sesja + uprawnienia redaktora); anonimowo
    zwracają 401/403."""
    # Zasób lokalny (dane pakietu) — brak I/O sieciowego, więc nie potrzebuje
    # BppClient z lifespan-contextu.
    return await tools.djangoql_schema(model, sekcje)


# Instrukcja-szablon dla promptu ``zloz_zapytanie_djangoql``. Trzymana jako
# jedna stała modułowa (łatwa do testu jednostkowego, bez odpalania serwera).
# Placeholder ``{opis}`` jest jedynym miejscem interpolacji — dlatego w tekście
# NIE wolno używać nawiasów klamrowych (DjangoQL ich nie potrzebuje, operatory
# to ``= != > ~`` itd.), inaczej ``str.format`` by się wywalił.
PROMPT_ZLOZ_ZAPYTANIE = """\
Jesteś asystentem, który UKŁADA (nie wykonuje) zapytanie w języku DjangoQL dla
systemu BPP. Prośba użytkownika (po polsku):

    {opis}

KROK 1 — POBIERZ SCHEMAT. Najpierw wywołaj narzędzie MCP
`djangoql_schema("rekord")`. Jego wynik jest JEDYNYM źródłem prawdy o polach,
typach, relacjach i dozwolonych wartościach słownikowych. Nie zgaduj nazw pól
ani wartości — bierz je dosłownie ze schematu (sekcja `dictionaries`).

To wywołanie zwraca RDZEŃ: reguły języka, pola modelu-korzenia i pełne
słowniki. Pól modeli relacyjnych w rdzeniu NIE ma — jeśli zapytanie trawersuje
relację (w polach korzenia zapis `zrodlo -> bpp.zrodlo`), dobierz jej pola
DRUGIM wywołaniem z parametrem sekcje, np.
`djangoql_schema("rekord", sekcje=["bpp.zrodlo"])`; podaj wszystkie potrzebne
sekcje naraz, a ich nazwy weź z pola `sekcje_dostepne`.

KROK 2 — REGUŁY KOMPOZYCJI:
- Operator dobierz do TYPU pola:
  - int / date (rok, impact_factor, punktacja, daty): `=` `!=` `>` `>=` `<`
    `<=` oraz `in (…)` dla listy wartości.
  - str tekstowy BEZ słownika (tytuł, uwagi): `~` = "zawiera" (podłańcuch),
    `=` = dokładne dopasowanie całości. Do szukania po fragmencie używaj `~`.
  - bool: `= True` / `= False` (bez cudzysłowów).
  - pole nullable / relacja opcjonalna: test istnienia przez `!= None`
    (albo `= None` dla braku).
- Relacje trawersuj KROPKĄ, schodząc do pola dopasowania podanego w schemacie,
  np. `autorzy.autor.nazwisko ~ "Kowalski"`, `charakter_formalny.nazwa = "…"`,
  `jezyk.nazwa = "angielski"`.
- Wartości słownikowe (charakter_formalny, jezyk, dyscyplina_naukowa, licencje
  OA itd.) wpisuj DOKŁADNIE tak, jak w appendiksie `dictionaries` — co do znaku,
  wielkości liter i polskich znaków. Nie tłumacz i nie skracaj.
- Pola tekstowe bez słownika dopasowuj przez `~` (zawiera).
- Negacja WYŁĄCZNIE operatorem: `!=`, `!~`, `not in (…)`. Nie używaj
  samodzielnego `not …`.
- Łącz warunki przez `and` / `or`; grupuj nawiasami `(` `)` gdy mieszasz
  `and` z `or`, żeby priorytet był jednoznaczny.
- Łańcuchy w cudzysłowach prostych `"…"`; liczby, `True`, `False`, `None` bez
  cudzysłowów.

KROK 3 — ZWALIDUJ zanim oddasz:
- każdy łańcuch w cudzysłowach, liczby/bool/None bez cudzysłowów;
- operator pasuje do typu pola (np. `~` tylko na tekście, `>` tylko na
  liczbie/dacie);
- wartości słownikowe zgadzają się CO DO ZNAKU z sekcją `dictionaries`;
- nawiasy się domykają, priorytet `and`/`or` jest jednoznaczny;
- istnienie/brak relacji wyrażone przez `!= None` / `= None`.

KROK 4 — ODDAJ WYNIK: JEDNO gotowe zapytanie DjangoQL w bloku kodu, a pod nim
jedno zdanie: to zapytanie WYKONASZ narzędziem zapytanie_rekord (model rekord)
po zalogowaniu (Bearer/sesja + uprawnienia redaktora), albo wklejając je do
edytora „zapytanie" w BPP; anonimowe API go nie uruchamia.
"""


def zloz_zapytanie_djangoql(opis: str) -> str:
    """Zwróć instrukcję-wiadomość dla klienta LLM: jak — korzystając z
    narzędzia ``djangoql_schema("rekord")`` — złożyć poprawne zapytanie
    DjangoQL realizujące ``opis`` użytkownika. Prompt tylko KONSTRUUJE
    zapytanie; wykonasz je narzędziem ``zapytanie_rekord`` (po zalogowaniu)."""
    return PROMPT_ZLOZ_ZAPYTANIE.format(opis=opis.strip())


# Wykonywanie zapytań DjangoQL po API jest już dostępne (AUTORYZOWANE) przez
# narzędzia zapytanie_rekord / zapytanie_autor / zapytanie_autorzy wyżej —
# endpointy /api/v1/zapytanie/{rekord,autor,autorzy}/ za Bearer/sesją + gate.
# Anonimowe wykonanie DjangoQL nadal NIE istnieje (i może nigdy nie powstać);
# dlatego te narzędzia poprawnie zwracają 401/403 bez ważnego tokenu/uprawnień.


# Adnotacje MCP wspólne dla WSZYSTKICH narzędzi — każde tylko czyta z BPP.
# Klient bez ``readOnlyHint: true`` uznaje narzędzie za zapisujące i (ChatGPT
# w developer mode) każe potwierdzać każde wywołanie.
#
# * ``read_only_hint=True`` — żadne narzędzie nie zmienia swojego otoczenia.
# * ``idempotent_hint=True`` — powtórzone wywołanie niczego dodatkowo nie
#   zmienia. Spec uznaje to pole za znaczące tylko przy ``read_only_hint``
#   false; przy odczycie jest prawdziwe z definicji i nie szkodzi.
# * ``open_world_hint=False`` — narzędzia rozmawiają z JEDNĄ skonfigurowaną
#   instancją BPP (a ``djangoql_schema`` z danymi pakietu), czyli z domeną
#   zamkniętą w sensie spec (jak narzędzie pamięci, nie wyszukiwarka WWW).
#   Domyślnie spec zakłada ``true``, więc pole trzeba ustawić jawnie.
# * ``destructive_hint`` — celowo NIEUSTAWIONE: spec nadaje mu znaczenie
#   wyłącznie przy ``read_only_hint`` false.
#
# Idą przez argument ``mcp.tool(...)``, a nie przez dopięcie po rejestracji:
# host (BPP) podmienia ``serwer.tool`` na wrapper przekazujący argumenty dalej,
# więc tylko ta droga gwarantuje, że adnotacje trafią na jego serwer.
ADNOTACJE_TYLKO_ODCZYT = ToolAnnotations(
    read_only_hint=True,
    idempotent_hint=True,
    open_world_hint=False,
)


# --- Redagowanie prac --------------------------------------------------------
#
# Narzędzia zapisujące mają ``read_only_hint=False`` — klient (Claude, ChatGPT)
# może prosić użytkownika o potwierdzenie wywołania; to pożądane. Same
# zabezpieczenia są po stronie BPP: zakres OAuth ``write``, grupa redaktorów,
# przełącznik uczelni i token z podglądu (zapis bez wcześniejszego podglądu
# jest odrzucany).

ADNOTACJE_ZAPIS = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=False,
)

_DWA_KROKI = (
    " ZAWSZE dwa kroki: (1) wywołaj bez zatwierdz — dostaniesz podgląd "
    "(rekord, autorzy, opis bibliograficzny, zmiany, bledy, ostrzezenia) i "
    "token; pokaż podgląd użytkownikowi, zwłaszcza ostrzeżenia (duplikaty, "
    "dopasowani autorzy); (2) dopiero po jego wyraźnej zgodzie wywołaj "
    "PONOWNIE z IDENTYCZNYMI argumentami oraz zatwierdz=true i token. Gdy "
    "podgląd ma bledy (mozna_zatwierdzic=false) — popraw dane (np. wybierz "
    "autora z kandydaci_autorow po rozmowie z użytkownikiem) i zrób podgląd "
    "jeszcze raz. Każdy zapis trafia do historii rekordu (historia_pracy) i da "
    "się go cofnąć (przywroc_wersje_pracy)."
)


async def redakcja_pola(ctx: Context, typ: str) -> dict[str, Any]:
    """Lista pól rekordu do utworz_prace/zmien_prace (typ: wydawnictwo_ciagle =
    artykuł w czasopiśmie, wydawnictwo_zwarte = książka/rozdział): nazwa,
    rodzaj, czy wymagane, a dla słowników — dopuszczalne wartości (ID, skrót,
    nazwa). Sprawdź tu nazwy pól zamiast je zgadywać."""
    return await tools.redakcja_pola(await _client(ctx), typ)


async def redakcja_dopasuj(
    ctx: Context,
    autorzy: list[dict[str, Any]] | None = None,
    zrodlo: dict[str, Any] | None = None,
    praca: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Dopasuj dane z bazą BPP bez zapisu. autorzy: [{nazwisko, imiona,
    orcid?}] → dopasowany autor i kandydaci z pewnością; zrodlo: {tytul,
    issn?, e_issn?} → kandydaci czasopism (ID do pola „zrodlo”); praca: {tytul,
    rok, doi?, isbn?} → możliwe duplikaty już obecne w bazie. Użyj przed
    utworz_prace, żeby wyjaśnić z użytkownikiem niejednoznaczności."""
    return await tools.redakcja_dopasuj(await _client(ctx), autorzy, zrodlo, praca)


async def utworz_prace(
    ctx: Context,
    typ: str,
    dane: dict[str, Any],
    autorzy: list[dict[str, Any]] | None = None,
    zatwierdz: bool = False,
    token: str | None = None,
) -> dict[str, Any]:
    """Dodaj pracę do BPP — np. gdy użytkownik wkleja PDF i prosi „wrzuć to do
    bazy”: wyciągnij z PDF-a metadane, sprawdź pola (redakcja_pola) i
    dopasowania (redakcja_dopasuj), potem to narzędzie.

    typ: wydawnictwo_ciagle (artykuł) albo wydawnictwo_zwarte (książka,
    rozdział). dane: pola rekordu, np. tytul_oryginalny, rok, zrodlo (ID),
    charakter_formalny, jezyk, typ_kbn (ID albo skrót), tom, nr_zeszytu,
    strony, doi, www, slowa_kluczowe (lista). autorzy: lista w kolejności z
    PDF-a; pozycja: {autor: ID} albo {nazwisko, imiona, orcid?}, opcjonalnie
    jednostka (ID), dyscyplina (ID albo kod np. "3.2"), typ_odpowiedzialnosci
    ("aut."/"red."), zapisany_jako (jak w PDF-ie, np. "Kowalski J."), afiliuje,
    utworz_autora=true (gdy osoby nie ma w bazie — tylko po potwierdzeniu
    przez użytkownika)."""
    return await tools.utworz_prace(
        await _client(ctx), typ, dane, autorzy, zatwierdz, token
    )


utworz_prace.__doc__ += _DWA_KROKI


async def zmien_prace(
    ctx: Context,
    typ: str,
    id: int,
    zmiany: dict[str, Any] | None = None,
    autorzy: list[dict[str, Any]] | None = None,
    zatwierdz: bool = False,
    token: str | None = None,
) -> dict[str, Any]:
    """Popraw istniejącą pracę. zmiany: tylko pola do zmiany (nazwy jak
    w redakcja_pola; null/"" czyści pole). autorzy (opcjonalnie): PEŁNA
    docelowa lista w kolejności — istniejące pozycje wskazuj przez
    {id_autorstwa: …} (z podglądu albo pobierz_rekord; pozostałe klucze
    zmieniają tylko podane wartości), nowe jak w utworz_prace; pozycje
    pominięte zostaną usunięte."""
    return await tools.zmien_prace(
        await _client(ctx), typ, id, zmiany, autorzy, zatwierdz, token
    )


zmien_prace.__doc__ += _DWA_KROKI


async def dolacz_plik(
    ctx: Context,
    typ: str,
    id: int,
    sciezka: str | None = None,
    plik_base64: str | None = None,
    nazwa_pliku: str | None = None,
    rodzaj: str | None = None,
    tryb_dostepu: str | None = None,
    zatwierdz: bool = False,
    token: str | None = None,
) -> dict[str, Any]:
    """Dołącz plik (np. PDF pracy) do rekordu jako element repozytorium.
    sciezka: plik na dysku użytkownika (tylko lokalny bpp-mcp) ALBO
    plik_base64 + nazwa_pliku. rodzaj: opis (domyślnie "pełny tekst").
    tryb_dostepu: niejawny (domyślnie) / tylko_w_sieci / jawny — jawny
    publikuje plik, ustaw go tylko na wyraźne życzenie użytkownika. Limit
    50 MB."""
    return await tools.dolacz_plik(
        await _client(ctx),
        typ,
        id,
        sciezka,
        plik_base64,
        nazwa_pliku,
        rodzaj,
        tryb_dostepu,
        zatwierdz,
        token,
    )


dolacz_plik.__doc__ += _DWA_KROKI


async def analizuj_pdf(
    ctx: Context,
    sciezka: str | None = None,
    plik_base64: str | None = None,
    nazwa_pliku: str | None = None,
    dopasuj: bool = True,
) -> dict[str, Any]:
    """Odczytaj metadane pracy z PDF-a usługą GROBID na serwerze BPP: tytuł,
    autorzy (z ORCID i afiliacjami), DOI, czasopismo (ISSN), rok, tom, numer,
    strony, wydawca, ISBN, streszczenie, słowa kluczowe, język. Przy
    dopasuj=true (domyślnie) od razu dopasowuje autorów, źródło i możliwe
    duplikaty z bazą — jak redakcja_dopasuj. Niczego nie zapisuje. Użyj na
    początku „wrzuć ten PDF do bazy”, zamiast przepisywać dane z PDF-a
    samodzielnie; wynik sprawdź z treścią PDF-a, potem utworz_prace.
    sciezka: plik na dysku użytkownika (tylko lokalny bpp-mcp) ALBO
    plik_base64 + nazwa_pliku. Działa tylko na instalacjach BPP z GROBID-em
    i dla redaktorów."""
    return await tools.analizuj_pdf(
        await _client(ctx), sciezka, plik_base64, nazwa_pliku, dopasuj
    )


async def historia_pracy(ctx: Context, typ: str, id: int) -> dict[str, Any]:
    """Historia zmian pracy: wersje (ID wersji, data, kto, źródło — np.
    moduł redagowania albo API / MCP z nazwą aplikacji — i komentarz).
    Najnowsza pierwsza. ID wersji podaj w przywroc_wersje_pracy."""
    return await tools.historia_pracy(await _client(ctx), typ, id)


async def przywroc_wersje_pracy(
    ctx: Context,
    typ: str,
    id: int,
    wersja: int,
    zatwierdz: bool = False,
    token: str | None = None,
) -> dict[str, Any]:
    """Przywróć wcześniejszą wersję pracy (pola, autorów, pliki) — tak jak
    przycisk „Przywróć tę wersję” w module redagowania. Podgląd pokazuje,
    co się zmieni."""
    return await tools.przywroc_wersje_pracy(
        await _client(ctx), typ, id, wersja, zatwierdz, token
    )


przywroc_wersje_pracy.__doc__ += _DWA_KROKI


def register_tools(mcp: MCPServer) -> None:
    """Zarejestruj 19 narzędzi + prompt na danej instancji ``MCPServer``.

    Narzędzia czytające dostają :data:`ADNOTACJE_TYLKO_ODCZYT`, zapisujące
    (redakcja prac) — :data:`ADNOTACJE_ZAPIS`; obie przez argument
    ``mcp.tool(annotations=...)`` — host podmieniający ``mcp.tool`` musi
    przekazać ``**kwargs`` do oryginału, inaczej adnotacje przepadną.

    Publiczny szew dla hostów, które budują serwer po swojemu (własny lifespan,
    montaż w istniejącej aplikacji ASGI) — zamiast kopiować wrappery narzędzi,
    wołają to na SWOJEJ instancji. Kopia rozjechałaby się z tą przy pierwszej
    zmianie w API BPP.

    Kontrakt, który host musi spełnić: lifespan przekazany do ``MCPServer`` ma
    oddawać :class:`KontekstApp` (albo obiekt o tych samych atrybutach), bo
    wrappery sięgają po klienta przez ``ctx.request_context.lifespan_context``:

    * ``client`` — :class:`~bpp_mcp.client.BppClient` (WYMAGANE); to on decyduje,
      dokąd i z jakim uwierzytelnieniem idą żądania. Host wołający własną
      aplikację w procesie zakłada go z ``transport=httpx.ASGITransport(...)``
      i ``tryb_auth=TrybAuth.W_PROCESIE``.
    * ``bearer_provider`` — :class:`~bpp_mcp.login_state.TokenProvider` albo
      ``None``. Fallback na token z lokalnego cache ma sens wyłącznie w stdio;
      host wielo-użytkownikowy przekazuje ``None``, inaczej token jednej osoby
      trafiłby do żądania innej.

    Zamknięcie klienta (``await client.aclose()``) należy do lifespanu hosta —
    ta funkcja tylko rejestruje narzędzia i niczego nie sprząta.
    """
    for narzedzie in (
        szukaj_publikacji,
        szukaj_autora,
        publikacje_autora,
        publikacje_jednostki,
        pobierz_rekord,
        lista_publikacji,
        slownik,
        zapytanie_rekord,
        zapytanie_autor,
        zapytanie_autorzy,
        djangoql_schema,
        redakcja_pola,
        redakcja_dopasuj,
        analizuj_pdf,
        historia_pracy,
    ):
        mcp.tool(annotations=ADNOTACJE_TYLKO_ODCZYT)(narzedzie)
    for narzedzie in (utworz_prace, zmien_prace, dolacz_plik, przywroc_wersje_pracy):
        mcp.tool(annotations=ADNOTACJE_ZAPIS)(narzedzie)
    mcp.prompt(
        name="zloz_zapytanie_djangoql",
        description=(
            "Ułóż (nie wykonuj) zapytanie DjangoQL dla modelu bpp.Rekord na "
            "podstawie opisu po polsku — do wklejenia w edytor „zapytanie” BPP."
        ),
    )(zloz_zapytanie_djangoql)


# Nazwa sprzed upublicznienia szwu. Trzymamy alias, bo nie wiadomo, kto już
# sięgnął po prywatną nazwę (pakiet jest na PyPI) — usunięcie jej byłoby
# zerwaniem kompatybilności bez powodu.
_register = register_tools


def _auth_kwargs(
    config: Config,
    mode: oauth_client.AuthMode = oauth_client.AuthMode.PASSTHROUGH,
) -> dict[str, Any]:
    """Argumenty auth do konstruktora MCPServer: puste w stdio; w http
    token_verifier + AuthSettings (RS). W PROXY issuer wskazuje na sam bpp-mcp
    (klient pobierze od nas metadane AS), w PASS-THROUGH — na BPP.

    Host i port NIE należą już tutaj: SDK 2.0 wyjęło je z konstruktora, bo ten
    sam serwer może być uruchomiony na różnych transportach. Przyjmuje je
    dopiero ``run()`` — patrz :func:`_http_kwargs`."""
    if config.transport != "http":
        return {}
    issuer = (
        config.effective_issuer_url
        if mode is oauth_client.AuthMode.PROXY
        else config.base_url
    )
    return {
        "token_verifier": WhoamiTokenVerifier(config.base_url),
        "auth": AuthSettings(
            issuer_url=issuer,
            resource_server_url=config.effective_resource_url,
            required_scopes=["read"],
        ),
    }


def _http_kwargs(config: Config) -> dict[str, Any]:
    """Argumenty transportu do ``MCPServer.run("streamable-http", ...)``.

    ``host`` musi tu być, nie tylko ``port``: ``run()`` przekazuje go dalej do
    ``streamable_http_app(host=...)``, skąd bierze się wbudowana ochrona przed
    DNS-rebinding. Bez niego wygrywa domyślny host SDK i udokumentowana
    własność bezpieczeństwa (``docs/uwierzytelnianie.md`` — „Bind na inny host
    wyłącza ochronę") przestałaby po cichu zależeć od naszej konfiguracji.

    Uwaga: ``streamable_http_app()`` przyjmuje ``host``, ale NIE ``port`` —
    tego słownika nie wolno rozpakować tam, tylko do ``run()``."""
    return {"host": config.http_host, "port": config.http_port}


def build_mcp(
    config: Config,
    mode: oauth_client.AuthMode = oauth_client.AuthMode.PASSTHROUGH,
) -> MCPServer:
    """Zbuduj serwer MCPServer. Lifespan zakłada BppClient związany z TYM config
    (W2 — nie z env), więc verifier i klient używają tej samej instancji BPP.
    W trybie PROXY (HTTP) dokłada trasę ``/.well-known/oauth-authorization-server``."""

    @asynccontextmanager
    async def lifespan(_server: MCPServer) -> AsyncIterator[KontekstApp]:
        client = BppClient(config)
        provider = (
            TokenProvider(config.base_url) if config.transport != "http" else None
        )
        try:
            yield KontekstApp(client=client, bearer_provider=provider)
        finally:
            await client.aclose()

    auth_kwargs = _auth_kwargs(config, mode)
    # ``version`` trafia do serverInfo w handshake. SDK 2.0 domyśla tu pustego
    # stringa (1.x podstawiało wersję SDK, co i tak wprowadzało w błąd —
    # klient widział wersję biblioteki zamiast naszej).
    mcp = MCPServer("bpp-mcp", version=__version__, lifespan=lifespan, **auth_kwargs)
    register_tools(mcp)
    if config.transport == "http" and mode is oauth_client.AuthMode.PROXY:
        # Issuer bierzemy z TEGO SAMEGO obiektu AuthSettings, który zasila PRM.
        # Wcześniej obie strony normalizowały URL niezależnie i musiały wychodzić
        # bajt w bajt tak samo (RFC 8414 §3.3: issuer == adres pobrania). SDK 2.0
        # zmieniło swoją normalizację — przestało doklejać ukośnik do URL bez
        # ścieżki — i cicho rozjechało dokument AS z PRM, czyli wywracało
        # „authorize" dokładnie w trybie PROXY, dla którego ten kod powstał.
        # Jedno źródło zamiast dwóch implementacji trzymanych ręcznie w zgodzie.
        _register_as_metadata_route(mcp, config, str(auth_kwargs["auth"].issuer_url))
    return mcp


def _register_as_metadata_route(mcp: MCPServer, config: Config, issuer: str) -> None:
    """PROXY: wystaw metadane serwera autoryzacji (RFC 8414) pod adresem
    bpp-mcp, wskazując endpointy na ``BPP/o/*``. Dla instancji bez #21, gdzie
    ``BPP/.well-known/`` oddaje 403.

    Nagłówek ``Access-Control-Allow-Origin: *`` jak w PRM od SDK — bez niego
    klient przeglądarkowy (zdalny connector) przeszedłby krok 1 discovery (PRM),
    a padł na kroku 2 (metadane AS blokowane przez SOP). Dokument jest publiczny,
    więc ``*`` jest tu poprawne. Discovery to proste GET-y (bez preflightu), więc
    sam nagłówek na odpowiedzi wystarcza."""
    from starlette.requests import Request
    from starlette.responses import JSONResponse

    @mcp.custom_route("/.well-known/oauth-authorization-server", methods=["GET"])
    async def _as_metadata(_request: Request) -> JSONResponse:
        return JSONResponse(
            oauth_client.authorization_server_metadata(config.base_url, issuer),
            headers={"Access-Control-Allow-Origin": "*"},
        )


# Modułowy serwer — ZAWSZE stdio (D2: niezależny od env BPP_MCP_TRANSPORT),
# używany przez stdio-entry i istniejące testy importujące ``mcp``.
#
# Bez BPP_BASE_URL nie da się go zbudować, ale import NIE może przez to
# wybuchnąć tracebackiem — ``main()`` ma najpierw wypisać czytelny komunikat
# (a ``--help`` zadziałać w ogóle bez konfiguracji).
try:
    mcp = build_mcp(replace(Config.from_env(), transport="stdio"))
except BrakKonfiguracji:
    mcp = None  # type: ignore[assignment]


def _cmd_login(config: Config) -> None:
    """Przeprowadź logowanie OAuth w przeglądarce i zapisz token do cache."""
    istniejacy = token_store.load(config.base_url)
    try:
        ts = oauth_client.login(
            config.base_url,
            existing_client_id=istniejacy.client_id if istniejacy else None,
        )
    except (httpx.HTTPError, ValueError, TimeoutError, RuntimeError, KeyError) as exc:
        print(f"Logowanie nieudane: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    token_store.save(ts)
    kto = ts.username or "(nieznany użytkownik)"
    print(f"Zalogowano jako {kto} @ {config.base_url}")


def main() -> None:
    """``bpp-mcp``: bez podkomendy → serwer (stdio; ``--http`` → Streamable HTTP
    + OAuth RS). ``login`` → logowanie w przeglądarce; ``logout`` → wyczyść token."""
    parser = argparse.ArgumentParser(prog="bpp-mcp")
    parser.add_argument(
        "--http", action="store_true", help="Streamable HTTP + OAuth (Resource Server)."
    )
    parser.add_argument("--host", default=None, help="Host HTTP (dom. 127.0.0.1).")
    parser.add_argument("--port", type=int, default=None, help="Port HTTP.")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("login", help="Zaloguj się do BPP (przeglądarka) i zapisz token.")
    sub.add_parser("logout", help="Usuń zapisany token tej instancji BPP.")
    args = parser.parse_args()
    try:
        config = Config.from_env()
    except BrakKonfiguracji as exc:
        print(f"bpp-mcp: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc

    if args.cmd == "login":
        _cmd_login(config)
        return
    if args.cmd == "logout":
        token_store.clear(config.base_url)
        print(f"Wylogowano z {config.base_url}")
        return

    if args.http:
        config = replace(
            config,
            transport="http",
            http_host=args.host or config.http_host,
            http_port=args.port or config.http_port,
        )
    if config.transport == "http":
        mode = oauth_client.probe_instance(config.base_url)
        gotowa = mode is oauth_client.AuthMode.PASSTHROUGH
        print(
            f"bpp-mcp: discovery OAuth = {mode.value} "
            f"(instancja {'wystawia' if gotowa else 'NIE wystawia'} "
            f".well-known — {'#21 wdrożony' if gotowa else 'proxy przez bpp-mcp'})",
            file=sys.stderr,
        )
        build_mcp(config, mode).run(transport="streamable-http", **_http_kwargs(config))
    else:
        mcp.run()


if __name__ == "__main__":
    main()
