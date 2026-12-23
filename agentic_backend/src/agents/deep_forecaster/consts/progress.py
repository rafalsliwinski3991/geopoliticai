"""Progress copy the deep forecaster emits.

`api.stream._generate` forwards these verbatim, so the labels are literals
and the templates are filled with integers only, never with a query, a name,
a title, or a URL.
"""

PROGRESS_NODE = "deep_forecaster"
RESEARCH_LABEL = "Planning the research..."
CLAIMS_LABEL = "Drafting the claims..."
ROUND_LABEL = "Council voting, round {round} of 2..."
WRITE_LABEL = "Writing the analysis..."
REWRITE_LABEL = "Rewriting the analysis..."
VERIFY_LABEL = "Checking the answer..."
