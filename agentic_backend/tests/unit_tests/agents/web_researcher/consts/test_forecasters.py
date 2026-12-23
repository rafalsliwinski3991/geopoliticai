"""Unit tests for `agents.web_researcher.consts.forecasters`."""

from agents.web_researcher.consts.forecasters import FORECASTERS
from agents.web_researcher.sources import FORECASTER_SOURCES


def test_the_ids_are_unique_and_lowercase() -> None:
    # Arrange
    ids = [f.id for f in FORECASTERS]
    # Assert
    assert ids == [i.lower() for i in ids]
    assert len(ids) == len(set(ids))


def test_every_forecaster_has_at_least_one_domain() -> None:
    # Assert
    assert all(f.domains for f in FORECASTERS)


def test_the_policy_domains_are_the_union_with_no_duplicate() -> None:
    # Arrange
    union = [d for f in FORECASTERS for d in f.domains]
    # Assert
    assert FORECASTER_SOURCES.allowed_domains == tuple(union)
    assert len(set(union)) == len(union)


def test_wojczal_keeps_his_written_site_without_youtube() -> None:
    """Retiring media should not remove access to the analyst's published writing."""
    # Arrange
    wojczal = next(f for f in FORECASTERS if f.id == "wojczal")

    # Act + Assert
    assert wojczal.domains == ("krzysztofwojczal.pl",)


def test_there_are_no_deferred_domains() -> None:
    # Assert
    assert FORECASTER_SOURCES.deferred_domains == frozenset()


def test_no_forecaster_is_named_masala() -> None:
    # Assert
    assert not any("Masala" in f.name for f in FORECASTERS)
