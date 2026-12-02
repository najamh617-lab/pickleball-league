import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from scoring.models import ScoreReport


@pytest.fixture
def game(division, make_team, make_game):
    return make_game(make_team(division, name="A"), make_team(division, name="B"))


@pytest.fixture
def reporter(game):
    return game.team_a.memberships.first().player.user


def test_valid_report(game, reporter):
    report = ScoreReport(game=game, submitted_by=reporter, submitting_team=game.team_a, score_a=11, score_b=7)
    report.full_clean()


def test_report_must_follow_score_rules(game, reporter):
    report = ScoreReport(game=game, submitted_by=reporter, submitting_team=game.team_a, score_a=11, score_b=10)
    with pytest.raises(ValidationError, match="win by"):
        report.full_clean()


def test_only_teams_in_the_game_can_report(game, reporter, division, make_team):
    outsider = make_team(division, name="C")
    report = ScoreReport(game=game, submitted_by=reporter, submitting_team=outsider, score_a=11, score_b=7)
    with pytest.raises(ValidationError, match="Only a team playing"):
        report.full_clean()


def test_only_one_pending_report_per_game(game, reporter):
    ScoreReport.objects.create(game=game, submitted_by=reporter, submitting_team=game.team_a, score_a=11, score_b=7)
    with pytest.raises(IntegrityError), transaction.atomic():
        ScoreReport.objects.create(
            game=game, submitted_by=reporter, submitting_team=game.team_b, score_a=7, score_b=11
        )
