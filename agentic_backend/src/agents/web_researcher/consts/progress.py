"""Progress copy the researcher emits.

`api.stream._generate` forwards these verbatim, so the labels are literals and
the templates are filled with integers only, never with a query or a URL.
"""

PROGRESS_NODE = "web_researcher"
SEARCH_PROGRESS_LABELS = {
    "news": "Searching the news sources ({used} of {cap})...",
    "forecasters": "Searching the forecasters' sites ({used} of {cap})...",
}
READ_PROGRESS_LABEL = "Reading sources ({count} so far)..."
