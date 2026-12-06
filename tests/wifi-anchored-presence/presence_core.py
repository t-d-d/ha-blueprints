"""
The presence ladder, written once and used by the exhaustive checker (presence_model.py,
abstract time), the log replay (presence_replay.py, seconds) and the check that the
blueprint's template says the same thing (test_blueprint_logic.py).

Options
  router  : use the router's away->home edge ("latest network event wins" + margin)
  uniform : after losing home Wi-Fi, GPS is ignored for the margin, the phone is asked
            for a fresh fix, and "away" waits for the answer (or a deadline)
  sticky  : while the tracker says home, a GPS fix outside the zone only moves it to away
            if the fix is decisive (clearly away, or accurate and outside the zone)
The blueprint is router + uniform + sticky. The other combinations exist for comparison.

Timings: GRACE (today's rule only), PINGAT and AWAYAT (after the Wi-Fi sensor changes:
ask the phone, then give up), M (the margin), PINGFOR (how long past the margin the
router rung keeps asking).
"""
from collections import namedtuple

HW, HR, GPS, FA, HOLD = range(5)
MN = ("home_wifi", "home_router", "gps", "forced_away", "hold")

Cfg = namedtuple("Cfg", "name desc router uniform sticky GRACE PINGAT AWAYAT M PINGFOR")

# What the ladder is allowed to look at.
#   W      "home" | "other" | "none"   app's Wi-Fi sensor, classified
#   Wage   time since the sensor last changed;  dGW: how long after that change the latest
#          GPS fix was received (-1: before it)            [today's rule only]
#   left   the app has reported leaving a home network at some point
#   Lage   time since it last did;  dGL: how long after that the latest GPS fix was received
#   router_latest  the router's last away->home edge is newer than "left home Wi-Fi"
#                  (and newer than joining another network, if the app says we are on one)
#   Rage   age of that edge;  dGR: how long after it the latest GPS fix was received
#   gps_home / gps_decisive   the latest fix is inside the home zone / decisively away
#   belief_home               what the tracker currently says
#   trig   gps | wifi | grace | ping | away | router | recheck | start
In = namedtuple("In", "W Wage dGW left Lage dGL router_latest Rage dGR "
                      "gps_home gps_decisive belief_home trig")


def ladder(i, c):
    """Return (mode, ping). HOLD leaves the tracker untouched; ping asks the phone for a fix."""

    def by_gps():
        if i.gps_home:
            return GPS
        if c.sticky and i.belief_home and not i.gps_decisive:
            return HOLD                      # probably drift: not enough to leave home
        return GPS

    # 1. App reports a home network: nothing overrides this.
    if i.W == "home":
        return HW, False

    # 2. The router saw the phone join, and nothing newer says otherwise.
    if c.router and i.router_latest:
        if i.dGR >= c.M:                     # GPS at least a margin newer than the edge
            return by_gps(), False
        # GPS inside the margin is ignored; if it disagreed, ask again once the margin is up.
        return HR, (i.trig == "recheck" and i.dGR >= 0 and not i.gps_home
                    and c.M <= i.Rage < c.M + c.PINGFOR)

    # 3. App reports some other network: away.
    if i.W == "other":
        m = FA if i.gps_home else GPS
        return m, (m == FA and i.trig in ("wifi", "ping"))

    # 4. App reports no Wi-Fi, and the last proof of home was the app's own Wi-Fi.
    if c.uniform and i.left:
        if i.dGL >= c.M:                     # GPS at least a margin newer than leaving home Wi-Fi
            return by_gps(), False
        if i.Lage >= c.AWAYAT:
            return FA, False                 # the phone never answered
        return HOLD, (i.trig == "ping" or (i.trig == "recheck" and i.Lage >= c.M))

    # Today's rule (the uniform ladder only gets here before home Wi-Fi has ever been seen).
    waited = i.trig in ("grace", "ping") or i.Wage >= c.GRACE
    if i.gps_home:
        if i.dGW >= 0:
            return GPS, False
    elif not (c.sticky and i.belief_home and not i.gps_decisive):
        return GPS, False
    elif i.dGW >= 0:
        return HOLD, False                   # indecisive fix since the change: keep believing home
    if waited:
        return FA, i.trig in ("wifi", "ping")
    return HOLD, False


def tracker_home(mode, gps_home):
    return True if mode in (HW, HR) else (gps_home if mode == GPS else False)
