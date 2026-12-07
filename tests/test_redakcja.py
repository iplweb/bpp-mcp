"""Narzędzia redakcji prac (``/api/v1/redakcja/`` w BPP) i ``post_json``."""

import base64
import json

import httpx
import pytest
import respx

from bpp_mcp import tools
from bpp_mcp.client import BppClient, BppError, BppNetworkError, TrybAuth
from bpp_mcp.oauth_client import Metadata
from conftest import API_ROOT


async def test_utworz_prace_podglad_wysyla_tresc_bez_sterowania(client):
    with respx.mock(base_url=API_ROOT) as mock:
        route = mock.post("/redakcja/wydawnictwo_ciagle/").respond(
            json={"podglad": True, "token": "t", "mozna_zatwierdzic": True}
        )
        wynik = await tools.utworz_prace(
            client, "wydawnictwo_ciagle", {"tytul_oryginalny": "X"}, [{"autor": 1}]
        )
    assert wynik["token"] == "t"
    tresc = json.loads(route.calls.last.request.content)
    assert tresc == {"dane": {"tytul_oryginalny": "X"}, "autorzy": [{"autor": 1}]}


async def test_zatwierdz_przekazuje_token(client):
    with respx.mock(base_url=API_ROOT) as mock:
        route = mock.post("/redakcja/wydawnictwo_zwarte/5/zmien/").respond(
            json={"zapisano": True}
        )
        await tools.zmien_prace(
            client, "wydawnictwo_zwarte", 5, {"tom": "2"}, zatwierdz=True, token="t"
        )
    tresc = json.loads(route.calls.last.request.content)
    assert tresc == {"zmiany": {"tom": "2"}, "zatwierdz": True, "token": "t"}


async def test_400_z_bledami_wraca_jako_wynik(client):
    """Odrzucony zapis (np. zły token) ma trafić do modelu w całości — razem
    z listą błędów i kandydatów — a nie jako obcięty komunikat wyjątku."""
    with respx.mock(base_url=API_ROOT) as mock:
        mock.post("/redakcja/wydawnictwo_ciagle/").respond(
            400, json={"zapisano": False, "bledy": ["Brak tokenu"]}
        )
        wynik = await tools.utworz_prace(
            client, "wydawnictwo_ciagle", {}, zatwierdz=True
        )
    assert wynik["bledy"] == ["Brak tokenu"]


async def test_post_nie_jest_ponawiany(client):
    with respx.mock(base_url=API_ROOT) as mock:
        route = mock.post("/redakcja/dopasuj/").mock(
            side_effect=httpx.ConnectError("boom")
        )
        with pytest.raises(BppNetworkError) as exc:
            await tools.redakcja_dopasuj(client, praca={"tytul": "X", "rok": 2020})
    assert route.call_count == 1
    assert "Nie ponawiam" in str(exc.value)


async def test_403_dalej_jest_bledem(client):
    with respx.mock(base_url=API_ROOT) as mock:
        mock.post("/redakcja/wydawnictwo_ciagle/").respond(
            403, json={"detail": "Token nie ma zgody na zapis"}
        )
        with pytest.raises(BppError) as exc:
            await tools.utworz_prace(client, "wydawnictwo_ciagle", {})
    assert "zgody na zapis" in str(exc.value)


async def test_nieznany_typ_bez_zadania(client):
    with pytest.raises(BppError):
        await tools.utworz_prace(client, "patent", {})


async def test_dolacz_plik_base64(client):
    zakodowany = base64.b64encode(b"%PDF-1.4").decode()
    with respx.mock(base_url=API_ROOT) as mock:
        route = mock.post("/redakcja/wydawnictwo_ciagle/7/plik/").respond(
            json={"podglad": True}
        )
        await tools.dolacz_plik(
            client, "wydawnictwo_ciagle", 7, plik_base64=zakodowany, nazwa_pliku="a.pdf"
        )
    tresc = json.loads(route.calls.last.request.content)
    assert tresc == {"plik_base64": zakodowany, "nazwa_pliku": "a.pdf"}


async def test_dolacz_plik_ze_sciezki_lokalnie_multipart(client, tmp_path):
    plik = tmp_path / "praca.pdf"
    plik.write_bytes(b"%PDF-1.4 tresc")
    with respx.mock(base_url=API_ROOT) as mock:
        route = mock.post("/redakcja/wydawnictwo_ciagle/7/plik/").respond(
            json={"podglad": True}
        )
        await tools.dolacz_plik(
            client,
            "wydawnictwo_ciagle",
            7,
            sciezka=str(plik),
            zatwierdz=True,
            token="t",
        )
    zadanie = route.calls.last.request
    assert zadanie.headers["content-type"].startswith("multipart/form-data")
    assert b"%PDF-1.4 tresc" in zadanie.content
    assert b'filename="praca.pdf"' in zadanie.content
    assert b"true" in zadanie.content  # zatwierdz


async def test_analizuj_pdf_base64(client):
    zakodowany = base64.b64encode(b"%PDF-1.4").decode()
    with respx.mock(base_url=API_ROOT) as mock:
        route = mock.post("/redakcja/pdf/").respond(json={"rozpoznano": True})
        wynik = await tools.analizuj_pdf(
            client, plik_base64=zakodowany, nazwa_pliku="a.pdf"
        )
    assert wynik == {"rozpoznano": True}
    tresc = json.loads(route.calls.last.request.content)
    assert tresc == {"plik_base64": zakodowany, "nazwa_pliku": "a.pdf"}


async def test_analizuj_pdf_bez_dopasowania_ze_sciezki(client, tmp_path):
    plik = tmp_path / "praca.pdf"
    plik.write_bytes(b"%PDF-1.4 tresc")
    with respx.mock(base_url=API_ROOT) as mock:
        route = mock.post("/redakcja/pdf/").respond(json={"rozpoznano": True})
        await tools.analizuj_pdf(client, sciezka=str(plik), dopasuj=False)
    zadanie = route.calls.last.request
    assert zadanie.headers["content-type"].startswith("multipart/form-data")
    assert b"%PDF-1.4 tresc" in zadanie.content
    assert b'filename="praca.pdf"' in zadanie.content
    assert b'name="dopasuj"' in zadanie.content


async def test_analizuj_pdf_bez_pliku(client):
    with pytest.raises(BppError, match="plik_base64"):
        await tools.analizuj_pdf(client)


@pytest.mark.parametrize("tryb", [TrybAuth.ZDALNY, TrybAuth.W_PROCESIE])
async def test_sciezka_zabroniona_na_serwerze(config, tmp_path, tryb):
    """W serwerze hostowanym ścieżka wskazywałaby dysk SERWERA."""
    plik = tmp_path / "sekret.pdf"
    plik.write_bytes(b"%PDF")
    klient = BppClient(config, tryb_auth=tryb)
    try:
        with pytest.raises(BppError) as exc:
            await tools.dolacz_plik(klient, "wydawnictwo_ciagle", 1, sciezka=str(plik))
    finally:
        await klient.aclose()
    assert "tylko w lokalnym" in str(exc.value)


def test_zakres_logowania_zalezy_od_serwera():
    nowy = Metadata("a", "t", None, scopes_supported=("read", "write"))
    stary = Metadata("a", "t", None, scopes_supported=("read",))
    assert nowy.zakres_logowania() == "read write"
    assert stary.zakres_logowania() == "read"
    assert Metadata("a", "t", None).zakres_logowania() == "read"
