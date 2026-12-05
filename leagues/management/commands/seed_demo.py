"""Create a demo league for local development.

    python manage.py seed_demo            # create it
    python manage.py seed_demo --reset    # delete the demo data and create it again

Creates: 1 organizer, 30 players, a 4-week league with 4 courts (6:00–9:00 pm,
30-minute games = 6 slots), and two doubles divisions with 7 and 8 teams.

By default the league started a week ago on today's weekday, so night 1 has
final scores, tonight's games that have already started have scores (the
first two slots final, the rest pending) and two nights are still to come.
Scores go through the real rules, so before 6 pm tonight has none yet. Pass --start YYYY-MM-DD for a league that hasn't started,
or --no-schedule to stop after creating teams.
"""

from __future__ import annotations

import random

from datetime import date, time, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from leagues.models import Court, Division, League, Registration, Team, TeamMembership

DEMO_SLUG = "demo-league"
DEMO_TIMEZONE = "America/Chicago"
DEMO_USER_PREFIX = "demo_"
DEFAULT_PASSWORD = "pickleball-demo"

FIRST_NAMES = [
    "Avery", "Blake", "Casey", "Dana", "Elliot", "Frankie", "Gray", "Harper",
    "Indy", "Jordan", "Kendall", "Logan", "Morgan", "Noel", "Oakley", "Parker",
    "Quinn", "Riley", "Sawyer", "Taylor", "Umi", "Val", "Wren", "Xen",
    "Yael", "Zion", "Ari", "Bo", "Cam", "Drew",
]
LAST_NAMES = [
    "Nguyen", "Patel", "Garcia", "Smith", "Kim", "Johnson", "Lopez", "Brown",
    "Khan", "Davis", "Martinez", "Wilson", "Ali", "Moore", "Taylor", "Clark",
    "Lewis", "Young", "Hall", "Allen", "King", "Wright", "Scott", "Green",
    "Baker", "Adams", "Nelson", "Hill", "Ramirez", "Campbell",
]
TEAM_NAMES = [
    "Dink Dynasty", "Kitchen Kings", "Net Ninjas", "Third Shot Drop", "Volley Llamas",
    "Erne Express", "Paddle Battle", "Lob City", "Spin Doctors", "Pickle Pros",
    "Smash Bros", "Baseline Bandits", "Drop Zone", "Rally Cats", "Court Jesters",
]
DIVISIONS = [("3.0–3.5", 7), ("4.0+", 8)]


class Command(BaseCommand):
    help = "Create a demo league (2 divisions of 7 and 8 teams, 4 courts, 4 weeks)."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Delete existing demo data first.")
        parser.add_argument(
            "--start",
            type=date.fromisoformat,
            help="League start date (YYYY-MM-DD). Defaults to one week ago today.",
        )
        parser.add_argument("--no-schedule", action="store_true", help="Only create the league and teams.")

    @transaction.atomic
    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("seed_demo only runs with DEBUG on; it creates users with a known password.")

        User = get_user_model()
        if options["reset"]:
            League.objects.filter(slug=DEMO_SLUG).delete()
            User.objects.filter(username__startswith=DEMO_USER_PREFIX).delete()
        elif League.objects.filter(slug=DEMO_SLUG).exists():
            raise CommandError("Demo league already exists. Run with --reset to recreate it.")

        # Every demo account shares one password, so hash it once (each hash
        # takes ~0.2s by design) and store the same hash on all 31 users.
        password_hash = make_password(DEFAULT_PASSWORD)

        today = timezone.localdate(timezone=ZoneInfo(DEMO_TIMEZONE))
        start = options["start"] or (today - timedelta(days=7))

        organizer = User.objects.create(
            username=f"{DEMO_USER_PREFIX}organizer",
            email="organizer@example.com",
            password=password_hash,
            first_name="Olivia",
            last_name="Organizer",
        )

        league = League(
            owner=organizer,
            name="Demo Pickleball League",
            slug=DEMO_SLUG,
            status=League.Status.REGISTRATION,
            start_date=start,
            num_weeks=4,
            play_weekdays=[start.weekday()],
            start_time=time(18, 0),
            end_time=time(21, 0),
            slot_minutes=30,
            matchups_per_pair=1,
            team_size=League.TeamSize.DOUBLES,
            timezone=DEMO_TIMEZONE,
        )
        league.full_clean()
        league.save()

        for i in range(1, 5):
            Court.objects.create(league=league, name=f"Court {i}", order=i)

        players = []
        for i, (first, last) in enumerate(zip(FIRST_NAMES, LAST_NAMES), start=1):
            user = User.objects.create(
                username=f"{DEMO_USER_PREFIX}player{i:02d}",
                email=f"player{i:02d}@example.com",
                password=password_hash,
                first_name=first,
                last_name=last,
            )
            players.append(user.player)  # Profile created by accounts.signals.

        team_names = iter(TEAM_NAMES)
        player_iter = iter(players)
        for order, (div_name, team_count) in enumerate(DIVISIONS, start=1):
            division = Division.objects.create(
                league=league, name=div_name, order=order, expected_teams=team_count
            )
            for _ in range(team_count):
                pair = [next(player_iter) for _ in range(league.team_size)]
                team = Team.objects.create(division=division, name=next(team_names), captain=pair[0])
                for player in pair:
                    Registration.objects.create(
                        division=division, player=player, status=Registration.Status.APPROVED
                    )
                    TeamMembership.objects.create(team=team, player=player)

        if not options["no_schedule"]:
            self._schedule_and_score(league, organizer)

        self.stdout.write(self.style.SUCCESS(
            f"Created '{league.name}' starting {start:%a %b %d, %Y}: "
            f"{league.divisions.count()} divisions, {Team.objects.filter(league=league).count()} teams, "
            f"{league.courts.count()} courts, {league.slots_per_night} slots/night, "
            f"{len(league.play_dates())} nights."
        ))
        self.stdout.write(
            f"Log in as '{organizer.username}' or 'demo_player01'…'demo_player30' "
            f"with password '{DEFAULT_PASSWORD}' (local development only)."
        )

    def _schedule_and_score(self, league, organizer):
        from scheduling.models import Game
        from scheduling.services import generate_schedule, publish_schedule
        from scoring.services import confirm_score, submit_score

        league.status = League.Status.SCHEDULING
        league.save()
        schedule = publish_schedule(generate_schedule(league, seed=42))
        rng = random.Random(42)
        now = timezone.now()

        def player_user(team):
            return team.memberships.select_related("player__user").first().player.user

        def random_score():
            loser = rng.choice([3, 5, 6, 7, 8, 9, 9, 10])
            win = 11 if loser <= 9 else 12
            return (win, loser) if rng.random() < 0.5 else (loser, win)

        games = Game.objects.filter(schedule=schedule).select_related("team_a", "team_b", "slot__night")
        finals = pending = 0
        for game in games.order_by("slot__night__date", "slot__index"):
            if game.slot.starts_at > now:
                continue  # players can't score a game before it starts
            score_a, score_b = random_score()
            report = submit_score(game, player_user(game.team_a), score_a, score_b)
            if now - game.slot.starts_at > timedelta(hours=12) or game.slot.index < 2:
                confirm_score(report, player_user(game.team_b))
                finals += 1
            else:
                pending += 1
        self.stdout.write(f"Published the schedule; {finals} final score(s), {pending} pending.")
