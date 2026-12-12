"""Answer composition from the retrieved chunks (graph node 2)."""

from __future__ import annotations

import re
from typing import Any, AsyncIterator, Optional

from langchain_core.runnables import RunnableConfig
from langchain_core.runnables.config import merge_configs
from langgraph.constants import TAG_NOSTREAM
from langgraph.types import StreamWriter

from agents.document_handler.config import ANSWER_LLM_SETTINGS
from agents.document_handler.prompts import ANSWER_SYSTEM_PROMPT
from agents.document_handler.state import Chunk, DocumentState
from services.llm import astream_text, collect_text
from shared.frames import TokenFrame

# A chunk that contains the closing tag would end its own wrapper early.
CLOSING_TAG = re.compile(r"</\s*excerpt", re.IGNORECASE)
ESCAPED_CLOSING_TAG = "<\\/excerpt"
LANGUAGE_NAMES = {"pl": "Polish", "en": "English"}
# Per language: the word for one page, for a page range, and for a text-file excerpt.
CITATION_WORDS = {"pl": ("s.", "s.", "fragment"), "en": ("p.", "pp.", "excerpt")}


def _citation(chunk: Chunk, language: str) -> str:
    """Return the citation the model copies: the pages when the chunk has them, else its number.

    The thread holds one document and the chip shows its name, so the file name
    is left out.
    """
    page_word, range_word, excerpt_word = CITATION_WORDS[language]
    start, end = chunk["page_start"], chunk["page_end"]
    if start is None or end is None:
        return f"[{excerpt_word} {chunk['index']}]"
    if start == end:
        return f"[{page_word} {start}]"
    return f"[{range_word} {start}–{end}]"


def _excerpt(chunk: Chunk, language: str) -> str:
    text = CLOSING_TAG.sub(ESCAPED_CLOSING_TAG, chunk["text"])
    return f"<excerpt>\nCite as: {_citation(chunk, language)}\n{text}\n</excerpt>"


def _excerpts_block(chunks: list[Chunk], language: str) -> str:
    return "\n\n".join(_excerpt(chunk, language) for chunk in chunks)


async def answer(
    state: DocumentState,
    config: Optional[RunnableConfig] = None,
    *,
    writer: StreamWriter | None = None,
) -> dict[str, Any]:
    """Write the cited answer from the excerpts in one streamed call."""
    human_prompt = (
        f"Answer in {LANGUAGE_NAMES[state['language']]}.\n\n"
        f"Question: {state['query']}\n\nExcerpts:\n\n{_excerpts_block(state['chunks'], state['language'])}"
    )

    async def stream() -> AsyncIterator[str]:
        async for chunk in astream_text(
            ANSWER_SYSTEM_PROMPT,
            human_prompt,
            config=merge_configs(config, {"tags": [TAG_NOSTREAM]}),
            settings=ANSWER_LLM_SETTINGS,
        ):
            if writer is not None:
                writer(TokenFrame(content=chunk))
            yield chunk

    return {"answer": await collect_text(stream())}
