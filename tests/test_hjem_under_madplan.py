"""Om hjemmet, mens en madplan kører (v0.42.2). Julius 2/12: "man kan skrive om ting i
homeassistant altid uden pis". Før gik alt til madplanen, så længe den kørte."""

import pytest

from handle_mcp import claude_p, ha_besked, telegram

from test_bil_samtale import _skriv, bil  # noqa: F401
from test_ha import FalskHA  # noqa: F401
from test_telegram import FalskTelegram, claude, par, tg  # noqa: F401  (fixtures)


@pytest.fixture
def madplan_koerer(monkeypatch, tg):  # noqa: F811
    monkeypatch.setattr(claude_p, "madplan_koerer", lambda: True)
    par(tg, 1)


@pytest.mark.parametrize(
    "tekst", ["Er lyset tændt i stuen?", "Er hoveddøren låst?", "Hvor meget batteri har bilen?"]
)
async def test_om_hjemmet_besvares_mens_madplanen_koerer(tg, bil, claude, madplan_koerer, tekst):  # noqa: F811
    await telegram.hent_og_haandter(0)
    claude.svar = "Ja, lyset i stuen er tændt."
    assert await _skriv(tg, tekst) == "fri tekst fra Julius besvaret af claude -p"
    assert claude_p.MADPLAN_KOERER in claude.kald[-1][2]  # claude -p ved, at madplanen venter
    assert tg.sendt[-1] == (1, "Ja, lyset i stuen er tændt.")
    assert telegram.antal_ulaeste() == 0  # madplanen skal ikke tage den


@pytest.mark.parametrize("svar", ["TIL_MADPLAN", "START_MADPLAN", "TIL_MADPLAN."])
async def test_et_svar_til_madplanen_gaar_stadig_til_den(tg, bil, claude, madplan_koerer, svar):  # noqa: F811
    await telegram.hent_og_haandter(0)
    claude.svar = svar
    assert (await _skriv(tg, "Tænd for ovnen til lasagnen, vi er 3")).endswith(" gemt")
    assert claude.kald and tg.sendt[-1] == (1, "Modtaget.") and telegram.antal_ulaeste() == 1


async def test_almindelige_svar_til_madplanen_spoerger_ikke_claude(tg, bil, claude, madplan_koerer):  # noqa: F811
    await telegram.hent_og_haandter(0)
    assert (await _skriv(tg, "vi er 2 alle aftener")).endswith(" gemt")
    assert claude.kald == [] and telegram.antal_ulaeste() == 1


async def test_claude_fejler_saa_tager_madplanen_den(tg, bil, claude, madplan_koerer):  # noqa: F811
    await telegram.hent_og_haandter(0)
    claude.kode = 1
    assert (await _skriv(tg, "Er lyset tændt?")).endswith(" gemt")
    assert tg.sendt[-1] == (1, "Modtaget.")


@pytest.mark.parametrize(
    ("tekst", "ventet"),
    [
        ("er lyset tændt i køkkenet", True),
        ("sluk varmepumpen", True),
        ("hvad er temperaturen i soveværelset?", True),
        ("kører opvaskemaskinen", True),
        ("hvornår er bilen ladet op", True),
        ("vi har kylling, ris og en porre", False),
        ("2 aftener og lidt mere grønt", False),
        ("ja tak, det lyder godt", False),
        ("lyserød laks er fint", False),
    ],
)
def test_om_hjemmet(tekst, ventet):
    assert ha_besked.om_hjemmet(tekst, []) is ventet


async def test_varmepumpen_klares_uden_ai_mens_madplanen_koerer(tg, bil, claude, madplan_koerer, monkeypatch):  # noqa: F811
    from handle_mcp import varme

    async def status():
        return varme.Status("heat", False, 21, 20, 0, None, None, None, None, None, None, None)

    monkeypatch.setattr(varme, "status", status)
    await telegram.hent_og_haandter(0)
    assert await _skriv(tg, "Kører varmepumpen?") == "varme (status) fra Julius"
    assert not claude.kald and telegram.antal_ulaeste() == 0
