# Roadmap

What is planned, in the order it will be built. What is done is in the [changelog](CHANGELOG.md).

## Before 0.1.0

- **What the recordings showed**:
  - the prompt lists the registration fields without saying which are optional: in the first recordings one model stopped two bookings to ask for the e-mail address;
  - one model wrote `**bold**` in a reply, which WhatsApp shows as written. Nothing checks the plain text the prompt asks for.
- **Evals that tell models apart**: seven of eight pass all 44 cases. Add harder ones (a longer conversation, a person who changes their mind, two subjects in one message), record three attempts a case to see how often, and add a judge where a pattern is too blunt (a decline in the model's own words).
- **Claude through the API, measured**: the default adapter has run against a stub only. Record the suite through it, with a key, for what caching makes a conversation cost.
- **The demo, on GitHub Pages**: `demo/` is a static page; publish it with the repository, and link it from the README in place of the file.
- **WhatsApp, against Meta**: the channel is tested against a stand-in. Run it on a real number, and correct what the documentation did not say.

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
