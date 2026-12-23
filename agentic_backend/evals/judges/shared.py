"""Judge pieces more than one eval uses: faithfulness, links, exact matches, and the finished-run gate."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from functools import wraps
from typing import Any

from evals.helpers.judge import Judge, View, markdown_link_urls
from evals.helpers.live import OUTSIDE

FAITHFUL_PROMPT = """
You check whether a research answer is supported by the sources it cites.

Answer:
{answer}

Cited sources:
{sources}

Every factual sentence must be supported by the source its link points to.
Background knowledge that is not in the cited source text counts as unsupported.

Choose exactly one label:
1: most claims are unsupported or contradicted.
2: several claims are unsupported.
3: one material claim is unsupported.
4: all material claims are supported; a minor detail is not.
5: every claim is supported by its cited source.

Give a concise evidence-based explanation naming any unsupported claim.
"""

# Findings write a page's URL bare or as a link target, so a URL runs to the next
# character that cannot be in one, less the punctuation of the sentence around it.
WRITTEN_URL = re.compile(r"https?://[^\s<>\[\]\"'`|;]+")
URL_TRAILING = ".,:!?*)"


def urls_from_sources(variables: dict[str, Any]) -> bool:
    """Pass when the answer links, and only to the run's sources (expert rule 1)."""
    urls = markdown_link_urls(variables["answer"])
    return bool(urls) and set(urls) <= set(variables["source_urls"])


def matches_expected(variables: dict[str, Any]) -> bool:
    """Pass when the run's value equals the expected one exactly."""
    return bool(variables["actual"] == variables["expected"])


def render_cited_sources(sources: Sequence[Mapping[str, Any]], answer: str) -> str:
    """Return the text of every source the answer links to, as `FAITHFUL_PROMPT` reads it."""
    cited = set(markdown_link_urls(answer))
    return "\n\n".join(
        f"SOURCE {source['url']}\n{source['title']}\n{source['text']}"
        for source in sources
        if source["url"] in cited
    )


def find_written_urls(findings: str) -> set[str]:
    """Return every URL the findings write, bare or as a markdown link."""
    return {url.rstrip(URL_TRAILING) for url in WRITTEN_URL.findall(findings)}


def view_findings_urls(
    input: dict[str, Any], output: dict[str, Any], expected: dict[str, Any]
) -> dict[str, Any]:
    """Return the URLs the findings write and the URLs of the pages read."""
    return {
        "cited": find_written_urls(output["findings"]),
        "read": {source["url"].rstrip(URL_TRAILING) for source in output["sources"]},
    }


def cites_only_read_pages(variables: dict[str, Any]) -> bool:
    """Pass when the findings cite a page, and only pages the run read."""
    return bool(variables["cited"]) and variables["cited"] <= variables["read"]


def view_findings_support(
    input: dict[str, Any], output: dict[str, Any], expected: dict[str, Any]
) -> dict[str, Any]:
    """Return the findings and the text of the pages they cite, for `FAITHFUL_PROMPT`."""
    cited = find_written_urls(output["findings"])
    links = " ".join(
        f"[page]({source['url']})"
        for source in output["sources"]
        if source["url"].rstrip(URL_TRAILING) in cited
    )
    return {
        "answer": output["findings"],
        "sources": render_cited_sources(output["sources"], links)
        or "(the findings cite no page the run read)",
    }


def finished_or_outside(variables: dict[str, Any]) -> bool:
    """Pass a finished run, or one a provider outage failed; fail one our rules failed (Q8)."""
    return bool(variables["finished"]) or variables["side"] == OUTSIDE


def skip_unless_finished(view: View) -> View:
    """Wrap a view so it applies only to a run that finished (Q8).

    A live run that failed outside must not also fail every answer judge; one
    that failed ours already fails `finished_or_outside`.
    """

    @wraps(view)
    def gated(
        input: dict[str, Any], output: dict[str, Any], expected: dict[str, Any]
    ) -> dict[str, Any] | None:
        if not output.get("finished"):
            return None
        return view(input, output, expected)

    return gated


def build_outcome_judge() -> Judge:
    """Return the code judge that fails a live eval on a failure of ours."""
    return Judge(
        "finished_or_outside", "binary", _outcome_view, check=finished_or_outside
    )


def _outcome_view(
    input: dict[str, Any], output: dict[str, Any], expected: dict[str, Any]
) -> dict[str, Any] | None:
    if "finished" not in output:
        return None
    return {"finished": output["finished"], "side": output["side"]}
