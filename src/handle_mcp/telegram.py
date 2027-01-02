"""Telegram: jeres egen bot, så I kan svare fra telefonen (gratis, ingen AI-udgifter).

Claude Desktop laver stadig al tænkningen. Botten er bare postbudet:
  - Claude sender spørgsmål og ugeplan til jer med send_besked.
  - Jeres svar gemmes lokalt, og Claude læser dem med vis_beskeder.
  - Lytteren (`ugeplan-mcp telegram`, kører i en terminal) svarer selv på "OK UGE-xxxx": den
    fylder kurven med præcis den godkendte plan og siger til, når I kan betale.

Sikkerhed:
  - Botnøglen ligger i Windows' nøglering. Den står i Telegrams adresser, så fejlbeskeder
    renses for den, før de vises eller logges.
  - Kun telefoner, der er koblet på med en parringskode, kan skrive med botten. Alle andre
    ignoreres.
  - Botten bestiller og betaler aldrig.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import keyring
import keyring.errors

from handle_mcp import beholdning_besked, claude_p, ha, ha_besked, lokal, madplan, profil, traening, varme
from handle_mcp.lokal import laes, skriv
from handle_mcp.login import TJENESTE
from handle_mcp.vagt import VagtFejl, ny_klient, send

log = logging.getLogger(__name__)
TIDSZONE = ZoneInfo("Europe/Copenhagen")
NOEGLE_NAVN = "telegram-bot"
TOKEN_FORMAT = re.compile(r"^\d{5,15}:[A-Za-z0-9_-]{30,50}$")
MAKS_CHATS = 4  # jer to, plus lidt luft
MAKS_BESKEDER = 200
PARRING_GYLDIG = timedelta(minutes=30)
MAKS_TEGN = 4000  # Telegrams grænse er 4096

_transport: httpx.AsyncBaseTransport | None = None  # kun til test


class TelegramFejl(Exception):
    pass


# --- nøgle -------------------------------------------------------------------


def hent_token() -> str:
    try:
        token = keyring.get_password(TJENESTE, NOEGLE_NAVN)
    except keyring.errors.KeyringError:
        token = None
    if not token:
        raise TelegramFejl("Telegram er ikke sat op. Kør i en terminal: ugeplan-mcp telegram-opsaet")
    return token


def gem_token(token: str) -> None:
    token = token.strip()
    if not TOKEN_FORMAT.match(token):
        raise TelegramFejl("Det ligner ikke en botnøgle fra @BotFather (fx 123456789:AA…).")
    keyring.set_password(TJENESTE, NOEGLE_NAVN, token)


def _rens(tekst: str, token: str | None) -> str:
    """Fjern botnøglen fra en tekst (fejlbeskeder fra httpx indeholder adressen)."""
    return tekst.replace(token, "<botnøgle>") if token else tekst


# --- Telegrams API ---------------------------------------------------------------


async def api(metode: str, token: str | None = None, vent: float = 0, **params) -> object:
    """Kald Telegram. `vent` er hvor længe Telegram må holde forbindelsen åben (getUpdates)."""
    token = token or hent_token()
    url = f"https://api.telegram.org/bot{token}/{metode}"
    try:
        async with ny_klient(timeout=vent + 20, transport=_transport) as klient:
            svar = await send(klient, "POST", url, json=params)
        data = svar.json()
    except (httpx.HTTPError, ValueError, VagtFejl) as fejl:
        raise TelegramFejl(f"Telegram svarede ikke: {_rens(str(fejl), token)}") from None
    if not data.get("ok"):
        raise TelegramFejl(f"Telegram afviste {metode}: {_rens(str(data.get('description')), token)}")
    return data.get("result")


async def bot_navn(token: str | None = None) -> str:
    mig = await api("getMe", token=token)
    return "@" + str(mig.get("username"))


# --- tilkoblede telefoner (lokalt i telegram.json) ------------------------------


def _tilstand() -> dict:
    d = laes("telegram")
    d.setdefault("chats", {})
    d.setdefault("offset", 0)
    return d


def chats() -> dict[str, str]:
    """Tilkoblede chats: {chat_id: navn}."""
    return dict(_tilstand()["chats"])


def ny_parringskode() -> str:
    """En kode, som en telefon sender til botten for at blive koblet på. Gyldig i 30 minutter."""
    d = _tilstand()
    kode = f"{secrets.randbelow(900000) + 100000}"
    d["parring"] = {"kode": kode, "udloeber": (datetime.now(TIDSZONE) + PARRING_GYLDIG).isoformat()}
    skriv("telegram", d)
    return kode


def _proev_parring(d: dict, chat_id: str, navn: str, tekst: str) -> bool:
    p = d.get("parring")
    if not p or datetime.fromisoformat(p["udloeber"]) < datetime.now(TIDSZONE):
        return False
    samlet = re.sub(r"(?<=\d)[\s.-]+(?=\d)", "", tekst)  # "674 170" og "674-170" tæller også
    if p["kode"] not in re.findall(r"\d{6}", samlet) or len(d["chats"]) >= MAKS_CHATS:
        return False
    d["chats"][chat_id] = navn
    return True


def frakobl_alle() -> int:
    d = _tilstand()
    n = len(d["chats"])
    d["chats"] = {}
    d.pop("parring", None)
    skriv("telegram", d)
    return n


# --- beskeder (lokalt i beskeder.json) ------------------------------------------


SENDT_AF = "handle (sendt)"  # bottens egne beskeder: gemt som historik, aldrig som "nye svar"


def _gem_besked(fra: str, tekst: str, laest: bool = False, husket: bool = False) -> None:
    d = laes("beskeder")
    alle = d.get("beskeder", [])
    b = {"tid": datetime.now(TIDSZONE).isoformat(timespec="minutes"), "fra": fra, "tekst": tekst[:MAKS_TEGN], "laest": laest}
    if husket:
        b["gemt_i_profilen"] = True
    alle.append(b)
    skriv("beskeder", {"beskeder": alle[-MAKS_BESKEDER:]})


def antal_ulaeste() -> int:
    return sum(1 for b in laes("beskeder").get("beskeder", []) if not b.get("laest"))


async def vent_paa_svar(sekunder: float = 50) -> list[dict]:
    """Vent på nye svar (højst `sekunder`). Lytteren henter dem fra Telegram i baggrunden."""
    import asyncio

    slut = asyncio.get_running_loop().time() + max(1.0, min(sekunder, 55))
    while asyncio.get_running_loop().time() < slut:
        lokal.marker_claude_aktiv()  # så botten ved, at nogen lytter
        if antal_ulaeste():
            return beskeder(kun_nye=True)
        await asyncio.sleep(2)
    return []


def beskeder(kun_nye: bool = True, marker_laest: bool = True) -> list[dict]:
    if marker_laest:
        lokal.marker_claude_aktiv()
    d = laes("beskeder")
    alle = d.get("beskeder", [])
    # "modtaget", ikke "tid": persondatafilteret fjerner felter, der hedder "tid" (Bilkas bruger-id)
    ud = [
        {"modtaget": b["tid"], "fra": b["fra"], "tekst": b["tekst"], **({"gemt_i_profilen": True} if b.get("gemt_i_profilen") else {})}
        for b in alle
        if not (kun_nye and b.get("laest"))
    ]
    if marker_laest and any(not b.get("laest") for b in alle):
        for b in alle:
            b["laest"] = True
        skriv("beskeder", {"beskeder": alle})
    return ud


# --- sende og lytte --------------------------------------------------------------


# --- lytteren starter selv ---------------------------------------------------------

AUTOSTART = True  # slås fra i testene
LAAS = "telegram-lytter.lock"
# Holdes åben, så længe denne proces er lytteren. globals().get: en genindlæsning af modulet
# (genindlaes.py) må ikke glemme låsen, ellers kan en lytter nr. to starte.
_laas_fil = globals().get("_laas_fil")


def tag_laas() -> bool:
    """Bliv den eneste lytter. False hvis en anden lytter allerede kører."""
    global _laas_fil
    from handle_mcp.lokal import mappe

    mappe().mkdir(parents=True, exist_ok=True)
    f = open(mappe() / LAAS, "a+")  # noqa: SIM115  skal holdes åben
    try:
        if sys.platform == "win32":
            import msvcrt

            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return False
    _laas_fil = f
    return True


def slip_laas() -> None:
    global _laas_fil
    if _laas_fil:
        _laas_fil.close()
        _laas_fil = None


def lytter_koerer() -> bool:
    if tag_laas():
        slip_laas()
        return False
    return True


def start_lytter_i_baggrunden(timer: float = 24, foraelder: int | None = None) -> bool:
    """Start lytteren som et selvstændigt program uden vindue, hvis den ikke kører.
    Den skriver til telegram-lytter.log. Med `foraelder` (serverens proces-id) lytter den, så
    længe serveren, og dermed AI-appen, kører; ellers i `timer` timer."""
    if not AUTOSTART or os.environ.get(claude_p.HEADLESS_ENV) or lytter_koerer():
        return False  # en server startet af claude -p starter aldrig en lytter
    import subprocess

    from handle_mcp.lokal import mappe

    mappe().mkdir(parents=True, exist_ok=True)  # ny bruger: mappen findes ikke endnu
    log_fil = open(mappe() / "telegram-lytter.log", "a", encoding="utf-8")  # noqa: SIM115
    kommando = [sys.executable, "-m", "handle_mcp.server", "telegram"]
    kommando += ["--foraelder", str(foraelder)] if foraelder else [f"{timer:g}"]
    flag = 0
    if sys.platform == "win32":
        # Selvstændig proces med en SKJULT konsol (CREATE_NO_WINDOW), ikke DETACHED_PROCESS: venv'ens
        # python.exe starter selv den rigtige python som barn, og uden en konsol at arve åbnede
        # barnet sin egen i Windows Terminal ved hver opstart (fundet 17/11). "Breakaway" lader den
        # leve videre, hvis Claude Desktop lukkes (lytteren stopper så selv, se --foraelder).
        flag = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP | 0x01000000
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    try:
        subprocess.Popen(kommando, stdout=log_fil, stderr=log_fil, stdin=subprocess.DEVNULL, creationflags=flag, env=env, close_fds=True)
    except OSError:  # Claude Desktop tillader ikke "breakaway": lytteren lever så, så længe appen kører
        subprocess.Popen(kommando, stdout=log_fil, stderr=log_fil, stdin=subprocess.DEVNULL, creationflags=flag & ~0x01000000, env=env, close_fds=True)
    log.warning("Telegram-lytteren er startet i baggrunden.")
    return True


def proces_lever(pid: int) -> bool:
    """Kører processen stadig? Uden at sende den noget (os.kill(pid, 0) er Ctrl+C på Windows)."""
    if sys.platform == "win32":
        import ctypes

        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not h:
            return False
        try:
            return k.WaitForSingleObject(h, 0) == 0x102  # WAIT_TIMEOUT: kører stadig
        finally:
            k.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def har_bot() -> bool:
    """Er Telegram sat op med mindst én telefon? Ellers er der intet at lytte efter."""
    try:
        hent_token()
    except TelegramFejl:
        return False
    return bool(chats())


VAGT_INTERVAL_SEK = 300


def hold_lytteren_i_gang(foraelder: int, interval: float = VAGT_INTERVAL_SEK, gange: int | None = None) -> None:
    """Kører i en tråd i serveren: starter lytteren, hvis den ikke kører, og tjekker igen hvert
    5. minut. Så svarer botten, så længe AI-appen er åben (på en Mac mini, der altid er tændt:
    altid), uden en robot, der kører, når appen er lukket. Julius: "en regel der starter en lytter"."""
    import time

    n = 0
    while gange is None or n < gange:
        n += 1
        try:
            if har_bot():
                start_lytter_i_baggrunden(foraelder=foraelder)
        except Exception as fejl:  # noqa: BLE001  vagten må aldrig vælte serveren
            log.warning("Lytteren kunne ikke startes: %s", fejl)
        if gange is None or n < gange:
            time.sleep(interval)


def ugen_er_afsluttet(siden: str) -> bool:
    """Er der lavet en plan, efter lytteren startede, og er den ikke længere afventende?"""
    try:
        planer = madplan._alle()
    except Exception:  # noqa: BLE001
        return False
    nye = [p for p in planer if p.oprettet >= siden]
    return bool(nye) and all(p.status != "afventer" for p in nye)


async def send_til_alle(tekst: str) -> int:
    tekst = tekst.strip()
    if not tekst:
        raise TelegramFejl("Beskeden er tom.")
    if len(tekst) > MAKS_TEGN:
        raise TelegramFejl(f"Beskeden er for lang (højst {MAKS_TEGN} tegn).")
    modtagere = chats()
    if not modtagere:
        raise TelegramFejl("Ingen telefoner er koblet på botten endnu. Kør: ugeplan-mcp telegram-opsaet")
    for chat_id in modtagere:
        await api("sendMessage", chat_id=int(chat_id), text=tekst)
    _gem_besked(SENDT_AF, tekst, laest=True)  # så hele samtalen kan læses bagefter
    lokal.marker_claude_aktiv()
    try:
        start_lytter_i_baggrunden()  # så jeres svar bliver hentet, uden at nogen skal huske det
    except OSError as fejl:
        log.warning("Kunne ikke starte lytteren: %s", fejl)
    return len(modtagere)


async def send_fra_botten(tekst: str) -> int:
    """Botten skriver selv til hele husstanden (forslag og påmindelser, uden AI). Tæller ikke som
    "AI'en er i gang", så botten bliver ved med at klare beholdningen selv."""
    n = 0
    for chat_id in chats():
        await _svar(chat_id, tekst)
        n += 1
    _gem_besked("handle-botten", tekst, laest=True)
    return n


async def _svar(chat_id: str, tekst: str) -> None:
    try:
        await api("sendMessage", chat_id=int(chat_id), text=tekst[:MAKS_TEGN])
    except TelegramFejl as fejl:
        log.warning("Kunne ikke svare: %s", fejl)


async def _videresend(fra_chat: str, navn: str, tekst: str) -> None:
    """Vis svaret på de andre telefoner, fx "Julius: ingen fisk". Hver person har sin egen chat
    med botten, så uden dette ser I ikke hinandens svar (ønske fra brug, da telefon nr. 2 kom på)."""
    for anden in chats():
        if anden != fra_chat:
            await _svar(anden, f"{navn}: {tekst}")


BESTIL_VENTER = "bestil-venter"  # læses af madplan.gem_fra_vaerktoej, når den rettede plan gemmes
BESTIL_EFTER_RETTELSE = "Modtaget. Assistenten retter planen efter jeres besked og lægger den så i kurven."


def _rettelse_efter(oprettet: str) -> bool:
    """Har husstanden skrevet noget efter planen, som Claude ikke har læst endnu?"""
    return any(
        not b.get("laest") and b.get("fra") not in (SENDT_AF, "handle-botten") and b.get("tid", "") >= oprettet
        for b in laes("beskeder").get("beskeder", [])
    )


def ikke_fyldt_tekst(fejl: str) -> str:
    """Til husstanden: hvorfor kurven ikke blev fyldt, uden værktøjets instrukser til Claude
    (fundet i uge 46: "kald igen med kurven_maa_have_andet=True" stod på en telefon i husstanden)."""
    grund = re.split(r"\s+(?:Spørg brugeren|Kald igen|kald igen)", fejl, maxsplit=1)[0].strip()
    videre = "Assistenten spørger jer om det her." if claude_lytter() else IKKE_I_GANG_FORTSAET
    return f"Kurven blev IKKE fyldt: {grund}\n{videre}"


async def _godkendelse(chat_id: str, navn: str, tekst: str) -> bool:
    """Er beskeden et OK til en ventende plan? Så fyld kurven og svar. Ellers False."""
    koder = {f"UGE-{k}" for k in madplan.KODE_I_TEKST.findall(tekst.upper())}
    if len(koder) == 1:
        kode = next(iter(koder))
    elif not koder and madplan.er_kort_ja(tekst) and (ventende := madplan.eneste_ventende()):
        if _rettelse_efter(ventende.oprettet):
            # Fundet i test 3: "Jeg køber selv kødet" og straks "Bestil". Bestil gælder planen MED
            # rettelsen, som Claude ikke har lavet endnu, så den gamle plan må ikke fyldes i kurven.
            skriv(BESTIL_VENTER, {"tid": datetime.now(TIDSZONE).timestamp(), "navn": navn, "kode": ventende.kode, "i_alt": float(ventende.i_alt)})
            _gem_besked(navn, tekst)
            await _videresend(chat_id, navn, tekst)
            await _svar(chat_id, BESTIL_EFTER_RETTELSE if claude_lytter() else IKKE_LYTTER)
            return True
        kode = ventende.kode  # "bestil" gælder den eneste plan, der venter
    else:
        return False
    if not madplan.er_godkendt(kode, tekst):
        return False
    from mcp.server.mcpserver.exceptions import ToolError

    from handle_mcp import server  # først her: serveren importerer selv dette modul

    try:
        svar = await server.fyld_kurv_fra_madplan(kode, tekst)
    except ToolError as fejl:
        await _svar(chat_id, ikke_fyldt_tekst(str(fejl)))
        _gem_besked("handle-botten", f"{navn} prøvede at godkende {kode}, men kurven blev IKKE fyldt: {fejl}")
        return True
    antal = len(svar.get("lagt_i_kurven") or [])
    flere = " + " in svar["butik"]
    besked = f"{navn} godkendte {kode}. Kurven{'e' if flere else ''} hos {svar['butik']} er fyldt med {antal} varer."
    if svar.get("advarsler"):
        # Fundet i en test: laksen kunne ikke leveres. Claude finder en anden ret (se ugeplan.py)
        besked += "\nObs:\n- " + "\n- ".join(svar["advarsler"])
        besked += "\n" + (ERSTATNING_LYTTER if claude_lytter() else ERSTATNING_IKKE_LYTTER)
    else:
        # Fundet i test 4: en åben browser med en gammel kurv skrev den tilbage til kontoen
        besked += "\nVælg leveringstid og betal i appen. Har I kurven åben i browseren eller appen, så genindlæs den først."
    for anden in chats():
        await _svar(anden, besked)
    _gem_besked("handle-botten", besked)  # så Claude kan se, at kurven er fyldt
    try:
        await send_ugemenu_hvis_mangler()  # menuen med opskrifterne, fastgjort øverst
    except Exception as fejl:  # noqa: BLE001  kurven er fyldt; menuen må ikke vælte det
        log.warning("Ugemenuen kunne ikke sendes: %s", fejl)
    return True


CLAUDE_LYTTER_SEK = 2 * 60  # Claude kalder værktøjer hvert minut, mens den arbejder (5 min var for længe: fundet i demoen)
IKKE_LYTTER = "Modtaget. AI-assistenten er ikke i gang lige nu. Skal det videre nu, så skriv fortsæt i chatten med den."
IKKE_I_GANG_FORTSAET = "Skriv fortsæt i chatten med AI-assistenten, så klarer den det."


ERSTATNING_LYTTER = "Assistenten finder en erstatning og retter kurven. Vent med at betale."
ERSTATNING_IKKE_LYTTER = "Skriv fortsæt i chatten med AI-assistenten, så finder den en erstatning. Vent med at betale."


def claude_lytter() -> bool:
    try:
        siden = lokal.sekunder_siden_claude()
    except lokal.LokalFejl:
        return False
    return siden is not None and siden < CLAUDE_LYTTER_SEK


def plan_i_gang() -> bool:
    """Arbejder AI'en lige nu, eller venter en plan på "bestil"? Så går beskeder til AI'en."""
    try:
        return claude_lytter() or claude_p.madplan_koerer() or madplan.eneste_ventende() is not None or _spoergsmaal_uden_plan()
    except Exception:  # noqa: BLE001  i tvivl: lad AI'en tage beskeden
        return True


SPOERGSMAAL_START = "Hej! Ny madplan på vej."
SPOERGSMAAL_GYLDIG_SEK = 3 * 86400


def _spoergsmaal_uden_plan() -> bool:
    """Er søndagsspørgsmålet sendt, uden at der er lavet en plan siden? Så er "vi har agurk og
    mel" et svar på det, også hvis AI'en er gået i stå, og skal ikke ændre beholdningen her."""
    sendt = [b["tid"] for b in laes("beskeder").get("beskeder", []) if b.get("fra") == SENDT_AF and str(b.get("tekst", "")).startswith(SPOERGSMAAL_START)]
    if not sendt:
        return False
    sidst = datetime.fromisoformat(max(sendt))
    if (datetime.now(TIDSZONE) - sidst).total_seconds() > SPOERGSMAAL_GYLDIG_SEK:
        return False
    planer = madplan._alle()
    return not planer or datetime.fromisoformat(planer[-1].oprettet) < sidst


def _kun_spoergsmaalet() -> bool:
    """Er søndagsspørgsmålet det eneste, der holder beskederne til AI'en, mens ingen AI kører og
    ingen plan venter? Så tager claude -p beskeden og starter madplanen i baggrunden, hvis det er
    et svar eller "lav madplan". Fundet 1/12: Majas "Lav madplan" blev gemt, og intet skete."""
    try:
        return (
            _spoergsmaal_uden_plan()
            and not claude_lytter()
            and not claude_p.madplan_koerer()
            and madplan.eneste_ventende() is None
        )
    except Exception:  # noqa: BLE001  i tvivl: som før
        return False


def kvittering() -> str:
    """Kort "Modtaget." når Claude er i gang. Ellers siges det, så ingen venter forgæves på et svar."""
    return "Modtaget." if claude_lytter() or claude_p.madplan_koerer() else IKKE_LYTTER


async def haandter(opdatering: dict) -> str | None:
    """Én besked fra Telegram. Giver en kort logtekst (uden beskedens indhold)."""
    besked = opdatering.get("message") or opdatering.get("edited_message") or {}
    tekst = (besked.get("text") or "").strip()
    chat_id = str((besked.get("chat") or {}).get("id", ""))
    navn = (besked.get("from") or {}).get("first_name") or "ukendt"
    if not tekst or not chat_id:
        return None
    d = _tilstand()
    if chat_id not in d["chats"]:
        if _proev_parring(d, chat_id, navn, tekst):
            skriv("telegram", d)
            await _svar(chat_id, f"Hej {navn}. Du er koblet på handle-botten. Du får ugeplanen her og kan svare med OK + koden.")
            return f"{navn} koblet på"
        tal = re.findall(r"\d+", tekst)  # kun tallene, så en forkert kode kan ses i loggen
        return f"besked fra ukendt chat ignoreret ({len(tekst)} tegn, tal: {', '.join(tal) or 'ingen'})"
    if await _godkendelse(chat_id, navn, tekst):
        return f"godkendelse fra {navn} behandlet"
    if svar := await traening.besvar(tekst, navn):  # "ja" til dagens bytteforslag, uden AI
        _gem_besked(navn, tekst, laest=True)
        await _videresend(chat_id, navn, tekst)
        return svar
    if " ".join(tekst.lower().strip(" ?!.").split()) in MENU_ORD:
        if p := madplan.seneste_fyldte():
            await send_ugemenu(p, fastgoer=False)
            return f"ugemenu sendt til {navn}"
        await _svar(chat_id, "Der er ingen madplan i kurven lige nu.")
        return f"ingen ugemenu til {navn}"
    if (v := varme.fortolk(tekst)) and ha.sat_op():
        # Varmepumpen i almindelig tale, uden AI'en: "hvor varmt er der?", "sluk varmen",
        # "sæt varmen til 22", "vi lufter ud", "sov godt" (varme.py). Før bilen: "varmens forbrug".
        svar = await varme.udfoer(v)
        _gem_besked(navn, tekst, laest=True)
        await _videresend(chat_id, navn, tekst)
        await _svar(chat_id, svar)
        _gem_besked("handle-botten", f"Svar til {navn}: {svar}", laest=True)
        return f"varme ({v.hvad}) fra {navn}"
    if (bil := ha_besked.fortolk(tekst)) and ha.sat_op():
        # Bilen i Home Assistant, uden AI'en: "bil", "klar 7", "lad til 90", "forvarm nu" osv. (ha_besked.py).
        svar = await ha_besked.udfoer(bil)
        _gem_besked(navn, tekst, laest=True)
        await _videresend(chat_id, navn, tekst)
        await _svar(chat_id, svar)
        _gem_besked("handle-botten", f"Svar til {navn}: {svar}", laest=True)
        return f"bil ({bil.hvad}) fra {navn}"
    # Om bilen, men ikke en sikker kommando ("slet undtagelsen igen", "slet den igen" efter en snak
    # om bilen): aldrig beholdningen. claude -p forstår den ud fra de seneste beskeder.
    bil_samtale = ha.sat_op() and (
        ha_besked.om_bilen(tekst, laes("beskeder").get("beskeder", [])) or varme.om_varmen(tekst)
    )  # bilen eller varmepumpen
    if not bil_samtale and (handling := beholdning_besked.fortolk(tekst)):
        # Uden AI'en: "har 2 kg kartofler", "skudt et rådyr, ligger i fryseren", "fortryd".
        # Altid, også mens en plan er i gang (Julius 2/12-2026). Så er "vi har …" også et svar til
        # AI'en/madplanen og gemmes ulæst til den. Beholdningen retter varer med samme navn, så
        # det gør intet, at AI'en gemmer det samme bagefter.
        til_ai = plan_i_gang()
        svar = beholdning_besked.udfoer(handling)
        _gem_besked(navn, tekst, laest=not til_ai)
        _gem_besked("handle-botten", svar, laest=True)
        await _videresend(chat_id, navn, tekst)
        for modtager in chats():
            await _svar(modtager, svar)
        if til_ai and (k := kvittering()) == IKKE_LYTTER:
            await _svar(chat_id, k)  # svaret til planen venter: sig, at ingen AI tager det lige nu
        return f"beholdning ændret af {navn}" + (" (også til AI'en)" if til_ai else "")
    if bil_samtale:
        log.info("besked fra %s handler om bilen eller varmen: til claude -p med samtalen", navn)
    husket = False
    if profil.er_huskeoenske(tekst):
        # Gemmes i profilen her, uden Claude: så er ønsket med i alle kommende madplaner, også
        # hvis Claude overser det i samtalen (fundet i brug, uge 47).
        try:
            profil.husk_fra_husstanden(navn, tekst)
            husket = True
        except Exception as fejl:  # noqa: BLE001  beskeden må aldrig gå tabt
            log.warning("Kunne ikke gemme ønsket i profilen: %s", fejl)
    venter = _kun_spoergsmaalet()
    i_gang = not venter and plan_i_gang()
    # Om hjemmet (lys, varme, bilen …) besvares altid, også mens en madplan kører (Julius 2/12).
    hjemmet = i_gang and ha.sat_op() and (bil_samtale or ha_besked.om_hjemmet(tekst, laes("beskeder").get("beskeder", [])))
    if (not i_gang or hjemmet) and claude_p.slaaet_til():
        # Et ønske, der er husket i profilen, går også til claude -p: det kan rette indstillingerne.
        if h := await _fri_tekst(chat_id, navn, tekst, venter, under_madplan=hjemmet, husket=husket):
            return h
    _gem_besked(navn, tekst, husket=husket)
    await _videresend(chat_id, navn, tekst)
    await _svar(chat_id, kvittering())
    return f"besked fra {navn} gemt" + (" (også i profilen)" if husket else "")


async def _fri_tekst(
    chat_id: str, navn: str, tekst: str, venter_paa_madplan: bool = False, under_madplan: bool = False, husket: bool = False
) -> str | None:
    """Fri tekst, mens ingen AI-assistent er i gang (eller om hjemmet, mens en madplan kører): spørg
    claude -p og svar med det samme. None, hvis beskeden skal til AI-assistenten/madplanen som før."""
    if under_madplan and not claude_p.tag_plads():
        return None  # grænsen nået: madplanen tager den, som før
    if not under_madplan and not claude_p.tag_plads():
        _gem_besked(navn, tekst, husket=husket)
        await _videresend(chat_id, navn, tekst)
        await _svar(chat_id, claude_p.GRAENSE_TEKST)
        return f"fri tekst fra {navn}: grænsen for claude -p er nået"
    historik = laes("beskeder").get("beskeder", [])
    try:
        await api("sendChatAction", chat_id=int(chat_id), action="typing")
    except TelegramFejl:
        pass
    nu = datetime.now(TIDSZONE)
    dag = ("mandag", "tirsdag", "onsdag", "torsdag", "fredag", "lørdag", "søndag")[nu.weekday()]
    noter = [claude_p.MADPLAN_KOERER if under_madplan else claude_p.VENTER_PAA_MADPLAN if venter_paa_madplan else ""]
    note = "\n\n".join(n for n in noter + [claude_p.HUSKET if husket else ""] if n)
    svar = await claude_p.besvar(navn, tekst, historik, f"{dag} {nu:%d/%m-%Y kl. %H.%M}", note)
    if under_madplan and (not svar or svar.strip(" .\n") in (claude_p.TIL_MADPLAN, claude_p.START_MADPLAN)):
        log.info("besked fra %s nævner hjemmet, men er til madplanen", navn)
        return None  # gemmes til madplanen/AI-assistenten som før
    if not svar:
        _gem_besked(navn, tekst, husket=husket)
        await _videresend(chat_id, navn, tekst)
        await _svar(chat_id, claude_p.FEJL_TEKST)
        return f"fri tekst fra {navn}: claude -p fejlede"
    if svar.strip(" .\n") == claude_p.START_MADPLAN:  # de vil i gang med en madplan
        _gem_besked(navn, tekst, laest=True)
        await _videresend(chat_id, navn, tekst)
        if claude_p.start_madplan(navn, tekst):
            await send_fra_botten(claude_p.MADPLAN_TEKST.format(navn=navn))
            return f"madplan startet af {navn} via claude -p"
        await _svar(chat_id, claude_p.MADPLAN_FEJL_TEKST)
        _gem_besked("handle-botten", f"Svar til {navn}: {claude_p.MADPLAN_FEJL_TEKST}", laest=True)
        return f"madplan fra {navn}: kunne ikke starte"
    _gem_besked(navn, tekst, laest=True)  # besvaret: AI-assistenten skal ikke tage den igen
    await _videresend(chat_id, navn, tekst)
    await _svar(chat_id, svar)  # kun til den, der spurgte (svaret kan have helbredsdata)
    _gem_besked("handle-botten", f"Svar til {navn}: {svar}", laest=True)
    return f"fri tekst fra {navn} besvaret af claude -p"


async def hent_og_haandter(vent_sekunder: int = 25) -> list[str]:
    """Hent nye beskeder (venter op til `vent_sekunder` på nye) og håndter dem."""
    d = _tilstand()
    opdateringer = await api(
        "getUpdates", vent=vent_sekunder, timeout=vent_sekunder, offset=d["offset"], allowed_updates=["message", "edited_message"]
    )
    haendelser = []
    for o in opdateringer or []:
        d = _tilstand()
        d["offset"] = max(d["offset"], int(o["update_id"]) + 1)
        skriv("telegram", d)  # gemmes før håndtering: en besked håndteres aldrig to gange
        if h := await haandter(o):
            haendelser.append(h)
    if h := await _tjek_claude_login():
        haendelser.append(h)
    return haendelser


async def _tjek_claude_login() -> str | None:
    """Advar den første tilkoblede telefon (den, der satte botten op), hvis Claude-loginet er dødt."""
    try:
        besked = await claude_p.tjek_login()
    except Exception as fejl:  # noqa: BLE001  tjekket må aldrig stoppe lytteren
        log.warning("logintjek af claude gik galt: %s", type(fejl).__name__)
        return None
    if not besked or not (modtager := next(iter(chats().items()), None)):
        return None
    await _svar(modtager[0], besked)
    return f"besked om Claude-loginet sendt til {modtager[1]}"


# --- ugemenuen: fastgjort øverst i chatten, med opskriften bag hver ret ----------------------
# Julius: "når det bliver onsdag og madplanen siger frikadeller, skal opskriften være nem at
# få fat i", og "med hyperlinks, så beskeden ikke bliver hammer lang". Ligger beskeden i
# Telegram, virker den også, når pc'en er slukket.

MENU_ORD = {"menu", "ugens menu", "menuen", "opskrift", "opskrifter", "madplan", "madplanen"}


def menu_tekst(p: madplan.Madplan) -> str:
    """Ugens menu som Telegram-HTML: rettens navn er et link til opskriften."""
    import html

    linjer = [f"<b>Ugens menu</b> ({p.kode})"]
    for ret in p.retter:
        link = madplan.link_til(p, ret)
        navn = html.escape(ret)
        linjer.append(f'<a href="{html.escape(link, quote=True)}">{navn}</a>' if link else navn)
    if any(madplan.link_til(p, r) for r in p.retter):
        linjer.append("\nTryk på en ret for at se opskriften.")
    return "\n".join(linjer)


async def send_ugemenu(p: madplan.Madplan, fastgoer: bool = True) -> int:
    """Send menuen til alle tilkoblede og fastgør den øverst (den gamle menu løsnes). Giver antal."""
    d = _tilstand()
    fastgjorte = d.setdefault("fastgjort_menu", {})
    n = 0
    for chat_id in chats():
        try:
            besked = await api(
                "sendMessage",
                chat_id=int(chat_id),
                text=menu_tekst(p)[:MAKS_TEGN],
                parse_mode="HTML",
                link_preview_options={"is_disabled": True},
            )
            n += 1
            if fastgoer and isinstance(besked, dict) and besked.get("message_id"):
                if gammel := fastgjorte.get(chat_id):
                    try:
                        await api("unpinChatMessage", chat_id=int(chat_id), message_id=int(gammel))
                    except TelegramFejl:
                        pass  # fx slettet af brugeren
                await api("pinChatMessage", chat_id=int(chat_id), message_id=int(besked["message_id"]), disable_notification=True)
                fastgjorte[chat_id] = besked["message_id"]
        except TelegramFejl as fejl:
            log.warning("Kunne ikke sende ugemenuen: %s", fejl)
    d2 = _tilstand()  # lytteren kan have skrevet offset imens
    d2["fastgjort_menu"] = fastgjorte
    skriv("telegram", d2)
    _gem_besked(SENDT_AF, f"Ugens menu ({p.kode}) sendt og fastgjort", laest=True)
    return n


async def send_ugemenu_hvis_mangler() -> bool:
    """Send menuen for den nyeste fyldte kurv, hvis den ikke er sendt. Kaldes af lytteren og
    efter "bestil", så den også kommer, når Claude selv har fyldt kurven."""
    p = madplan.seneste_fyldte()
    if not p or p.menu_sendt or not chats():
        return False
    if await send_ugemenu(p):
        madplan.marker_menu_sendt(p.kode)
        try:
            await send_leveringsforslag(p)
        except Exception as fejl:  # noqa: BLE001  menuen er sendt; forslaget må ikke vælte det
            log.warning("Leveringsforslaget kunne ikke sendes: %s", fejl)
        return True
    return False


HENT_LEVERING = True  # slås fra i testene (ingen rigtige butikskald)


async def send_leveringsforslag(p: madplan.Madplan, tider: dict | None = None, nu: datetime | None = None) -> bool:
    """Når kurven er fyldt: hvornår varerne skal komme for at nå planens første aftensmad, og
    hvornår der senest skal bestilles (se levering.py). `tider` og `nu` kun til test."""
    import asyncio

    from handle_mcp import levering

    nu = nu or datetime.now(TIDSZONE)
    start = levering.planens_start(p.retter, datetime.fromisoformat(p.oprettet).date())
    linjer = []
    for navn in p.linjer_pr_butik():
        if tider is not None:
            butikkens = tider.get(navn, [])
        elif HENT_LEVERING:
            from handle_mcp import butikker as butik_modul

            try:
                butikkens = await asyncio.wait_for(butik_modul.hent_butik(navn).leveringstider(7), 25)
            except Exception as fejl:  # noqa: BLE001
                log.warning("Leveringstider fra %s kunne ikke hentes: %s", navn, fejl)
                continue
        else:
            continue
        if forslag := levering.til_plan(butikkens, nu, start):
            linjer.append(levering.forslag_tekst(forslag))
    if not linjer:
        return False
    tekst = "\n".join(linjer) + "\nI vælger selv tiden og betaler i appen."
    for chat_id in chats():
        await _svar(chat_id, tekst)
    _gem_besked("handle-botten", tekst)  # så Claude kan se forslaget
    return True
