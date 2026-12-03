#!/usr/bin/env python3
"""
Exhaustive checker for the WiFi-Anchored Presence ladder (presence_core.ladder).

Simulates one person, their phone and the router, explores EVERY reachable combination
of events and checks each ladder variant against the same properties. For each broken
property it prints the shortest event sequence that breaks it.

Events: the person moves; time passes (timers fire); the app reports its Wi-Fi network
(truthful, but possibly late or never); the app delivers a GPS fix that may be fresh,
STALE (taken up to 5 minutes ago), coarse, or DRIFTING (coarse and wrong: "near" while
home, or "home" while near); the router sees the phone join or leave; HA restarts.

Abstract time: 1 tick is about 2.5 minutes.
  GRACE 1 (2 min)   PINGAT 2 (5 min)   M 2 (5 min margin)   AWAYAT 3 (deadline)   PINGFOR 1
  STALE 2: a delivered fix was taken strictly less than 2 ticks ago

Usage: presence_model.py [-v] [variant ...] [--responsive=0]
Not modelled: the battery<5% rule, coordinates.
"""
import sys
from collections import namedtuple, deque

from presence_core import Cfg, In, ladder, tracker_home, HW, HR, GPS, FA, HOLD, MN

H, Z, N, F, O = range(5)   # House (on Wi-Fi) / in home Zone without Wi-Fi (garden, Wi-Fi off)
PN = "HZNFO"               # Near (outside the zone, under 500 m) / Far / far on anOther network
ADJ = {H: (Z,), Z: (H, N), N: (Z, F), F: (N, O), O: (F,)}
CLS = (0, 0, 1, 2, 2)      # true GPS class of each place: 0 home zone, 1 near, 2 far
WN = ("none", "home", "other")
# what a fix says:  0 home zone | 1 near, coarse (indecisive) | 2 near, accurate | 3 far
GN = ("home", "near~", "near", "far")
STALE = 2
RESPONSIVE = True          # the phone answers every location request at once (any quality)


def w_truth(pos):
    return 1 if pos == H else 2 if pos == O else 0


def is_home(pos):
    return pos in (H, Z)


S = namedtuple("S", "pos ca "
                    "W Wage dGW L Lage dGL G R Rex Rage dGR RnL RnO "
                    "mode th proven")


def inputs(s, trig):
    return In(W=WN[s.W], Wage=s.Wage, dGW=s.dGW, left=s.L, Lage=s.Lage, dGL=s.dGL,
              router_latest=s.Rex and s.RnL and (s.W != 2 or s.RnO),
              Rage=s.Rage, dGR=s.dGR, gps_home=s.G == 0, gps_decisive=s.G >= 2,
              belief_home=s.th, trig=trig)


def fire(s, trig, c):
    m, ping = ladder(inputs(s, trig), c)
    if m == HOLD:
        return s, ping
    return s._replace(mode=m, th=tracker_home(m, s.G == 0)), ping


def cap(c):
    return max(c.GRACE, c.PINGAT, c.AWAYAT, c.M) + 1


def ev_move(s, p):
    ca = list(s.ca)
    ca[CLS[p]] = 0
    return s._replace(pos=p, ca=tuple(ca), proven=s.proven and is_home(p))


def ev_tick(s, c):
    ca = tuple(0 if i == CLS[s.pos] else min(a + 1, STALE) for i, a in enumerate(s.ca))
    w = s.Wage + 1
    s = s._replace(ca=ca, Wage=min(w, cap(c)), Lage=min(s.Lage + 1, cap(c)), Rage=min(s.Rage + 1, c.M + c.PINGFOR))
    ping = False
    for at, trig in ((c.GRACE, "grace"), (c.PINGAT, "ping"), (c.AWAYAT, "away")):
        if w == at:
            s, p = fire(s, trig, c)
            ping |= p
    if c.router or c.uniform:
        s, p = fire(s, "recheck", c)
        ping |= p
    return s, ping


def ev_app_wifi(s, c):
    wt = w_truth(s.pos)
    if wt == s.W:
        return None
    left = s.W == 1
    s = s._replace(W=wt, Wage=0, dGW=-1,
                   L=s.L or left, Lage=0 if left else s.Lage, dGL=-1 if left else s.dGL,
                   RnL=s.RnL and not left, RnO=s.RnO and wt != 2,
                   proven=s.proven or wt == 1)
    return fire(s, "wifi", c)


def ev_gps(s, g, c):
    s = s._replace(G=g, dGW=min(s.Wage, c.M), dGL=min(s.Lage, c.M) if s.L else c.M,
                   dGR=min(s.Rage, c.M))
    return fire(s, "gps", c)


def ev_deco_up(s, c):
    s = s._replace(R=True, Rex=True, Rage=0, dGR=-1, RnL=True, RnO=True, proven=True)
    return fire(s, "router", c)


def fixes(s, drift=True):
    """Every fix the phone could deliver now: (label, code)."""
    here = CLS[s.pos]
    for cls in range(3):
        if s.ca[cls] < STALE:
            kind = "fresh" if cls == here else "STALE"
            for g in ((0,), (1, 2), (3,))[cls]:
                yield "%s gps=%s" % (kind, GN[g]), g
    if drift and here == 0:
        yield "DRIFT gps=near~", 1
    if drift and here == 1:
        yield "DRIFT gps=home", 0


def replies(s, ping, c):
    """States after the phone has (or has not) answered a location request."""
    if not (ping and RESPONSIVE):
        return [("", s)]
    here = CLS[s.pos]
    out = []
    for lab, g in fixes(s):
        if lab.startswith("STALE"):
            continue                    # an answer to a request is never stale
        out.append((", phone answers %s" % lab.split("=")[1], ev_gps(s, g, c)[0]))
    return out


def successors(s, c):
    for p in ADJ[s.pos]:
        yield "move to " + PN[p], ev_move(s, p)
    t, ping = ev_tick(s, c)
    for lab, t2 in replies(t, ping, c):
        yield "time passes" + lab, t2
    r = ev_app_wifi(s, c)
    if r:
        for lab, t2 in replies(r[0], r[1], c):
            yield "app: wifi=" + WN[r[0].W] + lab, t2
    for lab, g in fixes(s):
        yield "app: " + lab, ev_gps(s, g, c)[0]
    if c.router:
        if not s.R and s.pos == H:
            yield "router: phone joined", ev_deco_up(s, c)[0]
        if s.R:
            yield "router: phone gone (ignored)", s._replace(R=False)
    yield "HA restart", fire(s, "start", c)[0]


def initial(c):
    return S(pos=F, ca=(STALE, STALE, 0), W=0, Wage=cap(c), dGW=c.M, L=False, Lage=cap(c), dGL=c.M,
             G=3, R=False, Rex=False, Rage=c.M + c.PINGFOR, dGR=c.M, RnL=False, RnO=False,
             mode=GPS, th=False, proven=False)


def settles(s, c, accurate, gps_first):
    """The person stops moving. The app makes ONE truthful report now (Wi-Fi + a fresh fix,
    either order) and afterwards only answers location requests. Does the tracker end up right?"""
    here = CLS[s.pos]
    g = (0, 2 if accurate else 1, 3)[here]
    ping = False
    if gps_first:
        s, _ = ev_gps(s, g, c)
    r = ev_app_wifi(s, c)
    if r:
        s, ping = r
    if not gps_first or ping:
        s, _ = ev_gps(s, g, c)
    for _ in range(2 * cap(c) + 2):
        s, ping = ev_tick(s, c)
        if ping:
            s, _ = ev_gps(s, g, c)
    return s.th == is_home(s.pos)


PROPS = [
    ("P1", "App says home Wi-Fi => home",
     lambda s, c: s.W != 1 or s.th),
    ("PH", "Proven home by Wi-Fi or router, and still home => never away (stale and drifting GPS included)",
     lambda s, c: not (s.proven and is_home(s.pos)) or s.th),
    ("PO", "App on another network (no newer router edge) => away",
     lambda s, c: not (s.W == 2 and not (s.Rex and s.RnL and s.RnO)) or not s.th),
    ("LA", "One truthful report with an accurate fix, after the last move, is enough to end up right",
     lambda s, c: settles(s, c, True, False) and settles(s, c, True, True)),
    ("LF", "...same with only coarse fixes, when the person is far away or home",
     lambda s, c: s.pos == N or (settles(s, c, False, False) and settles(s, c, False, True))),
    ("LN", "...same with only coarse fixes, when the person is near (100-500 m)",
     lambda s, c: s.pos != N or (settles(s, c, False, False) and settles(s, c, False, True))),
]

#           name desc                                         router uniform sticky G  P  A  M  PINGFOR
VARIANTS = [
    Cfg("E", "the previous blueprint", False, False, False, 1, 2, 3, 2, 1),
    Cfg("S", "previous + sticky home", False, False, True, 1, 2, 3, 2, 1),
    Cfg("U", "router + uniform margin (time only)", True, True, False, 1, 2, 3, 2, 1),
    Cfg("Zn", "uniform margin + sticky home, no router", False, True, True, 1, 2, 3, 2, 1),
    Cfg("Z", "router + uniform margin + sticky home (the blueprint)", True, True, True, 1, 2, 3, 2, 1),
]


def explore(c):
    init = initial(c)
    parent = {init: None}
    q = deque([init])
    first, count = {}, {n: 0 for n, _, _ in PROPS}
    while q:
        s = q.popleft()
        for name, _, ok in PROPS:
            if not ok(s, c):
                count[name] += 1
                first.setdefault(name, s)
        for lab, ns in successors(s, c):
            if ns not in parent:
                parent[ns] = (s, lab)
                q.append(ns)
    traces = {}
    for name, s in first.items():
        steps, cur = [], s
        while parent[cur] is not None:
            prev, lab = parent[cur]
            steps.append((lab, cur))
            cur = prev
        traces[name] = steps[::-1]
    return len(parent), count, traces


def show(steps):
    for lab, s in steps:
        print("      %-44s | person %s | app wifi=%-5s gps=%-5s | tracker %-11s %s"
              % (lab, PN[s.pos], WN[s.W], GN[s.G], MN[s.mode], "HOME" if s.th else "away"))


if __name__ == "__main__":
    args = sys.argv[1:]
    verbose = "-v" in args
    kw = dict(a[2:].split("=") for a in args if a.startswith("--"))
    RESPONSIVE = bool(int(kw.get("responsive", 1)))
    only = [a for a in args if not a.startswith("-")]
    names = [n for n, _, _ in PROPS]
    print("phone answers location requests: %s" % ("yes" if RESPONSIVE else "no"))
    print("%-3s %9s  %s" % ("", "states", "  ".join("%-5s" % n for n in names)))
    keep = []
    for c in VARIANTS:
        if only and c.name not in only:
            continue
        n, count, traces = explore(c)
        print("%-3s %9d  %s   %s" % (c.name, n, "  ".join("%-5s" % ("ok" if not count[k] else count[k]) for k in names), c.desc))
        keep.append((c, traces))
    if verbose:
        desc = {n: d for n, d, _ in PROPS}
        for c, traces in keep:
            for name, steps in traces.items():
                print("\n%s breaks %s: %s" % (c.name, name, desc[name]))
                show(steps)
