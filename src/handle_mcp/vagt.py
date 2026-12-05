"""Vagten: den eneste vej ud på nettet.

Hvert eneste HTTP-kald i ugeplan-mcp går gennem en klient fra `ny_klient()`. Inden kaldet
sendes, tjekker vagten to ting:

1. At adressen hører til en af de få værter, vi kender (butikkerne og deres login/søgning).
   Alt andet afvises. Så kan dit login aldrig ende et ukendt sted, heller ikke ved en fejl.
2. At stien ikke indeholder ord for bestilling, betaling eller ændring af levering.
   ugeplan-mcp må kun læse og ændre antal i kurven. Mennesket betaler altid selv.

Undtagelse: jeres egen Home Assistant på hjemmenettet, kun til bilen og varmepumpen (se HA_STIER og ha.py).

Vagten er bevidst dum og streng: hellere et kald for meget afvist end et for lidt.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import re

import httpx

log = logging.getLogger(__name__)

TILLADTE_VAERTER = {
    "www.nemlig.com",  # nemlig: login, kurv, leveringstider, ordrer
    "webapi.prod.knl.nemlig.it",  # nemlig: søgning, tilbud, opskrifter
    "accounts.eu1.gigya.com",  # BilkaToGo: login (Salling Groups login-tjeneste)
    "api.bilkatogo.dk",  # BilkaToGo: kurv, leveringstider, ordrer
    "f9vbjlr1bk-dsn.algolia.net",  # BilkaToGo: produktsøgning
    "api.telegram.org",  # jeres egen Telegram-bot: ugeplan og OK (telegram.py)
    # opskriftssider, I stoler på (opskrifter_web.py). Kun læsning af offentlige opskrifter.
    "www.valdemarsro.dk", "valdemarsro.dk", "www.arla.dk", "arla.dk", "www.dr.dk", "dr.dk",
    "madensverden.dk", "www.madensverden.dk", "www.hellofresh.dk", "hellofresh.dk",
    "www.aarstiderne.com", "aarstiderne.com", "www.madbanditten.dk", "madbanditten.dk",
    "www.gourministeriet.dk", "gourministeriet.dk",
}  # fmt: skip

# Små bogstaver. Står et af ordene i stien, sendes kaldet aldrig.
FORBUDTE_ORD = (
    "placeorder",
    "checkout",
    "payment",
    "creditcard",
    "pay/",
    "setdeliveryaddress",
    "setdeliverydate",
    "updatedeliverytime",
    "tryupdatedeliverytime",
    "emptycart",
    "clearbasket",
    "deletebasket",
    "addrecipe",
)


class VagtFejl(Exception):
    """Et kald, vagten ikke vil sende."""


# Jeres egen Home Assistant (ha.py): kun på hjemmenettet, kun den adresse, der er sat op, og kun
# disse stier. Hvilke enheder der må læses og trykkes, tjekker ha.py.
HA_STIER = re.compile(
    r"^/api/(?:states/[a-z_]+\.[a-z0-9_]+|calendars/calendar\.[a-z0-9_]+"
    r"|services/(?:input_boolean/turn_on|input_boolean/turn_off"
    r"|input_number/set_value|calendar/create_event|button/press"
    r"|climate/set_hvac_mode|climate/set_temperature|climate/set_fan_mode|climate/set_preset_mode"
    r"|script/turn_on|timer/finish))$"
)  # hvilke enheder hver service må bruges på, står i ha.SKRIV (og ha.WS_SKRIV for websocket)


def _lokal_vaert(vaert: str) -> bool:
    if vaert.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(vaert)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback


def _ha_vaert() -> str | None:
    from handle_mcp import ha  # sent: ha.py bruger selv vagten

    try:
        return ha.vaert()
    except Exception:  # noqa: BLE001  i tvivl: ingen Home Assistant
        return None


def tjek_url(url: httpx.URL) -> None:
    vaert = url.host
    if vaert == "queue-it.net" or vaert.endswith(".queue-it.net"):
        raise VagtFejl("Butikken har kø på hjemmesiden lige nu (queue-it). Prøv igen om lidt.")
    if vaert not in TILLADTE_VAERTER and _lokal_vaert(vaert) and vaert == _ha_vaert():
        if not HA_STIER.match(url.path):
            raise VagtFejl(f"Afvist: {url.path} i Home Assistant er ikke tilladt.")
        return
    if vaert not in TILLADTE_VAERTER:
        raise VagtFejl(f"Afvist: {vaert} er ikke en kendt butiksadresse.")
    sti = url.path.lower()
    for ord_ in FORBUDTE_ORD:
        if ord_ in sti:
            raise VagtFejl(f"Afvist: ugeplan-mcp må aldrig kalde '{ord_}'.")


async def _foer_kald(request: httpx.Request) -> None:
    tjek_url(request.url)


def tjek_ws(url: httpx.URL) -> None:
    """Websocket kun til jeres egen Home Assistant på hjemmenettet, kun /api/websocket.
    Hvilke kommandoer der må sendes, står i ha.WS_SKRIV."""
    vaert = url.host
    if url.scheme not in ("ws", "wss") or url.path != "/api/websocket" or not (_lokal_vaert(vaert) and vaert == _ha_vaert()):
        raise VagtFejl(f"Afvist: websocket til {vaert}{url.path} er ikke tilladt.")


def ny_klient(timeout: float = 20, transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    """En HTTP-klient med vagten indbygget. Den følger også omdirigeringer, og vagten tjekker
    hver af dem, så en omdirigering til en fremmed adresse bliver også stoppet.
    `transport` bruges kun i testene til at lade som om, vi er butikken."""
    return httpx.AsyncClient(
        timeout=timeout,
        transport=transport,
        follow_redirects=True,
        event_hooks={"request": [_foer_kald]},
        headers={"User-Agent": "Mozilla/5.0 (handle-mcp)"},
    )


GENTAG_STATUS = {429, 500, 502, 503, 504}


async def send(klient: httpx.AsyncClient, metode: str, url: str, **kw) -> httpx.Response:
    """Ét kald. Prøver op til 3 gange ved netværksfejl, 429 og 5xx, med pause imellem.
    Vær flink ved butikkerne: ingen hurtige gentagelser."""
    for forsoeg in range(3):
        try:
            svar = await klient.request(metode, url, **kw)
        except (httpx.TimeoutException, httpx.NetworkError):
            if forsoeg == 2:
                raise
        else:
            if svar.status_code not in GENTAG_STATUS or forsoeg == 2:
                return svar
        await asyncio.sleep(1.5 * (forsoeg + 1))
    raise AssertionError("nås ikke")
