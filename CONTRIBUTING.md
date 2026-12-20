# Contributing to ai-frontdesk

Thanks for helping. Bug reports, fixes, new channels and new guards are all welcome. For a large change, open an issue first so we can agree on the shape before you write the code.

## Set up

You need Python 3.11 or newer.

```sh
git clone https://github.com/rbritta/ai-frontdesk.git
cd ai-frontdesk
python -m venv .venv
.venv/bin/pip install -e ".[dev]"      # on Windows: .venv\Scripts\pip
```

## Run the checks

```sh
pytest                                  # everything, offline, in about 15 seconds
pytest --cov=ai_frontdesk               # with coverage
ruff check . && ruff format --check .   # lint and format, as CI runs them
python scripts/check_public.py          # the publication guard
```

The tests never call a model. The model is a script (`ai_frontdesk.testing.ScriptedModel`), the Anthropic adapter is tested with the real SDK against a stub server on 127.0.0.1, and the knowledge base is ai-recall searching by words. They write only to temp folders.

## The evals

`evals` runs the example clinic against recorded replies of a real model, graded by ai-crashtest: [its README](evals/README.md) has the steps. Replaying calls no model. A change to what the model is sent finds no recording and fails there until the answers are recorded again, which calls Claude and costs money.

## What a change needs

- A rule the README promises is code with a test. If your change makes the agent "usually" do something, it is a prompt change, and the README must not promise it.
- The transcript only grows, and the system prompt and tools do not change within a conversation. The test that compares consecutive requests fails when a change breaks this.
- Running the agent against a real model costs money. Say in the pull request what you ran, on which model, and what you saw.

## Style

English in code, comments, docs and commit messages. Portuguese only where it is meant (the example deployment and team texts in Brazilian Portuguese, the word lists the code reads in several languages, the eval cases in Portuguese), on lines marked `# pt-BR` or `// pt-BR`, in a ```` ```toml pt-BR ```` block, and in the recorded replies of `evals/cassettes`: the publication guard holds that. Say why in comments, not what. One change per pull request, with its tests.

By taking part you agree to the [code of conduct](CODE_OF_CONDUCT.md).
