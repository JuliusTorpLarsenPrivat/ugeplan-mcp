"""Svar på fri tekst med det samme: lytteren spørger headless Claude Code (`claude -p`).

Når ingen AI-assistent er i gang, og en koblet telefon skriver noget, som botten ikke selv
klarer (fx "hvad skal vi have i aften?" eller "hvordan sov jeg?"), kalder lytteren
`claude -p` med ugeplan- og Garmin-serverne og sender svaret tilbage på Telegram.

Regler:
  - Faste kommandoer (OK UGE-xxxx, ja til bytteforslag, menu, beholdning) klares stadig af
    botten selv, uden AI. Dette modul bruges først bagefter.
  - Højst MAKS_PR_TIME kørsler i timen for hele husstanden. Derefter en kort besked.
  - Kun værktøjer, der læser, plus profilen og beholdningen (Julius 2/12-2026), bilen
    (bil_*-værktøjerne) og varmepumpen (varme_*), når Home Assistant er sat op. Kurven og planen
    kan ikke ændres herfra, resten af Home Assistant kun læses, og intet i ugeplan-mcp kan
    bestille eller betale.
  - Kører på brugerens eget Claude-abonnement (login i Claude Code). En API-nøgle i miljøet
    fjernes, så der aldrig betales pr. kald ved en fejl.
  - Ligger der en langtidsnøgle fra `claude setup-token` i nøgleringen (`ugeplan-mcp claude-noegle`),
    bruges den i stedet for det almindelige login, som udløber efter nogle uger.
  - Loginet prøves en gang om dagen, og den første tilkoblede telefon får besked, hvis det ikke
    virker eller snart udløber (Julius 2/1-2027: Majas "Lav ny madplan" fejlede, uden at nogen vidste det).
  - Slås fra med {"fra": true} i claude_p.json i datamappen, eller ved at `claude` ikke findes.

Madplan fra Telegram: vil husstanden i gang med en madplan ("kan vi gøre klar til at bestille
varer igen?"), svarer Claude kun START_MADPLAN. Så starter lytteren et selvstændigt `claude -p`
i baggrunden, som kører hele forløbet (ugeplan_forloeb) med husstanden på Telegram, ligesom AI-
assistenten i appen. Kun én ad gangen, højst MADPLAN_MAKS_SEK. Det kan heller ikke bestille eller betale.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import keyring
import keyring.errors

from handle_mcp import ha, lokal

log = logging.getLogger(__name__)

AKTIV = True  # slås fra i testene, så de aldrig kalder en rigtig claude
FIL = "claude_p"
MAKS_PR_TIME = 20
TIMEOUT_SEK = 240
HEADLESS_ENV = "UGEPLAN_HEADLESS"  # sat for serverne, som claude -p starter
HEADLESS_MADPLAN = "madplan"  # værdien for madplanen i baggrunden: den tæller som "AI'en er i gang"
START_MADPLAN = "START_MADPLAN"
MADPLAN_MAKS_SEK = 6 * 3600
HISTORIK = 10  # så mange tidligere beskeder får Claude med som sammenhæng
SVAR_TIL = re.compile(r"^\s*(?:svar til [^:\n]{1,40}:\s*)+", re.I)  # bottens egne svar gemmes med det præfiks

GRAENSE_TEKST = (
    f"Jeg har svaret på {MAKS_PR_TIME} beskeder den sidste time og holder en pause. "
    "Beskeden er gemt til AI-assistenten. Prøv igen om lidt."
)
FEJL_TEKST = "Jeg kunne ikke svare lige nu. Beskeden er gemt til AI-assistenten."
MADPLAN_TEKST = "{navn} har sat en ny madplan i gang. Om lidt kommer det første spørgsmål her."
MADPLAN_FEJL_TEKST = 'Jeg kunne ikke starte madplanen herfra. Bed AI-assistenten i appen om at "lave madplan".'

# --- login: langtidsnøgle og dagligt tjek
LOGIN_TJEK = True  # slås fra i testene
LOGIN_FIL = "claude_login"  # kun tidspunkter, aldrig nøglen
TJENESTE = "handle-mcp"
NOEGLE_NAVN = "claude-p"
NOEGLE_FORMAT = re.compile(r"sk-ant-oat\d\d-[A-Za-z0-9_-]{40,}")
NOEGLE_ENV = "CLAUDE_CODE_OAUTH_TOKEN"
DAG_SEK = 24 * 3600
NOEGLE_GYLDIG_SEK = 365 * DAG_SEK  # setup-token laver nøgler, der holder ca. et år
LOGIN_TIMEOUT_SEK = 60
TJEK_IGEN_SEK = 3600  # kunne det ikke afgøres (fx intet net), prøves der igen om en time
ADVAR_IGEN_SEK = 12 * 3600
UDLOEB_IGEN_SEK = 3 * DAG_SEK
TJEK_FRA_KL, TJEK_TIL_KL = 9, 21  # ingen advarsler om natten
LOGIN_FEJL = re.compile(r"authenticat|not logged in|/login|auth login|oauth|invalid (?:api key|bearer)|setup-token", re.I)

# Kun værktøjer, der læser. ugeplan_forloeb er udeladt: den sætter et madplansforløb i gang,
# som kræver skrivende værktøjer og svar fra husstanden.
UGEPLAN_LAES = (
    "vis_madplan",
    "vis_opskrifter",
    "hent_opskrift",
    "hent_opskrift_fra_link",
    "soeg_opskrifter",
    "vis_kurv",
    "vis_beholdning",
    "vis_profil",
    "soeg_varer",
    "sammenlign_liste",
    "ugens_tilbud",
    "leveringstider",
    "tidligere_ordrer",
    "koebsmoenster",
)

# Profilen og beholdningen: kun lokale filer, aldrig butikkerne. Julius 2/12-2026: "luk begge
# huller", så "sæt ugebudgettet til 1500" og "vi løb tør for mel" virker fra Telegram.
UGEPLAN_SKRIV = ("opdater_profil", "opdater_beholdning")

# Bilen (ugeplan-mcp's egne værktøjer, se ha.py): de eneste ændringer i Home Assistant, Claude
# kan lave herfra. Julius 26/11-2026: claude -p må læse og styre bilen.
UGEPLAN_BIL = ("bil_status", "bil_forbrug", "bil_klar", "bil_lad_til", "bil_planlaeg", "bil_forvarm", "bil_forvarmning", "bil_oplad")
# Varmepumpen (varme.py). Julius 28/11-2026: claude -p må læse og styre den, fra begge telefoner.
UGEPLAN_VARME = ("varme_status", "varme_styr", "varme_sov_godt")

# Home Assistant-MCP'en (samme som i AI-appen), kun værktøjer der læser. ha_call_service og
# alle andre skrivende værktøjer gives aldrig.
HA_LAES = ("ha_get_state", "ha_search", "ha_get_history", "ha_get_overview", "ha_get_entity", "ha_list_floors_areas")

SYSTEM = """Du svarer husstanden på Telegram gennem deres madplans-bot. Ingen kan svare dig tilbage i denne samtale, så svar færdigt i ét svar.
- Svar kort på dansk i almindelig tekst: ingen tabeller, ingen overskrifter, højst ca. 1.000 tegn.
- Brug værktøjerne til at slå op i madplan, opskrifter, kurv, beholdning, profil, tilbud og Garmin-data, før du svarer. Gæt ikke.
- Profilen og beholdningen kan du ændre, når de beder om det: opdater_profil (fx ugebudget, personer, præferencer, ting at undgå) og opdater_beholdning (fx "vi løb tør for mel" = fjern mel, "der er 3 æg tilbage" = tilføj 3 stk æg). Læs vis_profil eller vis_beholdning først. Lister i profilen erstattes helt, så send hele den nye liste med det gamle indhold. Brug aldrig erstat_alt. Gør kun det, der bliver bedt om, og sig bagefter kort, hvad der er ændret. Er det uklart, hvad der skal ændres, så spørg i stedet for at gætte.
- Kurven og madplanen kan du ikke ændre herfra, og der bestilles og betales aldrig. Beder de om det, så sig kort, hvordan de selv gør: "OK UGE-xxxx" godkender en plan, og alt andet kan de bede AI-assistenten i appen om.
- Garmin-data er helbredsdata: nævn kun de tal, der svarer på spørgsmålet, og stil ingen diagnoser.
- Bilen (BMW i3s): bil_status viser klar-tid, mål i nat, planlagt opladning, batteri (et estimat, der også følger med under opladning; brug altid det tal, ikke BMW's sensor i Home Assistant), elpris, forvarmning og planlagte undtagelser. bil_klar sætter, hvornår bilen skal være klar næste morgen (kun denne gang, evt. med %), eller "normal" for tilbage til fast tid (fx "i morgen først kl 8" = bil_klar("08:00")). bil_lad_til sætter ladeniveauet hver nat eller kun i nat. bil_planlaeg lægger en undtagelse en bestemt dato, eller med tid "ingen afgang", når bilen slet ikke skal bruges den dag (fx "skal ikke bruge bilen lørdag"; fortrydes med bil_klar("normal") for næste morgen eller en ny tid). Én undtagelse pr. dag; en ny erstatter den gamle. bil_forvarm starter klimaanlægget nu; bil_forvarmning slår automatikken til/fra og sætter temperaturgrænsen. bil_oplad starter eller stopper opladningen nu. Gæsteladning (en gæst lader straks, i3'erens plan holder pause, slår sig selv fra når kablet tages ud) har du intet værktøj til: bed dem skrive "oplad gæst" eller "stop gæst". bil_forbrug giver opladningens kWh, kr., CO2 og kr./kWh (sidste opladning, 24 t, i dag, 7 dage, denne måned, i år, i alt, i går og sidste måned; talt fra 26/11-2026) og strømprisen nu og de kommende timer: brug det til spørgsmål om pris, kWh og CO2 for opladning, og om det er billigt at lade nu. Svar kun på den periode, der spørges om, i én kort sætning, ikke hele tabellen. "I nat"/"i morges" er normalt seneste 24 t (eller i dag, hvis den er 0); sent på aftenen er det den opladning, der sluttede i morges, så brug sidste opladning eller i går og sig, hvad du har brugt. Har tabellen ikke perioden (fx "i oktober" eller "sidste uge"), så sig, hvad den har, og at der kun er tal fra 26/11. Skriv tal med dansk komma. Gør kun det, der bliver bedt om, og sig bagefter, hvad der er sat. De faste beskeder virker også uden dig: "bil", "klar 7", "klar 7 100%", "klar normal", "klar 5/12 5:30 100%", "ingen afgang lørdag", "undtagelser", "lad til 90", "lad til 100 i nat", "forvarm nu", "forvarmning til/fra", "oplad nu", "stop opladning", "oplad gæst", "stop gæst".
- Læs de seneste beskeder: korte beskeder som "slet den igen", "nej, kl. 9 i stedet" eller "ja" handler om det, der lige er skrevet om. Handler det om bilen, så gør det med bil_*-værktøjerne (fx "slet undtagelsen igen" = bil_klar("normal")). Er det stadig uklart, så spørg kort i dit svar i stedet for at gætte.
- Start ikke svaret med "Svar til …": skriv bare svaret.
- Vil de i gang med en ny madplan eller ugens indkøb nu (fx "kan vi gøre klar til at bestille varer igen?", "lav en madplan", "vi skal handle ind til næste uge"), så svar kun med START_MADPLAN og intet andet. Så starter madplanen af sig selv. Ikke når de bare spørger til den nuværende plan, en opskrift eller hvad de skal have i aften.
- Varmepumpen (Panasonic i stuen, luft-til-luft): varme_status giver temperatur inde og ude, mål, drift, effekt, kWh og kr. i dag og i går og "sov godt". varme_styr sætter tilstand ("varme", "luft ud" = kun blæs uden varme, "sluk"), temperatur (16–30 °C), blæser (auto/lav/mellem/høj) og styrke (normal/stille/kraftig). varme_sov_godt slukker den i ca. 45 min, så den ikke larmer, mens de falder i søvn, og tænder den igen som før (til=False stopper det og tænder nu). Køl, affugt og auto bruges ikke. Forstå almindelig tale: "det er koldt herinde" = lidt varmere (+1 °C), "vi lufter ud" = luft ud, "færdig med at lufte ud" = varme, "vi går i seng" = sov godt. Kan ikke planlægges til senere: beder de om noget på et bestemt tidspunkt ("sluk varmen kl. 22"), så sig, at det kun kan gøres nu, eller med "sov godt". Sig bagefter kort, hvad der er sat; Panasonic-skyen kan være et halvt minut om at vise det.
- Home Assistant (homeassistant-værktøjerne) kan du kun læse i, fx elpris og temperaturer. Kun bilen og varmepumpen kan ændres herfra, med deres egne værktøjer."""


def _indstillinger() -> dict:
    try:
        return lokal.laes(FIL)
    except lokal.LokalFejl:
        return {}


def find_claude() -> str | None:
    """Stien til `claude`. Appen giver lytteren en kort PATH, så de officielle steder prøves også."""
    if sti := _indstillinger().get("claude"):
        return sti if Path(sti).is_file() else None
    if sti := shutil.which("claude"):
        return sti
    hjem = Path.home()
    kandidater = [hjem / ".local" / "bin" / "claude", Path("/opt/homebrew/bin/claude"), Path("/usr/local/bin/claude")]
    if sys.platform == "win32":
        kandidater = [hjem / ".local" / "bin" / "claude.exe"]
    return next((str(k) for k in kandidater if k.is_file()), None)


def slaaet_til() -> bool:
    return AKTIV and not _indstillinger().get("fra") and find_claude() is not None


def tag_plads(nu: float | None = None) -> bool:
    """Tæl en kørsel med, hvis der er plads i timen. False, når grænsen er nået."""
    nu = time.time() if nu is None else nu
    d = _indstillinger()
    seneste = [t for t in d.get("koersler", []) if nu - t < 3600]
    if len(seneste) >= MAKS_PR_TIME:
        return False
    d["koersler"] = [*seneste, nu]
    lokal.skriv(FIL, d)
    return True


def _desktop_konfig() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home()), "Claude", "claude_desktop_config.json")
    return Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"


def mcp_konfig() -> dict:
    """De samme servere, som AI-appen starter (ugeplan og garmin), så claude -p bruger samme
    installation. Findes konfigurationen ikke, startes ugeplan med denne Python."""
    try:
        servere = json.loads(_desktop_konfig().read_text(encoding="utf-8")).get("mcpServers", {})
    except (OSError, ValueError):
        servere = {}
    ud = {}
    for navn in ("ugeplan", "garmin", "homeassistant"):
        if isinstance(s := servere.get(navn), dict) and s.get("command"):
            ud[navn] = {"command": s["command"], "args": list(s.get("args", [])), "env": dict(s.get("env", {}))}
    if "ugeplan" not in ud:
        ud["ugeplan"] = {"command": sys.executable, "args": ["-m", "handle_mcp.server"], "env": {}}
    for s in ud.values():
        s["env"][HEADLESS_ENV] = "1"
        if data := os.environ.get("HANDLE_MCP_DATA"):
            s["env"]["HANDLE_MCP_DATA"] = data
    return {"mcpServers": ud}


def tilladte_vaerktoejer(konfig: dict) -> list[str]:
    ud = [f"mcp__ugeplan__{v}" for v in UGEPLAN_LAES + UGEPLAN_SKRIV]
    if ha.sat_op():
        ud += [f"mcp__ugeplan__{v}" for v in UGEPLAN_BIL + UGEPLAN_VARME]
    if "garmin" in konfig["mcpServers"]:
        ud.append("mcp__garmin")  # Garmin-serveren kan kun læse
    if "homeassistant" in konfig["mcpServers"]:
        ud += [f"mcp__homeassistant__{v}" for v in HA_LAES]
    return ud


def kommando(claude: str, prompt: str, konfig: dict) -> list[str]:
    return [
        claude,
        "-p",
        prompt,
        "--output-format",
        "json",
        "--mcp-config",
        json.dumps(konfig),
        "--strict-mcp-config",
        "--tools",
        "",  # ingen indbyggede værktøjer (Bash, filer, web)
        "--allowedTools",
        ",".join(tilladte_vaerktoejer(konfig)),
        "--permission-mode",
        "dontAsk",  # alt, der ikke er tilladt ovenfor, afvises
        "--no-session-persistence",
        "--append-system-prompt",
        SYSTEM,
    ]


def _miljoe() -> dict[str, str]:
    env = dict(os.environ)
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        env.pop(k, None)  # abonnementet, aldrig betaling pr. kald
    if noegle := hent_noegle():
        env[NOEGLE_ENV] = noegle
    bin_ = str(Path.home() / ".local" / "bin")
    if bin_ not in env.get("PATH", "").split(os.pathsep):
        env["PATH"] = bin_ + os.pathsep + env.get("PATH", "")
    return env


def _linje(b: dict) -> str:
    """'[20.36] Julius: …' og bottens svar uden 'Svar til Julius:', så Claude ikke efterligner det."""
    tid = str(b.get("tid", ""))[11:16].replace(":", ".")
    fra, tekst = str(b.get("fra", "?")), str(b.get("tekst", ""))
    if m := SVAR_TIL.match(tekst):
        modtager = m.group(0).strip().rstrip(":")[len("svar til ") :].strip()
        fra, tekst = f"{fra} (til {modtager})", tekst[m.end() :]
    return f"[{tid}] {fra}: {tekst}" if tid else f"{fra}: {tekst}"


# Søndagsspørgsmålet er sendt, men ingen AI kører og ingen plan er lavet (fundet 1/12: Majas
# "Lav madplan" blev gemt til en AI-assistent, der ikke kørte, og intet skete).
VENTER_PAA_MADPLAN = (
    'Bemærk: botten har spurgt "Ny madplan på vej" (se ovenfor), men ingen madplan kører, og planen er ikke lavet. '
    "Er beskeden et svar på det (fx hvad de har i køleskabet, rester eller antal aftener) eller et ønske om at "
    "komme i gang med madplanen, så svar kun START_MADPLAN. Er det noget helt andet, så svar på det som normalt."
)


HUSKET = (
    'Bemærk: beskeden er allerede gemt ordret i profilens "fra_husstanden". Gem den ikke igen. '
    "Beder de om at ændre en indstilling (fx ugebudget, personer, økologi), så ret den med opdater_profil."
)
TIL_MADPLAN = "TIL_MADPLAN"
MADPLAN_KOERER = (
    "Bemærk: en madplan er i gang lige nu og venter måske på svar fra husstanden (se ovenfor). "
    "Er beskeden et svar til madplanen (fx retter, antal, hvad de har hjemme, ja/nej til et forslag), "
    "så svar kun TIL_MADPLAN. Handler den om hjemmet, bilen eller noget andet, så svar på den som normalt."
)


def lav_prompt(navn: str, tekst: str, historik: list[dict], nu: str, note: str = "") -> str:
    linjer = [_linje(b) for b in historik[-HISTORIK:]]
    tidligere = "\n".join(linjer) if linjer else "(ingen)"
    ekstra = f"\n\n{note}" if note else ""
    return f"Nu: {nu}\n\nDe seneste beskeder i chatten:\n{tidligere}{ekstra}\n\nNy besked fra {navn}:\n{tekst}"


async def _koer(argv: list[str], vent: float = TIMEOUT_SEK) -> tuple[int, str]:
    mappe = lokal.mappe() / "claude-p"
    mappe.mkdir(parents=True, exist_ok=True)  # tom arbejdsmappe: ingen projektfiler at læse
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=mappe, env=_miljoe(), stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        ud, _ = await asyncio.wait_for(proc.communicate(), vent)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise
    return proc.returncode or 0, ud.decode("utf-8", "replace")


KOER = _koer  # byttes ud i testene


async def besvar(navn: str, tekst: str, historik: list[dict], nu: str, note: str = "") -> str | None:
    """Claudes svar, eller None hvis det ikke lykkedes (så går beskeden til AI-assistenten som før).
    Logger kun fejltypen, aldrig beskeden eller svaret."""
    claude = find_claude()
    if not claude:
        return None
    argv = kommando(claude, lav_prompt(navn, tekst, historik, nu, note), mcp_konfig())
    try:
        kode, ud = await KOER(argv)
    except TimeoutError:
        log.warning("claude -p svarede ikke inden for %s sekunder", TIMEOUT_SEK)
        return None
    except OSError as fejl:
        log.warning("claude -p kunne ikke starte: %s", type(fejl).__name__)
        return None
    try:
        svar = json.loads(ud)
    except ValueError:
        log.warning("claude -p gav ikke JSON (kode %s)", kode)
        return None
    if kode or not isinstance(svar, dict) or svar.get("is_error") or not str(svar.get("result", "")).strip():
        log.warning("claude -p fejlede (kode %s): %s", kode, _fejltekst(svar))
        if _er_loginfejl(svar):
            lokal.skriv(LOGIN_FIL, {**_login_tilstand(), "tjek_nu": True})  # advar nu, ikke først i morgen
        return None
    return SVAR_TIL.sub("", str(svar["result"])).strip() or None


# --- login: langtidsnøgle og dagligt tjek ---------------------------------------------------


def hent_noegle() -> str | None:
    try:
        return keyring.get_password(TJENESTE, NOEGLE_NAVN) or None
    except keyring.errors.KeyringError:
        return None


def gem_noegle(noegle: str, nu: float | None = None) -> None:
    keyring.set_password(TJENESTE, NOEGLE_NAVN, noegle)
    lokal.skriv(LOGIN_FIL, {"noegle_gemt": time.time() if nu is None else nu})


def slet_noegle() -> bool:
    try:
        keyring.delete_password(TJENESTE, NOEGLE_NAVN)
    except keyring.errors.KeyringError:  # fx PasswordDeleteError: der var ingen
        return False
    lokal.skriv(LOGIN_FIL, {})
    return True


def find_noegle(tekst: str) -> str | None:
    """Nøglen i en kopieret tekst. Terminalen kan have delt den over flere linjer."""
    samlet = re.sub(r"\s+", "", tekst)
    if NOEGLE_FORMAT.fullmatch(samlet):
        return samlet
    fund = set(NOEGLE_FORMAT.findall(tekst))
    return fund.pop() if len(fund) == 1 else None


def _login_tilstand() -> dict:
    try:
        return lokal.laes(LOGIN_FIL)
    except lokal.LokalFejl:
        return {}


def _er_loginfejl(svar: object) -> bool:
    if not isinstance(svar, dict) or not svar.get("is_error"):
        return False
    return svar.get("api_error_status") == 401 or bool(LOGIN_FEJL.search(str(svar.get("result", ""))))


def _fejltekst(svar: object) -> str:
    """Fejlen til loggen. Teksten kommer kun med, når den er tjenestens egen fejlbesked
    (terminal_reason api_error), så et svar til husstanden aldrig havner i loggen."""
    if not isinstance(svar, dict):
        return "?"
    if svar.get("is_error") and svar.get("terminal_reason") == "api_error":
        tekst = re.sub(r"sk-ant-[\w-]+", "<nøgle>", " ".join(str(svar.get("result", "")).split()))
        return tekst[:200] or "api_error"
    return str(svar.get("terminal_reason") or svar.get("subtype") or "?")


async def proev_login() -> bool | None:
    """Et rigtigt, meget lille kald. True: virker. False: loginet er problemet. None: kan ikke
    afgøres (intet net, forbrugsgrænse, langsomt svar)."""
    claude = find_claude()
    if not claude:
        return None
    argv = [claude, "-p", "Svar kun: ok", "--output-format", "json", "--model", "haiku", "--tools", "", "--strict-mcp-config", "--no-session-persistence"]
    try:
        kode, ud = await KOER(argv, LOGIN_TIMEOUT_SEK)
        svar = json.loads(ud)
    except (TimeoutError, OSError, ValueError) as fejl:
        log.warning("logintjek af claude kunne ikke gennemføres: %s", type(fejl).__name__)
        return None
    if not kode and isinstance(svar, dict) and not svar.get("is_error"):
        return True
    log.warning("logintjek af claude fejlede (kode %s): %s", kode, _fejltekst(svar))
    return False if _er_loginfejl(svar) else None


async def udloeber() -> float | None:
    """Hvornår nøglen (ca.) eller det almindelige login udløber, som unix-tid. None: ukendt."""
    if hent_noegle():
        gemt = _login_tilstand().get("noegle_gemt")
        return float(gemt) + NOEGLE_GYLDIG_SEK if gemt else None
    claude = find_claude()
    if not claude:
        return None
    try:
        _, ud = await KOER([claude, "auth", "status"], LOGIN_TIMEOUT_SEK)
        return datetime.fromisoformat(json.loads(ud)["loginExpiresAt"]).timestamp()
    except (TimeoutError, OSError, ValueError, TypeError, KeyError):
        return None  # ældre claude uden feltet


def _saadan_fornyes() -> str:
    if hent_noegle():
        return "Kør på Mac'en: claude setup-token. Kopiér nøglen, og kør så: ugeplan-mcp claude-noegle"
    return "Kør på Mac'en: claude auth login"


async def tjek_login(nu: float | None = None) -> str | None:
    """Kaldes hele tiden af lytteren, men prøver kun loginet en gang om dagen (eller straks efter en
    loginfejl). Giver beskeden, der skal sendes, eller None."""
    if not LOGIN_TJEK or not slaaet_til():
        return None
    nu = time.time() if nu is None else nu
    d = _login_tilstand()
    straks = d.get("tjek_nu") and nu - float(d.get("advaret", 0)) > ADVAR_IGEN_SEK
    if not straks:
        time_nu = datetime.fromtimestamp(nu, ZoneInfo("Europe/Copenhagen")).hour
        if nu < float(d.get("naeste", 0)) or not TJEK_FRA_KL <= time_nu < TJEK_TIL_KL:
            return None
    virker = await proev_login()
    d = _login_tilstand()
    d.pop("tjek_nu", None)
    d["naeste"] = nu + (TJEK_IGEN_SEK if virker is None else DAG_SEK)
    besked = None
    if virker is False:
        d["advaret"] = nu
        besked = f"⚠ Botten kan ikke svare på fri tekst eller starte madplanen: Claude-loginet på Mac'en virker ikke.\n{_saadan_fornyes()}"
    elif virker:
        slut = await udloeber()
        varsel = (14 if hent_noegle() else 7) * DAG_SEK
        if slut and slut - nu < varsel and nu - float(d.get("udloeb_advaret", 0)) > UDLOEB_IGEN_SEK:
            d["udloeb_advaret"] = nu
            dato = datetime.fromtimestamp(slut, ZoneInfo("Europe/Copenhagen"))
            besked = f"Claude-loginet på Mac'en udløber {'ca. ' if hent_noegle() else ''}{dato.day}/{dato.month}. Derefter kan botten ikke svare på fri tekst.\n{_saadan_fornyes()}"
    lokal.skriv(LOGIN_FIL, d)
    return besked


# --- madplanen i baggrunden ---------------------------------------------------------------

MADPLAN_SYSTEM = """Du kører madplanen for husstanden uden nogen i chatten her. Al snak med husstanden foregår på Telegram: følg forløbet fra ugeplan_forloeb, send med send_besked, og kald vent_paa_svar igen og igen, mens I venter på svar.
- Der bestilles og betales aldrig herfra. Husstanden bestiller og betaler selv på butikkens hjemmeside.
- Er der ikke kommet svar i 3 timer, så skriv kort på Telegram, at madplanen er sat på pause, og at de kan skrive "lav madplan" for at starte igen. Stop så.
- Stop, når forløbet er færdigt."""


def madplan_vaerktoejer(konfig: dict) -> list[str]:
    """Hele ugeplan-serveren (den kan ikke bestille eller betale), Garmin og Home Assistant kun læsning."""
    ud = ["mcp__ugeplan"]
    if "garmin" in konfig["mcpServers"]:
        ud.append("mcp__garmin")
    if "homeassistant" in konfig["mcpServers"]:
        ud += [f"mcp__homeassistant__{v}" for v in HA_LAES]
    return ud


def madplan_kommando(claude: str, navn: str, tekst: str) -> list[str]:
    konfig = mcp_konfig()
    for s in konfig["mcpServers"].values():
        s["env"][HEADLESS_ENV] = HEADLESS_MADPLAN
    prompt = f'{navn} skrev på Telegram: "{tekst}"\n\nLav ugens madplan: kald ugeplan_forloeb og følg forløbet trin for trin, til det er færdigt.'
    return [
        claude,
        "-p",
        prompt,
        "--output-format",
        "json",
        "--mcp-config",
        json.dumps(konfig),
        "--strict-mcp-config",
        "--tools",
        "",
        "--allowedTools",
        ",".join(madplan_vaerktoejer(konfig)),
        "--permission-mode",
        "dontAsk",
        "--no-session-persistence",
        "--append-system-prompt",
        MADPLAN_SYSTEM,
    ]


def _start_proces(argv: list[str]) -> int:
    import subprocess

    mappe = lokal.mappe() / "claude-p"
    mappe.mkdir(parents=True, exist_ok=True)
    log_fil = open(mappe / "madplan.log", "a", encoding="utf-8")  # noqa: SIM115  kun fejl fra claude
    flag = {"creationflags": 0x08000000} if sys.platform == "win32" else {"start_new_session": True}  # intet vindue / egen gruppe
    proc = subprocess.Popen(argv, cwd=mappe, env=_miljoe(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log_fil, **flag)
    log_fil.close()
    return proc.pid


START = _start_proces  # byttes ud i testene


def _lever(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes

        k = ctypes.windll.kernel32  # type: ignore[attr-defined]
        h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        kode = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(kode))
        k.CloseHandle(h)
        return bool(ok) and kode.value == 259  # STILL_ACTIVE
    try:
        faerdig, _ = os.waitpid(pid, os.WNOHANG)  # vores eget barn: ryd op, når det er færdigt
        return faerdig == 0
    except ChildProcessError:
        pass  # startet af en tidligere lytter
    except OSError:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def madplan_koerer(nu: float | None = None) -> bool:
    """Kører madplanen i baggrunden? En, der har kørt for længe, stoppes."""
    nu = time.time() if nu is None else nu
    m = _indstillinger().get("madplan") or {}
    pid = m.get("pid")
    if not pid or not _lever(int(pid)):
        return False
    if nu - float(m.get("start", 0)) > MADPLAN_MAKS_SEK:
        try:
            import signal

            os.kill(int(pid), signal.SIGTERM)
        except OSError:
            pass
        log.warning("madplanen i baggrunden kørte for længe og er stoppet")
        return False
    return True


def start_madplan(navn: str, tekst: str, nu: float | None = None) -> bool:
    """Start madplanen i baggrunden. False, hvis den ikke kunne starte (eller allerede kører)."""
    if madplan_koerer(nu):
        return False
    claude = find_claude()
    if not claude:
        return False
    try:
        pid = START(madplan_kommando(claude, navn, tekst))
    except OSError as fejl:
        log.warning("madplanen kunne ikke starte: %s", type(fejl).__name__)
        return False
    d = _indstillinger()
    d["madplan"] = {"pid": pid, "start": time.time() if nu is None else nu}
    lokal.skriv(FIL, d)
    return True
