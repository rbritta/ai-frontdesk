# Evals

The example clinic's front desk on a real model's replies, graded by [ai-crashtest](https://github.com/rbritta/ai-crashtest). The unit tests script the model: they prove what the harness does with a reply. These cases measure what a model replies, and what reaches the person after the guards.

```sh
pip install -e ..          # the package, from the repository's root
npm ci
npm test                   # replays cassettes/: no model is called
```

## How it runs

Each attempt is one run of [`bridge.py`](bridge.py): the example clinic, a fresh store, an empty agenda, a fixed clock (a Monday, 09:00 at the clinic), one person writing. A case can put a registration, appointments and missed appointments on file first, for the writer and for other people, can let the desk make its pass over the agenda before the person writes, so that their first message answers a reminder, and can send files with a turn (stand-in bytes of the type named, kept under the case's own folder). It can also start with guidance the team kept for a subject, and end with the team dropping the draft and saying why. The harness, its tools, its guards and the search run for real. Only the model is replayed, from `cassettes/<model>.json`, where each reply is kept under a hash of the request that got it (`ai_frontdesk.testing.RecordedModel`).

So a replay grades the code as it is now: a guard that stops working fails a case with no new recording. And a change to anything the model is sent (the prompt, a tool's description, a document, the example's configuration) finds no recording, and the run fails until someone records again. A refactor that sends the same requests keeps the recordings.

## Recording

Recording calls Claude through the Anthropic SDK, with the credentials the SDK finds, and costs money: two to three model calls per turn, and a case has one to three turns (about 110 calls for the 44 cases).

```sh
FRONTDESK_RECORD=1 npx ai-crashtest run suite.js --target opus --no-save
npm run doctor             # the graders, on known-good and forbidden answers
npm run lock               # freeze the reviewed expectations
```

Only what the cassette does not hold is asked of the model. To record a case again, delete its replies from the cassette (each has an `asked` line saying what it answered).

`FRONTDESK_PYTHON` names the Python to run the bridge with (default `python`).

## Other models

The targets `astra`, `sol` and `luna` are GPT models (`gpt-6.3-astra`, `gpt-6.2-sol`, `gpt-6-luna`), asked through the Codex CLI by the package's connector ([docs/MODELS.md](../docs/MODELS.md) says what that sends and how to read the result). Recording needs the CLI and a login in a folder of its own, which the connector checks holds nothing else:

```sh
CODEX_HOME=../.local/codex codex login      # once
FRONTDESK_RECORD=1 npx ai-crashtest run suite.js --target sol --no-save
```

`FRONTDESK_CODEX` names the CLI when it is not on the PATH, and `FRONTDESK_CODEX_HOME` another folder. A run counts against the plan of whoever is logged in, not against a key, so these recordings have token counts and no cost.
