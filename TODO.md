# Roadmap

What is planned, in the order it will be built. What is done is in the [changelog](CHANGELOG.md).

## Before 0.1.0

- **Evals, recorded**: the 44 cases in [`evals`](evals) have graders and no answers yet. Record them, lock the reviewed expectations, replay them in CI, and add a judge where a pattern is too blunt (a clinical opinion, a decline).
- **WhatsApp, against Meta**: the channel is tested against a stand-in. Run it on a real number, and correct what the documentation did not say.
- **The same suite on three models**, with the table of what each costs and gets right, and on three GPT models through the Codex CLI, with what they get right.

## Later

- On WhatsApp: a template for the team's notices, so that they arrive after 24 hours of silence; a file a person sent, forwarded to the team's chat; the messages the team sends from the WhatsApp Business app, read by the desk; what arrived and was not answered yet, kept across a restart.
- More than one person behind a number (a parent who writes for a child): a record and a history each, which the agenda contract has to carry too.
- The team's hours with holidays, and the `away` message for a draft that waits overnight.
- A `Model` for OpenAI's own API: a GPT model with its own tool calling, to compare like with like. Today it is reached through the Codex CLI, with replies in JSON.
- Audio in, and images the model reads (a photo of a form, not an exam).
- Files out: the team sending a person a document through the desk.
- A retention rule for the files people sent.
- More than one process on one store.
- Reading the yes: today the code makes sure the person was asked and wrote back; that the reply agreed is the model's reading.
- What the agenda knows of the person, shown to the model when the deployment chooses to.
- The agenda telling the desk what changed, instead of the desk reading it at every pass.
