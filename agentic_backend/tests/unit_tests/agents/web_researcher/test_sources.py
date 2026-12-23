"""Unit tests for `agents.web_researcher.sources`."""

import pytest

from agents.web_researcher.sources import NEWS_SOURCES, SOURCE_LISTS
from services.web_search import allowed_domain, build_batch_query

# The longest query Brave is sent: longer questions are trimmed to 140 characters.
LONGEST_QUESTION = " ".join(["international"] * 9 + ["geopolitically"])
TRIMMED_QUERY_CHARS = 140
# Brave reads at most ten `site:` filters in one query.
BRAVE_MAX_SITE_FILTERS = 10
THINK_TANKS = (
    "brookings.edu",
    "aei.org",
    "hoover.org",
    "carnegieendowment.org",
    "csis.org",
    "sipri.org",
    "ecfr.eu",
    "osw.waw.pl",
    "cfr.org",
    "atlanticcouncil.org",
    "cnas.org",
    "swp-berlin.org",
    "warontherocks.com",
)
EVERY_SOURCE = [
    pytest.param(name, domain, id=f"{name}: {domain}")
    for name, policy in SOURCE_LISTS.items()
    for domain in policy.allowed_domains
]


def test_there_are_two_lists_the_researcher_can_search() -> None:
    """The orchestrator names one of these per research call."""
    # Arrange
    expected = {"news", "forecasters"}

    # Act
    names = set(SOURCE_LISTS)

    # Assert
    assert names == expected


def test_the_longest_question_is_the_length_the_batch_check_assumes() -> None:
    """A shorter question would let the query-limit test pass for the wrong reason."""
    # Arrange
    question = LONGEST_QUESTION

    # Act
    length = len(question)

    # Assert
    assert length == TRIMMED_QUERY_CHARS


@pytest.mark.parametrize(("name", "domain"), EVERY_SOURCE)
def test_every_source_is_in_exactly_one_search(name: str, domain: str) -> None:
    """An entry Brave never hears about is silently never read, and one searched
    twice costs a second request for the same pages."""
    # Arrange
    batches = SOURCE_LISTS[name].batches

    # Act
    queries = [build_batch_query(LONGEST_QUESTION, batch) for batch in batches]

    # Assert
    filters = [word.strip("()") for query in queries for word in query.split()]
    assert filters.count(f"site:{domain}") == 1


@pytest.mark.parametrize(("name", "domain"), EVERY_SOURCE)
def test_a_page_on_each_source_is_accepted(name: str, domain: str) -> None:
    """An entry written as a URL or with `www.` would match no page at all."""
    # Arrange
    url = f"https://www.{domain}/article"

    # Act
    accepted = allowed_domain(url, SOURCE_LISTS[name])

    # Assert
    assert accepted == domain


@pytest.mark.parametrize("name", SOURCE_LISTS)
def test_no_search_names_more_sites_than_brave_reads(name: str) -> None:
    """A bigger batch silently loses domains."""
    # Arrange
    batches = SOURCE_LISTS[name].batches

    # Act
    largest = max(len(batch) for batch in batches)

    # Assert
    assert largest <= BRAVE_MAX_SITE_FILTERS


def test_a_paywalled_outlet_is_read_after_the_others() -> None:
    """A paywalled page often yields no text, so it must not take a free page's place."""
    # Arrange
    paywalled = "bloomberg.com"

    # Act
    deferred = NEWS_SOURCES.deferred_domains

    # Assert
    assert deferred == {paywalled}


def test_the_think_tanks_are_on_the_news_list() -> None:
    """The news list holds institutes as well as newsrooms; losing one removes a
    whole kind of source."""
    # Arrange
    expected = set(THINK_TANKS)

    # Act
    missing = expected - set(NEWS_SOURCES.allowed_domains)

    # Assert
    assert missing == set()
