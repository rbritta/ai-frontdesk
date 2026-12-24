# Messages the desk starts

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

`desk.tick()` is one pass over the agenda, and whoever runs the desk calls it every few minutes (`/tick` in the console). The first pass only looks. After that, what differs from the last pass and was not the desk's own doing is the team's: the person is told. Each occasion is handled once, and what was sent is told to the agent at the person's next message, so a "yes, I'll be there" has something to be a yes to. It is told in two parts. A note of the system's says when the message went and which appointment it was about, in fields the desk can vouch for and no other: the occasion, the day and the time, and the appointment's id when it is a short code ("A001", "APPT-2026-00123", a UUID) and not a line of words. The message itself is quoted among what people wrote, and with it what the agenda calls the service and the professional, on one line, cut at 80 characters each: they are another system's text, not the business's word, and the check of a reply takes from them a day or a time and no price or discount.

## What a pass does with an agenda it cannot trust

The agenda is someone else's system, and a pass takes it as it comes:

- **An appointment the desk cannot read** (a time written `9:00`, a date that is no date, no `minutes`) is left out of the pass. Nothing is started about it, it is not taken for one that was cancelled, and everyone else's messages go as they would. The team is told which appointment and what is wrong with it, once, and again when that changes. While the list holds one with no `id` to know it by (none, an empty one, a `true`), no appointment that left the list is taken for cancelled: it may be that one.
- **A list that cannot be read at all, or a server that does not answer**: no message is started, and the team is told once.
- **A list that comes back empty or short.** An appointment the agenda showed and no longer shows is read as cancelled by a server that deletes what it cancels, and its person is told. More than three gone in 24 hours is something the desk cannot tell apart: a server started on another file, a list cut off, a day the team cleared. Once more than three are gone nobody else is told, whoever was still waiting for the quiet hours to end included, and the team gets every one of those appointments with its person, five to a notice (`#12 Ada Byron, A001, 2026-03-04 08:00`): if the agenda is right, their people are the team's to tell. A list that comes back four or more short at once tells nobody. The count is kept in the store, so neither a list that loses a few at every pass nor a restart starts it again. One the agenda shows again stands as before, and the team is told: with the person when something was done about the cancellation (a message, a draft), who is then still to hear that the visit stands, and in one list when nobody had been told. What was told is then set aside: cancelled for good later, the person is told again. One that comes back as `cancelled` is told then, if it had not been. Appointments the agenda lists as `cancelled` are told however many they are.
- **Whatever the pass met**, the waits past the team's limits are still counted and told ([TEAM.md](TEAM.md)): they do not depend on the agenda.

Every key of `[outreach]` is in [CONFIG.md](CONFIG.md#outreach), and how each message goes on WhatsApp (as text or as a template) in [WHATSAPP.md](WHATSAPP.md#templates).
