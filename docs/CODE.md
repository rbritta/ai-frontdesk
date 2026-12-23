# In code

```python
from ai_frontdesk import Frontdesk, Inbound, load_config

config = load_config("examples/clinic")
with Frontdesk.open(config) as desk:  # the documents, the agenda and the model the configuration names
    for message in desk.receive(Inbound(address="12075550100", text="What time do you open?", channel="whatsapp")):
        send(message.address, message.text)  # your channel
```

On the `whatsapp` channel an address is the digits of the person's number, with the country code: one given as `+1 (207) 555-0100` is kept as `12075550100`, and that is the form `message.address` comes back in.

`Frontdesk.open(config, model)` takes another model (a `ScriptedModel`, for a test), and any part can be given instead of opened (`knowledge=`, `agenda=`, `store=`). Built with `Frontdesk(...)` directly, a desk has only what it is given: one whose configuration has an `[agenda]` and is given none says so in the log, and answers without it.

`desk.operator` receives what the team must see: a handoff (with the person's next and last appointment, read from the agenda by code), a draft, a message that arrived while a person has the conversation, a file that arrived (with where it was kept), a wait past the team's limit, and alerts nobody is waiting on. `queue`, `approve`, `discard`, `keep`, `guide`, `clear`, `say` and `release` are the team's side; the last three take the person as a notice names them, its `contact` or the desk's number for them, and a number nobody has is a `LookupError`. `tick` is the pass for the messages the desk starts and for the waits past their limit. `ai_frontdesk.whatsapp.WhatsApp` is a channel and an operator built on these, and `ai_frontdesk.team.TeamDesk` reads the team's lines for any channel that is a chat.

## Testing a deployment without a model

`ai_frontdesk.testing.ScriptedModel` replies what a test tells it to and keeps the requests it was sent:

```python
from ai_frontdesk.testing import ScriptedModel, call, say

model = ScriptedModel(
    [call("route", subject="information"), call("search_info", query="opening hours")],
    [say("We open at 7:30.")],  # not in the documents: held
    [say("We open at 8:00.")],
)
```

The repository's own tests run this way: no test calls a model or the network beyond a stub server on 127.0.0.1. The package ships its types (`py.typed`), and CI checks them with mypy.

`Frontdesk.open(config, model)` keeps what it is sent in the deployment's own store, whatever the model: a test gives it one of its own (`store=Store(tmp_path / "frontdesk.db")`), or runs on a copy of the folder. From the command line, `ai-frontdesk chat --scripted script.py` does that itself ([OPERATING.md](OPERATING.md#trying-the-desk)).

`RecordedModel`, in the same module, replays what a real model answered: each reply is kept in a file under a hash of the request that got it, so the whole harness runs on every replay and only the model is skipped. The [evals](../evals) are built on it.
