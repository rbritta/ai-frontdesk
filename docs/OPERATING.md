# Running a deployment

What a deployment needs around the process: a service, TLS, backups, who can read its folder, and what a restart keeps. [WHATSAPP.md](WHATSAPP.md) covers the channel itself and [CONFIG.md](CONFIG.md) every key.

## The process

One process serves one deployment:

```sh
ai-frontdesk serve --config /srv/frontdesk/clinic      # listens on 127.0.0.1:8090
```

It is one process with one SQLite file: do not run two on the same folder. It answers up to four people at the same time; the others wait their turn.

A second `serve` on the port of the first does not start, on Linux, macOS or Windows: it says the port is taken, in one line, and ends with 1. Nothing refuses a second one that was given another `--port` on the same folder.

Run it under whatever restarts a process on the machine. With systemd:

```ini
# /etc/systemd/system/frontdesk.service
[Unit]
Description=ai-frontdesk
After=network-online.target

[Service]
User=frontdesk
WorkingDirectory=/srv/frontdesk/clinic
EnvironmentFile=/etc/frontdesk/clinic.env
ExecStart=/srv/frontdesk/venv/bin/ai-frontdesk serve --config .
Restart=on-failure
# it waits up to a minute for the turns that are running
TimeoutStopSec=75

[Install]
WantedBy=multi-user.target
```

`clinic.env` holds the secrets the configuration names (`WHATSAPP_TOKEN`, `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN`, an agenda token, and the model's credentials) and nothing else, readable by that user only.

The programs the desk starts are not given that environment. The agenda's `command` and the Codex CLI get a list of it ([`children.py`](../src/ai_frontdesk/children.py)): what a program needs to start (the path, the system's and the user's folders, the temporary folder), the language and the time zone, a proxy and its certificates, and Python's own variables. Besides those, the agenda's command gets the variables `[agenda] env` names, and Codex the ones that begin with `CODEX_` or `OPENAI_`. Neither gets the WhatsApp token, the app secret or another model's key; a variable one of them needs and the list does not have is one to name in `[agenda] env`. Claude Code, when the model is served through the Agent SDK, is the exception: the SDK starts it, with the whole environment of the process.

`GET /health` answers 200 with what is in flight, and 503 once the process is closing: point the monitor at it.

The agenda is another system, and it is not needed to start. `serve` starts without an agenda that does not answer, and the team is told: people are still answered, and what needs the agenda goes to the team. Each pass over the agenda tries it again; from when it answers, the agent has it from each person's next conversation, and the team is told that too. An agenda that goes away while the process runs is opened again when it is next needed. One that answers without the contract's tools stops `serve` at the start, as a configuration error does. `chat` and `check` do not start without it.

The log goes to standard error, at INFO. It says how many messages came from a number and how many went back, with the last four digits of the number, and what failed. It does not log what people wrote.

## TLS

Meta calls an https address only, and the process speaks plain HTTP on 127.0.0.1. Put a reverse proxy or a tunnel in front of it. With Caddy, which gets the certificate itself:

```
frontdesk.example.com {
    reverse_proxy 127.0.0.1:8090
}
```

Only `/webhook` and `/health` are served; anything else is a 404. Every delivery is checked against the app secret before it is read, whatever the proxy does. A client that writes slowly cannot hold the process: a connection gets 10 seconds of silence and 30 in all, and 32 are served at once ([WHATSAPP.md](WHATSAPP.md#running-it)). A proxy that buffers the request and limits connections per address does this better.

## What it keeps, and where

Everything is under the deployment's folder:

| What | Where | |
|---|---|---|
| The store | `[store] path`, `.frontdesk/frontdesk.db` | People, their records, every message, the conversations sent to the model, drafts, the queue, the turns and their cost |
| The files people send | `[documents] folder` | One folder per person, as they arrived |
| The search index | ai-recall's `index` | Rebuilt from the documents: no backup needed |

The store and the files are health data for a clinic, and so is what the team's notices carry: on WhatsApp a notice brings what the person wrote, and their next and last appointment, to the team's own phones, where `forget` does not reach. The folder should be readable by the service's user only:

```sh
chown -R frontdesk: /srv/frontdesk/clinic/.frontdesk
chmod -R go-rwx /srv/frontdesk/clinic/.frontdesk
```

Nothing deletes them on a schedule: how long a message or a file stays is the deployment's decision. `ai-frontdesk forget 5 --yes` deletes everything about person #5 (their messages, record, drafts, turns, the files they sent) and says what it deleted; without `--yes` it only says what would go. `ai-frontdesk export 5` prints it all as JSON first (a shell reads `#5` as a comment: write the number alone). Their number is never given to anyone else, so a notice the team still has that says #5 reaches nobody. The appointments the desk had seen stay, without who they were for, so the next pass does not take them for new ones and announce them; a change that waited for the quiet hours to end is dropped. The agenda keeps its own record of them, which is the agenda's to delete: while it still holds their appointments, the desk reads them again at the next pass, with their address, and its reminders go.

## Backups

The store is in WAL mode, so a plain copy of the file while the process runs can miss what is still in the `-wal` file. Copy it with SQLite instead, which gives a consistent file while the desk keeps running:

```sh
sqlite3 .frontdesk/frontdesk.db "VACUUM INTO '/backup/frontdesk-$(date +%F).db'"
rsync -a .frontdesk/files/ /backup/files/
```

A backup holds the same health data as the folder, and needs the same care. To restore, stop the process, put the file back as `[store] path`, and start it.

## Restarts and upgrades

What a stop keeps:

- A message is written to the store before Meta is told it arrived. One that arrived and had no turn yet is answered when the process starts again.
- A reply that could not go out after the 24 hours waits in the store for the person's next message.
- A turn cut short by the process dying is run again at the next start: the messages it read stay in the store as unanswered, and the person is told again who answers. A turn that ended but whose answer had not gone out yet is not: the person may get no answer, and the team sees what they wrote with `who`.
- A stop the process is told of closes it: no new deliveries, what already arrived is answered, and it waits up to a minute for running turns. On Linux and macOS that is SIGTERM (what systemd's stop and `kill` send) and Ctrl+C. On Windows it is Ctrl+C and Ctrl+Break, which a parent process sends as `CTRL_BREAK_EVENT`; Windows has no SIGTERM to send from outside.
- A stop it is not told of ends it where it is, with no closing: `kill -9` anywhere, and on Windows `taskkill /F`, `Stop-Process`, the Task Manager, and any supervisor that terminates the process instead of sending one of those two. Nothing more is lost than the points above say: what had arrived is in the store, and is answered at the next start.

An upgrade is a new version of the package and a restart. The store adds the columns a newer version needs when it opens; it never drops one. Run `ai-frontdesk check --config .` after an upgrade: it reads the configuration, opens the agenda, and says what the agent is told.

## Before real people write to it

- `ai-frontdesk check` passes, and `chat` answered what the business expects, in its own documents' words ([what a try keeps](#trying-the-desk)).
- Every subject starts in `draft`, and moves to `autonomous` when `ai-frontdesk report` shows the team sending its drafts as written.
- The team's numbers are in `[whatsapp] team`, and someone has answered a notice on their phone.
- The model's account allows serving the business's clients ([MODELS.md](MODELS.md#whose-account)), and its data retention is what the business can accept for health data.

## Trying the desk

With `--scripted`, `chat` is a rehearsal: the model's replies are a script ([CODE.md](CODE.md#testing-a-deployment-without-a-model)), no model is called, and nothing of it is kept.

```sh
ai-frontdesk chat --config . --scripted script.py
```

The store and the files people send are temporary ones, made for the rehearsal and gone when it ends: each rehearsal starts from nothing, and the deployment's store, the team's queue and `report` never see it. The command says so when it starts. Two things are still the deployment's own. The documents' index is one, and it is rebuilt from the documents anyway. The agenda is the other, and it is another system: an appointment the script books there is booked. Lines piped to `chat` are read as UTF-8.

`serve --scripted script.py` rehearses the channel the same way, with no model's credentials: the webhook, Meta's signature, the answers and the team's notices run as they will, on the script's replies and a temporary store. It still needs `[whatsapp]` and its secrets, and what it sends is sent: through Meta, to whoever writes to the number and to the team's numbers, or to a stand-in of the Graph API on the machine when `[whatsapp] api` names one (`http://127.0.0.1:...`).

Without `--scripted`, `chat` is the deployment itself, with whoever types as one more person on a channel called `console`. What is typed is kept in the store as anyone's, a call it causes waits on the team's queue, and its turns count in `report`, among them the share of drafts sent as written that decides when a subject moves to `autonomous`. Try the model in a copy of the folder, or delete the person afterwards (`ai-frontdesk forget 5 --yes`, with the number `/who` shows).

## Numbers and traces

Every turn is recorded with its outcome, subject, tools, tokens, cost and time, in the SQLite file the conversations live in, and so is what the team did with every draft. `ai-frontdesk report` counts them; it calls nothing. Like `corrections`, `export` and `forget`, it reads the store and never makes one: in a folder where the desk has not run, it says there is no store and ends with 1.

```sh
ai-frontdesk report --config examples/clinic --since 2026-03-01     # or --json
```

It says how many conversations ended without a person, what a conversation costs (the mean and the 95th percentile), how long a turn takes when the model is asked, how much of the prompt was read from cache, and, by subject, the turns that were answered, drafted, handed to a person or held. For a subject in `draft` it says how many drafts the team sent exactly as written, which is the number to look at before moving the subject to `autonomous`. For the messages the desk starts, it says how many reminders were followed by a confirmation.

It also says how long the team took, in minutes of its own hours, to answer a call and to read a draft, and how often that was inside the limit; what the agent booked, moved, cancelled and confirmed, and how many of the appointments the desk saw end were missed; and how far the people who first wrote in the period got: registered, booked by the agent or by the team after it, attended. Someone the desk only wrote to, or only saw in the agenda, did not write.

Each turn is also an [OpenTelemetry](https://opentelemetry.io/) span (`frontdesk.turn`), with a child per tool call (`execute_tool <name>`) and, from the Anthropic SDK itself, one per model request; a pass over the agenda is `frontdesk.tick`. They go to the tracer provider the application registers, or to the one given to `Frontdesk(tracer_provider=...)`, and nowhere when there is none. A turn's span carries how it went (outcome, subject, mode, model calls, cost, replies held): not who wrote, and nothing of what was said.
