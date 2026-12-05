"""Score submission, confirmation, disputes, overrides, forfeits and standings."""

from datetime import timedelta

import pytest
from django.utils import timezone

from scheduling.models import Game, Schedule, TimeSlot
from scoring import services
from scoring.models import ScoreReport


@pytest.fixture
def published(schedule):
    schedule.status = Schedule.Status.PUBLISHED
    schedule.save()
    return schedule


@pytest.fixture
def game(published, division, make_team, make_game, slot):
    # Already started: players can only score games that have begun.
    slot.starts_at = timezone.now() - timedelta(hours=1)
    slot.save()
    return make_game(make_team(division, name="Aces"), make_team(division, name="Bangers"))


def member(team):
    return team.memberships.first().player.user


def test_submit_then_confirm_makes_game_final(game):
    report = services.submit_score(game, member(game.team_a), 11, 6)
    assert report.status == ScoreReport.Status.PENDING
    game.refresh_from_db()
    assert game.status == Game.Status.SCHEDULED  # pending doesn't count yet

    services.confirm_score(report, member(game.team_b))
    game.refresh_from_db()
    assert (game.status, game.score_a, game.score_b, game.winner_id) == ("final", 11, 6, game.team_a_id)
    assert game.result_source == Game.ResultSource.CONFIRMED


def test_submitting_team_cannot_confirm_itself(game):
    report = services.submit_score(game, member(game.team_a), 11, 6)
    with pytest.raises(services.ScoringError, match="other team"):
        services.confirm_score(report, member(game.team_a))


def test_outsiders_cannot_submit(game, make_user):
    with pytest.raises(services.ScoringError, match="Only players"):
        services.submit_score(game, make_user(), 11, 6)


def test_invalid_score_rejected(game):
    with pytest.raises(services.ScoringError, match="tie"):
        services.submit_score(game, member(game.team_a), 11, 11)
    with pytest.raises(services.ScoringError, match="win by"):
        services.submit_score(game, member(game.team_a), 11, 10)


def test_matching_reports_from_both_teams_auto_confirm(game):
    services.submit_score(game, member(game.team_a), 12, 10)
    services.submit_score(game, member(game.team_b), 12, 10)
    game.refresh_from_db()
    assert game.status == Game.Status.FINAL


def test_conflicting_report_disputes_the_first(game):
    first = services.submit_score(game, member(game.team_a), 11, 6)
    second = services.submit_score(game, member(game.team_b), 6, 11)
    first.refresh_from_db()
    assert first.status == ScoreReport.Status.DISPUTED
    assert second.status == ScoreReport.Status.PENDING
    assert list(services.disputed_games(game.schedule.league)) == []  # a pending one is still open
    services.dispute_score(second, member(game.team_a), "We won")
    assert list(services.disputed_games(game.schedule.league)) == [game]


def test_resubmitting_replaces_own_pending(game):
    first = services.submit_score(game, member(game.team_a), 11, 6)
    services.submit_score(game, member(game.team_a), 11, 7)
    first.refresh_from_db()
    assert first.status == ScoreReport.Status.SUPERSEDED
    assert services.pending_report(game).score_b == 7


def test_scores_need_a_published_schedule(schedule, division, make_team, make_game):
    draft_game = make_game(make_team(division), make_team(division))
    with pytest.raises(services.ScoringError, match="published"):
        services.submit_score(draft_game, member(draft_game.team_a), 11, 3)


def test_organizer_override_closes_pending(game, organizer):
    services.submit_score(game, member(game.team_a), 11, 6)
    services.override_score(game, organizer, 9, 11)
    game.refresh_from_db()
    assert (game.status, game.winner_id, game.result_source) == ("final", game.team_b_id, "override")
    assert not game.score_reports.filter(status="pending").exists()


def test_only_organizers_override(game):
    with pytest.raises(services.ScoringError, match="organizer"):
        services.override_score(game, member(game.team_a), 11, 0)


def test_forfeit_uses_league_default_score(game, organizer):
    league = game.schedule.league
    league.forfeit_winner_score, league.forfeit_loser_score = 11, 0
    league.save()
    services.mark_forfeit(game, organizer, game.team_a)
    game.refresh_from_db()
    assert (game.status, game.score_a, game.score_b, game.winner_id) == ("forfeit", 0, 11, game.team_b_id)


def test_cancel_and_reset(game, organizer):
    services.override_score(game, organizer, 11, 3)
    services.cancel_game(game, organizer)
    game.refresh_from_db()
    assert game.status == "cancelled" and game.score_a is None and game.winner_id is None
    services.reset_game(game, organizer)
    game.refresh_from_db()
    assert game.status == "scheduled"
    with pytest.raises(services.ScoringError, match="cancelled"):
        services.cancel_game(game, organizer)
        services.submit_score(game, member(game.team_a), 11, 3)


def test_final_game_cannot_be_resubmitted_by_players(game, organizer):
    services.override_score(game, organizer, 11, 3)
    with pytest.raises(services.ScoringError, match="final score"):
        services.submit_score(game, member(game.team_a), 11, 5)


def test_division_standings_count_only_final_and_forfeit(published, division, make_team, make_game, organizer, league):
    from datetime import datetime, timezone

    from scheduling.models import TimeSlot

    a, b, c = (make_team(division, name=n) for n in "ABC")
    slots = [TimeSlot.objects.get()]
    for i in (1, 2):
        slots.append(TimeSlot.objects.create(night=slots[0].night, index=i, starts_at=datetime(2026, 1, 6, i, tzinfo=timezone.utc)))
    TimeSlot.objects.filter(pk=slots[0].pk).update(starts_at=datetime(2026, 1, 6, tzinfo=timezone.utc))
    g1 = make_game(a, b, game_slot=slots[0])
    g2 = make_game(a, c, game_slot=slots[1])
    g3 = make_game(b, c, game_slot=slots[2])
    services.override_score(g1, organizer, 11, 4)  # A beats B
    services.mark_forfeit(g2, organizer, a)  # C wins by forfeit
    services.submit_score(g3, member(b), 11, 2)  # pending: ignored

    rows = services.division_standings(division, published)
    by = {r.team.name: r for r in rows}
    assert (by["A"].wins, by["A"].losses) == (1, 1)
    assert (by["B"].wins, by["B"].losses) == (0, 1)
    assert (by["C"].wins, by["C"].losses) == (1, 0)
    assert rows[0].team.name == "C"


def test_reports_awaiting_lists_only_other_teams_reports(game):
    services.submit_score(game, member(game.team_a), 11, 6)
    assert services.reports_awaiting(member(game.team_a)) == []
    assert len(services.reports_awaiting(member(game.team_b))) == 1


def test_reset_settles_an_old_dispute(game, organizer):
    """A reset game starts clean; it must not stay on the organizer's dispute list."""
    report = services.submit_score(game, member(game.team_a), 11, 6)
    services.dispute_score(report, member(game.team_b), "We won")
    services.override_score(game, organizer, 11, 6)
    services.reset_game(game, organizer)
    assert list(services.disputed_games(game.schedule.league)) == []
    report.refresh_from_db()
    assert report.note == "We won"  # history is kept
    assert report.responded_by == member(game.team_b)


def test_cannot_confirm_a_score_from_a_replaced_schedule(game):
    report = services.submit_score(game, member(game.team_a), 11, 6)
    Schedule.objects.filter(pk=game.schedule_id).update(status=Schedule.Status.SUPERSEDED)
    with pytest.raises(services.ScoringError, match="published"):
        services.confirm_score(report, member(game.team_b))


def test_organizer_sees_scores_waiting_for_confirmation(game):
    report = services.submit_score(game, member(game.team_a), 11, 6)
    assert list(services.unconfirmed_reports(game.schedule.league)) == [report]
    services.confirm_score(report, member(game.team_b))
    assert list(services.unconfirmed_reports(game.schedule.league)) == []


def test_players_cannot_score_a_game_before_it_starts(game):
    TimeSlot.objects.filter(pk=game.slot_id).update(starts_at=timezone.now() + timedelta(hours=2))
    game.refresh_from_db()
    with pytest.raises(services.ScoringError, match="hasn't started"):
        services.submit_score(game, member(game.team_a), 11, 6)
    assert not game.score_reports.exists()


def test_players_can_score_once_the_game_starts(game):
    TimeSlot.objects.filter(pk=game.slot_id).update(starts_at=timezone.now() - timedelta(minutes=1))
    game.refresh_from_db()
    services.submit_score(game, member(game.team_a), 11, 6)


def test_organizer_can_still_enter_an_early_result(game, organizer):
    TimeSlot.objects.filter(pk=game.slot_id).update(starts_at=timezone.now() + timedelta(days=7))
    game.refresh_from_db()
    services.override_score(game, organizer, 11, 6)  # e.g. a game played early by agreement
