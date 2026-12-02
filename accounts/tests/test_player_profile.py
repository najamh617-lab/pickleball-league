from accounts.models import Player


def test_every_user_gets_a_player_profile(make_user):
    user = make_user(username="pat", first_name="Pat", last_name="Lee")
    assert user.player.display_name == "Pat Lee"


def test_display_name_falls_back_to_username(make_user):
    assert make_user(username="noname").player.display_name == "noname"


def test_saving_existing_user_does_not_duplicate_profile(make_user):
    user = make_user()
    user.first_name = "Changed"
    user.save()
    assert Player.objects.filter(user=user).count() == 1
