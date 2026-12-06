"""Bilen (og varmepumpen, se varme.py) i Home Assistant: status, klar-tid, ladeniveau, planlagte undtagelser, forvarmning og
"oplad nu" fra Telegram og fra `claude -p`.

Julius, 26/11-2026: "så man kan skrive derinde at den skal x, y og z, og få status for det ene
og det andet data". 27/11-2026: "Ja, udvid den" (ladeniveau, kalender og forvarmning).
Home Assistant styrer laderen via OCPP og EV Smart Charging. Her laves kun disse ting, og kun på
de enheder, der står nedenfor (SKRIV):

  - status: læser klar-tid, planlagt opladning, batteri, elpris, laderen og forvarmning
  - klar-tid: en heldagsbegivenhed "HH:MM PCT%" i kalenderen `calendar.bil_afgang` (står under
    "Planlagte undtagelser" på dashboardet). Én pr. dag: en ny erstatter den gamle. Fortryd og
    erstat sletter via websocket (`calendar/event/delete`), da REST ikke kan slette.
    Automatiseringen sætter selv EV Smart Chargings sluttid og mål ud fra kalenderen.
  - ladeniveau: `input_number.lad_op_til` (hver nat). `input_number.bil_mal_i_nat` skriver
    automatiseringen; den læses kun.
  - forvarmning: `input_boolean.forvarm_bilen_nu` til (Mac-scriptet slukker selv), automatikken
    til/fra og temperaturgrænsen `input_number.forvarm_under`.
  - oplad nu / stop: trykker på EV Smart Chargings knapper for manuel start og stop
  - gæsteladning (3/12-2026): `input_boolean.gaesteladning` til/fra. Home Assistant sætter selv
    EV Smart Charging på pause, starter laderen, tæller gæstens kWh og kr. og slår den fra, når
    kablet tages ud (automation "Bil: gæsteladning").
27/11-2026: "Undtagelse i nat" (input_boolean.undtagelse_i_nat) bruges ikke længere; kun kalenderen.

Varmepumpen (varme.py): tilstand, temperatur, blæser, styrke og "sov godt" på `climate.stue_stue`.
Intet andet i Home Assistant kan ændres herfra (se også vagt.py, der kun tillader netop disse
adresser). Adressen ligger i home_assistant.json i datamappen, tokenet i nøgleringen.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx
import keyring
import keyring.errors
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from handle_mcp import lokal
from handle_mcp.login import TJENESTE
from handle_mcp.vagt import VagtFejl, ny_klient, tjek_ws

log = logging.getLogger(__name__)
TIDSZONE = ZoneInfo("Europe/Copenhagen")
FIL = "home_assistant"
NOEGLE_NAVN = "home-assistant"
STANDARD_URL = "http://192.168.128.2:8123"  # Mac mini'ens interne kort til VM'en
TIMEOUT_SEK = 15

FASTE = tuple(f"input_datetime.bil_klar_{d}" for d in ("mandag", "tirsdag", "onsdag", "torsdag", "fredag", "lordag", "sondag"))
SLUTTID = "select.ev_smart_charging_charge_completion_time"
LADNING = "sensor.ev_smart_charging_charging"
# Én fælles kilde (Julius 27/11: "lidt træls at tro den ikke sidder i laderen hvis den sidder i
# laderen"): laderens live-status først, BMW's stik kun som reserve, når data er friske. Brug aldrig
# EV Smart Chargings switch (en indstilling) eller BMW's stik direkte.
SAT_TIL = "binary_sensor.bil_sat_til_laderen"
# Batteri-%: estimatet først (BMW's seneste % + laderens kWh siden / 0,44, højst 100). BMW's eget
# tal opdateres ikke under opladning (28/11: ladet til 95 % i stedet for 80 %), så det er kun reserve.
BATTERI_ESTIMAT = "sensor.bil_batteri_estimat"
BATTERI = "sensor.i3s_120_battery_ev_displayed_state_of_charge"
ELPRIS = "sensor.energi_data_service"
LADER = "sensor.lader_status_connector"
START = "button.ev_smart_charging_manually_start_charging"
STOP = "button.ev_smart_charging_manually_stop_charging"
LAD_STANDARD = "input_number.lad_op_til"
MAAL_I_NAT = "input_number.bil_mal_i_nat"
KALENDER = "calendar.bil_afgang"
KOMMENDE = "input_text.bil_kommende_undtagelser"
# Hændelse efter hver ændring i kalenderen: automatiseringen "Bil: sæt sluttid for opladning" lytter
# på den og opdaterer sluttid, mål og listen straks (ellers først ved næste hele time). 6/12-2026.
UNDTAGELSE_GEMT = "bil_undtagelse_gemt"
FORVARM_NU = "input_boolean.forvarm_bilen_nu"
AUTO_FORVARM = "input_boolean.automatisk_forvarmning"
FORVARM_UNDER = "input_number.forvarm_under"
UDE = "sensor.stue_stue_outside_temperature"
# "Ingen afgang" (HA 2/12-2026): en heldagsbegivenhed med præcis denne titel i bilens kalender. Så
# sætter automatiseringen sluttiden til 23:45, slår INGEN_AFGANG til (ingen forvarmning) og lader
# dagen igennem i de billigste timer.
INGEN_AFGANG = "input_boolean.bil_ingen_afgang"
INGEN_AFGANG_TITEL = "Ingen afgang"
ELPRIS_CO2 = "sensor.energi_data_service_co2"  # g/kWh nu
# Gæsteladning (PRD del 6, 3/12-2026): en gæst lader straks, i3'erens plan holder pause.
GAEST = "input_boolean.gaesteladning"
GAEST_KWH = "input_number.gaest_kwh"
GAEST_KR = "input_number.gaest_kr"
# Opladningsforbrug (Julius 27/11-2026), talt fra 26/11-2026: (navn, kWh, kr., kg CO2)
FORBRUG = (
    ("Sidste opladning", "sensor.lader_energy_session", "input_number.ladning_sidste_kr", "input_number.ladning_sidste_co2"),
    ("Seneste 24 t", "sensor.bil_kwh_seneste_24_t", "sensor.bil_kr_seneste_24_t", "sensor.bil_co2_seneste_24_t"),
    ("I dag", "sensor.bil_kwh_i_dag", "sensor.bil_kr_i_dag", "sensor.bil_co2_i_dag"),  # nulstilles 00.00; last_period = i går
    ("Seneste 7 dage", "sensor.bil_kwh_seneste_7_dage", "sensor.bil_kr_seneste_7_dage", "sensor.bil_co2_seneste_7_dage"),
    ("Denne måned", "sensor.bil_kwh_denne_maned", "sensor.bil_kr_denne_maned", "sensor.bil_co2_denne_maned"),
    ("I år", "sensor.bil_kwh_i_ar", "sensor.bil_kr_i_ar", "sensor.bil_co2_i_ar"),
    ("I alt", "input_number.ladning_kwh_i_alt", "input_number.ladning_kr_i_alt", "input_number.ladning_co2_i_alt"),
)
FORBRUG_FRA = "26/11-2026"
FORBRUG_START = date(2026, 11, 26)

# Varmepumpen (Panasonic Etherea i stuen, varme.py). Julius 28/11-2026: begge telefoner må styre.
VARME = "climate.stue_stue"
VARME_INDE = "sensor.stue_stue_inside_temperature"
VARME_EFFEKT = "sensor.stue_stue_current_extrapolated_power"
VARME_KWH = "sensor.stue_stue_daily_energy"
VARME_KR = "sensor.varme_kr_i_dag"  # utility meter; last_period = i går
SOV_GODT = "script.varme_sov_godt"
SOV_TIMER = "timer.varme_sov_godt"
SOV_MINUTTER = "input_number.varme_sov_godt_minutter"
VARME_LAESER = (VARME, VARME_INDE, VARME_EFFEKT, VARME_KWH, VARME_KR, SOV_TIMER, SOV_MINUTTER)

LAESER = (
    *FASTE, SLUTTID, LADNING, SAT_TIL, BATTERI_ESTIMAT, BATTERI, ELPRIS, LADER,
    LAD_STANDARD, MAAL_I_NAT, KOMMENDE, AUTO_FORVARM, FORVARM_UNDER, UDE, INGEN_AFGANG,
    ELPRIS_CO2, GAEST, GAEST_KWH, GAEST_KR, *(e for _, *enheder in FORBRUG for e in enheder), *VARME_LAESER,
)  # fmt: skip
KNAPPER = (START, STOP)
# Det eneste, der kan ændres herfra: service -> de enheder, den må bruges på. Se også vagt.HA_STIER.
SKRIV = {
    "input_boolean/turn_on": {FORVARM_NU, AUTO_FORVARM, GAEST},
    "input_boolean/turn_off": {AUTO_FORVARM, GAEST},
    "input_number/set_value": {LAD_STANDARD, FORVARM_UNDER},
    "calendar/create_event": {KALENDER},
    "button/press": set(KNAPPER),
    "climate/set_hvac_mode": {VARME},
    "climate/set_temperature": {VARME},
    "climate/set_fan_mode": {VARME},
    "climate/set_preset_mode": {VARME},
    "script/turn_on": {SOV_GODT},
    "timer/finish": {SOV_TIMER},
}
WS_SKRIV = {"calendar/event/delete": {KALENDER}}  # websocket: kun sletning i bilens kalender
LAD_MIN, LAD_MAX = 50, 100  # som hjælperne i Home Assistant (trin på 5)
FORVARM_MIN, FORVARM_MAX = -10, 20

_transport: httpx.AsyncBaseTransport | None = None  # kun til test
_ws_transport = None  # kun til test: async (besked) -> svar


class HAFejl(Exception):
    pass


# --- opsætning ---------------------------------------------------------------------


def url() -> str:
    try:
        return str(lokal.laes(FIL).get("url") or STANDARD_URL).rstrip("/")
    except lokal.LokalFejl:
        return STANDARD_URL


def vaert() -> str:
    return httpx.URL(url()).host


def hent_token() -> str:
    try:
        token = keyring.get_password(TJENESTE, NOEGLE_NAVN)
    except keyring.errors.KeyringError:
        token = None
    if not token:
        raise HAFejl("Home Assistant er ikke sat op. Kør i en terminal: ugeplan-mcp ha-opsaet")
    return token


TOKEN_FORMAT = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")


def gem(token: str, adresse: str | None = None) -> None:
    if not TOKEN_FORMAT.fullmatch(token.strip()):
        raise HAFejl("Det ligner ikke et langtidstoken fra Home Assistant (begynder med eyJ…).")
    keyring.set_password(TJENESTE, NOEGLE_NAVN, token.strip())
    if adresse:
        lokal.skriv(FIL, {"url": adresse.rstrip("/")})


def slet() -> None:
    try:
        keyring.delete_password(TJENESTE, NOEGLE_NAVN)
    except keyring.errors.KeyringError:
        pass


def sat_op() -> bool:
    try:
        hent_token()
    except HAFejl:
        return False
    return True


# --- REST ---------------------------------------------------------------------------


def _rens(tekst: str, token: str) -> str:
    return tekst.replace(token, "<token>") if token else tekst


async def _kald(metode: str, sti: str, data: dict | None = None) -> object:
    token = hent_token()
    try:
        async with ny_klient(timeout=TIMEOUT_SEK, transport=_transport) as klient:
            # Ingen gentagelser her (som vagt.send gør): et tryk på "start" må kun sendes én gang.
            svar = await klient.request(metode, url() + sti, json=data, headers={"Authorization": f"Bearer {token}"})
    except httpx.TimeoutException:
        raise HAFejl("Home Assistant svarede ikke inden for 15 sekunder.") from None
    except (httpx.HTTPError, VagtFejl) as fejl:
        raise HAFejl(f"Kunne ikke nå Home Assistant: {_rens(str(fejl), token)}") from None
    if svar.status_code == 401:
        raise HAFejl("Home Assistant afviste tokenet. Lav et nyt og kør: ugeplan-mcp ha-opsaet")
    if svar.status_code >= 400:
        raise HAFejl(f"Home Assistant svarede {svar.status_code}.")
    try:
        return svar.json()
    except ValueError:
        return None


class _UdenOmdirigering(connect):
    def process_redirect(self, exc: Exception) -> Exception:
        return exc  # vagten har tjekket adressen; en omdirigering følges aldrig


async def _ws(besked: dict) -> dict:
    """Én websocket-kommando til Home Assistant (kun dem i WS_SKRIV). Ingen gentagelser."""
    if besked.get("entity_id") not in WS_SKRIV.get(str(besked.get("type")), ()):
        raise HAFejl(f"{besked.get('type')} må ikke bruges herfra.")
    token = hent_token()
    adresse = httpx.URL(url())
    adresse = adresse.copy_with(scheme="wss" if adresse.scheme == "https" else "ws", path="/api/websocket")
    try:
        tjek_ws(adresse)
    except VagtFejl as fejl:
        raise HAFejl(str(fejl)) from None
    if _ws_transport is not None:
        svar = await _ws_transport(besked)
    else:
        try:
            async with asyncio.timeout(TIMEOUT_SEK):
                async with _UdenOmdirigering(str(adresse), max_size=2**20, open_timeout=TIMEOUT_SEK) as ws:
                    await ws.recv()  # auth_required
                    await ws.send(json.dumps({"type": "auth", "access_token": token}))
                    if json.loads(await ws.recv()).get("type") != "auth_ok":
                        raise HAFejl("Home Assistant afviste tokenet. Lav et nyt og kør: ugeplan-mcp ha-opsaet")
                    await ws.send(json.dumps({"id": 1, **besked}))
                    while (svar := json.loads(await ws.recv())).get("id") != 1:
                        pass
        except TimeoutError:
            raise HAFejl("Home Assistant svarede ikke inden for 15 sekunder.") from None
        except (OSError, WebSocketException, ValueError) as fejl:
            raise HAFejl(f"Kunne ikke nå Home Assistant: {_rens(str(fejl), token)}") from None
    if not svar.get("success"):
        raise HAFejl(f"Home Assistant: {(svar.get('error') or {}).get('message', 'ukendt fejl')}")
    return svar


async def tilstand(entitet: str) -> dict:
    if entitet not in LAESER:
        raise HAFejl(f"{entitet} må ikke læses herfra.")
    try:
        return await _kald("GET", f"/api/states/{entitet}")  # type: ignore[return-value]
    except HAFejl as fejl:
        if "404" in str(fejl):
            return {"entity_id": entitet, "state": "unavailable", "attributes": {}}
        raise


async def _service(service: str, entitet: str, **data: object) -> None:
    if entitet not in SKRIV.get(service, ()):
        raise HAFejl(f"{service} på {entitet} må ikke bruges herfra.")
    await _kald("POST", f"/api/services/{service}", {"entity_id": entitet, **data})


async def _tryk(knap: str) -> None:
    if knap not in KNAPPER:
        raise HAFejl(f"{knap} må ikke trykkes herfra.")
    await _service("button/press", knap)


async def _begivenheder(fra: date, til: date) -> list[dict]:
    """Heldagsbegivenhederne i bilens kalender fra og med `fra` til (ikke med) `til`."""
    sti = f"/api/calendars/{KALENDER}?" + urlencode({"start": f"{fra.isoformat()}T00:00:00", "end": f"{til.isoformat()}T00:00:00"})
    try:
        svar = await _kald("GET", sti)
    except HAFejl as fejl:
        if "404" in str(fejl):
            return []
        raise
    return [b for b in (svar or []) if isinstance(b, dict)]  # type: ignore[union-attr]


BEGIVENHED = re.compile(r"^\s*(\d{1,2}):(\d{2})(?:\s+(\d{2,3})\s*%)?")


def er_ingen_afgang(titel: object) -> bool:
    return " ".join(str(titel or "").split()).lower() == INGEN_AFGANG_TITEL.lower()


def _paa_dato(begivenheder: list[dict], dag: date) -> dict | None:
    """Dagens undtagelse: en klar-tid ("07:30 100%") eller "Ingen afgang". Én pr. dag."""
    for b in begivenheder:
        titel = str(b.get("summary", ""))
        if str((b.get("start") or {}).get("date", "")) == dag.isoformat() and (BEGIVENHED.match(titel) or er_ingen_afgang(titel)):
            return b
    return None


# --- handlingerne ----------------------------------------------------------------------


DAGE = ("mandag", "tirsdag", "onsdag", "torsdag", "fredag", "lørdag", "søndag")
INGEN_KOMMENDE = "Ingen planlagte undtagelser"


def _hhmm(t: str) -> str:
    """'06:15:00' -> '06.15'."""
    return t[:5].replace(":", ".")


def naeste_morgen(nu: datetime) -> date:
    """Den morgen, en klar-tid gælder: i morgen fra kl. 6, ellers i dag."""
    return (nu + timedelta(days=1)).date() if nu.hour >= 6 else nu.date()


def _tid(iso: str | None) -> str | None:
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso).astimezone(TIDSZONE).strftime("%H.%M")
    except ValueError:
        return None


def _tal(t: object) -> float | None:
    try:
        return float(t)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _pct(v: float | None) -> str:
    return f"{v:.0f} %" if v is not None else "?"


def dato_tekst(d: date) -> str:
    """date(2026, 12, 5) -> 'lørdag 5/12'."""
    return f"{DAGE[d.weekday()]} {d.day}/{d.month}"


def _hvornaar(dag: date, nu: datetime) -> str:
    if dag == nu.date():
        return "i dag"
    if dag == nu.date() + timedelta(days=1):
        return "i morgen"
    return dato_tekst(dag)


@dataclass
class Status:
    klar: str  # "06.15"
    planlagt_undtagelse: str | None  # kalenderens titel for næste morgen, fx "07:30 100%"
    dag: str  # "fredag"
    sluttid: str | None  # EV Smart Chargings sluttid lige nu
    planlagt: bool
    start: str | None
    stop: str | None
    lader_nu: bool
    tilkoblet: bool | None  # binary_sensor.bil_sat_til_laderen; None = ved ikke
    batteri: float | None
    elpris: float | None
    lader: str  # laderens egen status, fx "Available" eller "unavailable"
    maal: float | None = None  # bil_mal_i_nat, som automatiseringen har sat
    lad_standard: float | None = None
    kommende: str | None = None  # input_text.bil_kommende_undtagelser
    auto_forvarm: bool | None = None
    forvarm_under: float | None = None
    ude: float | None = None
    batteri_fra_bmw: bool = False  # estimatet var unavailable: BMW's tal, kan være gammelt
    ingen_afgang: bool = False  # input_boolean.bil_ingen_afgang er on, eller næste morgen er "Ingen afgang"
    gaest: bool = False  # gæsteladning er i gang (i3'erens plan holder pause)

    def tekst(self) -> str:
        if self.ingen_afgang:
            linjer = [f"Ingen afgang {self.dag} – lader i dagens billigste timer."]
        else:
            hvilken = "undtagelse, kun denne gang" if self.planlagt_undtagelse else f"fast tid {self.dag}"
            linjer = [f"Bilen skal være klar kl. {self.klar} ({hvilken})."]
        if self.maal is not None:
            standard = f" (standard {_pct(self.lad_standard)})" if self.lad_standard is not None and self.lad_standard != self.maal else ""
            linjer.append(f"Mål i nat: {_pct(self.maal)}{standard}.")
        if self.gaest:
            linjer.append("Gæsteladning er i gang: i3'erens plan holder pause, til kablet tages ud.")
        if self.lader_nu:
            linjer.append("Bilen lader nu.")
        elif self.planlagt and self.start and self.stop:
            linjer.append(f"Opladning planlagt {self.start}–{self.stop}.")
        else:
            linjer.append("Ingen opladning planlagt.")
        if self.batteri is not None:
            linjer.append(f"Batteri: {self.batteri:.0f} %" + (" (BMW, kan være gammelt)." if self.batteri_fra_bmw else "."))
        if self.elpris is not None:
            linjer.append(f"Strøm nu: {self.elpris:.2f} kr./kWh".replace(".", ",", 1) + ".")
        lader_nede = self.lader in ("unavailable", "unknown")
        if self.tilkoblet is None:
            linjer.append("Ved ikke, om bilen er sat til (laderen svarer ikke).")
        elif self.tilkoblet:
            linjer.append("Bilen er sat til laderen." + (" Laderen svarer dog ikke Home Assistant lige nu." if lader_nede else ""))
        else:
            linjer.append("Bilen er ikke sat til." + (" Laderen svarer dog ikke Home Assistant lige nu." if lader_nede else ""))
        ude = f" (ude nu {self.ude:.0f} °C)" if self.ude is not None else ""
        if self.auto_forvarm and self.forvarm_under is not None:
            linjer.append(f"Forvarmning: automatisk under {self.forvarm_under:.0f} °C{ude}.")
        elif self.auto_forvarm is False:
            linjer.append(f"Automatisk forvarmning er slået fra{ude}.")
        if self.kommende and self.kommende not in ("unknown", "unavailable") and not self.kommende.startswith(INGEN_KOMMENDE):
            linjer.append(f"Planlagt: {self.kommende}")
        return "\n".join(linjer)


async def status(nu: datetime | None = None) -> Status:
    nu = nu or datetime.now(TIDSZONE)
    dag = naeste_morgen(nu)
    enheder = (FASTE[dag.weekday()], SLUTTID, LADNING, SAT_TIL, BATTERI_ESTIMAT, BATTERI, ELPRIS, LADER, MAAL_I_NAT, LAD_STANDARD, KOMMENDE, AUTO_FORVARM, FORVARM_UNDER, UDE, INGEN_AFGANG, GAEST)
    *navne, begivenheder = await asyncio.gather(*(tilstand(e) for e in enheder), _begivenheder(dag, dag + timedelta(days=1)))
    fast_t, slut, ladning, tilkoblet, estimat, batteri, elpris, lader, maal, standard, kommende, auto, under, ude, ingen, gaest = navne
    b = _paa_dato(begivenheder, dag)
    if b and (m := BEGIVENHED.match(str(b["summary"]))):
        tid = f"{int(m.group(1)):02d}:{m.group(2)}"
    else:
        tid = str(fast_t.get("state", "06:15:00"))
    attr = ladning.get("attributes") or {}
    return Status(
        klar=_hhmm(tid),
        planlagt_undtagelse=str(b["summary"]).strip() if b else None,
        dag=DAGE[dag.weekday()],
        sluttid=slut.get("state") if slut.get("state") not in ("unknown", "unavailable") else None,
        planlagt=bool(attr.get("charging_is_planned")),
        start=_tid(attr.get("charging_start_time")),
        stop=_tid(attr.get("charging_stop_time")),
        lader_nu=ladning.get("state") == "on",
        tilkoblet={"on": True, "off": False}.get(tilkoblet.get("state")),
        batteri=_tal(estimat.get("state")) if _tal(estimat.get("state")) is not None else _tal(batteri.get("state")),
        batteri_fra_bmw=_tal(estimat.get("state")) is None and _tal(batteri.get("state")) is not None,
        elpris=_tal(elpris.get("state")),
        lader=str(lader.get("state")),
        maal=_tal(maal.get("state")),
        lad_standard=_tal(standard.get("state")),
        kommende=str(kommende.get("state")) if kommende.get("state") else None,
        auto_forvarm={"on": True, "off": False}.get(auto.get("state")),
        forvarm_under=_tal(under.get("state")),
        ude=_tal(ude.get("state")),
        ingen_afgang=ingen.get("state") == "on" or bool(b and er_ingen_afgang(b.get("summary"))),
        gaest=gaest.get("state") == "on",
    )


def _tjek_pct(pct: int) -> int:
    if not LAD_MIN <= pct <= LAD_MAX:
        raise HAFejl(f"Ladeniveauet skal være mellem {LAD_MIN} og {LAD_MAX} %.")
    return round(pct / 5) * 5


def _planlaegning(dag: date, nu: datetime) -> str:
    if dag != naeste_morgen(nu):
        return ""
    if 6 <= nu.hour < 18:
        return " Opladningen planlægges kl. 18."
    return " Opladningen planlægges om lidt."


async def _kalender_aendret() -> None:
    """Sig til Home Assistant, at kalenderen er ændret, så planen slår igennem med det samme.
    Fejler det, står undtagelsen der stadig, og automatiseringen tager den ved næste hele time."""
    try:
        await _kald("POST", f"/api/events/{UNDTAGELSE_GEMT}", {})
    except HAFejl as fejl:
        log.warning("Home Assistant fik ikke besked om undtagelsen: %s", fejl)


async def _slet(b: dict) -> None:
    uid = b.get("uid")
    if not uid:
        raise HAFejl("Begivenheden har intet id.")
    await _ws({"type": "calendar/event/delete", "entity_id": KALENDER, "uid": uid})


def _dashboard(b: dict, dag: date, nu: datetime, fejl: HAFejl) -> HAFejl:
    return HAFejl(f"{fejl} Undtagelsen {_hvornaar(dag, nu)} ({b.get('summary')}) står der stadig. Slet den under Planlagte undtagelser på dashboardet.")


def _tjek_dag(dag: date, nu: datetime) -> None:
    if dag < naeste_morgen(nu):
        raise HAFejl(f"{dato_tekst(dag)} er allerede gået." if dag < nu.date() else f"Morgenen {_hvornaar(dag, nu)} er allerede gået.")
    if dag > nu.date() + timedelta(days=366):
        raise HAFejl("Det er mere end et år frem.")


async def _laeg(dag: date, titel: str, nu: datetime) -> str:
    """Læg `titel` som dagens undtagelse. Én pr. dag: en eksisterende slettes først. Giver
    " (erstatter …)" eller ""."""
    erstattet = ""
    if b := _paa_dato(await _begivenheder(dag, dag + timedelta(days=1)), dag):
        try:
            await _slet(b)  # først slet, så der aldrig ligger to; fejler oprettelsen, gælder den faste tid
        except HAFejl as fejl:
            raise _dashboard(b, dag, nu, fejl) from None
        erstattet = f" (erstatter {b.get('summary')})"
    await _service("calendar/create_event", KALENDER, summary=titel, start_date=dag.isoformat(), end_date=(dag + timedelta(days=1)).isoformat())
    await _kalender_aendret()
    return erstattet


async def planlaeg(dag: date, tid: time, pct: int | None = None, nu: datetime | None = None) -> str:
    """Undtagelse en bestemt morgen: en heldagsbegivenhed i bilens kalender. Én pr. dag: en
    eksisterende slettes først."""
    nu = nu or datetime.now(TIDSZONE)
    _tjek_dag(dag, nu)
    pct = _tjek_pct(pct) if pct is not None else None
    titel = f"{tid.hour:02d}:{tid.minute:02d}" + (f" {pct}%" if pct is not None else "")
    erstattet = await _laeg(dag, titel, nu)
    ladet = f", ladet til {pct} %" if pct is not None else ""
    return f"Bilen skal være klar kl. {_hhmm(titel)} {_hvornaar(dag, nu)}{ladet} (kun denne gang){erstattet}." + _planlaegning(dag, nu)


async def ingen_afgang(dag: date, nu: datetime | None = None) -> str:
    """Bilen skal ikke bruges `dag`: "Ingen afgang" i kalenderen (erstatter en klar-tid samme dag).
    Fortrydes med "klar normal" eller en ny tid."""
    nu = nu or datetime.now(TIDSZONE)
    _tjek_dag(dag, nu)
    erstattet = await _laeg(dag, INGEN_AFGANG_TITEL, nu)
    return (
        f"Ingen afgang {_hvornaar(dag, nu)}{erstattet}: bilen lades i dagens billigste timer og forvarmes ikke. "
        f'Skriv "klar normal" eller en tid for at fortryde.' + _planlaegning(dag, nu)
    )


async def saet_klar(tid: time | None, nu: datetime | None = None, pct: int | None = None) -> str:
    """Klar-tid næste morgen (evt. med ladeniveau), eller None for at fjerne undtagelsen igen."""
    nu = nu or datetime.now(TIDSZONE)
    dag = naeste_morgen(nu)
    if tid is not None:
        return await planlaeg(dag, tid, pct, nu)
    b = _paa_dato(await _begivenheder(dag, dag + timedelta(days=1)), dag)
    if b:
        try:
            await _slet(b)
        except HAFejl as fejl:
            raise _dashboard(b, dag, nu, fejl) from None
        await _kalender_aendret()
    s = await status(nu)
    if not b:
        return f"Der er ingen undtagelse {_hvornaar(dag, nu)}. Bilen skal være klar kl. {s.klar} (fast tid {s.dag})."
    return f"Undtagelsen {_hvornaar(dag, nu)} ({b.get('summary')}) er fjernet. Bilen skal være klar kl. {s.klar} (fast tid {s.dag})." + _planlaegning(dag, nu)


async def lad_til(pct: int, kun_i_nat: bool = False, nu: datetime | None = None) -> str:
    """Ladeniveau hver nat, eller kun i nat (undtagelse næste morgen med den tid, der gælder)."""
    nu = nu or datetime.now(TIDSZONE)
    pct = _tjek_pct(pct)
    if not kun_i_nat:
        await _service("input_number/set_value", LAD_STANDARD, value=pct)
        return f"Bilen lades nu til {pct} % hver nat (undtagelser kan sætte andet)."
    s = await status(nu)
    if s.planlagt_undtagelse and er_ingen_afgang(s.planlagt_undtagelse):
        raise HAFejl(f'Der er ingen afgang {_hvornaar(naeste_morgen(nu), nu)}. Skriv en tid med %, fx "klar 7 {pct}%".')
    return await planlaeg(naeste_morgen(nu), datetime.strptime(s.klar, "%H.%M").time(), pct, nu)


async def undtagelser() -> str:
    tekst = str((await tilstand(KOMMENDE)).get("state") or "")
    if not tekst or tekst in ("unknown", "unavailable") or tekst.startswith(INGEN_KOMMENDE):
        return "Ingen planlagte undtagelser. Skriv fx 'klar 5/12 5:30 100%' for at lægge en."
    return f"Planlagte undtagelser: {tekst}"


async def forvarm() -> str:
    await _service("input_boolean/turn_on", FORVARM_NU)
    return "Forvarmningen er sendt til bilen. Den slukker selv igen."


async def auto_forvarmning(til: bool) -> str:
    await _service("input_boolean/turn_on" if til else "input_boolean/turn_off", AUTO_FORVARM)
    if not til:
        return "Automatisk forvarmning er slået fra."
    under = _tal((await tilstand(FORVARM_UNDER)).get("state"))
    return "Automatisk forvarmning er slået til" + (f" (under {under:.0f} °C)." if under is not None else ".")


async def forvarm_under(grader: int) -> str:
    if not FORVARM_MIN <= grader <= FORVARM_MAX:
        raise HAFejl(f"Grænsen skal være mellem {FORVARM_MIN} og {FORVARM_MAX} °C.")
    await _service("input_number/set_value", FORVARM_UNDER, value=grader)
    return f"Bilen forvarmes automatisk, når det er under {grader} °C."


# --- opladningsforbrug (kun læsning) ---------------------------------------------------------


def _komma(v: float, dec: int) -> str:
    return f"{v:,.{dec}f}".replace(",", " ").replace(".", ",")


@dataclass
class Periode:
    navn: str
    kwh: float | None
    kr: float | None
    co2: float | None  # kg

    @property
    def kr_pr_kwh(self) -> float | None:
        return self.kr / self.kwh if self.kr is not None and self.kwh else None

    def linje(self) -> str:
        dele = [
            f"{_komma(self.kwh, 1)} kWh" if self.kwh is not None else "? kWh",
            f"{_komma(self.kr, 2)} kr." if self.kr is not None else "? kr.",
            f"{_komma(self.co2, 2)} kg CO2" if self.co2 is not None else "? kg CO2",
        ]
        if (p := self.kr_pr_kwh) is not None:
            dele.append(f"{_komma(p, 2)} kr./kWh")
        return f"{self.navn}: " + " · ".join(dele)


@dataclass
class Forbrug:
    perioder: list[Periode]
    elpris: float | None  # kr./kWh nu
    co2_nu: float | None  # g/kWh nu
    billigst: tuple[str, float] | None  # ("03.00", 2,05): billigste kommende time
    snit: float | None  # gennemsnit af de kommende timer, der kendes
    i_gaar: Periode | None = None  # last_period af i-dag-sensorerne, hvis de blev nulstillet kl. 00.00
    sidste_maaned: Periode | None = None  # last_period af måneds-sensorerne, hvis nulstillet d. 1.

    def periode(self, navn: str) -> Periode | None:
        return next((p for p in self.perioder if p.navn == navn), None)

    def vurdering(self) -> str | None:
        if self.elpris is None or self.snit is None:
            return None
        return "billigt" if self.elpris <= self.snit * 0.9 else "dyrt" if self.elpris >= self.snit * 1.1 else "middel"

    def __post_init__(self) -> None:
        self.kr_pr_kwh = {p.navn: p.kr_pr_kwh for p in self.perioder}

    def tekst(self) -> str:
        linjer = [f"Opladning (talt fra {FORBRUG_FRA}):"] + [p.linje() for p in self.perioder]
        if self.elpris is not None:
            nu = f"Strøm nu: {_komma(self.elpris, 2)} kr./kWh"
            if self.co2_nu is not None:
                nu += f", {self.co2_nu:.0f} g CO2/kWh"
            linjer += ["", nu + "."]
            if self.billigst and (vurdering := self.vurdering()):
                tid, pris = self.billigst
                linjer.append(f"Det er {vurdering} lige nu. Billigste kommende time: kl. {tid} ({_komma(pris, 2)} kr./kWh); snit {_komma(self.snit, 2)}.")
        return "\n".join(linjer)


def _kommende(attr: dict, nu: datetime) -> list[tuple[datetime, float]]:
    ud = []
    for t in list(attr.get("raw_today") or []) + list(attr.get("raw_tomorrow") or []):
        try:
            tid, pris = datetime.fromisoformat(str(t["hour"])).astimezone(TIDSZONE), float(t["price"])
        except (KeyError, TypeError, ValueError):
            continue
        if tid + timedelta(hours=1) > nu:
            ud.append((tid, pris))
    return ud


async def forbrug(nu: datetime | None = None) -> Forbrug:
    """Opladningens kWh, kr. og CO2 pr. periode, og strømmen nu og de kommende timer."""
    nu = nu or datetime.now(TIDSZONE)
    enheder = [e for _, *tre in FORBRUG for e in tre]
    *vaerdier, pris, co2 = await asyncio.gather(*(tilstand(e) for e in (*enheder, ELPRIS, ELPRIS_CO2)))
    tal = [_tal(v.get("state")) for v in vaerdier]
    perioder = [Periode(navn, *tal[i * 3 : i * 3 + 3]) for i, (navn, *_) in enumerate(FORBRUG)]
    attr = {e: v.get("attributes") or {} for e, v in zip(enheder, vaerdier, strict=True)}
    midnat = datetime.combine(nu.date(), time(0), TIDSZONE)
    den_1 = midnat.replace(day=1)
    i_gaar = _forrige("I går", [e for n, *t in FORBRUG if n == "I dag" for e in t], attr, midnat)
    sidste_maaned = _forrige("Sidste måned", [e for n, *t in FORBRUG if n == "Denne måned" for e in t], attr, den_1)
    kommende = _kommende(pris.get("attributes") or {}, nu)
    billigst = min(kommende, key=lambda x: x[1]) if kommende else None
    return Forbrug(
        perioder=perioder,
        elpris=_tal(pris.get("state")),
        co2_nu=_tal(co2.get("state")),
        billigst=(billigst[0].strftime("%H.%M"), billigst[1]) if billigst else None,
        snit=sum(p for _, p in kommende) / len(kommende) if kommende else None,
        i_gaar=i_gaar,
        sidste_maaned=sidste_maaned,
    )


def _forrige(navn: str, enheder: list[str], attr: dict[str, dict], graense: datetime) -> Periode | None:
    """last_period, men kun hvis måleren blev nulstillet netop ved `graense` (ellers dækker den
    ikke hele perioden, fx første døgn efter oprettelsen)."""
    tal = []
    for e in enheder:
        a = attr.get(e, {})
        try:
            nulstillet = datetime.fromisoformat(str(a.get("last_reset"))).astimezone(TIDSZONE)
        except ValueError:
            return None
        if abs((nulstillet - graense).total_seconds()) > 120:
            return None
        tal.append(_tal(a.get("last_period")))
    return Periode(navn, *tal)


# Perioder, som en besked kan spørge om (ha_besked.forbrug_periode), og hvordan de slås op.
NAVNE = {
    "sidste": "Sidste opladning", "24t": "Seneste 24 t", "7dage": "Seneste 7 dage", "i_dag": "I dag",
    "maaned": "Denne måned", "aar": "I år", "i_alt": "I alt",
}  # fmt: skip


def _saetning(etiket: str, p: Periode | None) -> str:
    if p is None or p.kwh is None:
        return f"Jeg kan ikke se forbruget for {etiket.lower()} lige nu."
    if p.kwh == 0:
        return f"{etiket} er der ikke ladet."
    dele = f"{_komma(p.kwh, 1)} kWh"
    if p.kr is not None:
        dele += f" for {_komma(p.kr, 2)} kr."
        if (k := p.kr_pr_kwh) is not None:
            dele += f" ({_komma(k, 2)} kr./kWh)"
    if p.co2 is not None:
        dele += f", {_komma(p.co2, 2)} kg CO2"
    return f"{etiket} er der ladet {dele}."


AELDRE = f"Jeg har kun tal for opladningen fra {FORBRUG_FRA}, så den periode kan jeg ikke svare på."


async def forbrug_svar(periode: str, etiket: str, nu: datetime | None = None) -> str:
    """Én kort sætning om én periode. `periode` fra ha_besked.forbrug_periode."""
    nu = nu or datetime.now(TIDSZONE)
    if periode == "aeldre":
        return AELDRE
    f = await forbrug(nu)
    if periode == "nu":
        if f.elpris is None:
            return "Jeg kan ikke se strømprisen lige nu."
        svar = f"Strøm nu: {_komma(f.elpris, 2)} kr./kWh"
        if v := f.vurdering():
            svar += f", det er {v}"
        if f.billigst:
            svar += f". Billigste kommende time er kl. {f.billigst[0]} ({_komma(f.billigst[1], 2)} kr./kWh)"
        return svar + "."
    if periode == "nat":  # "i nat"/"i morges", kun kl. 6-18: seneste 24 t, ellers i dag
        p = f.periode("Seneste 24 t")
        if p is None or not p.kwh:
            p = f.periode("I dag")
        return _saetning(etiket, p)
    if periode == "i_gaar":
        return _saetning(etiket, f.i_gaar) if f.i_gaar else (AELDRE if nu.date() - timedelta(days=1) < FORBRUG_START else _ukendt(etiket))
    if periode == "sidste_maaned":
        if f.sidste_maaned:
            return _saetning(etiket, f.sidste_maaned)
        forrige = (nu.date().replace(day=1) - timedelta(days=1)).replace(day=1)
        return AELDRE if forrige < FORBRUG_START.replace(day=1) else _ukendt(etiket)
    return _saetning(etiket, f.periode(NAVNE[periode]))


def _ukendt(etiket: str) -> str:
    return f"Home Assistant har ikke et sikkert tal for {etiket.lower()}. Spørg fx om denne måned eller de seneste 7 dage."


async def oplad(start: bool) -> str:
    await _tryk(START if start else STOP)
    if start:
        return "Opladningen er sendt til laderen. Den kan være et minut om at starte. Skriv 'stop opladning' for at stoppe."
    return "Stop er sendt til laderen. Den kan være et minut om at stoppe."


async def gaesteladning(start: bool) -> str:
    """Gæsteladning til eller fra. Resten (pause i EV Smart Charging, start/stop af laderen, kWh og
    kr., besked i HA-appen) laver Home Assistant selv."""
    til, kwh, kr = await asyncio.gather(tilstand(GAEST), tilstand(GAEST_KWH), tilstand(GAEST_KR))
    i_gang = til.get("state") == "on"
    hidtil = f"{_komma(_tal(kwh.get('state')) or 0, 1)} kWh, {_komma(_tal(kr.get('state')) or 0, 0)} kr."
    if start:
        if i_gang:
            return f"Gæsteladning er allerede i gang ({hidtil} indtil nu). Skriv 'stop gæst' for at stoppe."
        await _service("input_boolean/turn_on", GAEST)
        return (
            "Gæsteladning er startet: laderen lader straks, uanset strømpris, og i3'erens plan holder pause. "
            "Den kan være et minut om at starte og slår sig selv fra, når kablet har været ude i 1 minut. "
            "Skriv 'stop gæst' for at stoppe."
        )
    if not i_gang:
        return "Gæsteladning er ikke i gang."
    await _service("input_boolean/turn_off", GAEST)
    return f"Gæsteladning er stoppet ({hidtil} indtil nu; laderens sidste kvarter kommer med i beskeden i HA-appen). i3'erens plan kører igen."
