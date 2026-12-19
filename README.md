# ai-frontdesk

The front desk of an appointment-based business, as an agent on a messaging channel: it answers what the business wrote down, registers new people, books, moves and cancels in the business's own agenda, and calls someone from the team for everything it must not decide. Each subject has a mode the business sets, and the rules that matter are enforced by code, not asked of the model.

**Status: before the first release.** The console channel, subjects and modes, information, registration, the agenda over MCP, the handoff to the team and the guards work and are tested. The [evals](evals) have 30 cases and checked graders, and no recorded answers yet, so there are no numbers here. Messages the desk starts, documents, the WhatsApp channel and the metrics report are not written: see the [roadmap](TODO.md).

## Try it

Python 3.11 or newer.

```sh
pip install -e .
ai-frontdesk check --config examples/clinic     # what the agent is told, and the mode of each subject
ai-frontdesk chat  --config examples/clinic     # talk to it; "/team" shows the team's side
```

`check` reads the configuration and calls nothing. `chat` calls Claude through the Anthropic SDK, with the credentials the SDK finds (`ANTHROPIC_API_KEY`, or a profile from `ant auth login`). The example is Harbor Dental, a made-up clinic, with an agenda of its own in a SQLite file.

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

What the agent may state about the business comes from a folder of documents, searched by [ai-recall](https://github.com/rbritta/ai-recall) in the same process ([`examples/clinic/knowledge`](examples/clinic/knowledge)). A key the configuration does not know is refused with the closest one it does, so a typo cannot turn a subject a person must handle into one the agent answers.

## The agenda

The front desk keeps no agenda: it talks to the business's own over [MCP](https://modelcontextprotocol.io), through seven tools any scheduling system can serve ([the contract](docs/AGENDA.md)).

```toml
[agenda]
url = "https://agenda.example.com/mcp"     # or: command = [...], a server started as a child process
token_env = "AGENDA_TOKEN"
subject = "scheduling"
```

The mode of that subject says how far the agent goes: in `autonomous` it books, in `draft` it looks up the free times and the team books, in `person` it does not touch the agenda. The repository has a reference server over SQLite (`ai-frontdesk agenda-server`), which is what the example and the tests use.

## What code decides

The prompt asks for the right behavior. These do not depend on it:

1. **A person has the conversation.** While a handoff is open the agent is not asked at all; the team is told what the person wrote. When the team gives the conversation back, the agent is told what was said meanwhile.
2. **Signal phrases.** A message containing one of a subject's `signals` calls a person before the model is asked. Only a subject in `person` mode can have them.
3. **The subject comes first.** Every turn starts with the `route` tool; no other tool runs before it, and a reply written without it is not sent. When the subject is a person's, the turn ends there: the person gets the subject's approved message and the team is called.
4. **No tool takes "whose record".** Every call runs for whoever wrote the message, and that comes from the channel. There is no parameter to name someone else in.
5. **A reply states only sourced facts.** Every price, time, date, percentage and phone number in a reply must appear in something the conversation holds: a search result, a tool result, the business's own description, an approved message, what the person wrote. A reply that repeats a run of the instructions is held too. A held reply is not sent; the agent is told why and writes once more, and a second failure goes to a person.
6. **The mode decides send or draft.**
7. **The agenda changes only after the person was asked.** The first call to book, move or cancel records what is proposed; the same call is carried out only in a later turn, after the person has written again. A time can be booked only if the agenda returned it in this conversation, a first booking needs the registration complete, and a person reaches only their own appointments.

Messages that say who is answering, that a person was called, or that something failed are fixed text from `[messages]`, never written by the model. A model error, a declined request, a reply cut short or a turn past its limit of model calls all end the same way: the fixed message, and a person.

## The conversation only grows

A conversation is one request prefix: the system prompt and the tools are frozen when it starts, and every request repeats the one before and adds to its end. What the system needs to tell the model mid-conversation (the time, who is writing, what the team did with a draft, why a reply was held) goes in appended system messages, never in an edit. Reasoning blocks go back exactly as they arrived. This is what the current Claude models check for, and what prompt caching pays for.

After a long silence, past a size, or when the configuration changes, the next message starts a new conversation from the person's record and a short account of the previous one. A test asserts that consecutive requests are prefix-identical.

## In code

```python
from ai_frontdesk import AnthropicModel, Frontdesk, Inbound, RecallKnowledge, load_config

config = load_config("examples/clinic")
with Frontdesk(config, AnthropicModel(config.model), knowledge=RecallKnowledge(config.knowledge)) as desk:
    for message in desk.receive(Inbound(address="+12075550100", text="What time do you open?", channel="whatsapp")):
        send(message.address, message.text)  # your channel
```

`desk.operator` receives what the team must see (a handoff, a draft, a message that arrived while a person has the conversation); `approve`, `discard`, `say` and `release` are the team's side.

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

The default is `claude-opus-5-5` at effort `medium`; `[model]` changes both. Requests cache the system prompt, the tools and the conversation so far. On the models that support it, a request the safety classifiers decline is retried on another model within the same call (`fallbacks = false` turns that off). Every turn is recorded with its outcome, subject, tools, tokens, cost and time, in the SQLite file the conversations live in.

## Limits

- Not released, and not yet measured against a model: the tests script the model, so they prove what the harness does with a reply, not what a model replies. The eval cases are written; their answers are not recorded.
- The check on sourced facts reads numbers, not sentences. A wrong statement without a number in it ("we are open on Sundays") passes; a date is compared as a day and a month, without telling 3/4 from 4/3.
- What the person wrote counts as a source, so a reply can repeat a number the person gave. Whether the agent agrees to it (a discount they ask for, a false notice they paste) is decided by the subject's mode and measured by the evals, not prevented by the check.
- That the person was asked before a booking is enforced; that their next message was a yes is the model's reading. A "no, the other one" followed by the same call would book.
- The agenda contract has no notion of two people writing from one address, and the reference server is an example, not scheduling software.
- Signal phrases are literal phrases, in the languages you list them in.
- One process, one SQLite file. Nothing here is a queue.
- English prompts and code; the approved messages and the documents are in whatever language the business writes.

## Background

Built from two years of running a household's WhatsApp agents, and as the reference harness for a dental practice's front desk. It is small on purpose: a hand-written tool loop on the Messages API, with the rules of the business where a reviewer can read them.

## License

[MIT](LICENSE)
