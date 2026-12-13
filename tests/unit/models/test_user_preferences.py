from endless_moe.models.user_preferences import PAGE_WIDTH_LABELS, THEME_LABELS, PageWidth, Theme


def test_theme_values() -> None:
    assert [theme.value for theme in Theme] == [
        "system",
        "light",
        "dark",
        "solarized-light",
        "solarized-dark",
        "gruvbox-light",
        "gruvbox-dark",
        "alucard",
        "dracula",
    ]


def test_theme_labels_in_picker_order() -> None:
    assert list(THEME_LABELS.values()) == [
        "System",
        "Light",
        "Dark",
        "Solarized Light",
        "Solarized Dark",
        "Gruvbox Light",
        "Gruvbox Dark",
        "Alucard",
        "Dracula",
    ]


def test_theme_labels_cover_every_theme() -> None:
    assert set(THEME_LABELS) == set(Theme)


def test_page_width_values() -> None:
    assert [page_width.value for page_width in PageWidth] == ["narrow", "wide", "full"]


def test_page_width_labels_cover_every_width() -> None:
    assert set(PAGE_WIDTH_LABELS) == set(PageWidth)
