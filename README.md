# ZRH Vestaboard

Shows live landings and takeoffs at Zurich Airport (LSZH) on a Vestaboard Note (3 × 15).

```
┌───────────────┐
│■LDG14 LY343   │   ■ green tile = landing, red tile = takeoff
│B738 FROM TLV  │   aircraft type + origin / destination (IATA)
│STA1950 ETA1954│   scheduled + estimated time (local), STD/ETD for departures
└───────────────┘
```

For landings, the ETA is calculated by the board: detection time + 2 minutes. A landing is detected up to 9 km before the threshold, about 2 minutes before touchdown, and the airport's ETA is often outdated at that point.

For departures, Zurich Airport only sets an estimated time when it differs from the schedule. Without one, row 3 shows the actual time instead (`STD2055 ATD2057`; ATD is off-block, ATA is touchdown). If there is no actual time either, the flight is on time and the estimate equals the schedule (`STD2055 ETD2055`).

By default only runway 14 (landings from the north-west) and runway 32 (takeoffs to the north-west) are shown. Both are the same strip, used in opposite directions.

## How it works

```
adsb.fi, fallback adsb.lol (live ADS-B, every 10 s)
        │  position, track, altitude, climb rate, registration, callsign
        ▼
runway classifier ──► landing on 14? takeoff from 32? (or any runway)
        │
        ▼
Zurich Airport flight list (every 10 min)          adsbdb.com (fallback)
        │  match by registration + arrival/departure + nearest time
        ▼
passenger flight number (SN2735, not BEL1GG), STA/ETA or STD/ETD, origin/destination
        │
        ▼
Vestaboard Cloud API (max. 1 message per 20 s)
```

The board also shows the LSZH METAR at :25 and :55, and a night screen from 23:30 to 06:00.

**Runway classifier.** Each runway end has a corridor along its extended centreline (thresholds from OurAirports).

- Landing: up to 9 km before the threshold, within 700 m of the centreline, track within 20° of the runway heading, below 4500 ft, not climbing.
- Takeoff: from 1.5 km before the far end to 7 km beyond it, within 900 m of the centreline, track within 25°, below 5000 ft, climbing more than 300 ft/min.
- The approaches to 14 and 16 overlap north-west of the field. If an aircraft fits several runways, the one with the closest heading wins.

**METAR.** At :25 and :55 (5 minutes after the LSZH METARs at :20 and :50) the board shows the current weather for 2 minutes, from [aviationweather.gov](https://aviationweather.gov/data/api/) (free, no key):

```
■LSZH 1950 LIFR     tile = flight category: green VFR, blue MVFR, red IFR, violet LIFR
36003KT 0600M       wind, visibility (9999 = 10KM, CAVOK)
FG VV002 Q1014      weather, ceiling, QNH
```

If row 3 is too long, the intensity sign is dropped first (`-RA` → `RA`), then QNH, then the cloud layer. Weather such as `TS` or `FG` is always kept. Without weather and clouds (CAVOK), row 3 shows temperature/dewpoint and QNH. Movements detected during the slot wait. Afterwards the newest movement is shown, or the last one is restored. The METAR slot is skipped during the night screen.

**Night curfew.** From 23:30 to 06:00 the board shows

```
LEIDER BIS 0600
KEIN FLUGLAERM
SAVE THE PLANET
```

Movements in that window (late delayed flights) are not shown, and no ADS-B data is requested. The message stays until the first movement after 06:00 replaces it.

Each aircraft is reported once per movement (15 min cool-down). When several movements happen within 20 s, only the newest is shown.

**Flight number.** Radio callsigns such as `BEL1GG` or `SWR9BL` are not the numbers passengers see. The lookup order is:

1. **Zurich Airport flight list**, matched by aircraft registration (`OO-SSL` → `SN2735`). Every match is saved to `flight_numbers.json`. Non-commercial entries (`isCommercial: false`, e.g. Rega or business jets) carry placeholder numbers such as `ZRH006`. For those the radio callsign is kept (`SAZ62`). Origin and times still come from the list. The list gives these airports as ICAO codes (`OEJN`), so they are converted to IATA (`JED`). Small airfields without an IATA code keep the ICAO code.
2. **`flight_numbers.json`**: callsigns learned earlier, plus manual entries. Airlines reuse callsigns daily, so this table works even when the airport list is unavailable.
3. **Callsigns that are only digits after the airline code**: the airline code is swapped (`SWR287` → `LX287`, via adsbdb).
4. **Anything else** (private jets, unknown flights): the ICAO callsign.

## Setup

Requirements: Python 3.9+. Only the standard library is used.

1. Create a Vestaboard API token: [web.vestaboard.com](https://web.vestaboard.com) → API → *Create New Token* with *Write* permission. The token is shown only once.
2. Copy `.env.example` to `.env` and fill in the token (`.env` is git-ignored, keep it private):
   ```
   VB_TOKEN=your-token
   RUNWAYS=14,32
   ```
3. Run (`.env` is read automatically):
   ```bash
   python3 zrh_board.py
   ```

Test without touching the board:

```bash
DRY_RUN=1 RUNWAYS=all python3 zrh_board.py
```

Show one random flight that landed today:

```bash
python3 show_arrival.py
```

### Configuration (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `VB_TOKEN` | – | Vestaboard Cloud Read/Write API token |
| `VB_LOCAL_KEY` | – | Vestaboard Local API key (instead of `VB_TOKEN`) |
| `VB_HOST` | `vestaboard.local` | Board hostname or IP for the Local API |
| `RUNWAYS` | `14,32` | Runway ends to show, comma-separated, or `all` |
| `MIN_SEND_S` | `20` | Minimum seconds between board updates |
| `DRY_RUN` | `0` | `1` prints to the terminal only. Also on when no token or key is set |

## Executables (Windows 11, Linux)

No Python needed. Build them on GitHub: **Actions → Build executables → Run workflow**.

- Output: `zrh-vestaboard-windows.exe` and `zrh-vestaboard-linux-x86_64`, as downloads at the bottom of the workflow run.
- Tick *Also publish a GitHub release* (optional tag, e.g. `v0.1.0`) to attach both files to a release instead.
- The Linux build is x86_64 only. It does not run on a Raspberry Pi (ARM): use Python there.

Use:

1. Put the executable in its own folder.
2. Create a `.env` file next to it with `VB_TOKEN=...` (see `.env.example`).
3. Start it: double-click the `.exe` (a console window opens), or on Linux `chmod +x zrh-vestaboard-linux-x86_64 && ./zrh-vestaboard-linux-x86_64`.

Learned flight numbers are saved to `flight_numbers.json` next to the executable. Windows SmartScreen may warn on first start because the `.exe` is not signed: *More info → Run anyway*.

## Run on a Raspberry Pi

Any Pi works (Zero 2 W is enough). Copy the folder to `/home/pi/zrh-vestaboard`, add `.env`, then create `/etc/systemd/system/zrh-vestaboard.service`:

```ini
[Unit]
Description=ZRH Vestaboard
After=network-online.target
Wants=network-online.target

[Service]
WorkingDirectory=/home/pi/zrh-vestaboard
EnvironmentFile=/home/pi/zrh-vestaboard/.env
ExecStart=/usr/bin/python3 -u zrh_board.py
Restart=always
RestartSec=30
User=pi

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now zrh-vestaboard
journalctl -u zrh-vestaboard -f
```

## Data sources

| Source | Used for | Notes |
|---|---|---|
| [adsb.fi](https://github.com/adsbfi/opendata) | Live positions | Free, no key, personal non-commercial use, max. 1 request/s. |
| [adsb.lol](https://api.adsb.lol) | Live positions (fallback) | Free, no key, ODbL. Only 500 requests per IP per day: used only when adsb.fi fails. |
| [flightdata.flughafen-zuerich.ch](https://flightdata.flughafen-zuerich.ch/flights) | Flight numbers, registrations, times | Undocumented JSON behind the airport website (about 3 MB, about 3600 flights). Found in [mnemocron/LSZHMovements#2](https://github.com/mnemocron/LSZHMovements/issues/2). Fetched once every 10 min. The airport's website terms restrict automated access: private use only, and ask the airport before doing anything more. |
| [aviationweather.gov](https://aviationweather.gov/data/api/) | LSZH METAR | Free, no key. |
| [adsbdb.com](https://www.adsbdb.com) | Fallback route and airline | Free, no key. Routes are sometimes out of date. |
| [OurAirports](https://ourairports.com/data/) | Runway thresholds, ICAO → IATA airport codes | Thresholds are in the code. `airports_icao_iata.json` (8450 airports) is built from `airports.csv`. |
| [Vestaboard Cloud API](https://docs.vestaboard.com/docs/read-write-api/introduction) | Display | About 1 message per 15 s. Faster messages may be dropped. |

## Requests per hour

During operating hours (06:00–23:30). At night only the night screen is sent once.

| Target | How often | Per hour |
|---|---|---|
| adsb.fi (adsb.lol fallback) | every 10 s | 360 |
| Zurich Airport flight list (about 3 MB) | at most every 10 min, only when a movement needs it | ≤ 6 |
| adsbdb.com | once per new callsign (cached) | about 20–40 |
| aviationweather.gov | :25 and :55 | 2 |
| Vestaboard | at most every 20 s, one per movement shown + METAR | about 20–60 |

## Known limits

- ADS-B coverage close to the ground is good at ZRH, but not guaranteed. An own RTL-SDR receiver with readsb would remove this dependency.
- If the airport list is unavailable and a callsign is not in `flight_numbers.json`, letter-style callsigns (e.g. `DLH4AB`) are shown as they are.
- The Local API (`VB_LOCAL_KEY`) needs an enablement token from Vestaboard (form at vestaboard.com/local-api). It is supported in code but not tested.

## Files

| File | Purpose |
|---|---|
| `zrh_board.py` | Live watcher: detection, flight lookup, rendering, sending |
| `show_arrival.py` | One-shot: random flight that landed today |
| `flight_numbers.json` | Learned and manual callsign → flight number table |
| `airports_icao_iata.json` | ICAO → IATA airport codes (`OEJN` → `JED`), from OurAirports |
| `.env` | Token and settings (private, git-ignored) |
| `.github/workflows/build.yml` | Manual CI build of the Windows and Linux executables |
