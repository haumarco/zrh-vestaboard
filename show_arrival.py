#!/usr/bin/env python3
"""One-shot: show a random flight that landed at ZRH today (from the Zurich Airport flight list)."""

import random
from datetime import datetime

from zrh_board import CODES, GREEN, TZ, iata_airport, sched_number, sched_times, send, zrh_schedule


def row(text, lead=None):
    cells = [CODES.get(c, 0) for c in text.upper()]
    if lead is not None:
        cells = [lead] + cells
    return (cells + [0] * 15)[:15]


def main():
    today = datetime.now(TZ).date().isoformat()
    landed = [f for f in zrh_schedule()
              if f.get("flightType") == "A" and f.get("ATA") and f.get("SDT") == today and f.get("isCommercial")]
    if not landed:
        print("no landed flight found today")
        return
    f = random.choice(landed)
    lines = [f"ARR {sched_number(f)}", f"{f.get('ICT', '')} FROM {iata_airport(f.get('POR')) or ''}", sched_times(f)]
    send([row(lines[0], GREEN), row(lines[1]), row(lines[2])], lines)


if __name__ == "__main__":
    main()
