from endless_moe.models.user_preferences import THEME_LABELS, Theme


def test_theme_values() -> None:
    assert [theme.value for theme in Theme] == ["system", "light", "dark"]


def test_theme_labels_cover_every_theme() -> None:
    assert set(THEME_LABELS) == set(Theme)
