# Pickleball League Platform

A mobile-first Django + HTMX app for running recreational pickleball leagues:
setting up a league, registration and team formation, round-robin scheduling
with court assignment, rain-out make-ups, score entry and confirmation,
standings with configurable tiebreakers, and a public live scoreboard.

## Quick start (VS Code, macOS)

```bash
cd pickleball-league
python3.12 -m venv .venv          # 3.12 or 3.13; Django does not run on 3.15 yet
source .venv/bin/activate
pip install -r requirements-dev.txt
python manage.py migrate
python manage.py seed_demo          # demo league with a published, partly scored schedule
python manage.py createsuperuser    # optional: for /admin/
python manage.py runserver
```

Open http://127.0.0.1:8000. In VS Code, the **Run and Debug** panel has
"Django: runserver" and "Django: seed demo league". Tests appear in the
**Testing** panel, or run `pytest`. (Pick the `.venv` interpreter when VS Code asks.)

Demo logins (local only), password `pickleball-demo`:

| Username | Role |
|---|---|
| `demo_organizer` | Organizer of the demo league |
| `demo_player01` … `demo_player30` | Players (two per team) |

The demo league started a week ago on today's weekday, so **tonight is live**:
some games are final, some pending confirmation, and the board refreshes itself.
`python manage.py seed_demo --reset` rebuilds it; `--start 2027-03-02` makes one
that hasn't started; `--no-schedule` stops after creating teams.

## How it works

**Roles.** Spectators need no account. Players sign up, register for a division,
see their schedule and enter scores for their own games. Organizers (a league's
owner and co-organizers) control everything about their own leagues. Every
permission is checked on the server.

**Organizer flow.** Organize → New league → Basics → Divisions → Courts & time →
Format → Check & open. The check shows whether the games fit (games needed =
R × N(N−1)/2 per division vs. courts × slots × nights) and offers one-click fixes
(more weeks, more courts, later end time, shorter games, fewer matchups). Then
open registration, manage teams, close registration, build the schedule, preview
it, swap or move games, and publish.

**Players.** Register by starting a team (you get an invite link for your partner)
or as a solo player (the organizer pairs you). Organizers can create and edit
any team.

**Scores.** Either team reports; the other confirms or disputes. Matching reports
from both teams confirm automatically. Scores must be valid pickleball scores
(default to 11, win by 2: 12–10 is fine, 13–10 and 11–10 aren't). Organizers can
override, record forfeits (default 11–0), cancel or reset games. Only confirmed,
overridden and forfeit results count in standings.

**Standings.** Ordered rules, default win %, then total points scored; head-to-head
and point differential are also available. Ties are broken within the tied group
only; head-to-head applies only when every tied team has played the others;
teams still level share a rank (T-3).

**Rain-outs.** Organizer → Nights → Rain-out moves that night's unplayed games into
open court time on later nights, never double-booking a team. If there isn't room,
it changes nothing and offers to add game slots to the end of the remaining nights.

## Code map

| Path | What's there |
|---|---|
| `scheduling/engine.py` | Pure-Python scheduler: circle-method round robin, byes, round→night allocation, slot packing, court rotation, make-up placement |
| `scheduling/feasibility.py` | Feasibility check and fix search (uses the engine, so it never disagrees with it) |
| `scheduling/services.py` | Generate, publish, swap, move, rain-outs (database side) |
| `scoring/rules.py`, `scoring/standings.py` | Pure score validation and standings |
| `scoring/services.py` | Submit / confirm / dispute / override / forfeit |
| `leagues/services.py` | Registration and team formation rules |
| `*/views.py`, `templates/` | Pages; HTMX polls `templates/scheduling/_board.html` |
| `*/tests/` | 200+ pytest tests, including the scheduler properties and every standings rule |

## Deploying

Any host that runs Python works (Render, Railway, Fly.io, a VPS). Set the
variables in `.env.example`, then:

```bash
pip install -r requirements.txt
python manage.py migrate
python manage.py collectstatic --noinput
gunicorn config.wsgi
```

Static files are served by WhiteNoise. Password-reset emails print to the console
until SMTP settings are provided.

## Product decisions

The client wasn't available, so these were decided on common sense
(December 2026). Each one matches how the app works today. Revisit 1 and 2
first if the client disagrees: changing them means real rework.

1. **Fixed teams for the season.** Not rotating partners, which would need a
   different scheduler and individual rankings.
2. **One game per match**, not best of 3. One 30-minute slot, one score.
3. **"Games per night" is an optional cap on the total**, not a per-team
   number. The scheduler already spreads games evenly across teams.
4. **Divisions share all courts in every time slot**, so no court sits empty
   when divisions differ in size.
5. **Ranking: win %, then total points scored**, as the client asked.
   Organizers can switch to point differential or head-to-head in setup.
6. **Unconfirmed scores stay "pending"** until the other team confirms or the
   organizer settles them. There's no auto-confirm; the organizer dashboard
   lists every pending score.
7. **Rained-out games move to open spots on later nights.** The organizer can
   cancel individual games that can't be made up.
8. **Substitutes are allowed informally** and the game counts for the team.
   Subs aren't tracked; a no-show is recorded as a forfeit.
9. **Sign-ups are approved automatically.** A division can have a team limit,
   with a waitlist beyond it.
10. **Games to 11, win by 2** by default. Organizers can change the target.
11. **The public sees team names and players' chosen display names.** Email
    and phone are visible only to organizers.
12. **Players can't report a score before the game starts.** Organizers can
    still enter early results.
13. **No playoffs or reminders in this version** (see below).

## Not included

Court booking and payments (out of scope by request), push/SMS notifications,
playoffs/brackets, live point-by-point scoring, and undoing a rain-out (move
games back individually instead).
