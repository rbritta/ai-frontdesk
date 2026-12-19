# Changelog

## Unreleased

The first version, not released yet.

- **A deployment is one file**: `frontdesk.toml` names the business, its subjects with a mode each (`autonomous`, `draft`, `person`), what a new person is asked, and the approved messages. Unknown keys are refused with the closest known one.
- **One turn**: `Frontdesk.receive()` takes a person's messages and returns what to send. The tool loop is hand-written on the Messages API; the transcript is append-only, with the system prompt and the tools frozen per conversation.
- **Tools**: `route` (the subject, first in every turn), `search_info` (the business's documents, through ai-recall), `save_registration` (checked field by field), `hand_off`.
- **Guards in code**: quiet while a person has the conversation, signal phrases that skip the model, no tool before `route`, no "whose record" parameter, replies held when they state a price, time, date, percentage or phone number no source states, or when they repeat the instructions.
- **The team's side**: handoffs, drafts to send, rewrite or drop, a person writing in, and giving the conversation back.
- **Console channel**: `ai-frontdesk chat`, and `ai-frontdesk check` to read a configuration as the agent will.
- **Every turn recorded**: outcome, subject, tools, tokens, cost and time, in the same SQLite file as the conversations.
- **`ai_frontdesk.testing`**: a scripted model, to test a deployment without calling one.
