from __future__ import annotations

from zoneinfo import available_timezones

from django import forms
from django.forms import inlineformset_factory

from accounts.models import Player
from scoring.tiebreakers import TIEBREAKER_LABELS

from .models import WEEKDAY_NAMES, Division, League, Registration
from .services import league_takes_registrations

COMMON_TIMEZONES = [
    "America/New_York",
    "America/Chicago",
    "America/Denver",
    "America/Phoenix",
    "America/Los_Angeles",
    "America/Anchorage",
    "Pacific/Honolulu",
]
TIMEZONE_CHOICES = [(tz, tz.replace("_", " ")) for tz in COMMON_TIMEZONES] + [
    (tz, tz.replace("_", " ")) for tz in sorted(available_timezones()) if tz not in COMMON_TIMEZONES and "/" in tz
]
WEEKDAY_CHOICES = [(i, name) for i, name in enumerate(["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"])]


class DateInput(forms.DateInput):
    input_type = "date"


class TimeInput(forms.TimeInput):
    input_type = "time"


class LeagueBasicsForm(forms.ModelForm):
    play_weekdays = forms.TypedMultipleChoiceField(
        choices=WEEKDAY_CHOICES,
        coerce=int,
        widget=forms.CheckboxSelectMultiple,
        label="Play nights",
    )
    timezone = forms.ChoiceField(choices=TIMEZONE_CHOICES, initial="America/Chicago")

    class Meta:
        model = League
        fields = ["name", "start_date", "num_weeks", "play_weekdays", "team_size", "timezone"]
        widgets = {"start_date": DateInput()}
        labels = {"num_weeks": "Number of weeks", "team_size": "Format"}


DivisionFormSet = inlineformset_factory(
    League,
    Division,
    fields=["name", "expected_teams", "max_teams"],
    labels={"name": "Division (skill level)", "expected_teams": "Expected teams", "max_teams": "Team limit"},
    extra=1,
    min_num=1,
    validate_min=True,
    can_delete=True,
)


class CourtsTimeForm(forms.ModelForm):
    court_count = forms.IntegerField(min_value=1, max_value=40, label="Number of courts")

    class Meta:
        model = League
        fields = ["start_time", "end_time", "slot_minutes", "changeover_minutes", "max_games_per_night"]
        widgets = {"start_time": TimeInput(), "end_time": TimeInput()}
        labels = {
            "start_time": "First game starts",
            "end_time": "Last game ends by",
            "slot_minutes": "Minutes per game",
            "changeover_minutes": "Minutes between games",
            "max_games_per_night": "Max games per night (optional)",
        }


TIEBREAKER_CHOICES = [("", "—")] + list(TIEBREAKER_LABELS.items())


class FormatForm(forms.ModelForm):
    rule_1 = forms.ChoiceField(choices=TIEBREAKER_CHOICES[1:], label="Rank by")
    rule_2 = forms.ChoiceField(choices=TIEBREAKER_CHOICES, required=False, label="Then by")
    rule_3 = forms.ChoiceField(choices=TIEBREAKER_CHOICES, required=False, label="Then by")
    rule_4 = forms.ChoiceField(choices=TIEBREAKER_CHOICES, required=False, label="Then by")

    LOCKED_FIELDS = ["matchups_per_pair", "points_to_win", "win_by"]

    class Meta:
        model = League
        fields = ["matchups_per_pair", "points_to_win", "win_by", "forfeit_winner_score", "forfeit_loser_score"]
        labels = {
            "matchups_per_pair": "Times each pair of teams plays",
            "points_to_win": "Games to",
            "win_by": "Win by",
            "forfeit_winner_score": "Forfeit score (winner)",
            "forfeit_loser_score": "Forfeit score (loser)",
        }

    def __init__(self, *args, locked: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        rules = list(self.instance.tiebreakers or [])
        for i in range(4):
            self.fields[f"rule_{i + 1}"].initial = rules[i] if i < len(rules) else ""
        if locked:
            for name in self.LOCKED_FIELDS:
                self.fields[name].disabled = True
                self.fields[name].help_text = "Locked: the schedule is published."

    def clean(self):
        cleaned = super().clean()
        rules = [cleaned.get(f"rule_{i}") for i in range(1, 5)]
        rules = [r for r in rules if r]
        if len(set(rules)) != len(rules):
            raise forms.ValidationError("Each ranking rule can only be used once.")
        self.instance.tiebreakers = rules
        return cleaned


class FixForm(forms.Form):
    kind = forms.CharField()
    value = forms.IntegerField(min_value=1)


class RegisterForm(forms.Form):
    MODE_NEW_TEAM = "new_team"
    MODE_SOLO = "solo"

    division = forms.ModelChoiceField(queryset=Division.objects.none(), empty_label=None)
    mode = forms.ChoiceField(
        choices=[
            (MODE_NEW_TEAM, "I'm starting a team (I'll get a link to invite my partner)"),
            (MODE_SOLO, "I need a partner (the organizer will pair me)"),
        ],
        widget=forms.RadioSelect,
        initial=MODE_NEW_TEAM,
    )
    team_name = forms.CharField(max_length=60, required=False)

    def __init__(self, *args, league: League, **kwargs):
        super().__init__(*args, **kwargs)
        if league_takes_registrations(league):
            self.fields["division"].queryset = league.divisions.filter(registration_open=True)
        if league.team_size == 1:
            self.fields["mode"].choices = [(self.MODE_NEW_TEAM, "Register")]
            self.fields["team_name"].label = "Name shown on the schedule"

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("mode") == self.MODE_NEW_TEAM and not cleaned.get("team_name", "").strip():
            self.add_error("team_name", "Give your team a name.")
        return cleaned


class TeamForm(forms.Form):
    name = forms.CharField(max_length=60)
    division = forms.ModelChoiceField(queryset=Division.objects.none(), empty_label=None)
    players = forms.ModelMultipleChoiceField(
        queryset=Player.objects.none(), required=False, widget=forms.CheckboxSelectMultiple
    )

    def __init__(self, *args, league: League, team=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.league = league
        self.fields["division"].queryset = league.divisions.all()
        registered = Registration.objects.filter(league=league).exclude(status=Registration.Status.WITHDRAWN)
        queryset = Player.objects.filter(registrations__in=registered)
        if team is not None:
            queryset = queryset | Player.objects.filter(memberships__team=team)
        self.fields["players"].queryset = queryset.distinct().order_by("display_name")
        self.fields["players"].help_text = (
            f"Up to {league.team_size}. Only players who've signed up and registered for this league are listed."
        )

    def clean_players(self):
        players = list(self.cleaned_data["players"])
        if len(players) > self.league.team_size:
            raise forms.ValidationError(f"Pick at most {self.league.team_size}.")
        return players


class RainoutForm(forms.Form):
    reason = forms.CharField(max_length=200, required=False, initial="Rain")
    extra_slots = forms.IntegerField(min_value=0, max_value=6, initial=0, required=False)


def weekday_names(days) -> str:
    return ", ".join(WEEKDAY_NAMES[d] for d in sorted(days))
