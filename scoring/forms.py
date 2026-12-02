from django import forms


class ScoreForm(forms.Form):
    score_a = forms.IntegerField(min_value=0, max_value=99, widget=forms.NumberInput(attrs={"inputmode": "numeric"}))
    score_b = forms.IntegerField(min_value=0, max_value=99, widget=forms.NumberInput(attrs={"inputmode": "numeric"}))

    def __init__(self, *args, game=None, **kwargs):
        super().__init__(*args, **kwargs)
        if game is not None:
            self.fields["score_a"].label = game.team_a.name
            self.fields["score_b"].label = game.team_b.name


class DisputeForm(forms.Form):
    note = forms.CharField(max_length=200, required=False, label="What's wrong? (optional)")
