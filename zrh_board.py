#!/usr/bin/env python3
"""Show Zurich (LSZH) landings and takeoffs on a Vestaboard Note (3x15).

Data: adsb.fi / adsb.lol (live ADS-B, no key), Zurich Airport flight list, adsbdb.com, aviationweather.gov.
Output: Vestaboard Cloud Read/Write API, Local API, or terminal (dry run).

Env:
  VB_TOKEN       Cloud Read/Write API token (web.vestaboard.com > API)
  VB_LOCAL_KEY   Local API key (alternative to VB_TOKEN)
  VB_HOST        Local API host, default vestaboard.local
  RUNWAYS        Runway ends to show, default "14,32". "all" for every runway.
  DRY_RUN        1 = print to terminal only (default if no token/key set)
  MIN_SEND_S     Minimum seconds between board updates, default 20

Settings are also read from a .env file next to the script or executable.
"""

import json
import math
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

# Script folder, or the folder of the .exe / binary when built with PyInstaller.
# Bundled read-only data lives in sys._MEIPASS for a PyInstaller build.
FROZEN = getattr(sys, "frozen", False)
APP_DIR = os.path.dirname(sys.executable) if FROZEN else os.path.dirname(os.path.abspath(__file__))
BUNDLE_DIR = getattr(sys, "_MEIPASS", APP_DIR)


def load_dotenv(path):
    """Read KEY=VALUE lines from .env. Variables already set in the environment win."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_dotenv(os.path.join(APP_DIR, ".env"))

TZ = ZoneInfo("Europe/Zurich")
ZRH = (47.458, 8.548)
POLL_S = 10  # adsb.lol answers 429 at 5 s
RADIUS_NM = 15
ALT_MAX_FT = 5000
USER_AGENT = "zrh-vestaboard/0.1"

# Runway thresholds (OurAirports): end -> (lat, lon, heading_true)
RUNWAY_PAIRS = [
    (("10", 47.458900, 8.537470, 96), ("28", 47.456600, 8.570450, 276)),
    (("14", 47.483101, 8.534730, 137), ("32", 47.461300, 8.564460, 317)),
    (("16", 47.475601, 8.535950, 155), ("34", 47.445400, 8.556730, 335)),
]

# Vestaboard character codes
CODES = {" ": 0, "!": 37, "@": 38, "#": 39, "$": 40, "(": 41, ")": 42, "-": 44,
         "+": 46, "&": 47, "=": 48, ";": 49, ":": 50, "'": 52, '"': 53, "%": 54,
         ",": 55, ".": 56, "/": 59, "?": 60, "°": 62}
CODES.update({chr(ord("A") + i): 1 + i for i in range(26)})
CODES.update({str(d): 26 + d for d in range(1, 10)})
CODES["0"] = 36
RED, ORANGE, YELLOW, GREEN, BLUE, VIOLET, WHITE = 63, 64, 65, 66, 67, 68, 69


def to_xy(lat, lon):
    """Metres east/north of ZRH reference point."""
    x = (lon - ZRH[1]) * math.cos(math.radians(ZRH[0])) * 111320
    y = (lat - ZRH[0]) * 110540
    return x, y


def angle_diff(a, b):
    return abs((a - b + 180) % 360 - 180)


class RunwayEnd:
    def __init__(self, end, far_end):
        self.name, lat, lon, self.hdg = end
        _, flat, flon, _ = far_end
        self.thr = to_xy(lat, lon)
        self.far = to_xy(flat, flon)
        h = math.radians(self.hdg)
        self.ux, self.uy = math.sin(h), math.cos(h)  # unit vector along heading

    def local(self, x, y, origin):
        """(along, cross) in metres relative to origin, along = runway heading."""
        dx, dy = x - origin[0], y - origin[1]
        return dx * self.ux + dy * self.uy, abs(dx * self.uy - dy * self.ux)

    def landing(self, x, y, track, alt, rate):
        along, cross = self.local(x, y, self.thr)
        return (-9000 < along < 1500 and cross < 700 and angle_diff(track, self.hdg) < 20
                and alt < 4500 and rate <= 200)

    def departure(self, x, y, track, alt, rate):
        along, cross = self.local(x, y, self.far)
        return (-1500 < along < 7000 and cross < 900 and angle_diff(track, self.hdg) < 25
                and alt < 5000 and rate > 300)


RUNWAY_ENDS = []
for a, b in RUNWAY_PAIRS:
    RUNWAY_ENDS += [RunwayEnd(a, b), RunwayEnd(b, a)]


def _ssl_context():
    """System certificates plus the certifi bundle, if installed.

    Windows only fetches missing root certificates (e.g. Amazon Root CA 1 for
    cloud.vestaboard.com) on demand for its own programs, not for Python.
    The executables bundle certifi so verification works on a fresh PC.
    """
    ctx = ssl.create_default_context()
    try:
        import certifi
        ctx.load_verify_locations(certifi.where())
    except ImportError:
        pass
    return ctx


SSL_CONTEXT = _ssl_context()


def http_json(url, data=None, headers=None, method=None, timeout=10):
    h = {"User-Agent": USER_AGENT, **(headers or {})}
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=h, method=method)
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CONTEXT) as r:
        raw = r.read()
        return json.loads(raw) if raw else None


# Live ADS-B sources, same readsb JSON format. adsb.fi first (1 request/s, no daily cap);
# adsb.lol allows only 500 requests per IP per day, so it is the fallback.
ADSB_SOURCES = [
    ("adsb.fi", f"https://opendata.adsb.fi/api/v2/lat/{ZRH[0]}/lon/{ZRH[1]}/dist/{RADIUS_NM}", "aircraft"),
    ("adsb.lol", f"https://api.adsb.lol/v2/point/{ZRH[0]}/{ZRH[1]}/{RADIUS_NM}", "ac"),
]


def fetch_aircraft():
    """Aircraft near ZRH from the first source that answers. Raises the last error if all fail."""
    error = None
    for name, url, key in ADSB_SOURCES:
        try:
            return http_json(url).get(key) or []
        except Exception as e:
            print(f"{name} failed: {e}", flush=True)
            error = e
    raise error


_route_cache = {}

# Manual ICAO callsign -> real IATA flight number, for callsigns adsbdb cannot map (e.g. BEL1GG -> SN2735)
# Learned entries are written next to the script / executable; a build starts from the bundled copy.
_FLIGHT_NO_FILE = os.path.join(APP_DIR, "flight_numbers.json")
_flight_no_src = _FLIGHT_NO_FILE if os.path.exists(_FLIGHT_NO_FILE) else os.path.join(BUNDLE_DIR, "flight_numbers.json")
FLIGHT_NUMBERS = json.load(open(_flight_no_src)) if os.path.exists(_flight_no_src) else {}


def flight_number(callsign, airline_iata):
    """Passenger flight number where it can be derived, else the ICAO callsign.

    1. Manual table (flight_numbers.json), e.g. BEL1GG -> SN2735.
    2. Airline callsign with digits only: SWR287 -> LX287.
    3. Alphanumeric airline callsign (BEL1GG) or private/GA flight: ICAO callsign.
    """
    if callsign in FLIGHT_NUMBERS:
        return FLIGHT_NUMBERS[callsign]
    suffix = callsign[3:]
    if airline_iata and suffix.isdigit():
        return f"{airline_iata}{int(suffix)}"
    return callsign


def lookup_route(callsign):
    """Return (origin_iata, dest_iata, display_id). Unknown route parts are None."""
    if not callsign:
        return None, None, None
    if callsign not in _route_cache:
        try:
            r = http_json(f"https://api.adsbdb.com/v0/callsign/{callsign}")
            fr = r["response"]["flightroute"]
            airline = fr.get("airline") or {}
            _route_cache[callsign] = (fr["origin"]["iata_code"], fr["destination"]["iata_code"],
                                      airline.get("iata"))
        except Exception:
            _route_cache[callsign] = (None, None, None)
    origin, dest, airline_iata = _route_cache[callsign]
    return origin, dest, flight_number(callsign, airline_iata)


_AIRPORTS_FILE = os.path.join(BUNDLE_DIR, "airports_icao_iata.json")
ICAO_TO_IATA = json.load(open(_AIRPORTS_FILE)) if os.path.exists(_AIRPORTS_FILE) else {}


def iata_airport(code):
    """OEJN -> JED. Codes without an IATA equivalent (small airfields) stay as they are."""
    return ICAO_TO_IATA.get(code, code) if code else code


ZRH_FLIGHTS_URL = "https://flightdata.flughafen-zuerich.ch/flights"
SCHEDULE_REFRESH_S = 600
_schedule = {"t": 0.0, "flights": []}


def zrh_schedule():
    """Zurich Airport flight list (flight number, registration, times), refreshed every 10 min."""
    if time.time() - _schedule["t"] > SCHEDULE_REFRESH_S:
        try:
            _schedule["flights"] = http_json(ZRH_FLIGHTS_URL, timeout=30)
        except Exception as e:
            print(f"schedule fetch failed: {e}", flush=True)
        _schedule["t"] = time.time()
    return _schedule["flights"]


def _parse_time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() if value else None


def match_schedule(reg, kind, when):
    """Find the ZRH flight for registration and movement kind closest to `when` (epoch s).

    Returns the flight list entry (dict) or None.
    """
    if not reg:
        return None
    reg = reg.replace("-", "").upper()
    ftype = "A" if kind == "LDG" else "D"
    best, best_dt = None, 90 * 60
    # An aircraft lands or departs only once per flight: skip entries that are already done.
    # ATA = touchdown; ATD = off-block, takeoff follows within about an hour.
    done_key, done_age = ("ATA", 10 * 60) if ftype == "A" else ("ATD", 60 * 60)
    for f in zrh_schedule():
        if f.get("flightType") != ftype or (f.get("REG") or "").upper() != reg:
            continue
        done = _parse_time(f.get(done_key))
        if done is not None and done < when - done_age:
            continue
        keys = ("ATA", "ETA", "STA") if ftype == "A" else ("ATD", "ETD", "STD")
        t = next((_parse_time(f[k]) for k in keys if f.get(k)), None)
        if t is not None and abs(t - when) < best_dt:
            best, best_dt = f, abs(t - when)
    return best


def sched_number(f):
    return f"{f['FLC']}{f['FLN'].lstrip('0') or '0'}"


def sched_times(f, eta=None):
    """Third board row: 'STA1820 ETA1806' (arrival) or 'STD0620 ETD0635' (departure), local time.

    Without an estimate: 'STD2055 ATD2057' (actual time) or 'STD2055 ETD2055' (on time).
    `eta` (datetime) overrides the airport's ETA, which is often outdated on final approach.
    """
    a = "A" if f.get("flightType") == "A" else "D"

    def hhmm(key):
        t = f.get(key)
        return datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(TZ).strftime("%H%M") if t else "----"

    # The airport only sets ETx when it differs from schedule. Fall back to the actual time
    # (ATD = off-block, ATA = touchdown), then to the scheduled time (on time).
    if a == "A" and eta is not None:
        second = f"ETA{eta.astimezone(TZ):%H%M}"
    elif f.get("ET" + a):
        second = f"ET{a}{hhmm('ET' + a)}"
    elif f.get("AT" + a):
        second = f"AT{a}{hhmm('AT' + a)}"
    else:
        second = f"ET{a}{hhmm('ST' + a)}"
    return f"ST{a}{hhmm('ST' + a)} {second}"


def remember_flight_number(callsign, number):
    """Persist callsign -> flight number so it works even when the schedule is unavailable."""
    if callsign and number and FLIGHT_NUMBERS.get(callsign) != number:
        FLIGHT_NUMBERS[callsign] = number
        with open(_FLIGHT_NO_FILE, "w") as f:
            json.dump(FLIGHT_NUMBERS, f, indent=1, sort_keys=True)


def classify(ac, ends):
    alt = ac.get("alt_baro")
    if not isinstance(alt, (int, float)) or alt > ALT_MAX_FT:
        return None
    lat, lon, track = ac.get("lat"), ac.get("lon"), ac.get("track")
    if lat is None or lon is None or track is None:
        return None
    rate = ac.get("baro_rate", ac.get("geom_rate", 0)) or 0
    x, y = to_xy(lat, lon)
    # 14 and 16 approaches overlap NW of the field: take the match with the closest heading
    hits = [(angle_diff(track, rw.hdg), kind, rw.name) for rw in ends
            for kind, test in (("LDG", rw.landing), ("DEP", rw.departure)) if test(x, y, track, alt, rate)]
    if not hits:
        return None
    _, kind, name = min(hits)
    return kind, name


def render(ev):
    """Build 3x15 character grid for one event."""
    kind, rwy, ac, when = ev["kind"], ev["rwy"], ev["ac"], ev["time"]
    callsign = (ac.get("flight") or ac.get("r") or ac.get("hex", "")).strip()[:8]
    actype = (ac.get("t") or "").strip()[:4]
    origin, dest, iata = lookup_route(callsign)
    sched = match_schedule(ac.get("r"), kind, when.timestamp())
    if sched:
        # Non-commercial entries (Rega, business jets) carry placeholder numbers such as ZRH006: keep the callsign
        if sched.get("isCommercial"):
            iata = sched_number(sched)
            remember_flight_number(callsign, iata)
        else:
            iata = callsign
        if kind == "LDG":
            origin = iata_airport(sched.get("POR")) or origin
        else:
            dest = iata_airport(sched.get("PDS")) or dest
    callsign = iata or callsign
    if kind == "LDG":
        line2 = f"{actype} FROM {origin}" if origin else actype
    else:
        line2 = f"{actype} TO {dest}" if dest else actype
    alt = int(ac.get("alt_baro", 0))
    line1 = f"{kind}{rwy} {callsign}"
    # Landing is detected up to 9 km before the threshold, about 2 minutes before touchdown
    eta = when + timedelta(minutes=2) if kind == "LDG" else None
    line3 = sched_times(sched, eta) if sched else f"{when:%H:%M} {alt}FT"

    def row(text, lead=None):
        cells = [CODES.get(c, 0) for c in text.upper()]
        if lead is not None:
            cells = [lead] + cells
        return (cells + [0] * 15)[:15]

    color = GREEN if kind == "LDG" else RED
    grid = [row(line1, color), row(line2), row(line3)]
    return grid, [line1, line2, line3]


def send(grid, lines, tile=True):
    token, local_key = os.getenv("VB_TOKEN"), os.getenv("VB_LOCAL_KEY")
    dry = os.getenv("DRY_RUN", "0") == "1" or not (token or local_key)
    border = "+" + "-" * 16 + "+"
    print(border)
    for i, ln in enumerate(lines):
        lead = "#" if i == 0 and tile else ""
        print("|" + (lead + ln).ljust(16)[:16] + "|")
    print(border, flush=True)
    if dry:
        return
    try:
        if token:
            http_json("https://cloud.vestaboard.com/", {"characters": grid},
                      {"X-Vestaboard-Token": token}, method="POST")
        else:
            host = os.getenv("VB_HOST", "vestaboard.local")
            http_json(f"http://{host}:7000/local-api/message", grid,
                      {"X-Vestaboard-Local-Api-Key": local_key}, method="POST")
    except urllib.error.HTTPError as e:
        if e.code == 409:
            print("board already shows this message", flush=True)
        else:
            print(f"send failed: {e}", flush=True)
    except Exception as e:
        print(f"send failed: {e}", flush=True)


# Night curfew at ZRH: no regular movements between 23:30 and 06:00
NIGHT_START, NIGHT_END = (23, 30), (6, 0)
NIGHT_LINES = ["LEIDER BIS 0600", "KEIN FLUGLAERM", "SAVE THE PLANET"]


def is_night(dt):
    hm = (dt.hour, dt.minute)
    return hm >= NIGHT_START or hm < NIGHT_END


def text_row(text, lead=None):
    cells = [CODES.get(c, 0) for c in text.upper()]
    if lead is not None:
        cells = [lead] + cells
    return (cells + [0] * 15)[:15]


# METAR slot: LSZH METARs are issued at :20 and :50, shown at :25 and :55 for 2 minutes
METAR_URL = "https://aviationweather.gov/api/data/metar?ids=LSZH&format=json"
METAR_MINUTES = (25, 26, 55, 56)
CATEGORY_TILE = {"VFR": GREEN, "MVFR": BLUE, "IFR": RED, "LIFR": VIOLET}
_WX = re.compile(r"^(-|\+|VC)?(MI|BC|PR|DR|BL|SH|TS|FZ)?(DZ|RA|SN|SG|IC|PL|GR|GS|UP|BR|FG|FU|VA|DU|SA|HZ|PO|SQ|FC|SS|DS)*$")
_CLOUD = re.compile(r"^((FEW|SCT|BKN|OVC)\d{3}(CB|TCU)?|VV\d{3}|NSC|NCD|SKC|CLR)$")


def render_metar(m):
    """Aviation style, e.g. '■LSZH 1950 LIFR' / '36003KT 0600M' / 'FG VV002 Q1014'."""
    tokens = m["rawOb"].split()
    for stop in ("TEMPO", "BECMG", "NOSIG", "RMK"):
        if stop in tokens:
            tokens = tokens[:tokens.index(stop)]
    obs = next((t for t in tokens if re.fullmatch(r"\d{6}Z", t)), "000000Z")
    wind = next((t for t in tokens if re.fullmatch(r"(\d{3}|VRB)\d{2,3}(G\d{2,3})?KT", t)), "")
    if "CAVOK" in tokens:
        vis = "CAVOK"
    else:
        v = next((t for t in tokens[2:] if re.fullmatch(r"\d{4}", t)), "")
        vis = "10KM" if v == "9999" else (f"{v}M" if v else "")
    wx = next((t for t in tokens[2:] if t != "CAVOK" and t not in ("NSW",) and _WX.fullmatch(t)
               and not t.isdigit() and len(t) >= 2), "")
    clouds = [t for t in tokens if _CLOUD.fullmatch(t)]
    ceiling = next((c for c in clouds if c[:3] in ("BKN", "OVC") or c.startswith("VV")), clouds[0] if clouds else "")
    qnh = next((t for t in tokens if re.fullmatch(r"Q\d{4}", t)), "")

    cat = m.get("fltCat") or ""
    line1 = f"LSZH {obs[2:6]} {cat}".strip()
    line2 = f"{wind} {vis}".strip()
    temp = next((t for t in tokens if re.fullmatch(r"M?\d{2}/M?\d{2}", t)), "")
    parts = [p for p in (wx, ceiling, qnh) if p]
    if not wx and not ceiling and temp:
        parts.insert(0, temp)  # CAVOK etc.: show temperature/dewpoint instead
    if len(" ".join(parts)) > 15 and wx[:1] in "-+":
        parts[0] = wx[1:]  # -RA BKN012 Q1003 -> RA BKN012 Q1003
    while len(" ".join(parts)) > 15 and len(parts) > 1:
        parts.pop()  # weather matters most (TS, FG): drop QNH first, then cloud
    line3 = " ".join(parts)
    grid = [text_row(line1, CATEGORY_TILE.get(cat, WHITE)), text_row(line2), text_row(line3)]
    return grid, [line1, line2, line3]


def fetch_metar():
    data = http_json(METAR_URL)
    return data[0] if data else None


def main():
    want = os.getenv("RUNWAYS", "14,32")
    ends = RUNWAY_ENDS if want == "all" else [r for r in RUNWAY_ENDS if r.name in want.split(",")]
    min_send = float(os.getenv("MIN_SEND_S", "20"))
    seen = {}  # (hex, kind) -> timestamp
    queue = []
    last_send = 0.0
    print(f"watching runways {[r.name for r in ends]} (dry run: {not (os.getenv('VB_TOKEN') or os.getenv('VB_LOCAL_KEY')) or os.getenv('DRY_RUN') == '1'})", flush=True)
    try:
        import certifi  # noqa: F401
        certs = "system + certifi"
    except ImportError:
        certs = "system only"
    print(f"{len(ICAO_TO_IATA)} airport codes, {len(FLIGHT_NUMBERS)} known flight numbers, certificates: {certs}",
          flush=True)

    night_shown = False
    metar_shown = False
    last_movement = None  # (grid, lines) of the last movement shown, restored after the METAR slot

    while True:
        now = time.time()
        local = datetime.now(TZ)
        if is_night(local):
            if not night_shown:
                send([text_row(ln) for ln in NIGHT_LINES], NIGHT_LINES, tile=False)
                night_shown = True
            queue.clear()
            time.sleep(60)
            continue
        night_shown = False

        try:
            aircraft = fetch_aircraft()
        except urllib.error.HTTPError as e:
            print(f"fetch failed: {e}", flush=True)
            aircraft = []
            if e.code == 429:
                time.sleep(30)  # rate limited by every source: back off
        except Exception as e:
            print(f"fetch failed: {e}", flush=True)
            aircraft = []

        for ac in aircraft:
            hit = classify(ac, ends)
            if not hit:
                continue
            key = (ac.get("hex"), hit[0])
            if now - seen.get(key, 0) < 900:
                continue
            seen[key] = now
            ev = {"kind": hit[0], "rwy": hit[1], "ac": ac, "time": datetime.now(TZ)}
            print(f"{ev['time']:%H:%M:%S} {hit[0]} {hit[1]} {(ac.get('flight') or '').strip()} "
                  f"{ac.get('t')} alt={ac.get('alt_baro')} trk={ac.get('track')}", flush=True)
            queue.append(ev)

        seen = {k: t for k, t in seen.items() if now - t < 1800}

        if local.minute in METAR_MINUTES:
            # METAR slot: movements wait in the queue until it ends
            if not metar_shown and now - last_send >= min_send:
                try:
                    m = fetch_metar()
                    if m:
                        send(*render_metar(m))
                        last_send = now
                except Exception as e:
                    print(f"metar failed: {e}", flush=True)
                metar_shown = True
        else:
            if metar_shown:
                metar_shown = False
                if not queue and last_movement and now - last_send >= min_send:
                    send(*last_movement)
                    last_send = now
            if queue and now - last_send >= min_send:
                ev = queue.pop()  # newest first
                queue.clear()  # drop stale backlog
                last_movement = render(ev)
                send(*last_movement)
                last_send = now

        time.sleep(POLL_S)


if __name__ == "__main__":
    main()
