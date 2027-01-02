"""Claude-loginet bag botten (v0.47.0): langtidsnøgle, dagligt tjek og den rigtige fejl i loggen.

Fundet 2/1-2027: loginet var udløbet, og Majas "Lav ny madplan" fejlede, uden at nogen fik besked.
"""

import json
import logging
from datetime import datetime

import keyring
import keyring.errors
import pytest

from handle_mcp import claude_p, cli, telegram

from test_telegram import FalskTelegram, par, tg  # noqa: F401  (fixtures)

KL_12 = datetime(2027, 1, 2, 12, 0, tzinfo=telegram.TIDSZONE).timestamp()
DAG = claude_p.DAG_SEK
NOEGLE = "sk-ant-oat01-" + "aB3_-" * 18
OK = {"is_error": False, "result": "ok", "terminal_reason": "completed"}
UDLOEBET = {
    "is_error": True,
    "subtype": "success",
    "terminal_reason": "api_error",
    "result": "Failed to authenticate: this login reached its time limit and cannot be renewed. Run `claude auth login` to sign in again",
}
GRAENSE = {"is_error": True, "subtype": "success", "terminal_reason": "api_error", "api_error_status": 429, "result": "You've hit your session limit"}


@pytest.fixture
def ring(monkeypatch):
    d = {}

    def slet(tjeneste, navn):
        if (tjeneste, navn) not in d:
            raise keyring.errors.PasswordDeleteError("findes ikke")
        del d[tjeneste, navn]

    monkeypatch.setattr(keyring, "get_password", lambda t, n: d.get((t, n)))
    monkeypatch.setattr(keyring, "set_password", lambda t, n, v: d.__setitem__((t, n), v))
    monkeypatch.setattr(keyring, "delete_password", slet)
    return d


@pytest.fixture
def claude(monkeypatch, ring):
    class Claude:
        svar = OK
        udloeber = "2027-01-29T18:17:57.941Z"
        prompter = 0

        async def __call__(self, argv, vent=0):
            if argv[1:] == ["auth", "status"]:
                return 0, json.dumps({"loggedIn": True, "loginExpiresAt": self.udloeber})
            self.prompter += 1
            if isinstance(self.svar, Exception):
                raise self.svar
            return int(self.svar["is_error"]), json.dumps(self.svar)

    c = Claude()
    monkeypatch.setattr(claude_p, "AKTIV", True)
    monkeypatch.setattr(claude_p, "LOGIN_TJEK", True)
    monkeypatch.setattr(claude_p, "find_claude", lambda: "/bin/claude")
    monkeypatch.setattr(claude_p, "KOER", c)
    return c


async def test_virker_loginet_er_der_stille_og_kun_et_kald_om_dagen(claude):
    assert await claude_p.tjek_login(KL_12) is None
    assert await claude_p.tjek_login(KL_12 + 3600) is None
    assert claude.prompter == 1
    await claude_p.tjek_login(KL_12 + DAG)
    assert claude.prompter == 2


async def test_dodt_login_giver_advarsel_en_gang_om_dagen(claude):
    claude.svar = UDLOEBET
    besked = await claude_p.tjek_login(KL_12)
    assert "virker ikke" in besked and "claude auth login" in besked
    assert await claude_p.tjek_login(KL_12 + 3600) is None
    assert await claude_p.tjek_login(KL_12 + DAG)


@pytest.mark.parametrize("svar", [GRAENSE, TimeoutError(), OSError()])
async def test_graense_eller_intet_net_er_ikke_et_loginproblem(claude, svar):
    claude.svar = svar
    assert await claude_p.tjek_login(KL_12) is None
    await claude_p.tjek_login(KL_12 + 1800)
    assert claude.prompter == 1
    await claude_p.tjek_login(KL_12 + 3600)  # prøver igen efter en time
    assert claude.prompter == 2


async def test_ingen_tjek_om_natten(claude):
    await claude_p.tjek_login(KL_12 - 9 * 3600)
    assert claude.prompter == 0


async def test_varsel_foer_det_almindelige_login_udloeber(claude):
    foer = datetime(2027, 1, 24, 12, 0, tzinfo=telegram.TIDSZONE).timestamp()
    besked = await claude_p.tjek_login(foer)
    assert "udløber 29/1" in besked and "claude auth login" in besked
    assert await claude_p.tjek_login(foer + DAG) is None  # ikke hver dag
    assert await claude_p.tjek_login(foer + 4 * DAG)


async def test_varsel_foer_noeglen_udloeber(claude):
    claude_p.gem_noegle(NOEGLE, KL_12)
    assert await claude_p.tjek_login(KL_12 + 300 * DAG) is None
    besked = await claude_p.tjek_login(KL_12 + 355 * DAG)
    assert "ca. 2/1" in besked and "claude setup-token" in besked


async def test_fejl_paa_en_besked_advarer_straks_og_logger_aarsagen(claude, caplog):
    await claude_p.tjek_login(KL_12)
    claude.svar = UDLOEBET
    with caplog.at_level(logging.WARNING):
        assert await claude_p.besvar("Maja", "hemmelig besked", [], "lørdag") is None
    assert "reached its time limit" in caplog.text and "hemmelig besked" not in caplog.text
    assert "virker ikke" in await claude_p.tjek_login(KL_12 + 60)
    await claude_p.besvar("Maja", "igen", [], "lørdag")
    assert await claude_p.tjek_login(KL_12 + 120) is None  # allerede advaret


def test_loggen_viser_aldrig_svar_eller_noegle():
    assert claude_p._fejltekst({"is_error": False, "result": "Maja sov 5 timer", "terminal_reason": "completed"}) == "completed"
    assert NOEGLE not in claude_p._fejltekst({"is_error": True, "terminal_reason": "api_error", "result": f"bad {NOEGLE}"})


async def test_kun_den_foerste_telefon_faar_advarslen(tg, monkeypatch):  # noqa: F811
    par(tg, 1)
    await telegram.hent_og_haandter(0)
    d = telegram._tilstand()
    d["chats"]["2"] = "Maja"
    telegram.skriv("telegram", d)
    foer = len(tg.sendt)

    async def advar():
        return "advarsel"

    monkeypatch.setattr(claude_p, "tjek_login", advar)
    assert "Claude-loginet" in (await telegram.hent_og_haandter(0))[-1]
    assert [(int(x[0]), x[1]) for x in tg.sendt[foer:]] == [(1, "advarsel")]


async def test_fejl_i_tjekket_stopper_ikke_lytteren(tg, monkeypatch):  # noqa: F811
    async def i_stykker():
        raise RuntimeError

    monkeypatch.setattr(claude_p, "tjek_login", i_stykker)
    assert await telegram.hent_og_haandter(0) == []


def test_noeglen_bruges_af_claude_men_ikke_en_api_noegle(ring, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    assert claude_p.NOEGLE_ENV not in claude_p._miljoe()
    claude_p.gem_noegle(NOEGLE)
    env = claude_p._miljoe()
    assert env[claude_p.NOEGLE_ENV] == NOEGLE and "ANTHROPIC_API_KEY" not in env


def test_find_noegle():
    assert claude_p.find_noegle(f"{NOEGLE[:60]}\n{NOEGLE[60:]}\n") == NOEGLE  # delt af terminalen
    assert claude_p.find_noegle(f"Your token:\n{NOEGLE}\nStore it") == NOEGLE
    assert claude_p.find_noegle("sk-ant-api03-" + "a" * 90) is None
    assert claude_p.find_noegle("") is None


def test_claude_noegle_kommandoen(claude, ring, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_udklipsholder", lambda: NOEGLE)
    assert cli.kommando(["claude-noegle"]) == 0
    assert claude_p.hent_noegle() == NOEGLE
    ny = NOEGLE + "ny"
    monkeypatch.setattr(cli, "_udklipsholder", lambda: ny)
    claude.svar = UDLOEBET
    assert cli.kommando(["claude-noegle"]) == 1
    assert claude_p.hent_noegle() == NOEGLE  # den gamle er beholdt
    assert cli.kommando(["claude-noegle", "slet"]) == 0 and not ring
    ud = capsys.readouterr().out
    assert "sk-ant-oat01" not in ud
    # Nøglen må heller ikke ligge i en fil
    assert not any("sk-ant" in f.read_text() for f in claude_p.lokal.mappe().glob("*.json"))
