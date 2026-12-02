from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UserCreationForm

from .models import Player


class SignupForm(UserCreationForm):
    first_name = forms.CharField(max_length=60)
    last_name = forms.CharField(max_length=60)
    email = forms.EmailField()
    phone = forms.CharField(max_length=30, required=False, help_text="Optional. Shown only to organizers.")

    class Meta(UserCreationForm.Meta):
        model = get_user_model()
        fields = ["username", "first_name", "last_name", "email"]

    def clean_email(self):
        email = self.cleaned_data["email"].lower()
        if get_user_model().objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("An account with this email already exists. Try logging in.")
        return email

    def save(self, commit=True):
        user = super().save(commit=commit)
        if commit:
            # accounts.signals created the profile; fill in the phone number.
            user.player.phone = self.cleaned_data.get("phone", "")
            user.player.save(update_fields=["phone"])
        return user


class ProfileForm(forms.ModelForm):
    email = forms.EmailField()

    class Meta:
        model = Player
        fields = ["display_name", "phone"]
        labels = {"display_name": "Name shown on teams"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["email"].initial = self.instance.user.email

    def clean_email(self):
        email = self.cleaned_data["email"].lower()
        clash = get_user_model().objects.filter(email__iexact=email).exclude(pk=self.instance.user_id)
        if clash.exists():
            raise forms.ValidationError("Another account uses this email.")
        return email

    def save(self, commit=True):
        player = super().save(commit=commit)
        player.user.email = self.cleaned_data["email"]
        if commit:
            player.user.save(update_fields=["email"])
        return player
