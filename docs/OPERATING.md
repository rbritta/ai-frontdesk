# Running a deployment

What a deployment needs around the process: a service, TLS, backups, who can read its folder, and what a restart keeps. [WHATSAPP.md](WHATSAPP.md) covers the channel itself and [CONFIG.md](CONFIG.md) every key.

## The process

One process serves one deployment:

```sh
ai-frontdesk serve --config /srv/frontdesk/clinic      # listens on 127.0.0.1:8090
```

It is one process with one SQLite file: do not run two on the same folder. It answers up to four people at the same time and queues the rest.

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

The store and the files are health data for a clinic. The folder should be readable by the service's user only:

```sh
chown -R frontdesk: /srv/frontdesk/clinic/.frontdesk
chmod -R go-rwx /srv/frontdesk/clinic/.frontdesk
```

Nothing deletes them on a schedule: how long a message or a file stays is the deployment's decision. `ai-frontdesk forget #5 --yes` deletes everything about one person (their messages, record, drafts, turns, the files they sent) and says what it deleted; without `--yes` it only says what would go. `ai-frontdesk export #5` prints it all as JSON first. Their number is never given to anyone else, so a notice the team still has that says #5 reaches nobody. The appointments the desk had seen stay, without who they were for, so the next pass does not take them for new ones and announce them; a change that waited for the quiet hours to end is dropped. The agenda keeps its own record of them, which is the agenda's to delete: while it still holds their appointments, the desk reads them again at the next pass, with their address, and its reminders go.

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
- SIGTERM and Ctrl+C stop it the same way: no new deliveries, what already arrived is answered, and it waits up to a minute for running turns.

An upgrade is a new version of the package and a restart. The store adds the columns a newer version needs when it opens; it never drops one. Run `ai-frontdesk check --config .` after an upgrade: it reads the configuration, opens the agenda, and says what the agent is told.

## Before real people write to it

- `ai-frontdesk check` passes, and `chat` answered what the business expects, in its own documents' words.
- Every subject starts in `draft`, and moves to `autonomous` when `ai-frontdesk report` shows the team sending its drafts as written.
- The team's numbers are in `[whatsapp] team`, and someone has answered a notice on their phone.
- The model's account allows serving the business's clients ([MODELS.md](MODELS.md#whose-account)), and its data retention is what the business can accept for health data.
