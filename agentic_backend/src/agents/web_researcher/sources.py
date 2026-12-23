"""What each source list searches and accepts, built from `consts/`."""

from __future__ import annotations

from agents.web_researcher.consts.forecasters import FORECASTERS
from agents.web_researcher.consts.news import NEWS_OUTLETS
from models import SourcePolicy
from services.web_search import split_into_batches

MIN_SOURCE_CHARS = 500
MAX_SOURCE_CHARS = 20_000

NEWS_SOURCES = SourcePolicy(
    allowed_domains=tuple(outlet.domain for outlet in NEWS_OUTLETS),
    batches=split_into_batches([outlet.domain for outlet in NEWS_OUTLETS]),
    deferred_domains=frozenset(o.domain for o in NEWS_OUTLETS if o.paywalled),
    max_per_domain=2,
    min_source_chars=MIN_SOURCE_CHARS,
    max_source_chars=MAX_SOURCE_CHARS,
)

# One batch per forecaster: a search is narrowed to one of them and prefixed with
# their name. Reads are checked against all of the domains.
FORECASTER_SOURCES = SourcePolicy(
    allowed_domains=tuple(domain for f in FORECASTERS for domain in f.domains),
    batches=tuple(f.domains for f in FORECASTERS),
    deferred_domains=frozenset(),
    max_per_domain=10,
    min_source_chars=MIN_SOURCE_CHARS,
    max_source_chars=MAX_SOURCE_CHARS,
)

SOURCE_LISTS: dict[str, SourcePolicy] = {
    "news": NEWS_SOURCES,
    "forecasters": FORECASTER_SOURCES,
}
