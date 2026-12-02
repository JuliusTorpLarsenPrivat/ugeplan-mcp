"""Ingen afgang (2/12-2026): "jeg skal ikke bruge bilen lørdag" lægger en heldagsbegivenhed
"Ingen afgang" i bilens kalender. Home Assistant lader så dagen igennem i de billigste timer og
forvarmer ikke (input_boolean.bil_ingen_afgang). Én undtagelse pr. dag, som ved "klar"."""

from datetime import date, datetime, time

import pytest

from handle_mcp import ha, ha_besked, server, telegram

from test_ha import I_DAG, NU, OPRET, FalskHA, begivenhed, falsk_ha  # noqa: F401
from test_telegram import FalskTelegram, par, tg  # noqa: F401

ONSDAG_MIDDAG = datetime(2026, 12, 2, 12, 0, tzinfo=ha.TIDSZONE)


# --- fortolkning ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "tekst, dato",
    [
        ("jeg skal ikke bruge bilen lørdag", date(2026, 12, 5)),
        ("Skal ikke bruge bilen på lørdag.", date(2026, 12, 5)),
        ("vi skal ikke bruge bilen i morgen", date(2026, 12, 3)),
        ("lørdag skal jeg ikke bruge bilen", date(2026, 12, 5)),
        ("Bilen holder fri i morgen", date(2026, 12, 3)),
        ("bilen skal ikke bruges i overmorgen", date(2026, 12, 4)),
        ("ingen afgang 24/12", date(2026, 12, 24)),
        ("Ingen afgang lørdag", date(2026, 12, 5)),
        ("bilen holder fri den 5/1", date(2027, 1, 5)),
        ("skal ikke bruge bilen onsdag", date(2026, 12, 9)),  # onsdag middag: i dag er gået, så næste uge
    ],
)
def test_ingen_afgang_fortolkes(tekst, dato):
    assert ha_besked.fortolk(tekst, nu=ONSDAG_MIDDAG) == ha_besked.Handling("ingen_afgang", dato=dato)


def test_ugedag_om_natten_er_i_dag():
    nat = datetime(2026, 12, 5, 2, 0, tzinfo=ha.TIDSZONE)  # lørdag kl. 2: lørdag morgen er ikke gået
    assert ha_besked.fortolk("skal ikke bruge bilen lørdag", nu=nat).dato == date(2026, 12, 5)


@pytest.mark.parametrize("tekst", ["ingen afgang", "skal ikke bruge bilen", "jeg skal bruge bilen lørdag", "ingen afgang 31/2"])
def test_ikke_ingen_afgang(tekst):
    h = ha_besked.fortolk(tekst, nu=ONSDAG_MIDDAG)
    assert h is None or h.hvad != "ingen_afgang"


def test_klar_normal_og_tider_er_uaendrede():
    assert ha_besked.fortolk("klar normal") == ha_besked.Handling("klar")
    assert ha_besked.fortolk("klar 7") == ha_besked.Handling("klar", tid=time(7, 0))


# --- kalenderen ----------------------------------------------------------------------


async def test_ingen_afgang_laegger_begivenheden(falsk_ha):  # noqa: F811
    svar = await ha.ingen_afgang(date(2026, 11, 28), NU)
    assert falsk_ha.skrivninger() == [(OPRET, {"entity_id": ha.KALENDER, "summary": "Ingen afgang", "start_date": "2026-11-28", "end_date": "2026-11-29"})]
    assert svar.startswith("Ingen afgang lørdag 28/11: bilen lades i dagens billigste timer og forvarmes ikke.")
    assert '"klar normal"' in svar


async def test_ingen_afgang_erstatter_en_klar_tid(falsk_ha):  # noqa: F811
    falsk_ha.begivenheder.append(begivenhed("2026-11-27", "07:30 100%", "gammel"))
    svar = await ha.ingen_afgang(date(2026, 11, 27), NU)
    assert falsk_ha.ws == [{"type": "calendar/event/delete", "entity_id": ha.KALENDER, "uid": "gammel"}]
    assert [b["summary"] for b in falsk_ha.begivenheder] == ["Ingen afgang"]
    assert "i morgen (erstatter 07:30 100%)" in svar


async def test_en_klar_tid_erstatter_ingen_afgang(falsk_ha):  # noqa: F811
    await ha.ingen_afgang(date(2026, 11, 27), NU)
    svar = await ha.saet_klar(time(8, 0), NU)
    assert [b["summary"] for b in falsk_ha.begivenheder] == ["08:00"]
    assert "(erstatter Ingen afgang)" in svar


async def test_klar_normal_fortryder_ingen_afgang(falsk_ha):  # noqa: F811
    await ha.ingen_afgang(date(2026, 11, 27), NU)
    svar = await ha.saet_klar(None, NU)
    assert falsk_ha.begivenheder == []
    assert svar.startswith("Undtagelsen i morgen (Ingen afgang) er fjernet. Bilen skal være klar kl. 06.15 (fast tid fredag).")


async def test_ingen_afgang_en_dato_der_er_gaaet(falsk_ha):  # noqa: F811
    with pytest.raises(ha.HAFejl, match="allerede gået"):
        await ha.ingen_afgang(I_DAG, NU)  # torsdag aften: torsdag morgen er gået
    assert falsk_ha.skrivninger() == []


async def test_lad_til_i_nat_overskriver_ikke_ingen_afgang(falsk_ha):  # noqa: F811
    await ha.ingen_afgang(date(2026, 11, 27), NU)
    with pytest.raises(ha.HAFejl, match="ingen afgang i morgen"):
        await ha.lad_til(90, kun_i_nat=True, nu=NU)
    assert [b["summary"] for b in falsk_ha.begivenheder] == ["Ingen afgang"]


# --- status ----------------------------------------------------------------------------


async def test_status_naar_ingen_afgang_er_slaaet_til(falsk_ha):  # noqa: F811
    falsk_ha.tilstande[ha.INGEN_AFGANG] = {"state": "on"}
    s = await ha.status(NU)
    assert s.ingen_afgang and s.tekst().splitlines()[0] == "Ingen afgang fredag – lader i dagens billigste timer."
    assert ("GET", f"/api/states/{ha.INGEN_AFGANG}", None) in falsk_ha.kald


async def test_status_med_ingen_afgang_i_kalenderen_foer_automatikken(falsk_ha):  # noqa: F811
    falsk_ha.begivenheder.append(begivenhed("2026-11-27", "Ingen afgang"))
    falsk_ha.tilstande[ha.INGEN_AFGANG] = {"state": "off"}
    s = await ha.status(NU)
    assert s.ingen_afgang and s.klar == "06.15"  # ikke en tid fra titlen
    assert s.tekst().startswith("Ingen afgang fredag – lader i dagens billigste timer.")


async def test_status_uden_ingen_afgang_er_som_foer(falsk_ha):  # noqa: F811
    falsk_ha.tilstande[ha.INGEN_AFGANG] = {"state": "off"}
    s = await ha.status(NU)
    assert not s.ingen_afgang and s.tekst().startswith("Bilen skal være klar kl. 06.15 (fast tid fredag).")


async def test_listen_med_ingen_afgang_er_ikke_en_tid(falsk_ha):  # noqa: F811
    falsk_ha.tilstande[ha.KOMMENDE] = {"state": "søn 20/12 ingen afgang, man 21/12 kl. 05:30 100%"}
    falsk_ha.begivenheder.append(begivenhed("2026-11-27", "ingen  afgang"))  # skrevet i hånden i HA
    s = await ha.status(NU)
    assert s.klar == "06.15" and s.ingen_afgang
    assert "Planlagt: søn 20/12 ingen afgang, man 21/12 kl. 05:30 100%" in s.tekst()
    assert (await ha.undtagelser()) == "Planlagte undtagelser: søn 20/12 ingen afgang, man 21/12 kl. 05:30 100%"


def test_ingen_afgang_maa_laeses_og_intet_nyt_maa_skrives():
    assert ha.INGEN_AFGANG in ha.LAESER
    assert all(ha.INGEN_AFGANG not in enheder for enheder in ha.SKRIV.values())


# --- værktøjet og Telegram ----------------------------------------------------------


async def test_bil_planlaeg_med_ingen_afgang(falsk_ha):  # noqa: F811
    from datetime import timedelta

    dag = datetime.now(ha.TIDSZONE).date() + timedelta(days=3)
    ud = await server.bil_planlaeg(dag.isoformat(), "Ingen afgang")
    tekst = ud if isinstance(ud, str) else str(ud)
    assert "Ingen afgang" in tekst
    assert falsk_ha.skrivninger()[0][1]["summary"] == "Ingen afgang"


async def test_ingen_afgang_fra_telegram(tg, falsk_ha):  # noqa: F811
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    tg.besked(1, "jeg skal ikke bruge bilen lørdag")
    assert (await telegram.hent_og_haandter(0))[-1] == "bil (ingen_afgang) fra Maria"
    assert falsk_ha.skrivninger()[0][1]["summary"] == "Ingen afgang"
    assert "lades i dagens billigste timer" in tg.sendt[-1][1]
