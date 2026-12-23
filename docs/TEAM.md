# The team's side

What the desk leaves for the team, how the team answers it, and the rules a business sets for its team and for a person's history. On WhatsApp the team does all of this from its own chat ([WHATSAPP.md](WHATSAPP.md#the-team)).

## The queue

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

Dropping a reply takes a reason. The agent is told it, in the team's words, and writes the reply again in the same conversation; the new one waits for the team like the first. `keep`, or `guide(subject, text)`, turns a correction into guidance for a subject: a short, dated list the agent is given after `route` in every conversation, which the team reads with `guidance()` and shortens with `withdraw()`. Nothing is trained. The agent follows the list because the list is in front of it, and when the list changes it is told so.

The agent can also leave the team a note without calling anyone (`tell_team`: "will be ten minutes late"). It arrives as an alert, and the conversation goes on.

While a person from the team has a conversation the agent says nothing, and what the person writes is passed on as it comes (`message`). A signal phrase of an urgent subject outranks that: the person gets that subject's approved message at once, and `away` after it outside the team's hours, as anyone the desk calls a person for; the conversation goes to the top of the queue; and the notice reads as an urgent call does, with the phrase (`URGENT. #5 Ada Byron needs a person [emergency]: the person wrote "bleeding" while the team had the conversation`). A stop phrase in the same message ([OUTREACH.md](OUTREACH.md)) changes none of it, with the team in the conversation or with nobody: the request is recorded and answered as any stop is, and a person is called as the signal phrase alone would have it.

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
