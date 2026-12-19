# Roadmap

What is planned, in the order it will be built. What is done is in the [changelog](CHANGELOG.md).

## Before 0.1.0

- **Evals, recorded**: the 40 cases in [`evals`](evals) have graders and no answers yet. Record them, lock the reviewed expectations, replay them in CI, and add a judge where a pattern is too blunt (a clinical opinion, a decline).
- **The team's channel**: the queue, drafts and notes delivered where the team already is (a group chat, an inbox), and the team's replies there read as what the console's commands do.
- **Metrics and tracing**: cost per conversation, latency, how many conversations ended without a person, drafts sent as written, reminders answered, per subject; OpenTelemetry spans per turn and per model call.
- **WhatsApp**: the Cloud API as a channel (webhook in, messages and templates out), tested against a fake, with the pass for the messages the desk starts on a timer.
- **The same suite on three models**, with the table of what each costs and gets right.

## Later

- Audio in, and images the model reads (a photo of a form, not an exam).
- Files out: the team sending a person a document through the desk.
- A retention rule for the files people sent.
- More than one process on one store.
- Reading the yes: today the code makes sure the person was asked and wrote back; that the reply agreed is the model's reading.
- What the agenda knows of the person, shown to the model when the deployment chooses to.
- The agenda telling the desk what changed, instead of the desk reading it at every pass.
