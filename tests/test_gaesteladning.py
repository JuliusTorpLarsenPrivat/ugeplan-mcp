"""Gæsteladning fra Telegram og claude -p (PRD del 6, 3/12-2026) mod en falsk Home Assistant."""

import pytest

from handle_mcp import claude_p, ha, ha_besked, telegram, varme

from test_ha import NU, FalskHA, falsk_ha, tg  # noqa: F401  (samme falske Home Assistant og Telegram)
from test_telegram import par


@pytest.fixture
def gaest_ha(falsk_ha):  # noqa: F811
    falsk_ha.tilstande[ha.GAEST] = {"state": "off"}
    falsk_ha.tilstande[ha.GAEST_KWH] = {"state": "12.345"}
    falsk_ha.tilstande[ha.GAEST_KR] = {"state": "27.6"}
    return falsk_ha


@pytest.mark.parametrize("tekst", ["oplad gæst", "Oplad gæsten!", "lad gæstebil", "gæsteladning", "Start gæsteladning", "gæsteladning til"])
def test_start_ord(tekst):
    assert ha_besked.fortolk(tekst) == ha_besked.Handling("gaest", til=True)


@pytest.mark.parametrize("tekst", ["stop gæst", "Stop gæsten.", "stop gæsteladning", "gæsteladning fra"])
def test_stop_ord(tekst):
    assert ha_besked.fortolk(tekst) == ha_besked.Handling("gaest", til=False)


def test_ikke_gaest_og_ikke_varme():
    # Almindelig opladning er stadig i3'erens, og "gæst" er ikke varmepumpen.
    assert ha_besked.fortolk("oplad nu") == ha_besked.Handling("oplad")
    assert ha_besked.fortolk("stop opladning") == ha_besked.Handling("stop")
    assert ha_besked.fortolk("vi har gæster i weekenden") is None
    assert varme.fortolk("oplad gæst") is None
    # Tvetydigt om gæsten går til claude -p, ikke beholdningen
    assert ha_besked.om_bilen("kan gæsten lade her i aften?", [])


async def test_start_slaar_kontakten_til(gaest_ha):
    svar = await ha.gaesteladning(True)
    assert gaest_ha.skrivninger() == [("/api/services/input_boolean/turn_on", {"entity_id": ha.GAEST})]
    assert "lader straks" in svar and "stop gæst" in svar


async def test_start_to_gange_starter_ikke_igen(gaest_ha):
    gaest_ha.tilstande[ha.GAEST]["state"] = "on"
    svar = await ha.gaesteladning(True)
    assert gaest_ha.skrivninger() == []
    assert "allerede i gang (12,3 kWh, 28 kr. indtil nu)" in svar


async def test_stop(gaest_ha):
    gaest_ha.tilstande[ha.GAEST]["state"] = "on"
    svar = await ha.gaesteladning(False)
    assert gaest_ha.skrivninger() == [("/api/services/input_boolean/turn_off", {"entity_id": ha.GAEST})]
    assert "stoppet (12,3 kWh, 28 kr." in svar and "plan kører igen" in svar


async def test_stop_naar_den_ikke_er_i_gang(gaest_ha):
    assert await ha.gaesteladning(False) == "Gæsteladning er ikke i gang."
    assert gaest_ha.skrivninger() == []


async def test_status_viser_gaesteladning(gaest_ha):
    assert "Gæsteladning" not in (await ha.status(NU)).tekst()
    gaest_ha.tilstande[ha.GAEST]["state"] = "on"
    assert "Gæsteladning er i gang" in (await ha.status(NU)).tekst()


async def test_status_uden_hjaelperen(falsk_ha):  # noqa: F811
    # Ældre Home Assistant uden gæsteladning: status virker som før.
    assert (await ha.status(NU)).gaest is False


async def test_kun_gaestens_kontakt_kan_skrives(gaest_ha):
    with pytest.raises(ha.HAFejl):
        await ha._service("input_boolean/turn_off", ha.FORVARM_NU)
    assert ha.GAEST in ha.SKRIV["input_boolean/turn_on"] and ha.GAEST in ha.SKRIV["input_boolean/turn_off"]


async def test_fra_telegram(tg, gaest_ha):  # noqa: F811
    par(tg, 1, 2)
    await telegram.hent_og_haandter(0)
    tg.besked(2, "oplad gæst", navn="Maja")
    assert (await telegram.hent_og_haandter(0))[-1] == "bil (gaest) fra Maja"
    assert gaest_ha.skrivninger()[-1] == ("/api/services/input_boolean/turn_on", {"entity_id": ha.GAEST})
    assert "Gæsteladning er startet" in tg.sendt[-1][1]
    tg.besked(1, "stop gæst", navn="Julius")
    await telegram.hent_og_haandter(0)
    assert gaest_ha.skrivninger()[-1] == ("/api/services/input_boolean/turn_off", {"entity_id": ha.GAEST})
    assert telegram.antal_ulaeste() == 0


def test_claude_p_henviser_til_kommandoen():
    # Intet nyt MCP-værktøj (det ville kræve genstart af Claude-appen); claude -p henviser til
    # de faste beskeder, som virker uden AI.
    assert "oplad gæst" in claude_p.SYSTEM and "stop gæst" in claude_p.SYSTEM
    assert not any("gaest" in v for v in claude_p.UGEPLAN_BIL)
