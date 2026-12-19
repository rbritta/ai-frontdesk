# The agenda contract

ai-frontdesk keeps no agenda. It talks to the one the business already has, over [MCP](https://modelcontextprotocol.io): seven tools that any scheduling system can put in front of itself. This page is the contract; [`agenda_server.py`](../src/ai_frontdesk/agenda_server.py) is a small server that serves it, for the example and the tests.

## Connecting

In `frontdesk.toml`, a command to start (the server speaks MCP on its standard input and output) or a URL (streamable HTTP):

```toml
[agenda]
command = ["{python}", "-m", "ai_frontdesk.agenda_server", "agenda.toml"]
# or:
# url = "https://agenda.example.com/mcp"
# token_env = "AGENDA_TOKEN"      # the environment variable with the bearer token
subject = "scheduling"            # the subject in which the agent works with the agenda
timeout = 30                      # seconds to wait for an answer
```

A command runs from the folder of `frontdesk.toml`; `{python}` is the Python that runs the front desk. The client speaks protocol `2025-06-18` and makes one request at a time. At startup it lists the server's tools and refuses to go on if one of the seven is missing.

## The tools

Dates are `YYYY-MM-DD` and times `HH:MM` (24 hours), both on the business's own clock: the server owns the time zone, and the front desk never converts.

`person` is who an appointment is for: `{"channel": "whatsapp", "address": "+12075550100", "name": "Ada Byron"}`. The channel and the address are the ones the message arrived from, set by the harness and never by the model; `name` is there when the person is registered. Telling which of its own records that address belongs to is the server's job.

| Tool | Arguments | Answers |
|---|---|---|
| `list_services` | none | `{"services": [{"name", "minutes"}]}` |
| `find_slots` | `service`, `from`, `to`, and optionally `professional`, `after` | `{"slots": [{"date", "time", "professional", "minutes"}]}`, earliest first |
| `list_appointments` | `person` | `{"appointments": [appointment]}`: from today on, cancelled ones left out |
| `book_appointment` | `person`, `service`, `date`, `time`, `professional` | `{"appointment": appointment}` |
| `move_appointment` | `person`, `appointment`, `date`, `time`, `professional` | `{"appointment": appointment}` |
| `cancel_appointment` | `person`, `appointment` | `{"appointment": appointment}` |
| `confirm_appointment` | `person`, `appointment` | `{"appointment": appointment}` |

An appointment is `{"id", "date", "time", "professional", "service", "minutes", "status"}`. The id is a string and the server's own. The reference server uses the statuses `booked`, `confirmed` and `cancelled`; the front desk shows the status and does not interpret it.

`after` leaves out the times of each day before it (`13:00` asks for afternoons). A server may cap how many slots one answer carries; the reference server returns twelve.

A result goes in `structuredContent`, and as the same JSON in a text block for clients that read only text. The front desk reads either.

## What the server must refuse

A refusal is a tool result with `isError` and a sentence a person could read: the agent is shown the sentence and works from it ("that time is no longer free: ask for the free times again"). A protocol error is for what is not a refusal: an unknown tool, a broken request.

- **A time `find_slots` would not offer** cannot be booked or moved to: outside the hours, with someone who does not do the service, in the past, or taken since it was offered.
- **A person reaches only their own appointments.** Moving, cancelling or confirming one that belongs to someone else gets the same answer as one that never existed.
- **An unknown service or professional**, and a date or a time in another form.

The front desk does not rely on the server alone for these, and the server should not rely on the front desk.

## What the front desk adds

The model never sees the seven tools. It gets six of its own (`find_times`, `my_appointments`, `book_appointment`, `move_appointment`, `cancel_appointment`, `confirm_appointment`), none of which takes a person, and code decides when each one reaches the agenda:

- **Only in the agenda's subject.** An appointment tool called under another subject does nothing and says to `route` first.
- **The subject's mode decides how far.** `autonomous`: the agent books. `draft`: the agent looks up free times and writes the reply; the team reads it, books and sends. `person`: the turn ends at `route`, and the agenda is not touched.
- **A time must have come from the agenda.** A booking or a move names a date, a time and a professional that `find_times` returned for that service in this conversation. Anything else is refused before the agenda is asked. A reply that offers a time no source states is held, like any unsourced fact.
- **Changing the agenda takes two calls and a message in between.** The first `book_appointment`, `move_appointment` or `cancel_appointment` records what is proposed and tells the agent what to ask. The same call, with the same values, is carried out only in a later turn: after the person has written again. A proposal is used once, and different values replace it. Whether what the person wrote was a yes is the model's reading; that they were asked first, about exactly this, is not.
- **A first booking needs the registration complete.**
- **Own appointments only**, checked against `list_appointments` before the agenda is asked to change anything.
- **Weekdays come from the calendar**: every date the agent is shown carries its weekday, so it does not compute one.

`confirm_appointment` is the one change made at once: it records what the person just said.

## The reference server

```sh
ai-frontdesk agenda-server --config examples/clinic/agenda.toml
```

It reads [`agenda.toml`](../examples/clinic/agenda.toml): the time zone, the opening hours, the services with their length, who does which service on which weekdays, how far ahead it books, and the SQLite file. It is the example's agenda and a reading of the contract in about 450 lines, not scheduling software: no holidays, no breaks per professional, no rooms, and one process.

`ai_frontdesk.agenda_server.ReferenceAgenda` is the same agenda as a Python object, for tests: with `":memory:"` and a clock of your own, a test books and reads without a server.

## In front of a real system

What a server for an existing scheduling system has to decide:

- **Who the address is.** Match the channel address to a patient or customer record, and create one for a first booking. Two people writing from one phone is the usual hard case; the contract has no field for it.
- **What is offered.** `find_slots` is where the business's rules live (which services are bookable online, how soon, with whom). Offer only what the business would accept without a person looking at it.
- **The race.** A time can be taken between the offer and the yes. Refuse the booking with a reason, and the agent looks again.
- **Access.** A server at a URL should require the bearer token and serve only this client: every tool takes a `person`, and nothing in the protocol proves who that is.
