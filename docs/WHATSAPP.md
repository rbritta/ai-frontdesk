# The front desk on WhatsApp

`ai-frontdesk serve` runs a deployment on Meta's [WhatsApp Cloud API](https://developers.facebook.com/docs/whatsapp/cloud-api): a webhook for what people write, the Graph API for what the desk sends, and a pass over the agenda every few minutes for the messages the desk starts.

**Not yet run against Meta.** The channel is written to the shapes Meta documents (December 2026, Graph API v26.0) and tested against a stand-in for the Graph API on 127.0.0.1. Read this page as what the code does, not as a setup that someone has walked through end to end.

## What it needs from Meta

- A WhatsApp Business Account with a phone number on the Cloud API, and that number's **phone number id**.
- An **access token** that may send messages from that number.
- The **app secret** of the Meta app the webhook belongs to. Meta signs every delivery with it.
- A **verify token**: any text you choose. Meta sends it back once, when it checks the webhook's address.

The three secrets are read from the environment, never from the file:

```sh
export WHATSAPP_TOKEN=...            # the access token
export WHATSAPP_APP_SECRET=...       # the app secret
export WHATSAPP_VERIFY_TOKEN=...     # the verify token
```

## The configuration

```toml
[whatsapp]
phone_number_id = "106540352242922"
team = ["+1 207 555 0199"]     # the team's own numbers, with the country code: at least one
wait_seconds = 8               # messages one person sends this close together are one turn
tick_minutes = 5               # how often the desk looks at the agenda
language = "en_US"             # the language code of the templates
api = "https://graph.facebook.com/v26.0"

# the names of the three environment variables, if yours differ
token_env = "WHATSAPP_TOKEN"
secret_env = "WHATSAPP_APP_SECRET"
verify_env = "WHATSAPP_VERIFY_TOKEN"

[whatsapp.templates]           # a key of [messages] -> the template Meta approved for it
reminder = "appointment_reminder"
moved = "appointment_moved"
team_notice = "front_desk_notice"      # see "Outside the 24 hours" below
reply_waiting = "front_desk_answer"
```

Only `phone_number_id` and `team` are required. `ai-frontdesk check` prints how each message the desk starts would go: as which template, or as plain text only.

## Running it

```sh
ai-frontdesk serve --config path/to/deployment     # listens on 127.0.0.1:8090
```

The webhook is at `/webhook`. Meta calls an https address only, so put the process behind something that speaks TLS (a reverse proxy, a tunnel) and give Meta that address and the verify token. Subscribe the app to the `messages` field of the WhatsApp Business Account.

- `GET /webhook` answers Meta's check of the address: the challenge when the verify token matches, 403 otherwise.
- `POST /webhook` takes a delivery. It is read only when `X-Hub-Signature-256` is the HMAC-SHA256 of the body with the app secret; anything else gets 401 and is not parsed.
- A delivery for another phone number of the same app is ignored.
- The process answers Meta at once and runs the turn afterwards. A message delivered twice is answered once.
- Each message is kept in the store before Meta is answered, and taken when its turn starts. A process that stops in between (killed, or the machine restarted) answers it when it starts again.
- `GET /health` answers 200 with what is in flight (`{"waiting": 0, "running": 1, "closing": false}`), and 503 once the process is closing: for whatever watches it.
- A connection that sends nothing for 10 seconds is closed, and so is one whose request is not all in after 30. Up to 32 are served at once; past that a new one is closed unanswered. A body over 5 MB is refused unread, and one without a signature is read and dropped.
- Ctrl+C and SIGTERM both stop it the same way: no new deliveries, the messages already received are answered, and it waits up to a minute for the turns that are running. A turn still running then is left to end with the process.

## What is read

| A person sends | The desk |
|---|---|
| Text | Reads it. |
| A photo or a document, with or without a caption | Fetches the file and keeps it as any file is kept (`[documents]`), when its type is one the business takes. A type it does not take is refused without being fetched. |
| The button of a template, or a choice from a list or from reply buttons | Reads the button's text as what they wrote. |
| A voice message, an audio file, a video, a sticker, a location, a contact card, anything else | Does not read it. The agent is told what kind of thing arrived, so that it can say so and ask for it in writing. |
| A reaction | Ignores it. |

A file that cannot be fetched is told to the team, and the agent tells the person it did not arrive.

## Templates

WhatsApp delivers a plain message only to someone who wrote to the number in the last 24 hours. To anyone else it delivers only a template Meta approved. So a message the desk starts (a reminder, a notice that an appointment moved) goes:

- as **plain text** when the store says the person wrote in the last 24 hours, or when the message has no template;
- as its **template** otherwise.

A message of a rule in `draft` mode goes the same way when the team sends it as written (`send 12`). One the team rewrote is the team's own text, and goes like any answer of theirs: as plain text inside the 24 hours, and through `reply_waiting` after them.

Create each template with **named** parameters and the same words as the approved text it stands for. For

```toml
[messages]
reminder = "Hi {first_name}! You have a {service} with {professional} on {weekday}, {date}, at {time}. Can you confirm you're coming?"
```

the template body is

```
Hi {{first_name}}! You have a {{service}} with {{professional}} on {{weekday}}, {{date}}, at {{time}}. Can you confirm you're coming?
```

The desk sends the fields the approved text uses, by name, each on one line. It does not send a template with an empty field (an appointment whose person has no name, for a text that greets by name): the team is told instead.

Nothing compares the template at Meta with the text in `[messages]`. The store records the text; the person receives the template. Keep them the same.

### Outside the 24 hours

Two more templates are the channel's own, for what nobody starts but still has to arrive after the day has passed:

| Key | When | Its fields |
|---|---|---|
| `team_notice` | A notice for a team's number that has not written to the desk's number in the last 24 hours. The notice itself waits in the queue: writing anything back (`queue`) shows it, and opens the next 24 hours. | `{what}`: the notice's first line, such as `#1 Ada Byron, draft 1 [information]` |
| `reply_waiting` | An answer the team sends (`send 12`, `say #5 ...`) to someone whose last message is more than 24 hours old. The answer waits in the store, the person gets this template, and the answer goes out the moment they write, before their new message is answered. | none |

```toml
[messages]
team_notice = "Something waits for the team at the front desk: {what}. Reply here to see it."
reply_waiting = "Harbor Dental has answered your message. Reply here to read the answer."
```

When WhatsApp reports later that a plain notice or answer failed because the day had passed, it goes again this way. Without these templates, a notice to a quiet team number goes as plain text and may not arrive (`check` warns), and a late answer is tried as plain text, its failure told to the team.

## The team

The numbers in `team` are not people being served. Each notice goes to them as a message that names the person by the desk's own number for them, and says what can be written back:

```
#5 Ada Byron, draft 12 [information]:
We're open Monday to Friday, 8:00 to 18:00.
> send 12 | send 12 new text | drop 12 reason
```

What a team number writes to the desk's number is a command:

| Line | What it does |
|---|---|
| `queue` | What waits, everyone: the urgent first, then whoever waited longest. |
| `send 12` | Sends draft 12 as written. |
| `send 12 new text` | Sends it rewritten. |
| `drop 12 reason` | Does not send it. The agent is told the reason and writes it again. |
| `keep 12 [text]` | Makes that reason (or this text) guidance for the draft's subject. |
| `guide` | The guidance in force. |
| `guide subject text` | A new piece of it. |
| `forget 3` | Withdraws guidance 3. |
| `say #5 text` | Writes to person 5 as the team. |
| `back #5` | Gives person 5's conversation back to the agent. |
| `clear [#5]` | The notes and files of person 5, or about the desk itself, were read. |
| `who #5` | Who person 5 is: their record, their appointments, what happened with them. |
| `who ada` | The people a name, a piece of a phone number or a detail of the record belongs to. |

Anything else is answered with this list. People are named by their number at the desk, never by a phone number typed by hand.

### In the team's language

Every text the team reads and every command has an English default, and the business can give its own:

```toml pt-BR
[team]
language = "Brazilian Portuguese"     # what the agent writes for the team: a handoff's reason, a note

[team.commands]                       # other names for the commands; the English ones keep working
fila = "queue"
enviar = "send"
descartar = "drop"
dizer = "say"
devolver = "back"
quem = "who"

[team.messages]                       # any of the keys in config.TEAM_TEXTS, with the same {fields}
draft = "{person}, rascunho {draft} [{about}]:\n{text}"
answer_draft = "> {send} {draft} | {send} {draft} texto novo | {drop} {draft} motivo"
sent = "Enviado para {person}."
nothing_waiting = "Nada esperando."
```

The answers a notice suggests (`> send 12 | ...`) use the first name given to each command. The reasons the code writes (a message that did not go out, a wait past its limit) stay in English. [docs/CONFIG.md](CONFIG.md) lists every key.

## When a message does not go out

A message the API refuses, and one WhatsApp accepts and later reports as failed, both become a note for the team, with the person, WhatsApp's reason, and the words that did not arrive (when the process still remembers them: it keeps the last two thousand). Nothing is sent again on its own: what to do with it is the team's call.

## Limits

- Without `team_notice`, notices to the team are plain messages, so they reach a team number only within 24 hours of that number last writing to the desk's. The queue is in the store either way: `queue` shows it.
- A file a person sends stays on the server. The team's chat gets its name and where it was kept, not the file.
- A turn cut short by the process dying is run again at the next start: the messages it read stay in the store as unanswered, and the person is told again who answers. A turn that ended but whose answer had not gone out yet is not: the person may get no answer, and the team sees what they wrote with `who`.
- An address is the digits of the person's number. A Brazilian mobile number is kept with its ninth digit however WhatsApp, the agenda or `team` write it, so its two forms are one person, and the desk sends to that form; whether Meta delivers to it for an account WhatsApp reports without the digit has not been tried ([AGENDA.md](AGENDA.md#the-tools)).
- Messages the team sends from the WhatsApp Business app on the same number are not seen by the desk.
- No message is marked as read, and no typing indicator is shown.
- Up to four people are answered at the same time; the others wait their turn. One person has one turn at a time: what they write while it runs is the next turn, after it ends.
