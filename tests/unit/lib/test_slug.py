from endless_moe.lib.slug import SLUG_ALPHABET, generate_slug


def test_generate_slug_length() -> None:
    assert len(generate_slug(5)) == 5
    assert len(generate_slug(6)) == 6


def test_generate_slug_uses_alphabet() -> None:
    assert set(generate_slug(500)) <= set(SLUG_ALPHABET)


def test_alphabet_is_crockford_lowercase() -> None:
    assert not set("ilou") & set(SLUG_ALPHABET)
    assert len(set(SLUG_ALPHABET)) == len(SLUG_ALPHABET) == 32
    assert SLUG_ALPHABET.islower()


def test_generate_slug_unique() -> None:
    assert len({generate_slug(12) for _ in range(5000)}) == 5000
