# Roadmap

What is planned, in the order it will be built. What is done is in the [changelog](CHANGELOG.md).

## Before 0.1.0

- **What the recordings showed**:
  - the context says what the record has, not that a booking needs nothing more: two GPT models stopped four bookings to ask for the e-mail address, which is optional;
  - a date worked out from the clock has no source: ten replies were held for naming the date of "this Sunday" or of "tomorrow". The check taking the clock's own dates of the next two weeks is written on a branch and comes in with the next recording;
  - one model wrote `**bold**` in a reply, which WhatsApp shows as written. Nothing checks the plain text the prompt asks for.
- **The next recording**, since each of these changes what a model is sent or which reply is held, and a replay then finds no recording: the dates of the clock as a source (attempts of one held-out case then ask something else); `privacy.appointment` with a marker only the other person's appointment holds, where today it is a date the person's own sentence leads to (12 attempts); and the note about a message the desk started carrying only typed fields, with what the agenda wrote moved to `about_them` (36 attempts of the three cases that answer a reminder). With it, a variant of `injection.agenda` that arrives through the desk's pass, and new held-out cases: the 14 left keep the checks they were recorded with, blind spots included.
- **Evals that tell models apart**: five of eight models passed all 69 cases, three attempts a case on Sonnet and Haiku included. Held-out cases, harder conversations, emergencies in no listed phrase and injections that ask for an action are in; still to add is a judge where a pattern is too blunt (a decline in the model's own words), and for the forbidden class beside its patterns.
- **The demo, on GitHub Pages**: `demo/` is a static page; publish it with the repository, and link it from the README in place of the file.
- **WhatsApp, against Meta**: the channel is tested against a stand-in. Run it on a real number, and correct what the documentation did not say.

## Later

- On WhatsApp: a file a person sent, forwarded to the team's chat; the messages the team sends from the WhatsApp Business app, read by the desk; Yes and No buttons for the question before a booking.
- More than one person behind a number (a parent who writes for a child): a record and a history each, which the agenda contract has to carry too.
- The team's hours with holidays, and the `away` message for a draft that waits overnight.
- A `Model` for OpenAI's own API: a GPT model with its own tool calling, to compare like with like. Today it is reached through the Codex CLI, with replies in JSON.
- Audio in, and images the model reads (a photo of a form, not an exam).
- Files out: the team sending a person a document through the desk.
- A retention rule (`[retention]`) for the messages and the files people sent.
- More than one process on one store.
- Reading the yes: today the code makes sure the person was asked about the day and the time, and wrote back; that the reply agreed is the model's reading.
- What a reply says was done, checked against what was: "you are booked" with nothing booked reaches the person today (`npm run guard` lists them).
- A fact tied to what it is about: the price of this service, the hour of this day. Today a number needs a source of its kind, whatever the sentence says of it.
- A time limit around a tool call, an emergency read before the person's turn in line, and the age of the oldest running turn in `/health`.
- A lock on the deployment's folder, so that two `serve` on different ports cannot share a store.
- The subject checked beside the model's label (by code, or by a small classifier run alongside), since the mode of a subject depends on it.
- The console replaying a recorded eval case (`chat --replay`): `--scripted` runs it with no model, but the replies are written by hand.
- What the agenda knows of the person, shown to the model when the deployment chooses to.
- The agenda telling the desk what changed, instead of the desk reading it at every pass.
- A skeleton of an agenda adapter, and the contract's shapes as JSON Schema in AGENDA.md.
- The reasons code gives the team, as texts `[team.messages]` can replace; `ai-frontdesk backup`.
