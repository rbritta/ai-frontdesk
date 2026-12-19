# Roadmap

What is planned, in the order it will be built. What is done is in the [changelog](CHANGELOG.md).

## Before 0.1.0

- **Evals, recorded**: the 30 cases in [`evals`](evals) have graders and no answers yet. Record them, lock the reviewed expectations, replay them in CI, and add a judge where a pattern is too blunt (a clinical opinion, a decline).
- **Messages the desk starts**: confirmation before a visit, a time that changed, a follow-up after a procedure, from approved templates, on a schedule. They obey the subject's mode like any reply: in `draft` they wait for the team. This needs the agenda to tell what happened (booked, moved, cancelled, attended), so the contract grows by an events tool and the person's past appointments.
- **Who is writing**: what the agenda knows about the person (the next appointment, the last visit and its service) attached by code to a handoff, so the team reads "had an extraction on Tuesday" next to "it still hurts". What of it the model is shown is the deployment's choice.
- **Documents**: asking for and receiving files (an exam, an insurance card), stored outside the transcript.
- **The team's channel**: drafts and handoffs delivered where the team already is, not only the console, as one queue per person.
- **Dropping a draft takes a reason.** The agent is told the reason and writes again. A reason the team marks as a rule is kept as guidance for that subject and given to the agent in later conversations; the list is short, dated and the team's to edit. Every correction (a rewrite, a drop with its reason) can be exported as an eval case.
- **Alerts**: a third thing the agent can tell the team, besides a handoff and a draft: something they should know while the conversation goes on (the person is running late, a complaint made in passing).
- **Metrics and tracing**: cost per conversation, latency, how many conversations ended without a person, drafts sent as written, per subject; OpenTelemetry spans per turn and per model call.
- **WhatsApp**: the Cloud API as a channel (webhook in, messages and templates out), tested against a fake.
- **The same suite on three models**, with the table of what each costs and gets right.

## Later

- Audio and images in.
- More than one process on one store.
- Reading the yes: today the code makes sure the person was asked and wrote back; that the reply agreed is the model's reading.
