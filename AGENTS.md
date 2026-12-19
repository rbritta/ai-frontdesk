# Instructions for AI agents working on ai-frontdesk

- Read `README.md` (what it does, what code decides) and `src/ai_frontdesk/agent.py` (one turn, from the message to what is sent) first.
- Run `pytest`, `ruff check .`, `ruff format --check .` and `python scripts/check_public.py` before you say a change is done.
- Tests never call a model or the network: the model is `ScriptedModel` (`ai_frontdesk.testing`), the Anthropic adapter runs against the stub server in `tests/test_model.py`, the store is in memory, the clock is a fixture.
- Running the agent against a real model (the console, an eval recording) costs money: ask first, and say how many calls.
- A change to what the model is sent (the prompt, a tool's name, description or schema, the context messages, the example clinic's configuration or documents) voids the eval recordings in `evals/cassettes`: say so in the pull request. `npm test` in `evals` tells you.
- A rule that must hold is code, with a test, not a sentence in the prompt. The prompt may ask for the same thing; the guard is what the README promises.
- The transcript is append-only. Never edit, reorder or drop a stored message, and never put anything that changes between turns in the system prompt or the tool definitions: `test_every_request_repeats_the_one_before_and_adds_to_its_end` fails when a change does.
- A tool never takes "whose record" as a parameter. The person comes from the channel.
- The agenda is someone else's system: the contract is `docs/AGENDA.md`, and a change to it is a change for every server that serves it. Tests use `ReferenceAgenda` in memory (the `agenda` fixture); only `tests/test_mcp.py` starts a server.
- What the person receives without the model writing it (disclosure, handoff, trouble, a subject's reply) comes from `[messages]`, word for word.
- The model never writes a message the desk starts. A new occasion is code in `outreach.py`, an approved text with fields, and a test on the tests' clock; the default mode of a message is `draft`.
- Every notice for the team goes through `Frontdesk.notify`, which records it before the operator is told: the queue is the store's, not the operator's.
- What the team tells the agent (why a reply was dropped, guidance for a subject) goes in an appended system message: never in a tool result, never in the system prompt. A system message follows a user message, and two never come in a row.
- A span says how a turn went, never who wrote or what was said: no address, no name, no message text, no tool input or result in an attribute. `test_a_turn_is_a_span_with_a_span_per_tool_and_nothing_of_the_person` holds that.
- A file a person sends is never shown to the model: not its bytes, not its name. The agent is told a sort, a size and a number (`files.py`), and a test asserts the requests hold nothing else of it.
- Everything in this repository is in English. The example business is made up. No real names, paths, phone numbers or email addresses: the publication guard fails on them.
