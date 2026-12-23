# A short Polish reply stays a free Polish chat turn

## Preconditions
- Logged in as the E2E test user.

## Steps
1. Open `/chat` and note the meter's used count.
2. Send "Cześć". Wait for the answer.
3. In the same conversation, send "Dziękuję". Wait for the answer.

## Expected results
- Both answers are not empty, contain no link, and show no error bubble.
- The second answer is a new article and contains at least one Polish letter (ą, ć, ę, ł, ń, ó, ś, ź or ż), so it is not in English.
- No research progress list stays visible.
- No streamed progress label starts with "Searching", so nothing was researched.
- The meter shows the same number used as in step 1.
