# Tests for WiFi-Anchored Presence

`presence_core.py` holds the ladder as one Python function. The three checks below all call it.

| Check | Question it answers | Run time |
|---|---|---|
| `test_blueprint_logic.py` | Do the blueprint's `mode` and `do_ping` templates decide what the ladder decides? | 10 seconds |
| `presence_model.py` | Does the ladder hold its properties under every ordering of events? | about 15 minutes |
| `presence_replay.py` | How does the ladder behave on recorded history? | 1 minute |

## test_blueprint_logic.py

Renders the two templates with Jinja2 and compares them with `presence_core.ladder` for 129,600 combinations of facts, trigger and timings. It also checks the battery rule, which only the blueprint has. Run it after any edit to `mode` or `do_ping`.

It does not cover the `f` template, which reads Home Assistant state. Render that in Developer tools after editing it.

Needs `jinja2` and `pyyaml`.

## presence_model.py

A small model of one person, a phone and a router. The person is in the house, in the home zone without WiFi, near (under 500 m), far, or far and on another network. The app reports its WiFi network late or never. A GPS fix can be fresh, stale (up to 5 minutes old), coarse, or drifting (coarse and wrong). The router sees the phone join and leave. Timers fire.

The checker visits every reachable state and tests these properties. With `-v` it prints the shortest event sequence that breaks each one.

| Property | Meaning |
|---|---|
| P1 | The app reports home WiFi, so the tracker says home. |
| PH | WiFi or the router proved the person home and they have not left, so the tracker never says away. Holds if the phone answers the location request. |
| PO | The app reports another network and no newer router sighting exists, so the tracker says away. |
| LA | After the last move, one truthful report with an accurate fix leaves the tracker correct. |
| LF | The same with only coarse fixes, for a person who is home or far away. |
| LN | The same with only coarse fixes, for a person who is near. |

The blueprint (variant `Z`) fails LN on purpose. A coarse fix 100 to 500 m from home looks the same as drift, so the tracker keeps saying home until an accurate fix, a far fix or another network arrives. The previous blueprint (`E`) fails PH.

## presence_replay.py

Replays recorded history through each variant and scores it against a hindsight view of when each person was home. That view uses the router's tracker, accurate fixes and WiFi reports from both sides of each moment.

The data file holds location history, so it is not in this repository. The docstring gives its shape. Export it with `history/history_during_period` for the app's tracker (with attributes), the app's WiFi sensor, the router's tracker and the person.

On ten days of one household's history (four phones), replaying the previous rules reproduced the recorded person states exactly. The previous rules gave 22 false aways, 104 minutes in total. The blueprint gave none, and registered departures a median of 3.9 minutes later.
