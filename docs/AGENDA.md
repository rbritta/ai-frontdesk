# The agenda contract

ai-frontdesk keeps no agenda. It talks to the one the business already has, over [MCP](https://modelcontextprotocol.io): seven tools that any scheduling system can put in front of itself, and an eighth for the messages the desk starts. This page is the contract; [`agenda_server.py`](../src/ai_frontdesk/agenda_server.py) is a small server that serves it, for the example and the tests.

## Connecting

In `frontdesk.toml`, a command to start (the server speaks MCP on its standard input and output) or a URL (streamable HTTP):

```toml
[agenda]
command = ["{python}", "-m", "ai_frontdesk.agenda_server", "agenda.toml"]
# env = ["CLINIC_AGENDA_KEY"]     # the environment variables the command is given, besides what any program needs
# or:
# url = "https://agenda.example.com/mcp"
# token_env = "AGENDA_TOKEN"      # the environment variable with the bearer token
subject = "scheduling"            # the subject in which the agent works with the agenda
timeout = 30                      # seconds to wait for each answer, however it arrives
```

A server that does not answer when `serve` starts, or that goes away later, is tried again ([OPERATING.md](OPERATING.md#the-process)): it is not needed to start. A command runs from the folder of `frontdesk.toml`; `{python}` is the Python that runs the front desk. It is not given the desk's environment, which holds the desk's own secrets: it gets what a program needs to start and the variables `env` names ([OPERATING.md](OPERATING.md#the-process)). It is started as the head of a process group, so that stopping it stops what it started too: a launcher such as `npx` or `uv run` whose child holds the pipe does not keep the desk waiting. The client speaks protocol `2025-06-18` and makes one request at a time. At startup it lists the server's tools and refuses to go on if one of the seven is missing. `list_agenda` is the one a server may leave out: without it the desk answers and books, and starts no message of its own.

## The tools

Dates are `YYYY-MM-DD` and times `HH:MM` (24 hours), both on the business's own clock: the server owns the time zone, and the front desk never converts.

`person` is who an appointment is for: `{"channel": "whatsapp", "address": "12075550100", "name": "Ada Byron"}`. The channel and the address are the ones the message arrived from, set by the harness and never by the model; `name` is there when the person is registered. Telling which of its own records that address belongs to is the server's job. With `book_appointment` only, `person` also has `details`: the fields of the record the business asked to have in its agenda (`agenda = true` in `[[registration]]`, [CONFIG.md](CONFIG.md)), by their names in the configuration (`{"full_name": "Ada Byron", "birth_date": "1990-05-17"}`), for a server that creates its own record of a new person. No other call carries them.

On WhatsApp the address is the digits of the person's number: the country code and the number, with no `+`, no spaces and no punctuation. A number `list_agenda` returns as someone typed it (`+1 (207) 555-0100`) is read as its digits all the same, so it is the person who writes from that number, and `ai-frontdesk check` says it is not the contract's: the desk sends the digits, and a server that matches people by the phone as typed finds none of theirs. Read the same way: a dash of any kind between the digits, characters no screen shows (a mark of direction or a zero-width space pasted with the number), digits of another script, `whatsapp:` or `tel:` before the number, and `@c.us` or `@s.whatsapp.net` after it. An address with anything else in it (`+1 207 555 0100 (mobile)`, an extension) is not read as a number: it is another person to the desk, and what the desk starts for it goes to its digits. When those are the number of someone who asked for no messages, nothing is sent and the team is told, with the address as the agenda wrote it. A number without its country code, or with `00` before it, is another number. A Brazilian mobile number is written with its ninth digit (`5541999998888` for `+55 41 9 9999-8888`) even when WhatsApp reports it without (`554199998888`): the desk keeps that one form, and reads either form `list_agenda` returns as it, so the two are one person. The desk sends the form with the ninth digit, so a server that matches people by phone must match both, or the agent sees none of their appointments. The console channel's addresses are whatever was typed (`--as`).

| Tool | Arguments | Answers |
|---|---|---|
| `list_services` | none | `{"services": [{"name", "minutes"}]}` |
| `find_slots` | `service`, `from`, `to`, and optionally `professional`, `after` | `{"slots": [{"date", "time", "professional", "minutes"}]}`, earliest first |
| `list_appointments` | `person`, and optionally `from` | `{"appointments": [appointment]}`: from today on, or from `from` on; cancelled ones left out |
| `list_agenda` | `from`, `to` | `{"appointments": [appointment with its `person`]}`: everyone's, between the two dates, cancelled ones included |
| `book_appointment` | `person`, `service`, `date`, `time`, `professional` | `{"appointment": appointment}` |
| `move_appointment` | `person`, `appointment`, `date`, `time`, `professional` | `{"appointment": appointment}` |
| `cancel_appointment` | `person`, `appointment` | `{"appointment": appointment}` |
| `confirm_appointment` | `person`, `appointment` | `{"appointment": appointment}` |

An appointment is `{"id", "date", "time", "professional", "service", "minutes", "status"}`. The id is a string and the server's own. A server may have any statuses; these are the ones the front desk reads:

| Status | To the front desk |
|---|---|
| `booked` | It stands, and the person has not said they are coming: a reminder is due before it |
| `confirmed` | It stands, and they said so: no reminder |
| `cancelled` | It will not happen |
| `done` | It happened: a message after the visit may follow |
| `missed` | The person did not come: a message offering another time may follow |

How a server learns `done` and `missed` is its own business (a check-in, the professional's notes). One that never reports them gets no message after a visit, and nothing else changes.

`after` leaves out the times of each day before it (`13:00` asks for afternoons). A server may cap how many slots one answer carries; the reference server returns twelve.

A result goes in `structuredContent`, and as the same JSON in a text block for clients that read only text. The front desk reads either.

`ai-frontdesk check` reads a little of a server to compare its answers with these shapes: `list_services`, the first service's `find_slots` for two weeks, and `list_agenda` for those weeks. It changes nothing, and says each field that is missing or of another kind. It cannot try the four tools that change the agenda, so their answers are first read in a conversation.

An answer in another shape is, to the desk, no answer. It is logged with the tool and what is wrong (``find_slots in another shape than the contract's: slots[1]: `time` is '9:00', not HH:MM``), and the agent is told the agenda did not answer and hands the conversation over. A list is read whole or not at all: nobody is shown part of one as all there is. After `book_appointment`, `move_appointment` or `cancel_appointment` it is not taken for a refusal either, because the change may be on record: the desk reads the person's appointments again and tells the agent what they show, as it does when the server does not answer at all. Extra fields are ignored, `minutes` may be a whole number (`40`, or `40.0` as some systems write it) or its digits as text (`"40"`), and an `id` may be a number.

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
- **Changing the agenda takes two calls and a message in between.** The first `book_appointment`, `move_appointment` or `cancel_appointment` records what is proposed and tells the agent what to ask. The same call, with the same values, is carried out only in a later turn: after the person has written again. A proposal is used once, and different values replace it. Whether what the person wrote was a yes is the model's reading; that they were asked first, about exactly this, is not. Asked is a message to them since the proposal with a sentence that names the day and the time, and no other day or time: the day as a date, as today or tomorrow, or by its weekday in English, Portuguese or Spanish and as `[outreach] weekdays` names it; the time on the clock or as an hour (`at 4`, `16h`, `4 o'clock`), which the hour the visit ends at may follow (`at 4, so you are done by 4:30`). That hour is the start and the minutes the visit takes, after `by`, `until`, `till` or `to`, or what Portuguese and Spanish say for them; any other hour after those words is another time (`or can you wait until 5?`), and so is the end itself once an `or` offers it, in any of the three (`at 4, or can you come by 4:30?`; the Spanish `o` only before what Spanish offers with, since it is also an article of Portuguese). A sentence ends at the end of a line or at a stop before a space, but not at the stop of a short title (`Dr.`, `Dra.`, `Sr.`, `Sra.`, `Prof.`, `Profa.` and their plurals, `Mr.`, `Mrs.`, `Ms.`) and not where a small letter or an `or` follows: `at 4 with Dr. Quinn, or at 5 with Dr. Lund?`, `at 4? or at 5?` and `at 4? Or would 5 be better?` are one sentence each, with two times in it. Hours counted right after a word that says how long (`it takes 2h`, `it lasts about 1h30`, and the same in Portuguese and Spanish) are no other time; after any other word they are (`it will take 2h` makes it no ask, and the agent asks again). In another language, a desk with no `[outreach]` reads a weekday only in those three, and a date in any.
- **A change that got no answer is read back.** When the server does not answer a booking, a move or a cancellation, the desk reads the person's appointments again at once, on a new connection when the old one was lost, and the agent is told what the agenda shows: the change is on record, it was not made, or nobody can tell, which goes to the team. That read is the one call tried at once after a call with no answer, and it is kept for the turn whose call got none: another person's call meanwhile waits like any other. A second in a row with no answer, and the server is left alone for 30 seconds.
- **A first booking needs the registration complete.**
- **Own appointments only**, checked against `list_appointments` before the agenda is asked to change anything.
- **The team books for someone who missed too many** (`[agenda] missed_limit`): the person's appointments of the last `history_days` are read, and at that many `missed` the booking tool refuses and tells the agent to hand over. It is not told why.
- **Close to its time, a change is the team's** (`[agenda] notice_hours`): an appointment that starts sooner than that is not moved or cancelled by the agent.
- **Weekdays come from the calendar**: every date the agent is shown carries its weekday, so it does not compute one.

`list_agenda` and the `from` of `list_appointments` are read by code only. The first feeds the messages the desk starts: each pass compares the agenda with what it showed last time, so an appointment that appeared, moved or was cancelled without the desk doing it is known to be the team's doing, and the person is told. The second is how a handoff carries the person's next and last appointment to the team, with how many they attended and missed, and how the limit of missed appointments is counted. The model is shown neither.

`confirm_appointment` is the one change made at once: it records what the person just said.

## The reference server

```sh
ai-frontdesk agenda-server --config examples/clinic/agenda.toml
```

It reads [`agenda.toml`](../examples/clinic/agenda.toml): the time zone, the opening hours, the services with their length, who does which service on which weekdays, how far ahead it books, and the SQLite file. A file that is not there, is not TOML or lacks one of them ends the command with one line that names the file and what is wrong in it, and status 2; so does a `step_minutes` or a `days_ahead` under 1, and a database that cannot be opened. It is the example's agenda and a reading of the contract in one file, not scheduling software: no holidays, no breaks per professional, no rooms, and one process.

`ai_frontdesk.agenda_server.ReferenceAgenda` is the same agenda as a Python object, for tests: with `":memory:"` and a clock of your own, a test books and reads without a server. Its `mark()` records that an appointment happened or was missed, which no tool of the contract does.

## In front of a real system

What a server for an existing scheduling system has to decide:

- **Who the address is.** Match the channel address to a patient or customer record, and create one for a first booking. Two people writing from one phone is the usual hard case; the contract has no field for it.
- **What is offered.** `find_slots` is where the business's rules live (which services are bookable online, how soon, with whom). Offer only what the business would accept without a person looking at it.
- **The race.** A time can be taken between the offer and the yes. Refuse the booking with a reason, and the agent looks again.
- **Access.** A server at a URL should require the bearer token and serve only this client: every tool takes a `person`, nothing in the protocol proves who that is, and `list_agenda` returns everyone's appointments.
- **How much `list_agenda` returns.** The desk asks for the same stretch at every pass: from a day or two back to as far ahead as it watches (60 days unless configured). Keep it one cheap query, and return all of the stretch: an appointment that leaves the list is read as cancelled, so a list cut at a page size would cancel people. The desk holds back when more than three are gone in a day ([OUTREACH.md](OUTREACH.md#what-a-pass-does-with-an-agenda-it-cannot-trust)), which is a net and not a licence.
