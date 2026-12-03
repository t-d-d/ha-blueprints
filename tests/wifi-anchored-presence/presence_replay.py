#!/usr/bin/env python3
"""
Replay recorded Home Assistant history (phone GPS fixes, the app's Wi-Fi sensor,
the router's tracker) through each ladder variant, and score the result against a
hindsight reconstruction of when each person was really home.

Usage: presence_replay.py data.json

The data file is not part of the repository (it is your location history). Shape:
  {"home": {"latitude": .., "longitude": .., "radius": ..}, "home_ssids": ["..."],
   "people": {"<name>": {"gps":    [[t, lat, lon, accuracy, state], ...],   # the app's tracker
                         "wifi":   [[t, ssid], ...],                        # the app's Wi-Fi sensor
                         "deco":   [[t, state], ...],                       # the router's tracker
                         "person": [[t, state], ...]}}}                     # what HA recorded
with t in epoch seconds, one row per state change (history/history_during_period).
"""
import bisect
import datetime
import heapq
import json
import math
import statistics as st
import sys

from presence_core import Cfg, In, ladder, tracker_home, HW, HR, GPS, FA, HOLD, MN

HLAT = HLON = RADIUS = None        # set from the data file
HOME_SSIDS = set()
NOT_CONNECTED = {"unknown", "unavailable", "<not connected>", "Not Connected"}
INF = float("inf")


def dist(lat, lon):
    x = (lon - HLON) * math.cos(math.radians(HLAT)) * 111320
    y = (lat - HLAT) * 111320
    return math.hypot(x, y)


def ts(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%a %d %H:%M:%S")


def decisive(row, far=500, good=50):
    """Clearly away: far beyond doubt, or an accurate fix outside the zone."""
    _, lat, lon, acc, _ = row
    x = dist(lat, lon)
    return x > far or (acc <= good and x - acc > RADIUS)


# name, description, router, uniform, sticky, GRACE, PINGAT, AWAYAT, M   (seconds)
VARIANTS = [
    (Cfg("E", "the previous blueprint", False, False, False, 120, 300, 420, 300, 900), dict(fix_unknown=False)),
    (Cfg("S", "previous + sticky home (GPS must be clearly away)", False, False, True, 120, 300, 420, 300, 900), dict(fix_unknown=True)),
    (Cfg("U", "router + uniform 5-min margin (time only)", True, True, False, 120, 300, 540, 300, 900), dict(fix_unknown=True)),
    (Cfg("Zn", "uniform margin + sticky home, no router", False, True, True, 120, 300, 540, 300, 900), dict(fix_unknown=True)),
    (Cfg("Z", "router + uniform margin + sticky home (the blueprint)", True, True, True, 120, 300, 540, 300, 900), dict(fix_unknown=True)),
]


def classify(ssid, fix_unknown):
    if ssid in HOME_SSIDS:
        return "home"
    if ssid in NOT_CONNECTED or (fix_unknown and ssid == "<unknown ssid>"):
        return "none"
    return "other"


def replay(d, c, fix_unknown, replies, t_end, log=None):
    """Return the tracker timeline [(t, home?, mode)] for one person and one variant."""
    gps_t = [r[0] for r in d["gps"]]
    t0 = d["wifi"][0][0]
    ev = []
    for t, s in d["wifi"]:
        ev.append((t, 1, "wifi", s))
    for r in d["gps"]:
        if r[0] >= t0:
            ev.append((r[0], 2, "gps", r))
    if c.router:
        prev = None
        for t, s in d["deco"]:
            if s == "home" and prev == "not_home" and t >= t0:
                ev.append((t, 0, "router", None))
            prev = s
    if c.router or c.uniform:
        t = t0 - t0 % 300 + 300
        while t < t_end:
            ev.append((t, 3, "recheck", None))
            t += 300
    heapq.heapify(ev)

    k = bisect.bisect_left(gps_t, t0)
    G = d["gps"][k - 1] if k else d["gps"][0]
    tG = G[0] if k else -INF
    Wcls, t_raw, token = "none", -INF, 0
    t_left, t_other, tR = None, -INF, None
    mode, th = GPS, G[4] == "home"
    line = []
    seq = 10

    while ev:
        t, _, kind, pl = heapq.heappop(ev)
        if t > t_end:
            break
        if kind == "wifi":
            cls = classify(pl, fix_unknown)
            if Wcls == "home" and cls != "home":
                t_left = t
            if cls == "other" and Wcls != "other":
                t_other = t
            Wcls, t_raw = cls, t
            token += 1
            for after, name in ((c.GRACE, "grace"), (c.PINGAT, "ping")) + (((c.AWAYAT, "away"),) if c.uniform else ()):
                seq += 1
                heapq.heappush(ev, (t + after, seq, name, token))
            trig = "wifi"
        elif kind in ("grace", "ping", "away"):
            if pl != token:
                continue
            trig = kind
        elif kind == "gps":
            G, tG, trig = pl, t, "gps"
        elif kind == "router":
            tR, trig = t, "router"
        else:
            trig = "recheck"

        i = In(W=Wcls, Wage=t - t_raw, dGW=(tG - t_raw) if tG >= t_raw else -1,
               left=t_left is not None,
               Lage=INF if t_left is None else t - t_left,
               dGL=-1 if t_left is None or tG < t_left else tG - t_left,
               router_latest=(tR is not None and (t_left is None or tR > t_left)
                              and (Wcls != "other" or tR > t_other)),
               Rage=INF if tR is None else t - tR,
               dGR=INF if tR is None else ((tG - tR) if tG >= tR else -1),
               gps_home=G[4] == "home", gps_decisive=decisive(G), belief_home=th, trig=trig)
        m, ping = ladder(i, c)
        if m != HOLD:
            new = tracker_home(m, i.gps_home)
            if new != th or m != mode:
                if log is not None:
                    log.append((t, trig, MN[m], new))
            if new != th or not line:
                line.append((t, new))
            mode, th = m, new
        elif not line:
            line.append((t, th))
        if ping and replies:
            j = bisect.bisect_right(gps_t, t)
            if j < len(gps_t) and gps_t[j] <= t + 1800:
                seq += 1
                heapq.heappush(ev, (t + 15, seq, "gps", d["gps"][j]))
    return line


# ---- hindsight truth ---------------------------------------------------------
def truth(d, t_end):
    """Segments [(a, b, 'H'|'A')] where we are confident of the answer with hindsight."""
    conn = []
    deco = d["deco"]
    for n, (t, s) in enumerate(deco):
        if s != "home":
            continue
        t2, s2 = deco[n + 1] if n + 1 < len(deco) else (t_end, "end")
        b = t2 - (360 if s2 == "not_home" else 0)      # the router is slow to notice a departure
        if b > t:
            conn.append((t, b))
    starts = [a for a, _ in conn]

    def connected(t):
        j = bisect.bisect_right(starts, t) - 1
        return j >= 0 and conn[j][0] <= t <= conn[j][1]

    ev = [(a, b, "H") for a, b in conn]
    for r in d["gps"]:
        t, lat, lon, acc, s = r
        x = dist(lat, lon)
        if s == "home":
            ev.append((t, t, "H"))
        elif ((acc <= 50 and x > 200) or x - acc > 500) and not connected(t):
            ev.append((t, t, "A"))
    for t, s in d["wifi"]:
        if s in HOME_SSIDS:
            ev.append((t, t, "H"))
        elif s not in NOT_CONNECTED and s != "<unknown ssid>" and not connected(t):
            ev.append((t, t, "A"))
    ev.sort()
    segs, cur = [], None
    for a, b, l in ev:
        if cur and l == cur[2] and (l == "A" or a - cur[1] <= 7200):
            cur[1] = max(cur[1], b)
            continue
        if cur:
            cur[1] = min(cur[1], a)
            if cur[1] > cur[0]:
                segs.append(tuple(cur))
        cur = [a, b, l]
    if cur and cur[1] > cur[0]:
        segs.append(tuple(cur))
    return segs


def state_at(line, t):
    j = bisect.bisect_right([x[0] for x in line], t) - 1
    return line[j][1] if j >= 0 else None


def wrong_intervals(line, segs, t_end):
    """Intervals where the tracker contradicts a confident truth segment."""
    out = {"H": [], "A": []}
    pts = line + [(t_end, None)]
    for a, b, l in segs:
        for (t, h), (t2, _) in zip(pts, pts[1:]):
            lo, hi = max(a, t), min(b, t2)
            if hi > lo and h != (l == "H"):
                if out[l] and lo - out[l][-1][1] < 1:
                    out[l][-1][1] = hi
                else:
                    out[l].append([lo, hi])
    return out


def transitions(line, segs):
    """For each confident home->away / away->home change, when did the tracker follow?"""
    dep, arr = [], []
    times = [x[0] for x in line]
    for (a1, b1, l1), (a2, b2, l2) in zip(segs, segs[1:]):
        if l1 == l2:
            continue
        want = l2 == "H"
        ref = a2 if want else b1          # arrival: first home evidence; departure: last home evidence
        t = None
        if state_at(line, b1 - 1) == want:
            # already there before the previous segment ended: find when it switched
            j = bisect.bisect_right(times, b1 - 1) - 1
            t = line[j][0]
        else:
            j = bisect.bisect_right(times, b1 - 1)
            while j < len(line) and line[j][1] != want:
                j += 1
            if j < len(line) and line[j][0] <= b2:
                t = line[j][0]
        (arr if want else dep).append((ref, None if t is None else t - ref))
    return dep, arr


def main():
    global HLAT, HLON, RADIUS, HOME_SSIDS
    doc = json.load(open(sys.argv[1]))
    HLAT, HLON, RADIUS = (doc["home"][k] for k in ("latitude", "longitude", "radius"))
    HOME_SSIDS = set(doc["home_ssids"])
    data = doc["people"]
    verbose = "-v" in sys.argv
    t_end = max(r[0] for d in data.values() for r in d["gps"])
    total = {}
    for p, d in data.items():
        segs = truth(d, t_end)
        t0 = d["wifi"][0][0]
        segs = [(max(a, t0), b, l) for a, b, l in segs if b > t0]
        known = {l: sum(b - a for a, b, x in segs if x == l) / 3600 for l in "HA"}
        print("\n%s: %d days of history; confident home %.0f h, away %.0f h, unsure %.0f h"
              % (p.upper(), (t_end - t0) / 86400 + 0.5, known["H"], known["A"],
                 (t_end - t0) / 3600 - known["H"] - known["A"]))

        # sanity check: does replaying the previous rules reproduce what Home Assistant recorded?
        rec = [(t, s == "home") for t, s in d["person"] if s not in ("unknown", "unavailable")]
        e = replay(d, VARIANTS[0][0], False, False, t_end)
        agree = tot = 0
        for t in range(int(t0) + 600, int(t_end), 30):
            a, b = state_at(rec, t), state_at(e, t)
            if a is None or b is None:
                continue
            tot += 1
            agree += a == b
        print("  replay of the previous rules matches the recorded person state %.1f%% of the time" % (100 * agree / tot))

        base_dep = base_arr = None
        print("  %-3s %-48s | false away: n  (>=2min)  minutes | false home: n  minutes | leave lag  arrive lag (median, vs previous)"
              % ("", ""))
        for c, opt in VARIANTS:
            for replies in ((False,) if c.name == "E" else (True, False)):
                log = [] if verbose else None
                line = replay(d, c, opt["fix_unknown"], replies, t_end, log)
                w = wrong_intervals(line, segs, t_end)
                fa, fh = w["H"], w["A"]
                dep, arr = transitions(line, segs)
                if c.name == "E":
                    base_dep, base_arr = dict(dep), dict(arr)

                def rel(xs, base):
                    ds = [v - base[k] for k, v in xs if v is not None and base.get(k) is not None]
                    return "%+5.1f min" % (st.median(ds) / 60) if ds else "    n/a  "
                missed = sum(1 for _, v in arr if v is None)
                tag = c.name + ("" if replies or c.name == "E" else "*")
                print("  %-3s %-48s | %12d  %6d  %8.0f | %12d  %7.0f | %s  %s%s"
                      % (tag, c.desc, len(fa), sum(1 for a, b in fa if b - a >= 120), sum(b - a for a, b in fa) / 60,
                         len(fh), sum(b - a for a, b in fh) / 60, rel(dep, base_dep), rel(arr, base_arr),
                         ("  (%d arrivals never registered)" % missed) if missed else ""))
                key = tag
                tt = total.setdefault(key, [c.desc, 0, 0, 0.0, 0, 0.0])
                tt[1] += len(fa); tt[2] += sum(1 for a, b in fa if b - a >= 120); tt[3] += sum(b - a for a, b in fa) / 60
                tt[4] += len(fh); tt[5] += sum(b - a for a, b in fh) / 60
                if verbose and c.name in ("E", "Z") and replies in (True,) or (verbose and c.name == "E"):
                    for a, b in fa:
                        print("        false away %s for %5.1f min" % (ts(a), (b - a) / 60))
                    for a, b in fh:
                        print("        false HOME %s for %5.1f min" % (ts(a), (b - a) / 60))
    print("\nALL FOUR PEOPLE")
    for k, (desc, n, n2, m, hn, hm) in total.items():
        print("  %-3s %-48s | false away: %3d (%3d of 2+ min) %6.0f min | false home: %3d %6.0f min" % (k, desc, n, n2, m, hn, hm))
    print("\n  * = pessimistic run: the phone never answers the ladder's own location requests")


if __name__ == "__main__":
    main()
