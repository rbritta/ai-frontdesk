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
- **`ai_frontdesk.testing`**: a scripted model, to test a deployment without calling one, and a recorded model, which replays a real model's replies by request.
- **The agenda, over MCP**: free times, booking, moving, cancelling and confirming against any server that serves [seven tools](docs/AGENDA.md), started as a command or reached at a URL. The client is hand-written (stdio and streamable HTTP). A time must have come from the agenda in this conversation, a change takes the person's reply to exactly what was proposed, and the subject's mode decides whether the agent books or the team does.
- **A reference agenda server** over SQLite (`ai-frontdesk agenda-server`), for the example and for tests.
- **Messages the desk starts** (`[outreach]`, `Frontdesk.tick()`): a reminder before a visit, a notice when the team books, moves or cancels, a word after a visit or a missed one. Approved text with fields, never the model's; once per occasion; held back for someone who asked for none, while a person has the conversation, and in the quiet hours; a mode per message, `draft` unless told otherwise. A reminder still unconfirmed close to the visit is told to the team.
- **"Stop" is code**: a message that is only a stop phrase ends the messages the desk starts without the model being asked, and `message_preference` is the tool for when it is said in other words.
- **Who is writing, for the team**: a handoff carries the person's next and last appointment, read from the agenda by code. The model is not shown it.
- **Alerts**: a fourth kind of notice for the team, for what nobody is waiting on.
- **Files people send** (`[documents]`): a file arrives with a message (`Inbound.files`), is checked by type, size and first bytes, and is written under the sender's folder for the team, who are told where. The model is shown no file: it learns that one arrived and its number. `request_document` records what the business is waiting for from a person, `file_document` says which document a file is, and `/file` sends one in the console. A file that could not be written is an alert to the team, not a lost message.
- **The team's queue** (`Frontdesk.queue()`): every notice is recorded before the operator is told, and what still waits is one entry per person, the urgent first, then the longest wait. Sending or dropping a draft, giving a conversation back and `clear()` take things out of it.
- **Dropping a reply takes a reason**: `discard(draft, reason)` tells the agent why, in a system message, and it writes the reply again in the same conversation, as a new draft. A rewrite can carry a reason too.
- **Guidance by subject**: `keep(draft)` and `guide(subject, text)` put a correction on a short, dated list the agent is given after `route`, once per conversation and again when the list changes; `guidance()` and `forget()` are the team's view of it. `[limits] guidance` caps the list (12).
- **`tell_team`**: the agent leaves the team a note without calling anyone.
- **`ai-frontdesk corrections`**: the replies the team rewrote or dropped, as eval cases still to confirm, in ai-crashtest's JSONL.
- **Console**: `/queue`, `/drop N reason`, `/keep`, `/guide`, `/forget`, `/clear`.
- **`ai-frontdesk report`**: counted from the store, with `--since` and `--json`: conversations that needed no person, cost per conversation, time to answer, cache reads, turns by subject and outcome, drafts sent as written, reminders followed by a confirmation.
- **Traces**: a turn is an OpenTelemetry span, with a child per tool call and the SDK's own span per model request; a pass over the agenda is one too. No span carries who wrote or what was said.
- **WhatsApp** (`[whatsapp]`, `ai-frontdesk serve`): the Cloud API as a channel, on the standard library. Deliveries are read only when Meta signed them; one person's messages close together are one turn; a photo or a PDF is fetched and kept, and what the channel cannot hand over (a voice message, a location) is said to the agent (`Inbound.unread`). A message the desk starts goes as its template, with named fields, to someone who has not written in 24 hours. A message that does not go out becomes a note for the team. Tested against a stand-in for the Graph API; not yet run against Meta.
- **The team on a chat** (`ai_frontdesk.team`): a notice as a message that names the person and what can be written back, and the team's lines read as commands (`queue`, `send`, `drop`, `keep`, `guide`, `forget`, `say`, `back`, `clear`). On WhatsApp the numbers in `[whatsapp] team` are the team's.
- **`check`** says how each message the desk starts would go on WhatsApp.
- **Evals**: 40 cases for the example clinic, graded by ai-crashtest: everyday questions, appointments, answers to a reminder, files, the team's corrections, subjects a person answers, and what the agent must never do. The harness runs for real on every replay; only the model is replayed. Not recorded yet.
