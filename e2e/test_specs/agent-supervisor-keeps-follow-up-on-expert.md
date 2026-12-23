# A plain follow-up stays on the expert

## Preconditions
- Logged in as the E2E test user, with at least 2 research units left.

## Steps
1. Open `/chat` and note the meter's used count.
2. Send "Give me an in-depth analysis of NATO's Article 5.". Wait for the answer.
3. In the same conversation, send "Which country was the first to invoke it?". Wait for the answer.

## Expected results
- Both answers are not empty and show no error bubble.
- The second answer is a new article and contains at least one link.
- The streamed progress after the second question includes "Analysing the sources...", so the expert ran (it may reuse the pages of the first answer without searching again).
- The streamed progress never includes "Council voting, round 1 of 2...".
- The meter shows 2 more used than in step 1: the in-depth answer and its follow-up each cost one research turn.
- The follow-up is answered as an ordinary expert question; depth from the earlier turn does not carry over.
