# frontdesk.toml

A deployment is one folder with a `frontdesk.toml` in it. This page lists every table and every key; [`examples/clinic`](../examples/clinic/frontdesk.toml) is a whole deployment, with a comment on each part. A key the file does not know is refused with the closest one it does, and so is a value of the wrong kind, TOML's `inf` and `nan` among them where a number goes: `ai-frontdesk check` reads the file and says what the agent would be told.

Paths are relative to the folder of `frontdesk.toml`. Times are `HH:MM`, on the business's clock.

## [business]

| Key | Default | |
|---|---|---|
| `name` | required | The business's name. |
| `kind` | required | What it is, in a few words ("dental clinic"). |
| `timezone` | required | An IANA name (`America/New_York`, `America/Sao_Paulo`). Every time the agent reads or writes is on this clock. |
| `about` | empty | What the agent may always state: the address, the phone, who works there. |
| `sourced_terms` | none | Words a reply may use only where a source uses them, as the business's medicines and diagnoses: "ibuprofen", "cavity". A reply that uses one no document, tool or `about` uses is held, like an invented price. Read as words, without case or accents. In the full name of one of the agenda's services the word is the name's, and passes ("your cavity filling is at 10:00"). |

## [subjects.&lt;name&gt;]

One table per subject; the name is lowercase letters, digits and `_`. At least one subject must not be `person`.

| Key | Default | |
|---|---|---|
| `about` | required | What belongs here. The model reads it to choose the subject. |
| `mode` | required | `autonomous` (the agent answers), `draft` (it writes and the team sends) or `person` (it only calls someone). |
| `reply` | `handoff` | The key of the approved message the person gets when a person takes the subject. |
| `signals` | none | Phrases that call a person before the model is asked. Only in a `person` subject. A phrase matches as a whole, in any case, with or without accents. |
| `urgent` | `false` | A call for this subject is marked urgent for the team. |

## [messages]

What the system says word for word; the model never writes these. `disclosure`, `handoff` and `trouble` are required; any other key is one a subject, `[team]`, `[outreach]` or `[whatsapp]` names.

| Key | Said when |
|---|---|
| `disclosure` | Before the first reply to someone: who is answering. |
| `handoff` | A person was called, and the subject names no other message. |
| `trouble` | Something failed: the model, the agenda, a turn past its limit. A person is called too. |
| `team_notice` | On WhatsApp, the template a notice to the team goes in after 24 hours (one field, `{what}`). See [WHATSAPP.md](WHATSAPP.md#outside-the-24-hours). |
| `reply_waiting` | On WhatsApp, the template that tells someone a reply is waiting for them after 24 hours (no field). |

## [[registration]]

What a new person is asked, one table per field, in order. The agent collects it in conversation and the code checks each value.

| Key | Default | |
|---|---|---|
| `name` | required | The field's name in code: lowercase letters, digits and `_`. |
| `label` | required | What it is called, for the model and the team. |
| `kind` | `text` | `text`, `date`, `phone` or `email`: how the code checks the value. |
| `required` | `true` | A first booking waits for every required field. The agent is told which are optional, and asks for one of those at most once. |
| `role` | none | `name`: the field that holds the person's name, for the agenda, the reminders and the team. One field at most. |
| `shown` | `true` | `false`: the model is told the record has it, never what it is. |
| `agenda` | `false` | The value goes to the agenda with a booking, as `person.details`, and with no other call. |

## [model]

| Key | Default | |
|---|---|---|
| `provider` | `anthropic` | `anthropic` (the Messages API), `claude-agent-sdk` (Claude Code and its login) or `codex` (a GPT model through the Codex CLI, for evals). See [MODELS.md](MODELS.md). |
| `name` | `claude-opus-5-6` | The model. Required with `codex`. |
| `effort` | `medium` | `low`, `medium`, `high`, `xhigh` or `max`. |
| `max_tokens` | `2048` | The longest reply, in tokens (256 or more). |
| `fallbacks` | `true` | On the API, a request the safety classifiers decline is tried on another model within the same call. |
| `timeout` | `60` | Seconds one model call may take; `300` with `codex` and `claude-agent-sdk`, whose program is stopped then. With `anthropic` it is the API client's timeout, which counts the silence between bytes: `[limits] turn_seconds` is the bound on the whole call. |
| `retries` | `1` | How many times the API's client tries a call again. |
| `command` | none | The program to run, with `codex` or `claude-agent-sdk`, when it is not the default one. |
| `home` | `.frontdesk/codex` | With `codex`: the folder its login is kept in, and nothing else. |
| `prices` | the known ones | `[model.prices]` with `input`, `output`, `cache_read`, `cache_write`, in dollars per million tokens, for a model the package has no prices for. |

## [limits]

| Key | Default | |
|---|---|---|
| `rounds` | `6` | Model calls in one turn. Before the last one the agent is told to write to the person with what it has; past it the person gets `trouble` and a person is called. |
| `turn_seconds` | `180` | How long one turn may take, the same way. It is wall-clock time: a model still answering then is not waited for. |
| `person_turns_hour` | `30` | Turns with the model one person may have in an hour. Past it they get `handoff`, and a person is called instead of the model. `0`: no limit. |
| `day_dollars` | `0` | Dollars the model may cost the desk in the last 24 hours, the same way for everyone. Counted from the model's prices (`[model] prices`); `0`: no limit. |
| `session_idle_hours` | `12` | After this silence, the next message starts a new conversation (a new request prefix) from the person's record. |
| `session_messages` | `80` | And past this many messages. |
| `guidance` | `12` | Pieces of guidance the team may keep for one subject. |

## [store] and [knowledge]

| Key | Default | |
|---|---|---|
| `[store] path` | `.frontdesk/frontdesk.db` | The SQLite file the conversations, the drafts, the queue and the turns live in. [OPERATING.md](OPERATING.md) says how to back it up. |
| `[knowledge] config` | none | The [ai-recall](https://github.com/rbritta/ai-recall) configuration of the business's documents. Without it the agent has only `[business] about`. |
| `[knowledge] passages` | `4` | Passages a search returns. |

`ai-frontdesk check` reads that configuration as the desk does, indexes the documents by words (it asks no embedder) and says how many it found; with `--offline` it only reads the file and looks for the folders it names. A file ai-recall does not take, or a source it could not read, is an error there. `chat` and `serve` do not start on the first, and say it in one line.

A document edited while the desk runs is searched as it is now within half a minute. With no embedder configured the search is by words as written: "Saturdays" does not find a document that says "Saturday", and "weekend" finds neither. In a language that marks the plural on most words, as Portuguese does, that is most questions: the singular does not find a document that states the plural, and the agent says it does not have what the document answers. The agent searches again with other words when a search comes back empty, but for real use point ai-recall's `[embedder]` at a model, so that it searches by meaning too. It goes in the file `[knowledge] config` names, and the model has to be one that reads the language of the documents:

```toml
[embedder]
kind = "openai"  # any endpoint that answers as OpenAI's embeddings do: Ollama, LM Studio, vLLM, OpenAI
url = "http://127.0.0.1:11434/v1/embeddings"  # Ollama on this machine
model = "bge-m3"  # multilingual; the endpoint has to have it
# api_key_env = "EMBEDDINGS_API_KEY"  # the variable that holds the key, where the endpoint asks for one
```

Or with the model in the desk's own process, after `pip install "ai-recall[local]"`, which brings sentence-transformers:

```toml
[embedder]
kind = "sentence-transformers"
model = "BAAI/bge-m3"
```

Those are the two kinds of ai-recall 0.3 that ask a model, and [its page](https://github.com/rbritta/ai-recall) has the rest. `ai-frontdesk check` does not ask the embedder; the desk does when it opens, and at every search. One that does not answer does not stop it: the log says `search by meaning is unavailable right now`, and the search is by words meanwhile.

Short of a model, the same file takes

```toml
[search]
typos = true
```

and a word the index does not have is searched as the closest one it has: "Saturdays" then finds "Saturday". It is the closest spelling, not the meaning: "weekend" still finds nothing.

## [agenda]

The business's agenda, over MCP: [AGENDA.md](AGENDA.md) is the contract.

| Key | Default | |
|---|---|---|
| `command` | | The program that serves it, and its arguments; `{python}` is the Python running the desk. Or: |
| `url` | | The address of a server over HTTP. One of the two. |
| `token_env` | none | The environment variable that holds the bearer token for `url`. |
| `env` | none | The environment variables `command` is given, by name (`["CLINIC_AGENDA_KEY"]`), besides what any program needs to start. It gets nothing else of the desk's environment ([OPERATING.md](OPERATING.md#the-process)). |
| `subject` | `scheduling` | The subject the agent works with the agenda in. Its mode decides how far: `draft`, the agent looks up times and the team books. |
| `timeout` | `30` | Seconds to wait for an answer. |
| `history_days` | `180` | How far back a person's appointments are read, for the team and for the rule below. |
| `missed_limit` | `0` | Someone who missed this many appointments in those days is booked by the team. `0`: no rule. |
| `notice_hours` | `0` | Closer than this to an appointment, the team moves or cancels it. `0`: any time. |

## [outreach]

The messages the desk starts. It needs `[agenda]`.

| Key | Default | |
|---|---|---|
| `quiet` | none | Two times: nothing is sent between them (`["20:00", "08:00"]`). |
| `stop` | none | Phrases that stop these messages, without asking the model. A one-word phrase counts when it is the whole message; a longer one wherever it is. |
| `stopped` | `stopped` | The message that answers a stop. |
| `weekdays` | English | The seven names from Monday, as the messages write them, as the team reads the day of a person's next and last appointment, and as the check that the person was asked reads a weekday (English, Portuguese and Spanish are read without it). |
| `date_format` | `%Y-%m-%d` | How a date is written in them, and in those two lines (strftime). |
| `days_ahead` | `60` | How far ahead the agenda is watched for what the team changes. |

Each message is one `[[outreach.messages]]`:

| Key | Default | |
|---|---|---|
| `when` | required | `booked`, `moved`, `cancelled` (the team did it), `reminder`, `after` (the appointment happened) or `missed`. |
| `message` | required | The key in `[messages]`. It may use `{name}`, `{first_name}`, `{business}`, `{service}`, `{professional}`, `{weekday}`, `{date}`, `{time}`, and a moved one also `{old_weekday}`, `{old_date}`, `{old_time}`, `{old_professional}`. |
| `mode` | `draft` | As for a subject: `autonomous` sends, `draft` waits for the team, `person` only tells the team it is due. |
| `hours` | 24 for a reminder, 0 otherwise | For `reminder`, `after` and `missed`: how many hours before or after the appointment. |
| `services` | all | Only for appointments of these services. |
| `unanswered_hours` | `0` | For a reminder: this many hours before the appointment, one still not confirmed is told to the team. |

## [documents]

| Key | Default | |
|---|---|---|
| `folder` | required | Where the files people send are kept, one folder per person. |
| `types` | JPEG, PNG, PDF | The media types taken. JPEG, PNG and PDF are checked by their first bytes. |
| `max_mb` | `20` | The largest file. |
| `person_files_day` | `30` | The files kept from one person in 24 hours. Past it a file is refused: the person is told, and the team once in 24 hours ([FILES.md](FILES.md)). `0`: no limit. |
| `person_mb_day` | `100` | The same, in megabytes. A file the business already keeps from the same person is not kept twice, and counts once. `0`: no limit. |

`[[documents.kinds]]`, with `name`, `label` and `about`, are the documents the business asks for: the agent can ask for one and file what arrives as one.

## [team]

| Key | Default | |
|---|---|---|
| `upset` | `person` | When the agent reads someone as upset: `person` (someone is called), `note` (the team is told) or `off`. |
| `away` | none | The message a person also gets when someone is called outside the team's hours. |
| `urgent_minutes` | `0` | Minutes of the team's hours an urgent call may wait before the team is told again. `0`: no limit. |
| `person_minutes` | `0` | The same, for any other call. |
| `draft_minutes` | `0` | The same, for a draft that waits to be read. |
| `language` | English | The language the agent writes in for the team: a handoff's reason, a note. |

`[team.hours]` has a key per weekday (`mon` to `sun`), each a list of spans: `mon = [["08:00", "12:00"], ["13:00", "18:00"]]`. A day left out is a day the team is not there; with no table, the team is always there.

`[team.commands]` gives the team's commands other names (`fila = "queue"`); the English ones keep working. `[team.messages]` replaces any text the team reads, by its key in `TEAM_TEXTS` ([config.py](../src/ai_frontdesk/config.py)), with the same `{fields}`. [WHATSAPP.md](WHATSAPP.md#in-the-teams-language) has all of them in Brazilian Portuguese, to copy.

## [whatsapp]

| Key | Default | |
|---|---|---|
| `phone_number_id` | required | The number's id in the Cloud API. |
| `team` | required | The team's own numbers, with the country code. What they write is a command, and they get the notices. |
| `token_env` | `WHATSAPP_TOKEN` | The environment variable with the access token. |
| `secret_env` | `WHATSAPP_APP_SECRET` | The one with the app secret, which signs every delivery. |
| `verify_env` | `WHATSAPP_VERIFY_TOKEN` | The one with the token Meta sends back when it checks the address. |
| `api` | `https://graph.facebook.com/v26.0` | The Graph API's address. A stand-in on the machine (`http://127.0.0.1:...`) takes what the desk would send, for [a rehearsal of the channel](OPERATING.md#trying-the-desk). |
| `wait_seconds` | `8` | Messages one person sends within this many seconds of each other are one turn. What they send while their turn runs is the next one. From `0.1` to `60`: a turn never runs inside Meta's delivery, and `0` is refused; and nobody is answered while the desk waits, so more than a minute is refused too. |
| `tick_minutes` | `5` | How often the desk makes its pass over the agenda. From `0.1` to `1440`, a day. |
| `language` | `en_US` | The language code of the templates. |

`[whatsapp.templates]` maps a key of `[messages]` to the name of the template Meta approved for it. [WHATSAPP.md](WHATSAPP.md) has the rest.

## A deployment in Brazilian Portuguese

The code, the prompt and the instructions to the model stay in English; what people and the team read is the business's. This one parses as it is (a test reads it from this page):

```toml pt-BR
[business]
name = "Clínica Exemplo"
kind = "clínica odontológica"
timezone = "America/Sao_Paulo"
about = "Rua Exemplo, 100, Centro. Atendemos de segunda a sexta, das 8h às 18h."

[knowledge]
config = "recall.toml"

[agenda]
url = "https://agenda.example.com/mcp"
token_env = "AGENDA_TOKEN"
subject = "agenda"
missed_limit = 2
notice_hours = 24

[outreach]
quiet = ["20:00", "08:00"]
stop = ["parar", "sair", "não quero mais mensagens"]
stopped = "parado"
weekdays = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"]
date_format = "%d/%m/%Y"

[[outreach.messages]]
when = "reminder"
hours = 24
message = "lembrete"
mode = "autonomous"

[team]
language = "Brazilian Portuguese"
away = "fora"
person_minutes = 60
draft_minutes = 30

[team.hours]
mon = [["08:00", "18:00"]]
tue = [["08:00", "18:00"]]
wed = [["08:00", "18:00"]]
thu = [["08:00", "18:00"]]
fri = [["08:00", "18:00"]]

[team.commands]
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

[team.messages]                       # every one of them is in WHATSAPP.md, in the team's language
sent = "Enviado para {person}."
nothing_waiting = "Nada esperando."

[[registration]]
name = "nome"
label = "Nome completo"
role = "name"
agenda = true

[[registration]]
name = "nascimento"
label = "Data de nascimento"
kind = "date"
shown = false
agenda = true

[subjects.informacao]
mode = "autonomous"
about = "Horários, endereço, estacionamento, serviços, formas de pagamento, o que levar na consulta."

[subjects.agenda]
mode = "draft"
about = "Marcar, remarcar, cancelar ou confirmar uma consulta."

[subjects.urgencia]
mode = "person"
reply = "urgencia"
urgent = true
signals = ["sangrando", "sangramento", "inchaço", "inchado", "dor forte"]
about = "Dor forte, sangramento, inchaço, dente quebrado ou arrancado: o que pode ser urgente."

[subjects.clinico]
mode = "person"
about = "O que um sintoma pode ser, se precisa de tratamento, qual remédio tomar, o que um exame mostra."

[subjects.precos]
mode = "person"
about = "Quanto custa um tratamento, orçamento, desconto, parcelamento."

[messages]
disclosure = "Olá! Você está falando com a assistente virtual da Clínica Exemplo: ajudo com informações, cadastro e consultas, e chamo alguém da equipe para o resto."
handoff = "Vou passar para alguém da equipe, que responde aqui mesmo."
trouble = "Desculpe, não consegui terminar isso. Alguém da equipe vai responder aqui mesmo."
urgencia = "Isso precisa de atenção agora: já chamei a equipe. Em caso de falta de ar ou dificuldade para engolir, ligue 192."
lembrete = "Olá, {first_name}! Lembrete da Clínica Exemplo: {service} com {professional} na {weekday}, {date}, às {time}. Você confirma?"
parado = "Pronto: você não recebe mais lembretes. Pode escrever aqui quando quiser."
fora = "Nossa equipe atende de segunda a sexta, das 8h às 18h. Respondemos assim que voltarmos."
```
