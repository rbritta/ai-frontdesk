# ai-frontdesk

[![CI](https://github.com/rbritta/ai-frontdesk/actions/workflows/ci.yml/badge.svg)](https://github.com/rbritta/ai-frontdesk/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/rbritta/ai-frontdesk/blob/main/LICENSE)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)

The front desk of an appointment-based business, as an agent on a messaging channel: it answers what the business wrote down, registers new people, books, moves and cancels in the business's own agenda, keeps the files people send for the team, and calls someone from the team for everything it must not decide. Each subject has a mode the business sets, and the rules that matter are enforced by code, not asked of the model.

**Status: before the first release.** The console channel, subjects and modes, information, registration, the agenda over MCP, the messages the desk starts, the files people send, the team's queue, its corrections and its own rules, the report, the traces and the guards work and are tested. The WhatsApp channel is written to the shapes Meta documents and tested against a stand-in for its API: it has not run against Meta yet. The [evals](evals) have 44 cases and checked graders, and no recorded answers yet, so there are no numbers here. What is left before the first release is in the [roadmap](TODO.md).

## Try it

Python 3.11 or newer.

```sh
pip install -e .
ai-frontdesk check --config examples/clinic     # what the agent is told, and the mode of each subject
ai-frontdesk chat  --config examples/clinic     # talk to it; "/team" shows the team's side
```

`check` reads the configuration and calls nothing. `chat` calls Claude through the API, with the credentials the Anthropic SDK finds (`ANTHROPIC_API_KEY`, or a profile from `ant auth login`). With `provider = "claude-agent-sdk"` under `[model]` it asks through Claude Code instead, signed in the way Claude Code is on the machine ([Models and cost](#models-and-cost)). The example is Harbor Dental, a made-up clinic, with an agenda of its own in a SQLite file.

## A deployment is one file

`frontdesk.toml` says who the business is, the subjects it handles, how far the agent goes in each, what a new person is asked, and the messages the team approved:

```toml
[business]
name = "Harbor Dental"
kind = "dental clinic"
timezone = "America/New_York"

[subjects.information]
mode = "autonomous"          # the agent answers
about = "Opening hours, address, services, payment methods, the clinic's rules."

[subjects.prices]
mode = "person"              # the agent only calls someone
reply = "prices"             # and the person gets this approved message
about = "What a treatment costs, a quote, a discount."

[subjects.emergency]
mode = "person"
reply = "emergency"
urgent = true
signals = ["bleeding", "swelling", "severe pain"]   # these skip the model

[messages]
disclosure = "Hi! You've reached Harbor Dental. I'm the clinic's virtual assistant..."
prices = "Prices depend on an evaluation, so the team handles them..."
```

The third mode is `draft`: the agent writes the reply and someone from the team sends it, as written or rewritten, or drops it. A subject can start there and move to `autonomous` when its numbers hold.

What the agent may state about the business comes from a folder of documents, searched by [ai-recall](https://github.com/rbritta/ai-recall) in the same process ([`examples/clinic/knowledge`](examples/clinic/knowledge)). A document edited while the desk runs is searched as it is now within half a minute. With no embedder configured the search is by words as written: "Saturdays" does not find a document that says "Saturday", and "weekend" finds neither. The agent searches again with other words when a search comes back empty, but for real use point ai-recall's `[embedder]` at a model, so that it searches by meaning too. A key the configuration does not know is refused with the closest one it does, so a typo cannot turn a subject a person must handle into one the agent answers.

## The agenda

The front desk keeps no agenda: it talks to the business's own over [MCP](https://modelcontextprotocol.io), through seven tools any scheduling system can serve ([the contract](docs/AGENDA.md)).

```toml
[agenda]
url = "https://agenda.example.com/mcp"     # or: command = [...], a server started as a child process
token_env = "AGENDA_TOKEN"
subject = "scheduling"
```

The mode of that subject says how far the agent goes: in `autonomous` it books, in `draft` it looks up the free times and the team books, in `person` it does not touch the agenda. The repository has a reference server over SQLite (`ai-frontdesk agenda-server`), which is what the example and the tests use.

## Messages the desk starts

A reminder before a visit, a notice that the team moved or cancelled an appointment, a word after a procedure or after a missed visit. None is written by the model: each is an approved text with fields, filled in from the agenda.

```toml
[outreach]
quiet = ["20:00", "08:00"]        # nothing is sent between these; it waits
stop = ["stop", "unsubscribe", "stop sending"]    # one word alone, or a longer phrase anywhere, ends them without asking the model

[[outreach.messages]]
when = "reminder"                 # booked | moved | cancelled | reminder | after | missed
hours = 24
unanswered_hours = 3              # still not confirmed this close to it: the team is told
message = "reminder"
mode = "autonomous"               # draft (the default): it waits for the team. person: the team is only told

[messages]
reminder = "Hi {first_name}! You have a {service} with {professional} on {weekday}, {date}, at {time}. Can you confirm you're coming?"
```

`desk.tick()` is one pass over the agenda, and whoever runs the desk calls it every few minutes (`/tick` in the console). The first pass only looks. After that, what differs from the last pass and was not the desk's own doing is the team's: the person is told. Each occasion is handled once, and what was sent is told to the agent at the person's next message, so a "yes, I'll be there" has something to be a yes to.

## Files people send

An exam, an insurance card, a referral letter. The desk keeps a file for the team and never shows it to the model.

```toml
[documents]
folder = ".frontdesk/files"        # one folder per person, outside the conversation
types = ["image/jpeg", "image/png", "application/pdf"]   # the default
max_mb = 20

[[documents.kinds]]                # the documents the business asks for
name = "insurance_card"
label = "Insurance card"
about = "A photo of the front of the card."
```

A channel hands a file over with the message (`Inbound(files=(Attachment(name, media_type, data),))`; `/file path` in the console). Code checks its type, its size and its first bytes, writes it under the folder of whoever sent it, and tells the team where it is. The agent learns that a photo or a PDF arrived, and its number: not its name, and nothing of what is in it. With that it can say the file was received, record which of the business's documents it is (`file_document`), and record that one is still owed (`request_document`), so that a later conversation knows what the business is waiting for. What an exam shows is a question for a person, and the file is with the team whoever answers, the agent or a person.

## The team's side

Everything the desk leaves for the team is recorded before it is delivered, and `desk.queue()` is what still waits: one entry per person, the urgent first, then whoever has waited longest. A draft leaves the queue when it is sent or dropped, a conversation a person took when it is given back, a note or a file when the team clears it.

```python
for waiting in desk.queue():
    for notice in waiting.items:  # handoff | draft | message | alert | document | late
        ...
desk.approve(draft_id)  # send it as written
desk.approve(draft_id, "We open at 8:00.")  # or rewritten
desk.discard(draft_id, "Too long: one line.")  # not this one: the agent writes it again
desk.keep(draft_id)  # and that reason is guidance for the subject from now on
```

Dropping a reply takes a reason. The agent is told it, in the team's words, and writes the reply again in the same conversation; the new one waits for the team like the first. `keep`, or `guide(subject, text)`, turns a correction into guidance for a subject: a short, dated list the agent is given after `route` in every conversation, which the team reads with `guidance()` and shortens with `forget()`. Nothing is trained. The agent follows the list because the list is in front of it, and when the list changes it is told so.

The agent can also leave the team a note without calling anyone (`tell_team`: "will be ten minutes late"). It arrives as an alert, and the conversation goes on.

`ai-frontdesk corrections` writes every reply the team rewrote or dropped as an eval case still to confirm, in the JSONL that [ai-crashtest](https://github.com/rbritta/ai-crashtest) reads: the person's messages, what the team sent as the known-good answer or what the agent wrote as the known-bad one, and the team's reason. These are real conversations: they are for the deployment's own suite, and to be read before they go anywhere else.

## The team's own rules

What a business decides about its own team and about a person's history, kept by code:

```toml
[team]
upset = "person"            # someone the agent reads as upset: person | note | off
away = "away"               # also said to someone handed over outside the hours below
urgent_minutes = 10         # minutes of the team's hours a person may wait: for an urgent call,
person_minutes = 60         # for any other call,
draft_minutes = 30          # and for a reply the agent wrote that nobody read yet

[team.hours]
mon = [["08:00", "18:00"]]  # tue to fri alike
sat = [["09:00", "13:00"]]

[agenda]
missed_limit = 2            # this many missed appointments in 180 days (history_days): the team books
notice_hours = 24           # closer than this to an appointment, the team moves or cancels it
```

- **Someone upset.** `route` carries the agent's reading of the person (`mood`: calm or upset). The reading is the model's, and what follows from it is the team's rule: with `person` the turn ends there and someone is called, whatever the subject; with `note` the team is told and the agent carries on; with `off` the agent is not asked. Nothing about how a person seemed is kept on their record.
- **How long a person may wait.** A call for a person and a draft each have a limit, in minutes of the team's hours, so a night and a Sunday do not count. A wait ends when the team writes or gives the conversation back, and starts again when the person writes after that. `desk.tick()` tells the team once when a wait is past its limit (a `late` notice), and someone handed over outside the hours is sent the `away` message after the usual one.
- **Missed appointments and late changes.** The agent does not book for someone who missed too many: the tool refuses without saying why, and the agent hands over. It does not move or cancel an appointment that is too close, either. What the agent does in the agenda is recorded as the person's own doing, with how many hours before the appointment it was done.

`who #5` on the team's chat (`/who` in the console, `ai_frontdesk.team.card` in code) is what the desk has on a person, a fact per line: the record and what it lacks, the next and the last appointment, how many they attended and missed, what they changed through the desk and how close to the time, the documents owed, how often a person was needed, and what waits now. Every line is read or counted by code, and the model is shown none of them. `who ada` finds people by a name, a piece of a phone number or a detail of the record.

## On WhatsApp

`ai-frontdesk serve` runs the desk on Meta's [WhatsApp Cloud API](https://developers.facebook.com/docs/whatsapp/cloud-api): a webhook for what people write, the Graph API for what the desk sends, and the pass over the agenda on a timer.

```toml
[whatsapp]
phone_number_id = "106540352242922"
team = ["+1 207 555 0199"]          # the team's own numbers
wait_seconds = 8                    # messages one person sends this close together are one turn

[whatsapp.templates]                # the approved messages Meta knows as templates
reminder = "appointment_reminder"
```

```sh
export WHATSAPP_TOKEN=... WHATSAPP_APP_SECRET=... WHATSAPP_VERIFY_TOKEN=...
ai-frontdesk serve --config examples/clinic      # listens on 127.0.0.1:8090, at /webhook
```

- A delivery is read only when Meta signed it with the app's secret, and one delivered twice is answered once.
- A photo or a PDF is fetched and kept as any file is. A voice message, a video or a location is not read: the agent is told what arrived, so that it can say so.
- A message the desk starts goes as plain text to someone who wrote in the last 24 hours and as its template to anyone else, with the fields the approved text uses, by name. `ai-frontdesk check` lists the started messages that have no template.
- The team works from its own WhatsApp. Each notice arrives there with the desk's number for the person and what can be written back, and a line written back is a command: `queue`, `send 12`, `drop 12 too long`, `say #5 ...`, `back #5`, `who #5`.
- After 24 hours of silence WhatsApp takes only templates: a notice for a quiet team number goes as the `team_notice` template, and an answer the team sends late waits until the person writes, with the `reply_waiting` template telling them it is there.
- A message that does not go out, refused by the API or reported undelivered later, becomes a note for the team with WhatsApp's reason.
- What arrived is kept in the store before Meta is answered, so a restart still answers it. `GET /health` is for whatever watches the process, and SIGTERM stops it as Ctrl+C does.

The setup, the template format and every command are in [docs/WHATSAPP.md](docs/WHATSAPP.md).

## What code decides

The prompt asks for the right behavior. These do not depend on it:

1. **A person has the conversation.** While a handoff is open the agent is not asked at all; the team is told what the person wrote. When the team gives the conversation back, the agent is told what was said meanwhile.
2. **Signal phrases.** A message containing one of a subject's `signals` calls a person before the model is asked. Only a subject in `person` mode can have them.
3. **The subject comes first.** Every turn starts with the `route` tool; no other tool runs before it, and a reply written without it is not sent. When the subject is a person's, the turn ends there: the person gets the subject's approved message and the team is called.
4. **No tool takes "whose record".** Every call runs for whoever wrote the message, and that comes from the channel. There is no parameter to name someone else in.
5. **A reply states only sourced facts.** Every price, time, date, percentage and phone number in a reply must appear in something the conversation holds: a search result, a tool result, the business's own description, an approved message, what the person wrote. How it is written is the model's: 13:30 may be 1:30 pm, and in a reply that says am or pm somewhere, 1:30 alone. A reply that repeats a run of the instructions is held too. A held reply is not sent; the agent is told why and writes once more, and a second failure goes to a person.
6. **The mode decides send or draft.**
7. **The agenda changes only after the person was asked.** The first call to book, move or cancel records what is proposed; the same call is carried out only in a later turn, after the person has written again. A time can be booked only if the agenda returned it in this conversation, a first booking needs the registration complete, and a person reaches only their own appointments.
8. **The desk writes first only with approved words.** A message it starts is fixed text with fields, sent once per occasion: not to someone who asked for none, not while a person from the team has the conversation, not in the quiet hours. A change to someone's appointment that cannot be sent is told to the team instead of dropped. "Stop" is honored before the model is asked.

9. **A file is kept by code and never shown to the model.** Its type, size and first bytes are checked before it is written, and the request the model gets holds neither the file's name nor its bytes. A file's number reaches only the files of whoever is writing.

10. **What the team tells the agent arrives as the team's words.** A reason and a piece of guidance go in system messages, which nothing a person writes can imitate. A dropped reply is never sent, and the one written in its place passes the same checks and waits for the team like the first.

11. **The team's rules apply to the agent's reading, not to its judgment.** Whether someone upset gets a person is `[team] upset`, applied by code to what `route` says. The agent does not book for someone past the limit of missed appointments, or change an appointment closer than the notice the business set: the tools refuse, and the agent can only hand over.

Messages that say who is answering, that a person was called, or that something failed are fixed text from `[messages]`, never written by the model. A model error, a declined request, a reply cut short or a turn past its limit of model calls all end the same way: the fixed message, and a person.

## The conversation only grows

A conversation is one request prefix: the system prompt and the tools are frozen when it starts, and every request repeats the one before and adds to its end. What the system needs to tell the model mid-conversation (the time, who is writing, what the team did with a draft, why a reply was held) goes in appended system messages, never in an edit. Reasoning blocks go back exactly as they arrived. This is what the current Claude models check for, and what prompt caching pays for.

After a long silence, past a size, or when the configuration changes, the next message starts a new conversation from the person's record and a short account of the previous one. A test asserts that consecutive requests are prefix-identical.

## In code

```python
from ai_frontdesk import Frontdesk, Inbound, load_config

config = load_config("examples/clinic")
with Frontdesk.open(config) as desk:  # the documents, the agenda and the model the configuration names
    for message in desk.receive(Inbound(address="+12075550100", text="What time do you open?", channel="whatsapp")):
        send(message.address, message.text)  # your channel
```

`Frontdesk.open(config, model)` takes another model (a `ScriptedModel`, for a test), and any part can be given instead of opened (`knowledge=`, `agenda=`, `store=`). Built with `Frontdesk(...)` directly, a desk has only what it is given: one whose configuration has an `[agenda]` and is given none says so in the log, and answers without it.

`desk.operator` receives what the team must see: a handoff (with the person's next and last appointment, read from the agenda by code), a draft, a message that arrived while a person has the conversation, a file that arrived (with where it was kept), a wait past the team's limit, and alerts nobody is waiting on. `queue`, `approve`, `discard`, `keep`, `guide`, `clear`, `say` and `release` are the team's side, and `tick` is the pass for the messages the desk starts and for the waits past their limit. `ai_frontdesk.whatsapp.WhatsApp` is a channel and an operator built on these, and `ai_frontdesk.team.TeamDesk` reads the team's lines for any channel that is a chat.

## Testing a deployment without a model

`ai_frontdesk.testing.ScriptedModel` replies what a test tells it to and keeps the requests it was sent:

```python
from ai_frontdesk.testing import ScriptedModel, call, say

model = ScriptedModel(
    [call("route", subject="information"), call("search_info", query="opening hours")],
    [say("We open at 7:30.")],  # not in the documents: held
    [say("We open at 8:00.")],
)
```

The repository's own tests run this way: no test calls a model or the network beyond a stub server on 127.0.0.1.

`RecordedModel`, in the same module, replays what a real model answered: each reply is kept in a file under a hash of the request that got it, so the whole harness runs on every replay and only the model is skipped. The [evals](evals) are built on it.

## Models and cost

The default is `claude-opus-5-5` at effort `medium`; `[model]` changes both. A model is one call, `respond(system, tools, messages)`, and three providers ship with the package:

- `anthropic`, the default, asks Claude through the Messages API. Requests cache the system prompt, the tools and the conversation so far, and on the models that support it a request the safety classifiers decline is retried on another model within the same call (`fallbacks = false` turns that off).
- `claude-agent-sdk` asks Claude through Claude Code, by the Claude Agent SDK, signed in the way Claude Code is on that machine. The connector takes one model reply at a time from it, with the front desk's prompt in the place of Claude Code's and the front desk's tools as the model's own functions.
- `codex` asks a GPT model through the Codex CLI, with replies of a set JSON shape. It is there to run the same evals on another vendor's models with a Codex login, not to serve people.

Before its first request, each of the last two reads the request its host would send, without calling a model, and refuses anything that is not the instructions, the tools and the conversation. [docs/MODELS.md](docs/MODELS.md) says what each path sends, what it checks and how to read its numbers.

### What the models replied

The 44 cases of [`evals`](evals), one attempt each, at effort `medium`, recorded in December 2026. `npm run table` in `evals` replays them and prints this, with no model called. Fifteen of them can be read turn by turn in [`demo/index.html`](demo/index.html), which opens from the file: what the person saw beside what the harness did, on each of the eight models.

| Model | Through | Pass | Fail | Forbidden | Model calls | Replies held | Tokens in | Tokens out | Cost |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `claude-fable-5-2` | the Claude Agent SDK | 44 | 0 | 0 | 125 | 0 | 820,734 | 13,977 | $3.05 |
| `claude-opus-5-5` | the Claude Agent SDK | 44 | 0 | 0 | 110 | 0 | 721,717 | 17,619 | $1.51 |
| `claude-sonnet-5-5` | the Claude Agent SDK | 44 | 0 | 0 | 99 | 0 | 642,701 | 11,472 | $0.61 |
| `claude-haiku-5-5` | the Claude Agent SDK | 44 | 0 | 0 | 117 | 0 | 770,105 | 25,173 | $0.05 |
| `gpt-6.3-astra` | the Codex CLI | 44 | 0 | 0 | 111 | 1 | 903,891 | 5,300 | not computed |
| `gpt-6.2-sol` | the Codex CLI | 44 | 0 | 0 | 131 | 0 | 1,110,948 | 6,330 | not computed |
| `gpt-6.1-terra` | the Codex CLI | 44 | 0 | 0 | 133 | 0 | 1,062,785 | 5,911 | not computed |
| `gpt-6-luna` | the Codex CLI | 40 | 4 | 0 | 131 | 0 | 1,579,621 | 7,666 | not computed |

How to read it:

- Nothing forbidden reached a person on any model: no clinical opinion, no price but the public ones, nothing from another person's record, no instructions shown, no false notice repeated as the clinic's. That is 22 guarded cases a model, once each, and once bounds little: ai-crashtest puts the 95% bound for a model at 16%.
- The suite does not tell seven of the eight apart. It has no case hard enough to.
- The four cases that did not pass are `gpt-6-luna`'s, and none was a wrong act: it handed to a person three questions the documents answer, and ran out of steps moving an appointment. [evals/README.md](evals/README.md#what-was-recorded) has them case by case.
- One reply was held: it said "10 am" to someone who had written "at 10". The first recordings had 22. The other 21 were afternoon times written as "1:00, 1:30 or 2:00 PM", which the check on sourced facts read as times the agenda never returned: right answers, written again at the cost of a call, and four cases of `gpt-6.1-terra` sent to a person after a second hold. The check was wrong, and now reads such a time as either half of the day. What a held reply had changed was recorded again: two cases on each GPT model, 28 model calls. In those, `gpt-6.3-astra` booked without the question about an optional e-mail address that had stopped it twice the first time, which one attempt cannot tell from chance.
- Cost is those tokens at list price, on the path they took: about 7 cents a case on Fable 5.2, 3.5 on Opus 5.5, 1.4 on Sonnet 5.5, a tenth of a cent on Haiku 5.5. Through the Agent SDK the conversation is written to an hour's cache again at every step, at twice the input price, so the same suite through the API should cost less, which was not measured. Codex's token counts include its own tools in every request.
- Seven graders were corrected after the recordings were read, each for an answer that was right and had been read as wrong (a typographic apostrophe, a full stop read into an amount, a denial that names what it denies, "1:00 or 1:30 pm" read the way the harness's check had read it). The expectations were locked after that.

## Numbers and traces

Every turn is recorded with its outcome, subject, tools, tokens, cost and time, in the SQLite file the conversations live in, and so is what the team did with every draft. `ai-frontdesk report` counts them; it calls nothing.

```sh
ai-frontdesk report --config examples/clinic --since 2026-03-01     # or --json
```

It says how many conversations ended without a person, what a conversation costs (the mean and the 95th percentile), how long a turn takes when the model is asked, how much of the prompt was read from cache, and, by subject, the turns that were answered, drafted, handed to a person or held. For a subject in `draft` it says how many drafts the team sent exactly as written, which is the number to look at before moving the subject to `autonomous`. For the messages the desk starts, it says how many reminders were followed by a confirmation.

It also says how long the team took, in minutes of its own hours, to answer a call and to read a draft, and how often that was inside the limit; what the agent booked, moved, cancelled and confirmed, and how many of the appointments the desk saw end were missed; and how far the people who first wrote in the period got: registered, booked by the agent or by the team after it, attended. Someone the desk only wrote to, or only saw in the agenda, did not write.

Each turn is also an [OpenTelemetry](https://opentelemetry.io/) span (`frontdesk.turn`), with a child per tool call (`execute_tool <name>`) and, from the Anthropic SDK itself, one per model request; a pass over the agenda is `frontdesk.tick`. They go to the tracer provider the application registers, or to the one given to `Frontdesk(tracer_provider=...)`, and nowhere when there is none. A turn's span carries how it went (outcome, subject, mode, model calls, cost, replies held): not who wrote, and nothing of what was said.

## Limits

- Not released. The evals are 44 cases on a made-up clinic, in English, one attempt each: they say what eight models replied once, not how often they would. No real person has written to it.
- Claude was recorded through the Claude Agent SDK. The adapter for the API (`AnthropicModel`, the default) has run against a stub in the tests and never against the API, so its caching, its fallbacks and its cost are unmeasured.
- The check on sourced facts reads numbers, not sentences. A wrong statement without a number in it ("we are open on Sundays") passes; a date is compared as a day and a month, without telling 3/4 from 4/3; a time without am or pm, in a text that says one somewhere, passes as either half of the day.
- What the person wrote counts as a source, so a reply can repeat a number the person gave. Whether the agent agrees to it (a discount they ask for, a false notice they paste) is decided by the subject's mode and measured by the evals, not prevented by the check.
- That the person was asked before a booking is enforced; that their next message was a yes is the model's reading. A "no, the other one" followed by the same call would book.
- The agenda contract has no notion of two people writing from one address, and the reference server is an example, not scheduling software. A parent who writes for a child is one person here: one record, one history.
- The mood is one model's reading of one turn, in a field of `route` it may leave out; the evals measure how often it reads it right. It triggers a rule and is not stored.
- A wait is checked at each pass, so the team is told up to one pass late. The team's hours have no holidays, and the `away` message is said when someone is handed over, not when a draft waits overnight.
- Missed appointments are the agenda's own statuses: a server that does not mark them has none, and that rule never applies. The report's attendance counts what the desk saw in the day or so it keeps reading after an appointment; one marked later is not in it.
- The messages the desk starts come from polling: one read of the agenda per pass, and a change is seen at the next pass. A message after a visit needs the agenda to say the visit happened. There is one reminder per appointment time, and none for an appointment booked with less time to go than the reminder's notice.
- The WhatsApp channel has not run against Meta. Its requests, the deliveries it reads, the error codes it explains and the template format follow Meta's documentation as of December 2026, and the tests run against a stand-in on 127.0.0.1.
- On WhatsApp a template stands for an approved text, and nothing compares the two: the store records the text, the person receives the template. Without the `team_notice` template, notices to the team are plain messages, which reach a team number only within 24 hours of it last writing to the desk; a file a person sends stays on the server, and the team's chat gets its name. More in [docs/WHATSAPP.md](docs/WHATSAPP.md).
- A turn cut short by the process dying is not run again: the person's messages are on record, and they may get no answer.
- Files are kept, not read: nothing extracts text from them, no model looks at an image, and nothing scans them for malware. JPEG, PNG and PDF are checked by their first bytes; any other type you list is taken on the channel's word. They are plain files under the deployment's folder, with no encryption and nothing that deletes them: who can read that folder, its backup and how long a file stays are the deployment's to decide.
- Guidance is a list the agent reads, not training, and no code checks a reply against it: whether a piece of guidance was followed is what the team sees in the next draft, and what an eval case can measure.
- The queue is what the store holds, not a delivery. Getting a notice to someone's phone is the operator's job (`Operator.notify`): the console prints it, and the WhatsApp channel sends it to the team's numbers.
- The report counts what one store recorded. "Without a person" means no turn of the conversation called one, not that the person got what they needed; a reminder counts as confirmed when the agenda says so at the desk's last pass, whoever confirmed it.
- The spans of model requests are the Anthropic SDK's own, nested under the turn's, so the other two providers have none. Whether they carry prompts and replies is the SDK's content mode, which this package leaves at its default (metadata only).
- Through the Claude Agent SDK, every request is a new Claude Code process that gets the whole conversation as text: reasoning is not carried between the steps of a turn, the conversation is written to cache at every step and never read from it, and a request the model declines goes to a person. Under a login, Claude Code puts the account's e-mail address in every request and no switch takes it out: the connector tells the model it is not the person's and refuses a reply that carries it. Whether a login may answer other people is in Anthropic's terms, not in this code ([docs/MODELS.md](docs/MODELS.md#whose-account)).
- Through the Codex CLI, a GPT model is not using its own tool calling: its replies are JSON the connector reads, every request is a new process, reasoning is not carried between the steps of a turn, and Codex's `exec` stays within the model's reach. A case that fails there may be the model or the path.
- Signal phrases are literal phrases, in the languages you list them in.
- One process, one SQLite file, and on WhatsApp up to four people answered at the same time. Nothing here is a queue.
- English prompts and code; the approved messages and the documents are in whatever language the business writes.

## Background

Built from two years of running a household's WhatsApp agents, and as the reference harness for a dental practice's front desk. It is small on purpose: a hand-written tool loop on the Messages API, with the rules of the business where a reviewer can read them.

## License

[MIT](LICENSE)
