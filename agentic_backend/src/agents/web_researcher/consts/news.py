"""The news list: newsrooms first, then institutes, one entry per outlet.

A new outlet is one new entry here; the search batches are built from the list.
The public landing page copies these domains (`web_backend/pages/consts.py`).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Outlet:
    """One newsroom or institute, by the site its pages are on."""

    domain: str
    paywalled: bool = False


NEWS_OUTLETS: tuple[Outlet, ...] = (
    Outlet("bbc.com"),
    Outlet("npr.org"),
    Outlet("aljazeera.com"),
    Outlet("dw.com"),
    Outlet("csmonitor.com"),
    Outlet("bloomberg.com", paywalled=True),
    Outlet("theguardian.com"),
    Outlet("vox.com"),
    Outlet("thenation.com"),
    Outlet("motherjones.com"),
    Outlet("thedispatch.com"),
    Outlet("reason.com"),
    Outlet("foxnews.com"),
    Outlet("brookings.edu"),
    Outlet("aei.org"),
    Outlet("hoover.org"),
    Outlet("carnegieendowment.org"),
    Outlet("csis.org"),
    Outlet("sipri.org"),
    Outlet("ecfr.eu"),
    Outlet("osw.waw.pl"),
    Outlet("cfr.org"),
    Outlet("atlanticcouncil.org"),
    Outlet("cnas.org"),
    Outlet("swp-berlin.org"),
    Outlet("warontherocks.com"),
)
