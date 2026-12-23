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
- The process answers Meta at once and runs the turn afterwards. A message delivered twice is answered once, and a line of the team's delivered twice is done once: each by the id WhatsApp gave it, kept in the store, so also when the process started again in between. A line the process died in the middle of is not done again either, since part of it may have been: when WhatsApp delivers it again, the number that wrote it is told that the line was cut short, to check what was done and to write it again if it was not.
- Each message is kept in the store before Meta is answered, and taken when its turn starts. A process that stops in between (killed, or the machine restarted) answers it when it starts again.
- `GET /health` answers 200 with what is in flight (`{"waiting": 0, "running": 1, "closing": false}`), and 503 once the process is closing: for whatever watches it.
- A connection that sends nothing for 10 seconds is closed, and so is one whose request is not all in after 30. Up to 32 are served at once; past that a new one is closed unanswered. A body over 5 MB is refused unread, and one without a signature is read and dropped.
- Ctrl+C and SIGTERM both stop it the same way, and on Windows, which has no SIGTERM to send from outside, Ctrl+C and Ctrl+Break: no new deliveries, the messages already received are answered, and it waits up to a minute for the turns that are running. A turn still running then is left to end with the process. A process ended without being told (`kill -9`, `taskkill /F`) closes nothing, and answers what it had kept when it starts again ([OPERATING.md](OPERATING.md#restarts-and-upgrades)).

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

When WhatsApp reports later that a plain notice or answer failed because the day had passed, it goes again this way. An answer whose `reply_waiting` does not go out, refused by the API or reported as failed later (to the process that sent it or to one started since: the store keeps which answer the template told of), stops waiting: the team gets the note with its words, and it is theirs to pass on, not something the person receives on their own the next time they write. Without these templates, a notice to a quiet team number goes as plain text and may not arrive (`check` warns), and a late answer is tried as plain text, its failure told to the team.

### Consent and template categories

The desk writes first to anyone the agenda holds who has not asked it to stop. It keeps no record of an opt-in: a person is reminded because the agenda has their appointment, not because they agreed to messages on WhatsApp. Meta's policy asks a business to have that agreement before it starts a conversation, and a number that writes to people who did not expect it loses quality rating and can be blocked: whole, not one message at a time.

Meta also sorts templates into categories, with their own rules and prices. A reminder, a notice that an appointment moved or was cancelled, and a word after a visit are *utility* messages. A template that offers to book again (the example's `missed` and `cancelled` end with "Would you like to book another time?") may be read as *marketing*. Submit each for the category it is, and keep an offer out of a utility template.

Both are the business's: collect the agreement where people book, and leave out of `[outreach]` the occasions it has none for.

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
| `withdraw 3` | Withdraws guidance 3. |
| `say #5 text` | Writes to person 5 as the team. |
| `back #5` | Gives person 5's conversation back to the agent. |
| `clear [#5]` | The notes and files of person 5, or about the desk itself, were read. |
| `who #5` | Who person 5 is: their record, their appointments, what happened with them. |
| `who ada` | The people a name, a piece of a phone number or a detail of the record belongs to. |

Anything else is answered with this list. People are named by their number at the desk, never by a phone number typed by hand. A line break parts the words of a command as a space does, so the text may be written on the line below the number; a break inside the text stays in it.

### In the team's language

Every text the team reads and every command has an English default, and the business can give its own. This is all of them for a team that reads Brazilian Portuguese, to copy into `frontdesk.toml` as it is or to start from:

```toml pt-BR
[team]
language = "Brazilian Portuguese"     # what the agent writes for the team: a handoff's reason, a note

[team.commands]                       # other names for the commands; the English ones keep working
fila = "queue"
enviar = "send"
descartar = "drop"
guardar = "keep"
orientar = "guide"
retirar = "withdraw"
dizer = "say"
devolver = "back"
lido = "clear"
quem = "who"

[team.messages]                       # the keys of config.TEAM_TEXTS, with the same {fields}
desk = "a recepção"
urgent = "URGENTE. "
late = "ATRASADO. "
no_subject = "sem assunto"
draft = "{person}, rascunho {draft} [{about}]:\n{text}"
handoff = "{urgent}{person} precisa de uma pessoa [{subject}]: {reason}"
they_wrote = "Escreveu: {text}"
message = "{person} escreveu: {text}"
document = "{person} mandou um arquivo: {text}: {reason}"
late_notice = "{urgent}{late}{person}: {reason}"
note = "{person}, nota: {reason}"
note_text = "{person}, nota: {reason}: {text}"
answer_draft = "> {send} {draft} | {send} {draft} texto novo | {drop} {draft} motivo"
answer_person = "> {say} #{number} texto | {back} #{number}"
answer_clear = "> {clear} #{number}"
answer_clear_desk = "> {clear}"
nothing_waiting = "Nada esperando."
waiting_since = "{urgent}{person}, esperando desde {since}"
sent = "Enviado para {person}."
dropped = "Rascunho {draft} descartado."
dropped_keep = "Rascunho {draft} descartado. `{keep} {draft}` faz desse motivo uma orientação para o assunto dele."
guidance = "Orientação {number} para `{subject}` ({date}): {text}"
no_guidance = "Nenhuma orientação em vigor."
withdrawn = "Orientação {number} retirada."
not_in_force = "Nenhuma orientação {number} em vigor."
given_back = "O agente está de novo com a conversa de {person}."
not_taken = "Ninguém tinha assumido a conversa de {person}."
nobody = "Ninguém no cadastro corresponde a '{text}'."
cleared = "Marcado como lido: {count}."
not_done = "Não feito: {why}"
card_wrote = "escreveu a primeira vez em {first}, a última em {last}"
card_talked = "; {count} conversa{s}, a última sobre {subject} ({outcome})"
nothing_routed = "sem assunto definido"
unanswered = "sem resposta"
card_record = "no cadastro: {fields}"
card_missing = "falta no cadastro: {fields}"
card_changes = "pela recepção: agendou {booked}, remarcou {moved}, cancelou {cancelled}, confirmou {confirmed}"
card_late_changes = "; {count} das mudanças a menos de um dia da consulta"
card_team_changes = "mudado pela equipe: remarcou {moved}, cancelou {cancelled}"
card_documents = "documentos: {what}"
card_waiting_for = "esperando {kinds}"
card_files = "{count} arquivo{s} guardado{s}"
card_needed = "precisou de uma pessoa em {count} de {turns} turno{s}"
card_opted_out = "pediu para não receber as mensagens que a recepção inicia"
card_handoff = "agora: uma pessoa está com a conversa desde {since} [{subject}]"
card_draft = "agora: o rascunho {draft} espera leitura"
next_appointment = "próxima consulta: {service} com {professional}, {weekday}, {date}, às {time} ({status})"
last_appointment = "última consulta: {service} com {professional}, {weekday}, {date}, às {time} ({status})"
attendance = "nos últimos {days} dias: compareceu a {came}, faltou a {missed}"
help = """
    {queue}   o que espera, de todos: o urgente primeiro, depois quem espera há mais tempo
    {send} 12   envia o rascunho 12 como está
    {send} 12 texto novo   ou reescrito
    {drop} 12 motivo   este não: o agente fica sabendo por quê e escreve de novo
    {keep} 12 [texto]   faz desse motivo (ou deste texto) uma orientação para o assunto do rascunho
    {guide}   as orientações em vigor
    {guide} assunto texto   uma orientação nova
    {withdraw} 3   retira a orientação 3
    {say} #5 texto   escreve você mesmo para a pessoa 5
    {back} #5   devolve ao agente a conversa da pessoa 5
    {clear} [#5]   as notas e os arquivos da pessoa 5 (ou da própria recepção) foram lidos
    {who} #5   quem é a pessoa 5: o cadastro, as consultas, o que aconteceu com ela
    {who} nome   as pessoas de um nome, de um pedaço de telefone ou de um dado do cadastro"""
```

`help` writes each command as `{send}`, and the list the team gets has the name `[team.commands]` gives it first, in columns lined up again. Set `[whatsapp] language` to the language the templates were approved in (`pt_BR` here): it is `en_US` unless set, and `check` warns when `[team] language` says otherwise.

The answers a notice suggests (`> send 12 | ...`) use the first name given to each command. The reasons the code writes (a message that did not go out, a wait past its limit, why a command was not done) stay in English, and so does an appointment's status. Its day is written as the messages the desk starts write one (`[outreach] weekdays` and `date_format`). [docs/CONFIG.md](CONFIG.md) lists every key.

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
