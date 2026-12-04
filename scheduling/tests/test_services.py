"""Generating, publishing, editing schedules and rain-outs against the database."""

from collections import Counter
from datetime import date, time

import pytest
from django.core.management import call_command

from leagues.models import League, Team
from scheduling import services
from scheduling.models import Game, Night, Schedule, TimeSlot
from scoring import services as scoring


@pytest.fixture
def demo(db, settings):
    settings.DEBUG = True
    call_command("seed_demo", start=date(2027, 1, 5), no_schedule=True)
    return League.objects.get(slug="demo-league")


def test_generate_persists_a_valid_schedule(demo):
    schedule = services.generate_schedule(demo, seed=3)
    assert schedule.status == Schedule.Status.DRAFT
    assert schedule.nights.count() == 4
    assert TimeSlot.objects.filter(night__schedule=schedule).count() == 24
    assert schedule.games.count() == 49
    assert schedule.byes.count() == 7  # odd division: one bye per team
    # No team twice in one slot, straight from the database.
    per_slot = Counter()
    for g in schedule.games.all():
        per_slot[(g.slot_id, g.team_a_id)] += 1
        per_slot[(g.slot_id, g.team_b_id)] += 1
    assert max(per_slot.values()) == 1
    # Slots are in the league's local time.
    first = TimeSlot.objects.filter(night__schedule=schedule).order_by("starts_at").first()
    assert first.starts_at.astimezone(__import__("zoneinfo").ZoneInfo(demo.timezone)).time() == time(18, 0)
    demo.refresh_from_db()
    assert demo.status == League.Status.SCHEDULING


def test_regenerate_replaces_draft_and_publish_goes_live(demo):
    first = services.generate_schedule(demo, seed=1)
    second = services.generate_schedule(demo, seed=2)
    assert not Schedule.objects.filter(pk=first.pk).exists()
    services.publish_schedule(second)
    second.refresh_from_db()
    demo.refresh_from_db()
    assert second.status == Schedule.Status.PUBLISHED and demo.status == League.Status.ACTIVE
    assert not demo.divisions.filter(registration_open=True).exists()
    with pytest.raises(services.SchedulingError, match="draft"):
        services.publish_schedule(second)


def test_cannot_regenerate_after_scores(demo):
    schedule = services.publish_schedule(services.generate_schedule(demo, seed=1))
    scoring.override_score(schedule.games.first(), demo.owner, 11, 4)
    with pytest.raises(services.SchedulingError, match="already have scores"):
        services.generate_schedule(demo)


def test_division_needs_two_teams(demo):
    division = demo.divisions.first()
    Team.objects.filter(division=division).exclude(pk=division.teams.first().pk).delete()
    with pytest.raises(services.SchedulingError, match="needs at least 2"):
        services.generate_schedule(demo)


def test_infeasible_settings_are_refused_not_truncated(demo):
    services.set_court_count(demo, 1)
    with pytest.raises(services.SchedulingError):
        services.generate_schedule(demo)
    assert not Schedule.objects.exists()


def test_feasibility_and_fix_options(demo):
    services.set_court_count(demo, 1)
    report = services.feasibility_for(demo, actual=True)
    assert not report.feasible
    options = services.fix_options(demo, report.fixes)
    kinds = {o.kind for o in options}
    assert {"num_weeks", "courts"} <= kinds
    fix = next(o for o in options if o.kind == "courts")
    services.apply_fix(demo, fix.kind, fix.value)
    assert services.feasibility_for(demo, actual=True).feasible


def test_expected_counts_used_before_teams_exist(demo):
    division = demo.divisions.first()
    division.expected_teams = 30
    division.save()
    assert services.team_counts(demo, actual=False)[division.name] == 30
    assert services.team_counts(demo, actual=True)[division.name] == 7


def test_swap_keeps_slots_and_checks_conflicts(demo):
    schedule = services.generate_schedule(demo, seed=5)
    games = list(schedule.games.order_by("slot__night__date", "slot__index", "court__order"))
    a = games[0]
    a_teams = (a.team_a_id, a.team_b_id)
    slots_before = {g.id: (g.slot_id, g.court_id) for g in games}
    for b in (g for g in games if g.slot.night_id != a.slot.night_id):
        b_teams = (b.team_a_id, b.team_b_id)
        try:
            services.swap_games(a, b)
            break
        except services.SchedulingError:
            continue
    else:
        pytest.fail("no valid swap found")
    a.refresh_from_db()
    b.refresh_from_db()
    assert (a.team_a_id, a.team_b_id) == b_teams and (b.team_a_id, b.team_b_id) == a_teams
    assert (a.slot_id, a.court_id) == slots_before[a.id]  # matchups moved, cells didn't


def test_swap_refuses_double_booking(demo):
    schedule = services.generate_schedule(demo, seed=5)
    slot = TimeSlot.objects.filter(night__schedule=schedule, games__isnull=False).first()
    in_slot = list(slot.games.all())
    assert len(in_slot) >= 2
    # Find a game elsewhere that shares a team with in_slot[1] but not in_slot[0].
    target_teams = {in_slot[1].team_a_id}
    other = (
        schedule.games.exclude(slot=slot)
        .filter(team_a_id__in=target_teams)
        .exclude(team_b_id__in=[in_slot[0].team_a_id, in_slot[0].team_b_id])
        .first()
    )
    if other is None:
        pytest.skip("no suitable game for this seed")
    with pytest.raises(services.SchedulingError, match="twice"):
        services.swap_games(in_slot[0], other)


def test_move_to_open_cell(demo):
    schedule = services.generate_schedule(demo, seed=5)
    slot, court = services.open_cells(schedule)[-1]
    game = next(
        g for g in schedule.games.all()
        if not Game.objects.filter(slot=slot).filter(team_a_id__in=[g.team_a_id, g.team_b_id]).exists()
        and not Game.objects.filter(slot=slot).filter(team_b_id__in=[g.team_a_id, g.team_b_id]).exists()
    )
    services.move_game(game, slot, court)
    game.refresh_from_db()
    assert (game.slot, game.court) == (slot, court)


def test_scored_games_cannot_be_moved(demo):
    schedule = services.publish_schedule(services.generate_schedule(demo, seed=5))
    game = schedule.games.first()
    scoring.override_score(game, demo.owner, 11, 3)
    slot, court = services.open_cells(schedule)[-1]
    with pytest.raises(services.SchedulingError, match="already has a score"):
        services.move_game(game, slot, court)


def test_rainout_moves_games_into_later_open_cells(demo):
    schedule = services.publish_schedule(services.generate_schedule(demo, seed=5))
    night = schedule.nights.order_by("date").first()
    moving = set(Game.objects.filter(slot__night=night).values_list("id", flat=True))
    plan = services.cancel_night(night, reason="Rain")
    assert set(plan.moves) == moving
    night.refresh_from_db()
    assert night.status == Night.Status.CANCELLED
    for game in Game.objects.filter(id__in=moving):
        assert game.slot.night.date > night.date
        assert game.original_slot.night == night
    # Still no team twice in a slot anywhere.
    per_slot = Counter()
    for g in schedule.games.all():
        per_slot[(g.slot_id, g.team_a_id)] += 1
        per_slot[(g.slot_id, g.team_b_id)] += 1
    assert max(per_slot.values()) == 1
    with pytest.raises(services.SchedulingError, match="already cancelled"):
        services.cancel_night(night)


def test_rainout_without_room_is_all_or_nothing_and_extra_slots_fix_it(demo):
    # Tight league: 2 courts, 4 slots → 8 per night; 49 games need 32+ per... use fewer games.
    demo.end_time = time(20, 0)  # 4 slots
    demo.save()
    services.set_court_count(demo, 4)
    schedule = services.publish_schedule(services.generate_schedule(demo, seed=5))
    last = schedule.nights.order_by("date").last()
    second_last = schedule.nights.order_by("-date")[1]
    before = dict(Game.objects.filter(schedule=schedule).values_list("id", "slot_id"))
    # The second-to-last night only has one later night to absorb its games.
    plan = services.plan_rainout(second_last)
    if plan.ok:
        pytest.skip("enough room with this seed")
    with pytest.raises(services.SchedulingError, match="Adding"):
        services.cancel_night(second_last)
    assert dict(Game.objects.filter(schedule=schedule).values_list("id", "slot_id")) == before
    second_last.refresh_from_db()
    assert second_last.status == Night.Status.SCHEDULED

    needed = services.extra_slots_needed(second_last)
    assert needed is not None
    services.cancel_night(second_last, extra_slots=needed)
    assert TimeSlot.objects.filter(night=last).count() > 4


def test_rainout_of_last_night_cannot_be_made_up(demo):
    schedule = services.publish_schedule(services.generate_schedule(demo, seed=5))
    last = schedule.nights.order_by("date").last()
    with pytest.raises(services.SchedulingError, match="can't be made up"):
        services.cancel_night(last)


# --- Stale drafts: a draft must match the league when it's published ------


def _publish_after(demo, change):
    draft = services.generate_schedule(demo, seed=1)
    change(demo)
    demo.refresh_from_db()
    draft.refresh_from_db()
    return draft


@pytest.mark.parametrize(
    ("change", "label"),
    [
        (lambda lg: services.set_court_count(lg, 3), "courts"),
        (lambda lg: League.objects.filter(pk=lg.pk).update(end_time=time(20, 0)), "game times"),
        (lambda lg: League.objects.filter(pk=lg.pk).update(timezone="America/New_York"), "game times"),
        (lambda lg: League.objects.filter(pk=lg.pk).update(num_weeks=5), "play dates"),
        (lambda lg: League.objects.filter(pk=lg.pk).update(matchups_per_pair=2), "times each pair plays"),
        (lambda lg: League.objects.filter(pk=lg.pk).update(max_games_per_night=10), "games per night"),
        (lambda lg: Team.objects.create(division=lg.divisions.first(), name="Late Entry"), "teams"),
    ],
)
def test_stale_draft_cannot_be_published(demo, change, label):
    draft = _publish_after(demo, change)
    assert label in services.schedule_changes(draft)
    with pytest.raises(services.SchedulingError, match="Regenerate"):
        services.publish_schedule(draft)
    draft.refresh_from_db()
    assert draft.status == Schedule.Status.DRAFT


def test_fresh_draft_has_no_changes_and_publishes(demo):
    draft = services.generate_schedule(demo, seed=1)
    assert services.schedule_changes(draft) == []
    services.publish_schedule(draft)


def test_manual_swaps_do_not_make_a_draft_stale(demo):
    draft = services.generate_schedule(demo, seed=1)
    games = list(draft.games.order_by("slot__night__date", "slot__index", "id"))
    for first in games:
        for other in games:
            if other.slot_id == first.slot_id:
                continue
            try:
                services.swap_games(first, other)
            except services.SchedulingError:
                continue  # that pair would double-book a team; try the next
            assert services.schedule_changes(draft) == []
            return
    pytest.fail("no legal swap found in the demo draft")


def test_regenerating_clears_the_warning(demo):
    _publish_after(demo, lambda lg: services.set_court_count(lg, 3))
    fresh = services.generate_schedule(demo, seed=2)
    assert services.schedule_changes(fresh) == []
    assert not fresh.games.exclude(court__is_active=True).exists()
