"""Telegram-botten testet mod en falsk Telegram (ingen rigtige beskeder sendes)."""

import json
import os
from datetime import datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from handle_mcp import server, telegram
from handle_mcp.data import AntalResultat, Kurv, Kurvlinje
from handle_mcp.lokal import laes, skriv

TOKEN = "123456789:" + "A" * 35


class FalskTelegram:
    """Svarer som api.telegram.org og husker, hvad botten sendte."""

    def __init__(self):
        self.sendt: list[tuple[int, str]] = []
        self.html: list[str] = []  # beskeder sendt med parse_mode=HTML
        self.fastgjort: dict[int, int] = {}  # chat -> fastgjort message_id
        self.naeste_besked = 100
        self.loesnet = 0
        self.ventende: list[dict] = []
        self.naeste_id = 1

    def besked(self, chat_id: int, tekst: str, navn: str = "Maria"):
        self.ventende.append(
            {"update_id": self.naeste_id, "message": {"text": tekst, "chat": {"id": chat_id}, "from": {"first_name": navn}}}
        )
        self.naeste_id += 1

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.telegram.org"
        metode = request.url.path.rsplit("/", 1)[-1]
        data = json.loads(request.content or b"{}")
        if metode == "getMe":
            return httpx.Response(200, json={"ok": True, "result": {"username": "vores_handlebot"}})
        if metode == "sendMessage":
            self.sendt.append((data["chat_id"], data["text"]))
            if data.get("parse_mode") == "HTML":
                self.html.append(data["text"])
            self.naeste_besked += 1
            return httpx.Response(200, json={"ok": True, "result": {"message_id": self.naeste_besked}})
        if metode == "pinChatMessage":
            self.fastgjort[data["chat_id"]] = data["message_id"]
            return httpx.Response(200, json={"ok": True, "result": True})
        if metode == "unpinChatMessage":
            self.fastgjort.pop(data["chat_id"], None)
            self.loesnet += 1
            return httpx.Response(200, json={"ok": True, "result": True})
        if metode == "getUpdates":
            nye = [u for u in self.ventende if u["update_id"] >= data.get("offset", 0)]
            return httpx.Response(200, json={"ok": True, "result": nye})
        return httpx.Response(404, json={"ok": False, "description": "ukendt"})


@pytest.fixture
def tg(tmp_path, monkeypatch):
    monkeypatch.setenv("HANDLE_MCP_DATA", str(tmp_path))
    falsk = FalskTelegram()
    monkeypatch.setattr(telegram, "_transport", httpx.MockTransport(falsk))
    monkeypatch.setattr(telegram, "hent_token", lambda: TOKEN)
    monkeypatch.setattr(telegram, "AUTOSTART", False)  # ingen rigtige lyttere i testene
    return falsk


def par(tg, *chat_ids):
    kode = telegram.ny_parringskode()
    for c in chat_ids:
        tg.besked(c, f"/start {kode}", navn=f"person{c}")


# --- nøgle og sikkerhed ---------------------------------------------------------


@pytest.mark.parametrize("token", ["", "abc", "123:kort", "123456789:" + "A" * 35 + " ; rm"])
def test_forkert_botnoegle_afvises(token, monkeypatch):
    monkeypatch.setattr(telegram.keyring, "set_password", lambda *a: pytest.fail("må ikke gemmes"))
    with pytest.raises(telegram.TelegramFejl):
        telegram.gem_token(token)


async def test_botnoeglen_vises_aldrig_i_fejl(tmp_path, monkeypatch):
    monkeypatch.setenv("HANDLE_MCP_DATA", str(tmp_path))

    def nede(request):
        raise httpx.ConnectError(f"kunne ikke forbinde til {request.url}")

    monkeypatch.setattr(telegram, "_transport", httpx.MockTransport(nede))
    with pytest.raises(telegram.TelegramFejl) as fejl:
        await telegram.api("getMe", token=TOKEN)
    assert TOKEN not in str(fejl.value) and "<botnøgle>" in str(fejl.value)


def test_telegram_er_eneste_nye_adresse():
    import httpx as h

    from handle_mcp.vagt import VagtFejl, tjek_url

    tjek_url(h.URL(f"https://api.telegram.org/bot{TOKEN}/sendMessage"))
    with pytest.raises(VagtFejl):
        tjek_url(h.URL("https://api.telegram.org.evil.dk/bot1/sendMessage"))


# --- parring --------------------------------------------------------------------


async def test_parring_og_fremmede_ignoreres(tg):
    tg.besked(999, "hej, hvem er du?", navn="Fremmed")
    par(tg, 1, 2)
    tg.besked(3, "123456", navn="Gætter")  # forkert kode
    haendelser = await telegram.hent_og_haandter(0)
    assert haendelser == [
        "besked fra ukendt chat ignoreret (16 tegn, tal: ingen)",
        "person1 koblet på",
        "person2 koblet på",
        "besked fra ukendt chat ignoreret (6 tegn, tal: 123456)",  # kun tallene, aldrig teksten
    ]
    assert telegram.chats() == {"1": "person1", "2": "person2"}
    assert {c for c, _ in tg.sendt} == {1, 2}  # fremmede får intet svar


@pytest.mark.parametrize("tekst", ["674 170", "674-170", "Koden er 674170"])
async def test_parring_med_mellemrum(tg, tekst):
    kode = telegram.ny_parringskode()
    tg.besked(5, tekst.replace("674170", kode).replace("674 170", f"{kode[:3]} {kode[3:]}").replace("674-170", f"{kode[:3]}-{kode[3:]}"), navn="Kim")
    assert await telegram.hent_og_haandter(0) == ["Kim koblet på"]


async def test_udloebet_parringskode_virker_ikke(tg):
    kode = telegram.ny_parringskode()
    d = laes("telegram")
    d["parring"]["udloeber"] = (datetime.now(telegram.TIDSZONE) - timedelta(minutes=1)).isoformat()
    skriv("telegram", d)
    tg.besked(1, kode)
    await telegram.hent_og_haandter(0)
    assert telegram.chats() == {}


async def test_samme_besked_haandteres_kun_en_gang(tg):
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    tg.besked(1, "Tak for maden")
    await telegram.hent_og_haandter(0)
    await telegram.hent_og_haandter(0)  # Telegram ville sende den igen uden offset
    assert [b["tekst"] for b in telegram.beskeder(kun_nye=False)] == ["Tak for maden"]


# --- beskeder og send ------------------------------------------------------------


async def test_send_kraever_tilkoblede(tg):
    with pytest.raises(ToolError, match="Ingen telefoner"):
        await server.send_besked("hej")


async def test_svar_gemmes_og_laeses_af_claude(tg):
    par(tg, 1, 2)
    await telegram.hent_og_haandter(0)
    assert (await server.send_besked("Hvad har I i køleskabet?")) == {"sendt_til": 2}
    tg.besked(1, "2 løg og en halv pakke smør", navn="person1")
    await telegram.hent_og_haandter(0)
    nye = await server.vis_beskeder()
    assert [(b["fra"], b["tekst"]) for b in nye] == [("person1", "2 løg og en halv pakke smør")]
    # fundet live: et felt kaldet "tid" blev fjernet af persondatafilteret
    assert nye[0]["modtaget"].startswith("20") and "[fjernet]" not in str(nye)
    assert await server.vis_beskeder() == []  # nu læst
    # bottens egen besked gemmes som historik, så hele samtalen kan læses bagefter
    alle = telegram.beskeder(kun_nye=False)
    assert [(b["fra"], b["tekst"]) for b in alle][0] == (telegram.SENDT_AF, "Hvad har I i køleskabet?")
    # kvitteringen er kort (fundet i brug: den lange tekst var forvirrende)
    assert (1, "Modtaget.") in tg.sendt


# --- godkendelse fra telefonen ----------------------------------------------------


class FalskButik:
    def __init__(self):
        self.kald = []

    async def kurv(self):
        return Kurv("nemlig", [Kurvlinje(i, i, n, Decimal(10) * n) for c in self.kald for i, n in c.items()], Decimal(0), {}, None)

    async def saet_antal(self, antal):
        self.kald.append(dict(antal))
        return [AntalResultat(i, n, n, True) for i, n in antal.items()]


async def test_ok_fra_telefonen_fylder_kurven(tg, monkeypatch):
    butik = FalskButik()
    monkeypatch.setattr(server, "hent_butik", lambda _n: butik)
    par(tg, 1, 2)
    await telegram.hent_og_haandter(0)
    plan = await server.gem_madplan("nemlig", ["Man: Laks"], [{"vare_id": "111", "navn": "Laks", "antal": 1, "pris": 10.0}])
    tg.besked(2, f"ok {plan['kode']}", navn="person2")
    haendelser = await telegram.hent_og_haandter(0)
    assert haendelser == ["godkendelse fra person2 behandlet"]
    assert butik.kald == [{"111": 1}]
    beskeder_om_kurv = [t for _, t in tg.sendt if "fyldt" in t]
    assert len(beskeder_om_kurv) == 2 and "betal i appen" in beskeder_om_kurv[0]  # begge får besked
    tg.besked(1, f"OK {plan['kode']}")  # anden godkendelse: planen er brugt
    await telegram.hent_og_haandter(0)
    assert butik.kald == [{"111": 1}] and "IKKE fyldt" in tg.sendt[-1][1]


async def test_ok_med_forkert_kode_fylder_intet(tg, monkeypatch):
    butik = FalskButik()
    monkeypatch.setattr(server, "hent_butik", lambda _n: butik)
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    tg.besked(1, "OK UGE-0000")
    await telegram.hent_og_haandter(0)
    assert butik.kald == [] and "IKKE fyldt" in tg.sendt[-1][1]


async def test_fremmed_kan_ikke_godkende(tg, monkeypatch):
    butik = FalskButik()
    monkeypatch.setattr(server, "hent_butik", lambda _n: butik)
    plan = await server.gem_madplan("nemlig", ["Man"], [{"vare_id": "1", "navn": "x", "antal": 1, "pris": 1.0}])
    tg.besked(666, f"OK {plan['kode']}", navn="Fremmed")
    tg.besked(666, "bestil", navn="Fremmed")
    await telegram.hent_og_haandter(0)
    assert butik.kald == [] and tg.sendt == []


async def test_bestil_fra_telefonen_og_claude_ser_det(tg, monkeypatch):
    butik = FalskButik()
    monkeypatch.setattr(server, "hent_butik", lambda _n: butik)
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    await server.gem_madplan("nemlig", ["Man"], [{"vare_id": "7", "navn": "x", "antal": 1, "pris": 1.0}])
    tg.besked(1, "Bestil det bare")
    await telegram.hent_og_haandter(0)
    assert butik.kald == [{"7": 1}]
    svar = await server.vent_paa_svar(1)
    assert svar[0]["fra"] == "handle-botten" and "fyldt" in svar[0]["tekst"]


async def test_rettelse_er_ikke_bestil(tg, monkeypatch):
    butik = FalskButik()
    monkeypatch.setattr(server, "hent_butik", lambda _n: butik)
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    await server.gem_madplan("nemlig", ["Man"], [{"vare_id": "7", "navn": "x", "antal": 1, "pris": 1.0}])
    tg.besked(1, "ja, men uden laks")
    await telegram.hent_og_haandter(0)
    assert butik.kald == []
    assert [b["tekst"] for b in await server.vent_paa_svar(1)] == ["ja, men uden laks"]


async def test_vent_paa_svar_uden_svar(tg):
    assert await server.vent_paa_svar(1) == {"ingen_svar_endnu": True}


# --- lytteren starter selv ----------------------------------------------------------


def test_kun_en_lytter_ad_gangen(tmp_path, monkeypatch):
    monkeypatch.setenv("HANDLE_MCP_DATA", str(tmp_path))
    assert telegram.tag_laas()
    try:
        assert telegram.lytter_koerer()  # låsen er taget: en ny lytter må ikke starte
    finally:
        telegram.slip_laas()
    assert not telegram.lytter_koerer()


def test_lytteren_startes_ved_foerste_besked(tg, monkeypatch):
    startet = []
    monkeypatch.setattr(telegram, "AUTOSTART", True)
    monkeypatch.setattr("subprocess.Popen", lambda kommando, **kw: startet.append(kommando))
    assert telegram.start_lytter_i_baggrunden()
    assert startet and startet[0][-3:] == ["handle_mcp.server", "telegram", "24"]
    assert telegram.tag_laas()  # en kørende lytter ville holde låsen; her er den bare startet som falsk
    try:
        assert not telegram.start_lytter_i_baggrunden()  # kører allerede: ingen nr. to
    finally:
        telegram.slip_laas()
    assert len(startet) == 1


async def test_send_starter_lytteren(tg, monkeypatch):
    kald = []
    monkeypatch.setattr(telegram, "start_lytter_i_baggrunden", lambda: kald.append(1) or True)
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    await server.send_besked("Hvad har I i køleskabet?")
    assert kald == [1]


async def test_ugen_er_afsluttet_naar_planen_er_brugt(tg, monkeypatch):
    from handle_mcp import madplan

    start = (datetime.now(telegram.TIDSZONE) - timedelta(minutes=1)).isoformat(timespec="minutes")
    assert not telegram.ugen_er_afsluttet(start)  # ingen plan endnu: bliv ved med at lytte
    p = madplan.gem("nemlig", ["Man"], [{"vare_id": "1", "navn": "x", "antal": 1, "pris": 1.0}])
    assert not telegram.ugen_er_afsluttet(start)  # planen venter på OK
    madplan.saet_status(p.kode, "kurv fyldt", "test")
    assert telegram.ugen_er_afsluttet(start)
    fremtid = (datetime.now(telegram.TIDSZONE) + timedelta(hours=1)).isoformat(timespec="minutes")
    assert not telegram.ugen_er_afsluttet(fremtid)  # gamle planer tæller ikke


# --- ønsker til fremover (fundet i brug, uge 47) -----------------------------------


@pytest.mark.parametrize(
    "tekst",
    [
        "Husk at chokoladen skal være mindst 85 %",
        "Fra nu af vil vi gerne have mere fisk",
        "vi kan ikke lide rosenkål",
        "Næste gang må kyllingen gerne være økologisk",
        "Gem det til fremover: ingen koriander",
        "Vi køber aldrig light-produkter",
    ],
)
async def test_oensker_gemmes_i_profilen_af_botten_selv(tg, tekst):
    """Uden Claude: ønsket ligger i profilen, også hvis Claude overser beskeden."""
    from handle_mcp import profil

    par(tg, 1)
    await telegram.hent_og_haandter(0)
    tg.besked(1, tekst, navn="Kim")
    assert (await telegram.hent_og_haandter(0))[-1] == "besked fra Kim gemt (også i profilen)"
    (linje,) = profil.hent().fra_husstanden
    assert linje.endswith(f"Kim: {tekst}")
    (b,) = await server.vis_beskeder()
    assert b["gemt_i_profilen"] is True and b["tekst"] == tekst
    assert (1, telegram.IKKE_LYTTER) in tg.sendt  # ingen snak om profilen (Claude var ikke i gang)


@pytest.mark.parametrize(
    "tekst",
    ["2 løg og en halv pakke smør", "Ikke fisk tirsdag", "Byt torsdag og fredag", "5 aftener fra søndag, gæster lørdag"],
)
async def test_almindelige_svar_gemmes_ikke_i_profilen(tg, tekst):
    from handle_mcp import profil

    par(tg, 1)
    await telegram.hent_og_haandter(0)
    tg.besked(1, tekst)
    await telegram.hent_og_haandter(0)
    assert profil.hent().fra_husstanden == []
    assert "gemt_i_profilen" not in (await server.vis_beskeder())[0]


async def test_samme_oenske_gemmes_kun_en_gang_og_kan_ryddes(tg):
    from handle_mcp import profil

    par(tg, 1)
    await telegram.hent_og_haandter(0)
    tg.besked(1, "husk mørk chokolade", navn="Kim")
    await telegram.hent_og_haandter(0)
    tg.besked(1, "husk mørk chokolade", navn="Kim")
    await telegram.hent_og_haandter(0)
    assert len(profil.hent().fra_husstanden) == 1
    # Claude flytter ønsket til det rette felt og rydder op i samme kald
    await server.opdater_profil({"varepraeferencer": ["Mørk chokolade: mindst 85 %"], "fra_husstanden": []})
    p = profil.hent()
    assert p.fra_husstanden == [] and p.varepraeferencer == ["Mørk chokolade: mindst 85 %"]


async def test_fejl_i_profilen_taber_ikke_beskeden(tg, monkeypatch):
    from handle_mcp import profil

    def gaar_galt(*a):
        raise OSError("disken er fuld")

    monkeypatch.setattr(profil, "husk_fra_husstanden", gaar_galt)
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    tg.besked(1, "husk ingen koriander")
    await telegram.hent_og_haandter(0)
    assert [b["tekst"] for b in await server.vis_beskeder()] == ["husk ingen koriander"]



# --- siger botten til, når Claude ikke lytter? (fundet i demoen, uge 48) -----------------


async def test_svar_mens_claude_ikke_lytter_faar_besked_om_det(tg):
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    telegram._gem_besked(telegram.SENDT_AF, telegram.SPOERGSMAAL_START + " Hvad har I i køleskabet?", laest=True)
    tg.besked(1, "vi har agurk og mel")
    await telegram.hent_og_haandter(0)
    assert tg.sendt[-1] == (1, telegram.IKKE_LYTTER) and "fortsæt" in telegram.IKKE_LYTTER
    assert "Lagt i beholdningen" in tg.sendt[-2][1]  # beholdningen er rettet med det samme (2/12-2026)


async def test_svar_mens_claude_venter_faar_kort_modtaget(tg):
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    assert await telegram.vent_paa_svar(1) == []  # Claude venter (og markerer sig som i gang)
    tg.besked(1, "vi er 2 alle aftener")
    await telegram.hent_og_haandter(0)
    assert tg.sendt[-1] == (1, "Modtaget.")


async def test_claude_der_er_gaaet_i_staa_regnes_ikke_som_lyttende(tg):
    import time

    par(tg, 1)
    await telegram.hent_og_haandter(0)
    skriv("claude-aktiv", {"sidst": time.time() - telegram.CLAUDE_LYTTER_SEK - 1})
    telegram._gem_besked(telegram.SENDT_AF, telegram.SPOERGSMAAL_START + " Hvad har I i køleskabet?", laest=True)
    tg.besked(1, "vi har agurk og mel")
    await telegram.hent_og_haandter(0)
    assert tg.sendt[-1] == (1, telegram.IKKE_LYTTER)


@pytest.mark.parametrize(
    "tekst",
    [
        "Vi vil ikke spise fisk fra frost. Desuden vil vi ikke spise opdrættet fisk - gem i profilindstillinger",
        "Vi vil kun have rådyr om lørdagen",
        "gem i profilen at vi kun vil have vildfanget fisk",
    ],
)
def test_oensker_fra_demoen_fanges(tekst):
    from handle_mcp import profil

    assert profil.er_huskeoenske(tekst)


class ButikDerAfviserLaks(FalskButik):
    async def saet_antal(self, antal):
        self.kald.append(dict(antal))
        return [
            AntalResultat(i, n, 0 if i == "laks" else n, i != "laks", "Du kan desværre ikke bestille dette produkt til HD Testby" if i == "laks" else None)
            for i, n in antal.items()
        ]


@pytest.mark.parametrize("claude_i_gang", [True, False])
async def test_vare_der_ikke_kom_i_kurven_giver_besked_om_erstatning(tg, monkeypatch, claude_i_gang):
    """Fundet i en test: laksen kunne ikke leveres, og der stod bare "betal i appen"."""
    monkeypatch.setattr(server, "hent_butik", lambda _n: ButikDerAfviserLaks())
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    linjer = [{"vare_id": "laks", "navn": "Laks", "antal": 1, "pris": 50.0}, {"vare_id": "kart", "navn": "Kartofler", "antal": 1, "pris": 15.0}]
    await server.gem_madplan("bilka", ["Tor: Laks"], linjer)
    import time

    skriv("claude-aktiv", {"sidst": time.time() if claude_i_gang else 0})
    tg.besked(1, "bestil")
    await telegram.hent_og_haandter(0)
    sidste = next(t for _, t in reversed(tg.sendt) if "godkendte" in t)  # ugemenuen kommer efter
    assert "HD Testby" in sidste and "betal i appen" not in sidste and "Vent med at betale" in sidste
    assert (telegram.ERSTATNING_LYTTER in sidste) is claude_i_gang
    assert (telegram.ERSTATNING_IKKE_LYTTER in sidste) is not claude_i_gang


async def test_bestil_lige_efter_en_rettelse_fylder_ikke_den_gamle_plan(tg, monkeypatch):
    """Fundet i test 3: "Jeg køber selv kødet" + "Bestil". Den gamle plan (med kødet) må ikke
    fyldes; bestil gælder den rettede plan, når Claude gemmer den, hvis den ikke er dyrere."""
    import time

    butik = FalskButik()
    monkeypatch.setattr(server, "hent_butik", lambda _n: butik)
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    linjer = [{"vare_id": "kod", "navn": "Hakket kød", "antal": 1, "pris": 60.0}, {"vare_id": "kart", "navn": "Kartofler", "antal": 1, "pris": 15.0}]
    gammel = await server.gem_madplan("nemlig", ["Ons: Frikadeller"], linjer)
    skriv("claude-aktiv", {"sidst": time.time()})
    tg.besked(1, "Jeg handler selv øko kød til frikadeller i Brugsen")
    tg.besked(1, "Bestil")
    await telegram.hent_og_haandter(0)
    assert butik.kald == []  # intet i kurven endnu
    assert tg.sendt[-1] == (1, telegram.BESTIL_EFTER_RETTELSE)
    assert [b["tekst"] for b in await server.vis_beskeder()][-1] == "Bestil"  # Claude ser det
    ny = await server.gem_madplan("nemlig", ["Ons: Frikadeller (eget kød)"], linjer[1:])
    assert ny["kode"] != gammel["kode"] and f'fyld_kurv_fra_madplan("{ny["kode"]}", "bestil")' in ny["bestil_venter"]
    svar = await server.fyld_kurv_fra_madplan(ny["kode"], "bestil")
    assert butik.kald == [{"kart": 1}] and svar["lagt_i_kurven"]
    # og det gælder kun én gang
    assert "bestil_venter" not in await server.gem_madplan("nemlig", ["x"], linjer[1:])


async def test_bestil_efter_rettelse_men_dyrere_plan_kraever_nyt_bestil(tg, monkeypatch):
    import time

    monkeypatch.setattr(server, "hent_butik", lambda _n: FalskButik())
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    await server.gem_madplan("nemlig", ["Ons"], [{"vare_id": "a", "navn": "a", "antal": 1, "pris": 50.0}])
    skriv("claude-aktiv", {"sidst": time.time()})
    tg.besked(1, "Tilføj laks")
    tg.besked(1, "bestil")
    await telegram.hent_og_haandter(0)
    ny = await server.gem_madplan("nemlig", ["Ons"], [{"vare_id": "a", "navn": "a", "antal": 1, "pris": 50.0}, {"vare_id": "l", "navn": "laks", "antal": 1, "pris": 90.0}])
    assert "bed om et nyt bestil" in ny["bestil_venter"]



# --- ugemenuen med opskrifterne (Julius: "nemt at få fat i opskriften om onsdagen") ----------


async def test_ugemenu_sendes_og_fastgoeres_naar_kurven_fyldes(tg, monkeypatch):
    butik = FalskButik()
    monkeypatch.setattr(server, "hent_butik", lambda _n: butik)
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    links = {"Tir: Nakkekoteletter": "https://www.valdemarsro.dk/nakkekoteletter/", "Ons: Frikadeller": "https://www.dr.dk/mad/opskrift/frikadeller"}
    await server.gem_madplan(
        "nemlig",
        ["Man: Rester af chili", "Tir: Nakkekoteletter med kartofler", "Ons: Frikadeller <med> rødbeder"],
        [{"vare_id": "1", "navn": "x", "antal": 1, "pris": 1.0}],
        valg={"opskrifter": links},
    )
    tg.besked(1, "bestil")
    await telegram.hent_og_haandter(0)
    (menu,) = tg.html
    # rettens navn er linket (kort besked), rester har intet link, og HTML-tegn er escapet
    assert '<a href="https://www.valdemarsro.dk/nakkekoteletter/">Tir: Nakkekoteletter med kartofler</a>' in menu
    assert '<a href="https://www.dr.dk/mad/opskrift/frikadeller">Ons: Frikadeller &lt;med&gt; rødbeder</a>' in menu
    assert "\nMan: Rester af chili\n" in menu and "https://" not in menu.split("Man:")[1].split("\n")[0]
    assert 1 in tg.fastgjort
    assert not await telegram.send_ugemenu_hvis_mangler()  # kun én gang pr. plan


async def test_ny_ugemenu_loesner_den_gamle(tg, monkeypatch):
    monkeypatch.setattr(server, "hent_butik", lambda _n: FalskButik())
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    for uge in ("Man: Lasagne", "Man: Tacos"):
        await server.gem_madplan("nemlig", [uge], [{"vare_id": "1", "navn": "x", "antal": 1, "pris": 1.0}])
        tg.besked(1, "bestil")
        await telegram.hent_og_haandter(0)
    assert len(tg.html) == 2 and "Tacos" in tg.html[-1]
    assert tg.loesnet == 1 and list(tg.fastgjort) == [1]  # den gamle menu blev løsnet, den nye fastgjort


@pytest.mark.parametrize("tekst", ["menu", "Menu?", "ugens menu", "opskrift"])
async def test_menu_sender_ugemenuen_igen(tg, monkeypatch, tekst):
    monkeypatch.setattr(server, "hent_butik", lambda _n: FalskButik())
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    await server.gem_madplan("nemlig", ["Ons: Frikadeller"], [{"vare_id": "1", "navn": "x", "antal": 1, "pris": 1.0}])
    tg.besked(1, "bestil")
    await telegram.hent_og_haandter(0)
    tg.besked(1, tekst)
    assert (await telegram.hent_og_haandter(0))[-1] == "ugemenu sendt til Maria"
    assert len(tg.html) == 2


async def test_menu_uden_madplan(tg):
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    tg.besked(1, "menu")
    await telegram.hent_og_haandter(0)
    assert tg.sendt[-1] == (1, "Der er ingen madplan i kurven lige nu.")


async def test_ugemenu_naar_claude_selv_fyldte_kurven(tg, monkeypatch):
    """Fx "bestil" lige efter en rettelse: Claude fylder kurven, og lytteren sender menuen."""
    monkeypatch.setattr(server, "hent_butik", lambda _n: FalskButik())
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    kode = (await server.gem_madplan("nemlig", ["Ons: Frikadeller"], [{"vare_id": "1", "navn": "x", "antal": 1, "pris": 1.0}]))["kode"]
    await server.fyld_kurv_fra_madplan(kode, f"OK {kode}")
    assert await telegram.send_ugemenu_hvis_mangler() and len(tg.html) == 1


# --- I kan se hinandens svar (hver har sin egen chat med botten) ----------------------------


async def test_svar_vises_paa_den_anden_telefon(tg):
    par(tg, 1, 2)
    await telegram.hent_og_haandter(0)
    tg.sendt.clear()
    tg.besked(1, "Ingen fisk i denne uge", navn="Julius")
    await telegram.hent_og_haandter(0)
    assert (2, "Julius: Ingen fisk i denne uge") in tg.sendt
    assert not any(c == 1 and t.startswith("Julius:") for c, t in tg.sendt)  # ikke tilbage til afsenderen
    assert [b["fra"] for b in telegram.beskeder()] == ["Julius"]  # Claude får det kun én gang


async def test_menu_videresendes_ikke(tg, monkeypatch):
    par(tg, 1, 2)
    await telegram.hent_og_haandter(0)
    tg.sendt.clear()
    tg.besked(1, "menu", navn="Julius")
    await telegram.hent_og_haandter(0)
    assert not any(t.startswith("Julius:") for _, t in tg.sendt)


# --- beholdningen fra Telegram og lytteren, der følger appen ---------------------------------


async def test_beholdning_fra_telegram_uden_ai(tg):
    from handle_mcp import beholdning

    par(tg, 1, 2)
    await telegram.hent_og_haandter(0)
    tg.besked(1, "skudt et rådyr, ligger i fryseren")
    assert (await telegram.hent_og_haandter(0))[-1] == "beholdning ændret af Maria"
    assert [v.navn for v in beholdning.hent()] == ["rådyr"]
    svar = [t for c, t in tg.sendt if "Lagt i beholdningen" in t]
    assert len(svar) == 2  # begge telefoner får svaret
    assert telegram.antal_ulaeste() == 0  # AI'en skal ikke behandle den igen


async def test_beholdning_rettes_ogsaa_mens_planen_venter_paa_svar(tg):
    """Julius 2/12-2026: beholdningen skal altid kunne ændres fra Telegram. Mens en plan er i
    gang, er beskeden også et svar til AI'en og gemmes ulæst til den."""
    from handle_mcp import beholdning

    par(tg, 1)
    await telegram.hent_og_haandter(0)
    assert await telegram.vent_paa_svar(1) == []  # AI-assistenten venter
    tg.besked(1, "har 2 kg kartofler")
    assert (await telegram.hent_og_haandter(0))[-1] == "beholdning ændret af Maria (også til AI'en)"
    assert [v.navn for v in beholdning.hent()] == ["kartofler"]
    assert telegram.antal_ulaeste() == 1 and "Lagt i beholdningen" in tg.sendt[-1][1]


def test_lytteren_foelger_serveren(monkeypatch):
    startet = []
    monkeypatch.setattr(telegram, "AUTOSTART", True)
    monkeypatch.setattr(telegram, "lytter_koerer", lambda: False)
    monkeypatch.setattr("subprocess.Popen", lambda kommando, **kw: startet.append(kommando))
    monkeypatch.setattr(telegram, "har_bot", lambda: True)
    telegram.hold_lytteren_i_gang(4242, interval=0, gange=1)
    assert startet[0][-3:] == ["telegram", "--foraelder", "4242"]
    monkeypatch.setattr(telegram, "har_bot", lambda: False)
    telegram.hold_lytteren_i_gang(4242, interval=0, gange=1)
    assert len(startet) == 1  # ingen bot sat op: ingen lytter


def test_proces_lever():
    import os

    assert telegram.proces_lever(os.getpid())
    assert not telegram.proces_lever(2**22 + 12345)


async def test_ja_til_bytteforslag_på_telegram(tg, monkeypatch):
    """Hele vejen: forslaget ligger, Maja skriver "ja", planen byttes og menuen sendes igen, uden AI."""
    from datetime import datetime, timedelta

    from handle_mcp import madplan, traening

    par(tg, 1, 2)
    await telegram.hent_og_haandter(0)
    p = madplan.gem("bilka", ["Tir: Shakshuka", "Fre: Nakkekoteletter"], [{"vare_id": "1", "navn": "Æg", "antal": 1, "pris": 30.0}], retinfo={"Tir: Shakshuka": {"niveau": "rolig"}, "Fre: Nakkekoteletter": {"niveau": "hård"}})
    madplan.saet_status(p.kode, "kurv fyldt", "test")
    om_lidt = (datetime.now(traening.TIDSZONE) + timedelta(hours=2)).isoformat(timespec="minutes")
    traening._gem_haendelse({"type": "bytteforslag", "kode": p.kode, "i": 0, "j": 1, "retter": ["Tir: Shakshuka", "Fre: Nakkekoteletter"], "tekst": "…", "gyldig_til": om_lidt, "status": "afventer"})
    tg.besked(1, "Ja")
    assert (await telegram.hent_og_haandter(0))[-1] == "bytteforslag godkendt af Maria"
    assert madplan.hent(p.kode).retter == ["Tir: Nakkekoteletter", "Fre: Shakshuka"]
    tekster = [t for _, t in tg.sendt]
    assert any(t.startswith("Byttet: Fre ↔ Tir") for t in tekster) and any("Ugens menu" in t for t in tekster)


def test_lytteren_åbner_intet_vindue_på_windows(monkeypatch):
    """Fundet 17/11: DETACHED_PROCESS gav et Windows Terminal-vindue ved hver opstart, fordi
    venv'ens python.exe starter et barn, der så laver sin egen konsol. Skjult konsol i stedet."""
    import subprocess

    flag = []
    monkeypatch.setattr(telegram, "AUTOSTART", True)
    monkeypatch.setattr(telegram, "lytter_koerer", lambda: False)
    monkeypatch.setattr(telegram.sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200, raising=False)
    monkeypatch.setattr(subprocess, "DETACHED_PROCESS", 0x00000008, raising=False)
    monkeypatch.setattr("subprocess.Popen", lambda kommando, **kw: flag.append(kw["creationflags"]))
    telegram.start_lytter_i_baggrunden(foraelder=1)
    assert flag[0] & 0x08000000 and not flag[0] & 0x00000008


# --- fri tekst besvares med det samme af claude -p --------------------------------------


class FalskClaude:
    """Står i stedet for `claude -p` og husker, hvordan den blev kaldt."""

    def __init__(self, svar="I aften: frikadeller med kartofler.", kode=0):
        self.kald: list[list[str]] = []
        self.svar = svar
        self.kode = kode

    async def __call__(self, argv):
        self.kald.append(argv)
        if isinstance(self.svar, Exception):
            raise self.svar
        return self.kode, json.dumps({"type": "result", "is_error": self.kode != 0, "result": self.svar})

    def flag(self, navn):
        argv = self.kald[-1]
        return argv[argv.index(navn) + 1]


@pytest.fixture
def claude(tg, monkeypatch):
    from handle_mcp import claude_p

    falsk = FalskClaude()
    monkeypatch.setattr(claude_p, "AKTIV", True)
    monkeypatch.setattr(claude_p, "find_claude", lambda: "/falsk/claude")
    monkeypatch.setattr(claude_p, "KOER", falsk)
    monkeypatch.setattr(claude_p, "_desktop_konfig", lambda: __import__("pathlib").Path("/findes/ikke.json"))
    return falsk


async def test_fri_tekst_besvares_af_claude_p(tg, claude):
    par(tg, 1, 2)
    await telegram.hent_og_haandter(0)
    tg.besked(1, "hvad skal vi have i aften?", navn="Julius")
    assert (await telegram.hent_og_haandter(0))[-1] == "fri tekst fra Julius besvaret af claude -p"
    assert tg.sendt[-1] == (1, "I aften: frikadeller med kartofler.")
    assert (2, "Julius: hvad skal vi have i aften?") in tg.sendt  # spørgsmålet ses på den anden telefon
    assert (2, "I aften: frikadeller med kartofler.") not in tg.sendt  # svaret kun til den, der spurgte
    assert telegram.antal_ulaeste() == 0  # besvaret: AI-assistenten skal ikke tage den igen
    assert "hvad skal vi have i aften?" in claude.kald[-1][2]


async def test_claude_p_kan_kun_laese(tg, claude):
    from handle_mcp import claude_p

    par(tg, 1)
    await telegram.hent_og_haandter(0)
    tg.besked(1, "hvad koster mælk hos nemlig?")
    await telegram.hent_og_haandter(0)
    assert "--strict-mcp-config" in claude.kald[-1]
    assert claude.flag("--tools") == ""  # ingen Bash, filer eller web
    assert claude.flag("--permission-mode") == "dontAsk"
    tilladt = claude.flag("--allowedTools").split(",")
    assert {"mcp__ugeplan__opdater_profil", "mcp__ugeplan__opdater_beholdning"} <= set(tilladt)  # Julius 2/12-2026
    for skriver in ("saet_antal_i_kurv", "fyld_kurv_fra_madplan", "gem_madplan",
                    "send_besked", "vis_beskeder", "vent_paa_svar", "ugeplan_forloeb", "gem_opskrift", "fjern_opskrift"):
        assert f"mcp__ugeplan__{skriver}" not in tilladt
    findes = {t.name for t in await server.mcp.list_tools()}
    assert {v for v in claude_p.UGEPLAN_LAES} <= findes  # stavet som i serveren
    konfig = json.loads(claude.flag("--mcp-config"))
    assert konfig["mcpServers"]["ugeplan"]["env"][claude_p.HEADLESS_ENV] == "1"


async def test_faste_kommandoer_bruger_ikke_claude_p(tg, claude, monkeypatch):
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    for tekst in ("menu", "har 2 kg kartofler", "fortryd"):
        tg.besked(1, tekst)
        await telegram.hent_og_haandter(0)
    assert claude.kald == []


async def test_claude_p_bruges_ikke_mens_ai_assistenten_er_i_gang(tg, claude):
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    assert await telegram.vent_paa_svar(1) == []  # AI-assistenten venter på svar
    tg.besked(1, "vi er 2 alle aftener")
    await telegram.hent_og_haandter(0)
    assert claude.kald == [] and tg.sendt[-1] == (1, "Modtaget.")


async def test_claude_p_bruges_ikke_mens_ai_assistenten_venter_paa_svar(tg, claude):
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    telegram._gem_besked(telegram.SENDT_AF, telegram.SPOERGSMAAL_START + " Hvad har I i køleskabet?", laest=True)
    assert await telegram.vent_paa_svar(1) == []  # AI-assistenten kører og venter
    tg.besked(1, "vi er 2 alle aftener")
    await telegram.hent_og_haandter(0)
    assert claude.kald == [] and tg.sendt[-1] == (1, "Modtaget.")


async def test_hoejst_20_koersler_i_timen(tg, claude):
    from handle_mcp import claude_p

    par(tg, 1)
    await telegram.hent_og_haandter(0)
    for i in range(claude_p.MAKS_PR_TIME + 1):
        tg.besked(1, f"spørgsmål {i}")
    await telegram.hent_og_haandter(0)
    assert len(claude.kald) == claude_p.MAKS_PR_TIME
    assert tg.sendt[-1] == (1, claude_p.GRAENSE_TEKST)
    assert telegram.antal_ulaeste() == 1  # gemt til AI-assistenten
    assert claude_p.tag_plads(nu=__import__("time").time() + 3601)  # en time efter er der plads igen


@pytest.mark.parametrize("fejl", ["kode", "tom", "timeout", "mangler"])
async def test_fejl_i_claude_p_taber_ikke_beskeden(tg, claude, fejl):
    from handle_mcp import claude_p

    if fejl == "kode":
        claude.kode = 1
    elif fejl == "tom":
        claude.svar = "  "
    elif fejl == "timeout":
        claude.svar = TimeoutError()
    else:
        claude.svar = FileNotFoundError()
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    tg.besked(1, "hvordan sov jeg?")
    await telegram.hent_og_haandter(0)
    assert tg.sendt[-1] == (1, claude_p.FEJL_TEKST)
    assert [b["tekst"] for b in telegram.beskeder()] == ["hvordan sov jeg?"]


async def test_claude_p_kan_slaas_fra(tg, claude):
    from handle_mcp import claude_p

    skriv(claude_p.FIL, {"fra": True})
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    tg.besked(1, "hvad skal vi have i aften?")
    await telegram.hent_og_haandter(0)
    assert claude.kald == [] and tg.sendt[-1] == (1, telegram.IKKE_LYTTER)


async def test_fremmede_kan_ikke_bruge_claude_p(tg, claude):
    tg.besked(99, "hvad skal vi have i aften?")
    await telegram.hent_og_haandter(0)
    assert claude.kald == [] and tg.sendt == []


def test_claude_p_bruger_abonnementet_og_appens_servere(tmp_path, monkeypatch):
    from handle_mcp import claude_p, lokal

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-falsk")
    assert "ANTHROPIC_API_KEY" not in claude_p._miljoe()
    konfig = tmp_path / "claude_desktop_config.json"
    konfig.write_text(json.dumps({"mcpServers": {
        "ugeplan": {"command": "/hjem/.local/bin/ugeplan-mcp", "args": []},
        "garmin": {"command": "/hjem/.local/bin/garmin-mcp", "args": []},
        "andet": {"command": "noget-andet"},
    }}))
    monkeypatch.setattr(claude_p, "_desktop_konfig", lambda: konfig)
    k = claude_p.mcp_konfig()
    assert set(k["mcpServers"]) == {"ugeplan", "garmin"}  # kun vores egne servere
    assert k["mcpServers"]["garmin"]["command"] == "/hjem/.local/bin/garmin-mcp"
    assert "mcp__garmin" in claude_p.tilladte_vaerktoejer(k)
    # en server startet af claude -p tæller ikke som "AI-assistenten er i gang" og starter ingen lytter
    monkeypatch.setenv(claude_p.HEADLESS_ENV, "1")
    monkeypatch.setattr(telegram, "AUTOSTART", True)
    lokal.marker_claude_aktiv()
    assert lokal.sekunder_siden_claude() is None
    assert telegram.start_lytter_i_baggrunden() is False


def test_claude_findes_ikke_giver_det_gamle_svar(monkeypatch):
    from handle_mcp import claude_p

    monkeypatch.setattr(claude_p, "AKTIV", True)
    monkeypatch.setattr(claude_p.shutil, "which", lambda _: None)
    monkeypatch.setattr(claude_p.Path, "home", lambda: __import__("pathlib").Path("/findes/ikke"))
    monkeypatch.setattr(claude_p.Path, "is_file", lambda self: False)
    assert claude_p.find_claude() is None and not claude_p.slaaet_til()


# --- madplan fra Telegram i almindelig tale ----------------------------------------------------


@pytest.fixture
def baggrund(claude, monkeypatch):
    from handle_mcp import claude_p

    startet: list[list[str]] = []

    def falsk_start(argv):
        startet.append(argv)
        return os.getpid()  # en proces, der lever

    monkeypatch.setattr(claude_p, "START", falsk_start)
    claude.svar = claude_p.START_MADPLAN
    return startet


async def test_madplan_startes_fra_almindelig_tale(tg, claude, baggrund):
    from handle_mcp import claude_p

    par(tg, 1, 2)
    await telegram.hent_og_haandter(0)
    tg.besked(2, "Hejsa, kan vi gøre klar til at bestille varer igen?", navn="Maja")
    assert (await telegram.hent_og_haandter(0))[-1] == "madplan startet af Maja via claude -p"
    argv = baggrund[-1]
    assert "bestille varer igen" in argv[2] and "ugeplan_forloeb" in argv[2]
    assert argv[argv.index("--allowedTools") + 1].split(",")[0] == "mcp__ugeplan"
    assert argv[argv.index("--tools") + 1] == ""
    konfig = json.loads(argv[argv.index("--mcp-config") + 1])
    assert konfig["mcpServers"]["ugeplan"]["env"][claude_p.HEADLESS_ENV] == claude_p.HEADLESS_MADPLAN
    tekst = claude_p.MADPLAN_TEKST.format(navn="Maja")
    assert (1, tekst) in tg.sendt and (2, tekst) in tg.sendt  # begge ved, at den er i gang
    assert claude_p.madplan_koerer()


async def test_svar_under_madplanen_gaar_til_den(tg, claude, baggrund):
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    tg.besked(1, "lav en madplan")
    await telegram.hent_og_haandter(0)
    kald = len(claude.kald)
    tg.besked(1, "vi er 2 alle aftener")
    assert (await telegram.hent_og_haandter(0))[-1].endswith(" gemt")
    assert len(claude.kald) == kald and tg.sendt[-1] == (1, "Modtaget.")  # ikke claude -p
    assert len(baggrund) == 1


async def test_madplan_der_ikke_kan_starte_giver_besked(tg, claude, monkeypatch):
    from handle_mcp import claude_p

    def fejl(argv):
        raise OSError("findes ikke")

    monkeypatch.setattr(claude_p, "START", fejl)
    claude.svar = claude_p.START_MADPLAN
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    tg.besked(1, "lav madplan til næste uge")
    assert (await telegram.hent_og_haandter(0))[-1].endswith(": kunne ikke starte")
    assert tg.sendt[-1] == (1, claude_p.MADPLAN_FEJL_TEKST)


def test_madplan_der_har_koert_for_laenge_regnes_ikke(tg, monkeypatch):
    from handle_mcp import claude_p, lokal

    stoppet = []
    monkeypatch.setattr(claude_p.os, "kill", lambda pid, sig: stoppet.append(sig))
    monkeypatch.setattr(claude_p, "_lever", lambda pid: True)
    lokal.skriv(claude_p.FIL, {"madplan": {"pid": 123, "start": 0}})
    assert not claude_p.madplan_koerer(nu=claude_p.MADPLAN_MAKS_SEK + 1)
    assert stoppet


def test_madplanen_taeller_som_ai_er_i_gang(tg, monkeypatch):
    from handle_mcp import lokal

    monkeypatch.setenv("UGEPLAN_HEADLESS", "madplan")
    lokal.marker_claude_aktiv()
    assert lokal.sekunder_siden_claude() is not None


# --- søndagsspørgsmålet, men ingen AI kører (fundet 1/12) ----------------------------------------
# 29/11 sendte AI-appen "Hej! Ny madplan på vej." og gik i stå. Majas svar og hendes "Lav madplan"
# 1/12 blev gemt til en AI-assistent, der ikke kørte, og intet skete i tre døgn.


@pytest.fixture
def spoergsmaal_uden_ai(tg):
    import time

    par(tg, 1, 2)
    skriv("claude-aktiv", {"sidst": time.time() - 2 * 86400})  # AI-appen gik i stå for to døgn siden
    telegram._gem_besked(telegram.SENDT_AF, telegram.SPOERGSMAAL_START + " Hvad har I i køleskabet?", laest=True)


@pytest.mark.parametrize(
    "tekst",
    ["Lav madplan", "Hej vi har ikke særlig mange rester jeg har gulerødder så har jeg lidt selleri og en porre"],
)
async def test_lav_madplan_efter_spoergsmaalet_starter_den_naar_ingen_ai_koerer(tg, claude, baggrund, spoergsmaal_uden_ai, tekst):
    from handle_mcp import claude_p

    await telegram.hent_og_haandter(0)
    tg.besked(2, tekst, navn="Maja")
    assert (await telegram.hent_og_haandter(0))[-1] == "madplan startet af Maja via claude -p"
    assert claude_p.VENTER_PAA_MADPLAN in claude.kald[-1][2]  # claude -p ved, at spørgsmålet venter
    assert tekst in baggrund[-1][2]  # beskeden går med til madplanen
    assert (2, claude_p.MADPLAN_TEKST.format(navn="Maja")) in tg.sendt
    assert telegram.IKKE_LYTTER not in [t for _, t in tg.sendt]
    assert telegram.antal_ulaeste() == 0


async def test_andet_efter_spoergsmaalet_besvares_som_normalt(tg, claude, baggrund, spoergsmaal_uden_ai):
    await telegram.hent_og_haandter(0)
    claude.svar = "Strømmen koster 2,12 kr./kWh lige nu."
    tg.besked(2, "Hvad er strømpriserne lige nu?", navn="Maja")
    assert (await telegram.hent_og_haandter(0))[-1] == "fri tekst fra Maja besvaret af claude -p"
    assert tg.sendt[-1] == (2, "Strømmen koster 2,12 kr./kWh lige nu.") and baggrund == []


async def test_beholdningen_rettes_ogsaa_efter_spoergsmaalet(tg, claude, baggrund, spoergsmaal_uden_ai):
    from handle_mcp import beholdning

    await telegram.hent_og_haandter(0)
    tg.besked(1, "har 2 kg kartofler")
    await telegram.hent_og_haandter(0)
    assert [v.navn for v in beholdning.hent()] == ["kartofler"] and telegram.antal_ulaeste() == 1
    assert claude.kald == [] and tg.sendt[-1] == (1, telegram.IKKE_LYTTER)


async def test_madplan_i_baggrunden_tager_stadig_svarene(tg, claude, baggrund, spoergsmaal_uden_ai):
    await telegram.hent_og_haandter(0)
    tg.besked(2, "Lav madplan", navn="Maja")
    await telegram.hent_og_haandter(0)
    kald = len(claude.kald)
    tg.besked(2, "vi er 2 alle aftener", navn="Maja")
    assert (await telegram.hent_og_haandter(0))[-1].endswith(" gemt")
    assert len(claude.kald) == kald and len(baggrund) == 1  # ikke en madplan mere


async def test_uden_claude_p_er_det_som_foer(tg, spoergsmaal_uden_ai):
    await telegram.hent_og_haandter(0)
    tg.besked(2, "Lav madplan", navn="Maja")
    await telegram.hent_og_haandter(0)
    assert tg.sendt[-1] == (2, telegram.IKKE_LYTTER)


# --- profilen og beholdningen fra Telegram via claude -p (Julius 2/12-2026: "luk begge huller") ---


async def test_et_husket_oenske_gaar_ogsaa_til_claude_p(tg, claude):
    from handle_mcp import claude_p, profil

    par(tg, 1)
    await telegram.hent_og_haandter(0)
    claude.svar = "Ugebudgettet er nu 1.500 kr."
    tg.besked(1, "sæt ugebudgettet i profilen til 1500")
    assert (await telegram.hent_og_haandter(0))[-1] == "fri tekst fra Maria besvaret af claude -p"
    assert claude_p.HUSKET in claude.kald[-1][2]  # claude -p ved, at ønsket allerede er gemt
    assert any("ugebudgettet" in linje for linje in profil.hent().fra_husstanden)  # stadig gemt uden AI
    assert tg.sendt[-1] == (1, "Ugebudgettet er nu 1.500 kr.") and telegram.antal_ulaeste() == 0


async def test_et_husket_oenske_gemmes_stadig_naar_claude_p_fejler(tg, claude):
    from handle_mcp import profil

    par(tg, 1)
    await telegram.hent_og_haandter(0)
    claude.kode = 1
    tg.besked(1, "husk at vi aldrig vil have svampe")
    await telegram.hent_og_haandter(0)
    assert any("svampe" in linje for linje in profil.hent().fra_husstanden) and telegram.antal_ulaeste() == 1


async def test_et_husket_oenske_under_madplanen_gaar_til_den(tg, claude, baggrund):
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    tg.besked(1, "lav en madplan")
    await telegram.hent_og_haandter(0)
    kald = len(claude.kald)
    tg.besked(1, "husk at vi aldrig vil have svampe")
    assert (await telegram.hent_og_haandter(0))[-1].endswith("(også i profilen)")
    assert len(claude.kald) == kald  # madplanen har selv opdater_profil


def test_claude_p_faar_kun_profil_og_beholdning_at_skrive_i():
    from handle_mcp import claude_p

    assert set(claude_p.UGEPLAN_SKRIV) == {"opdater_profil", "opdater_beholdning"}
    assert "erstat_alt" in claude_p.SYSTEM and "aldrig erstat_alt" in claude_p.SYSTEM


async def test_skrivevaerktoejerne_findes_i_serveren():
    from handle_mcp import claude_p

    findes = {t.name for t in await server.mcp.list_tools()}
    assert set(claude_p.UGEPLAN_SKRIV) <= findes
