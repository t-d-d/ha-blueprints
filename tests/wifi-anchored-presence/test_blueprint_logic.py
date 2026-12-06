#!/usr/bin/env python3
"""
Check that the blueprint's `mode` and `do_ping` templates decide exactly what the
tested ladder (presence_core.ladder, router + uniform + sticky) decides.

The templates are pure functions of the facts dict `f`, the trigger id and three
timings, so they can be rendered here with plain Jinja2, no Home Assistant needed.
The part of the blueprint that gathers `f` from Home Assistant state is not covered.

Usage: test_blueprint_logic.py [path/to/WiFi-Anchored-Presence-Template.yaml]
Needs: jinja2, pyyaml
"""
import itertools
import os
import random
import sys
from types import SimpleNamespace

import jinja2
import yaml

from presence_core import Cfg, In, ladder, MN, FA

GRACE, MARGIN, WAIT, PINGFOR = 120, 300, 240, 900
CFG = Cfg("Z", "the blueprint", True, True, True, GRACE, MARGIN, MARGIN + WAIT, MARGIN, PINGFOR)
TRIGGERS = ["gps", "wifi", "grace", "ping", "away", "router", "recheck", "start", "reload"]
AGES = [0, 1, 60, 119, 120, 121, 299, 300, 301, 419, 420, 421, 539, 540, 541, 1199, 1200, 1201, 5000]
GAPS = [-1] + AGES


class Loader(yaml.SafeLoader):
    pass


Loader.add_constructor("!input", lambda loader, node: "!input " + node.value)


def load_templates(path):
    with open(path) as fh:
        doc = yaml.load(fh, Loader)
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    v = doc["variables"]
    return env.from_string(v["mode"]), env.from_string(v["do_ping"])


def check_router_edge(path):
    """Every router state sequence up to length 7: the blueprint's router_edge fires
    exactly when the tracker becomes home and its last real state was not_home."""
    with open(path) as fh:
        v = yaml.load(fh, Loader)["variables"]
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    edge_t, real_t = env.from_string(v["router_edge"]), env.from_string(v["router_real"])
    states, real_states = ["home", "not_home", "unavailable", "unknown"], ("home", "not_home")
    checked = bad = 0
    for n in range(2, 8):
        for seq in itertools.product(states, repeat=n):
            if any(a == b for a, b in zip(seq, seq[1:])):
                continue  # a state trigger only fires on a change
            for first_seen in ("", "home", "not_home"):  # what the tracker remembered before
                mem = want_mem = first_seen
                if seq[0] in real_states:
                    mem = want_mem = seq[0]
                for prev, cur in zip(seq, seq[1:]):
                    ctx = dict(trigger=SimpleNamespace(id="router"), router_now=cur, router_from=prev,
                               router_prev_real=mem)
                    got = edge_t.render(**ctx).strip() == "True"
                    want = cur == "home" and want_mem == "not_home"
                    mem = real_t.render(**ctx).strip()
                    if cur in real_states:
                        want_mem = cur
                    checked += 1
                    if got != want or mem != want_mem:
                        bad += 1
                        if bad <= 5:
                            print("ROUTER MISMATCH", seq, first_seen, prev, cur, got, want, mem, want_mem)
    # no other trigger may ever count as the router seeing the phone join
    for trig in TRIGGERS:
        if trig != "router":
            for now, frm, mem in itertools.product(states, states + [""], ["", "home", "not_home"]):
                ctx = dict(trigger=SimpleNamespace(id=trig), router_now=now, router_from=frm, router_prev_real=mem)
                checked += 1
                if edge_t.render(**ctx).strip() == "True":
                    bad += 1
    print("router edge: %d steps, %d mismatches" % (checked, bad))
    return bad


def render(mode_t, ping_t, f, trig):
    ctx = dict(f=f, trigger=SimpleNamespace(id=trig), grace_sec=GRACE, margin_sec=MARGIN, wait_sec=WAIT)
    mode = mode_t.render(**ctx).strip()
    ping = ping_t.render(mode=mode, **ctx).strip().lower() == "true"
    return mode, ping


def cases(n, seed=1):
    rnd = random.Random(seed)
    bools = (True, False)
    # every combination of the discrete facts and triggers, each with several random timings
    for w, rl, left, gh, dec, bel, trig in itertools.product(
            ("home", "other", "none"), bools, bools, bools, bools, bools, TRIGGERS):
        for _ in range(n):
            yield dict(w=w, router_latest=rl, left=left, gps_home=gh, decisive=dec, belief_home=bel,
                       wage=rnd.choice(AGES), dgw=rnd.choice(GAPS), lage=rnd.choice(AGES), dgl=rnd.choice(GAPS),
                       rage=rnd.choice(AGES), dgr=rnd.choice(GAPS), batt_ok=True), trig


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(here, "..", "..", "WiFi-Anchored-Presence-Template.yaml")
    mode_t, ping_t = load_templates(path)
    checked = bad = 0
    seen = set()
    for f, trig in cases(150):
        i = In(W=f["w"], Wage=f["wage"], dGW=f["dgw"], left=f["left"], Lage=f["lage"], dGL=f["dgl"],
               router_latest=f["router_latest"], Rage=f["rage"], dGR=f["dgr"], gps_home=f["gps_home"],
               gps_decisive=f["decisive"], belief_home=f["belief_home"], trig=trig)
        want_mode, want_ping = ladder(i, CFG)
        got = render(mode_t, ping_t, f, trig)
        checked += 1
        seen.add(got)
        if got != (MN[want_mode], want_ping):
            bad += 1
            if bad <= 10:
                print("MISMATCH", trig, f, "ladder:", MN[want_mode], want_ping, "blueprint:", got)
        # battery rule (blueprint only): a silent phone with a nearly flat battery is never forced away
        low = dict(f, batt_ok=False)
        got_low = render(mode_t, ping_t, low, trig)
        silent_away = want_mode == FA and f["w"] == "none" and not f["router_latest"]
        expect_low = ("hold", got_low[1]) if silent_away else got
        if got_low[0] != expect_low[0]:
            bad += 1
            if bad <= 10:
                print("BATTERY MISMATCH", trig, low, "expected", expect_low[0], "blueprint:", got_low[0])
    print("%d cases, %d distinct outcomes, %d mismatches" % (checked, len(seen), bad))
    bad += check_router_edge(path)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
