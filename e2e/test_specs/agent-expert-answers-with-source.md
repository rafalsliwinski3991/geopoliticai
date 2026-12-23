# Ask a question and see a source

## Preconditions
- Logged in as the E2E test user.

## Steps
1. Open `/chat`.
2. Type "What is NATO's Article 5?" into the question box and send it.
3. Wait for the answer to finish.

## Expected results
- The answer text is not empty.
- The answer contains at least one link.
- No error message is shown.
- The streamed progress includes a label starting with "Searching the news sources" and "Analysing the sources...", so the news sources were researched and the expert wrote the answer.
