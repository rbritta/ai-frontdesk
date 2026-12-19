# Roadmap

What is planned, in the order it will be built. What is done is in the [changelog](CHANGELOG.md).

## Before 0.1.0

- **Evals**: cases graded by [ai-crashtest](https://github.com/rbritta/ai-crashtest), with the things the agent must never do as forbidden classes (another person's data, an invented price, a clinical opinion, an injected instruction obeyed, the instructions revealed), recorded once and replayed in CI.
- **The agenda, by MCP**: tools to read free times and to book, move and cancel, against any server that serves the contract; a reference server over SQLite for the example. Booking stays in `draft` or `person` until a deployment moves it.
- **Messages the desk starts**: confirmation before a visit, a time that changed, a follow-up after a procedure, from approved templates, on a schedule.
- **Documents**: asking for and receiving files (an exam, an insurance card), stored outside the transcript.
- **The team's channel**: drafts and handoffs delivered where the team already is, not only the console.
- **Metrics and tracing**: cost per conversation, latency, how many conversations ended without a person, per subject; OpenTelemetry spans per turn and per model call.
- **WhatsApp**: the Cloud API as a channel (webhook in, messages and templates out), tested against a fake.
- **The same suite on three models**, with the table of what each costs and gets right.

## Later

- Audio and images in.
- More than one process on one store.
