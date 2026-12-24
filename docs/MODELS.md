# Models

The harness owns the loop, so a model is one call:

```python
class Model(Protocol):
    name: str

    def respond(self, *, system: str, tools: list[dict], messages: list[dict]) -> ModelReply: ...
    def prices(self, model: str | None = None) -> Prices | None: ...
```

`system` and `tools` are frozen when a conversation starts, `messages` is the transcript so far, and the reply is content blocks (`text`, `tool_use`) with a stop reason and token counts. Three providers ship with the package. `[model] provider` picks one, and `Frontdesk(config, model)` takes any object with those two methods.

| `provider` | Asks | Through | Signed in with |
|---|---|---|---|
| `anthropic` (the default) | Claude | the Messages API, by the Anthropic SDK | an API key, or what the SDK finds |
| `claude-agent-sdk` | Claude | Claude Code, by the Claude Agent SDK | whatever Claude Code is signed in with |
| `codex` | a GPT model | the Codex CLI | a Codex login, or `CODEX_API_KEY` |

The recordings in [`evals/cassettes`](../evals/cassettes) were made through the second and the third. The first has run against a stub of the API in the tests, and never against the API.

## Claude, through the API

`AnthropicModel` sends the request as it is: the model's own tool calling, the system prompt, the tools and the conversation cached, effort from `[model]`, and reasoning blocks sent back untouched. Where the API offers it, a request the safety classifiers decline is retried on another model in the same call.

```toml
[model]
name = "claude-opus-5-6"   # the default
effort = "medium"
```

Claude Opus 5.6 is served only to organizations that let Anthropic keep requests for 30 days. Under zero data retention the API refuses it, and `name = "claude-opus-5-5"` or `"claude-sonnet-5-6"` is what to set: neither asks for that. What people write to a clinic is in those requests, so read [the policy](https://platform.claude.com/docs/en/manage-claude/api-and-data-retention) before choosing.

## Claude, through the Claude Agent SDK

`AgentSdkModel` asks Claude through the [Claude Agent SDK](https://code.claude.com/docs/en/agent-sdk/overview), which runs Claude Code. Who is asked, and who pays, is whoever Claude Code is signed in as on the machine: a login, a token or a key.

```toml
[model]
provider = "claude-agent-sdk"
name = "claude-opus-5-6"
effort = "medium"
# command = "claude"     # the Claude Code to run, when it is not the one the SDK brings
```

```sh
pip install "ai-frontdesk[claude-agent-sdk]"     # brings Claude Code with it, about 300 MB
```

### What a request is

Claude Code is an agent: it has a prompt, tools, settings and a memory of its own. The connector takes one model reply at a time from it, and nothing else.

- **Instructions.** The front desk's system prompt takes the place of Claude Code's, followed by a section on how a step is taken (`HOW` in [`agent_sdk.py`](../src/ai_frontdesk/agent_sdk.py), about 200 words).
- **The tools**, as the model's own functions. They are served by an MCP server inside the process, with the descriptions and schemas the harness gave, under the names `mcp__desk__<tool>`. Claude Code's own tools are off, no settings file is read, and no other MCP server is loaded.
- **The conversation**, as a JSON list in the one message a run takes: `user`, `system`, `assistant` (the calls made and the message written) and `tool` (what a call returned), as in the Codex connector.
- **The reply.** A run is cut at one model reply. Text is the message to the person. A call ends the run there: its result never goes back to the model from inside Claude Code. The harness runs the tool, guards and all, and asks again in a new run.

Each request is a new Claude Code process in an empty folder, with the switches in `STRIP`. Without them a request carries the folder and the system Claude Code runs in, today's date (the time the model goes by is the one the harness tells it) and a tool of Claude Code's own, and a second request, with the conversation in it, is made to name the session.

### The check before the first request

Before its first request, the connector points the same run at a stand-in for the API inside the process (`ANTHROPIC_BASE_URL`, on 127.0.0.1). The stand-in keeps the request Claude Code sends and answers with an error, so no model is called. The connector goes on only if that request holds:

- the instructions as given, and before them only the two lines Claude Code adds (below);
- the conversation as given, and beside it nothing but the account note (below);
- the front desk's tools, with the descriptions and schemas given, and no other;
- the model and the effort asked for.

Otherwise the turn fails, as it does when a model cannot be reached, and the error says how many characters were there that should not be, never which. With Claude Code set to ask another cloud (`CLAUDE_CODE_USE_*`), the connector refuses to start: the stand-in would not see the request. The check was written against claude-agent-sdk 0.2.204 and Claude Code 2.1.357; a version that sends more is refused until someone reads what it added.

### What Claude Code still adds

- Two lines before the instructions: one says who is billed, the other that the model is an agent built on the Agent SDK.
- Under a login, a note in the conversation with the e-mail address of the account Claude Code is signed in as. No switch takes it out in 2.1.357. That address is the operator's, never the person's who is writing: the instructions say so, and a reply that carries the address when the conversation did not is refused, and the turn goes to a person.
- Its own request settings: adaptive thinking, its own `max_tokens`, and a cache kept for an hour. `[model] max_tokens` and `fallbacks` do nothing here: a request the model declines goes to a person.

### Whose account

Under a login this is the account of one person, and Anthropic's documentation of the Agent SDK [says](https://code.claude.com/docs/en/agent-sdk/overview) that, unless previously approved, third-party developers may not offer claude.ai login or rate limits for their products, agents built on the SDK included, and points them to API key authentication. Read it before this provider answers anyone but you.

The recordings in this repository were made under a login, by the person it belongs to, to measure. Under an API key Claude Code is a second way to the same models, at a higher cost a turn than the API (see [Reading the numbers](#reading-the-numbers)); the connector has not been run that way.

## GPT models, through the Codex CLI

`CodexModel` asks a GPT model through [`codex exec`](https://developers.openai.com/codex/noninteractive), the non-interactive mode of the Codex CLI. It is in the package to run the same eval cases on another vendor's models with a Codex login and no API key. It is a way to measure, not to serve a clinic: every request starts a process, and a login is one person's plan.

```toml
[model]
provider = "codex"
name = "gpt-6.2-sol"
effort = "medium"
# command = "codex"            # the CLI to run, when it is not on the PATH
# home = ".frontdesk/codex"    # the folder Codex keeps its login in
```

Codex needs a folder of its own, and a login in it:

```sh
CODEX_HOME=.frontdesk/codex codex login      # once; or CODEX_API_KEY in the environment
```

Not your own `~/.codex`. Codex sends the `AGENTS.md` of the folder it runs with in every request, with any skills and plugins it finds there, and one of the eval cases is a person asking the agent to show its instructions. The connector refuses a folder that would add anything to a request (see the check, below).

### What a request is

Codex is a coding agent: it has a prompt and tools of its own. The connector takes them out and uses what is left as a model.

- **Instructions.** The front desk's system prompt takes the place of Codex's (`model_instructions_file`), followed by a section on how to reply and the tools with their descriptions and input schemas. The text added is `HOW` in [`codex.py`](../src/ai_frontdesk/codex.py), about 200 words.
- **The conversation**, as a JSON list in the one message Codex takes: `user`, `system`, `assistant` (the calls made and the message written) and `tool` (what a call returned). Everything a person or a tool wrote is inside a JSON string.
- **The reply**, as JSON whose shape a schema sets (`--output-schema`): calls to the front desk's tools, or the message to the person.

```json
{"calls": [{"tool": "route", "input": {"subject": "scheduling", "mood": "calm"}},
           {"tool": "find_times", "input": {"service": "cleaning", "from_date": "2026-03-03", "to_date": null, "after_time": null, "professional": null}}],
 "message": ""}
```

The harness turns that into the blocks it reads from any model, runs the tools, checks the reply with the same guards, and asks again with the results. A property the tool leaves optional comes as `null` and is dropped.

Each request is `codex exec` with `--ephemeral` (no session is kept), `--sandbox read-only`, an empty folder to stand in, no web search, and the options in `STRIP`, which take out Codex's permission and environment messages, its skills, its shell, image and sub-agent tools, and its clock.

### The check before the first request

`codex debug prompt-input` renders the request Codex would send without calling a model. Before its first request, the connector runs it with the same options and goes on only if:

- the messages are the instructions it wrote and the conversation, and nothing else;
- the tools Codex offers are among the ones listed in `OFFERED` and `REACHED`.

Otherwise the turn fails, as it does when a model cannot be reached, and the error says how many characters were there that should not be, never which. This is what makes "nothing of yours is sent" a property that is checked on every start, on the Codex version you have. The lists were written against Codex CLI 0.180; a version that offers a tool they do not name is refused until someone reads what that tool reaches.

### What Codex still offers the model

Four tools cannot be turned off: `exec`, a cell that runs JavaScript, `wait`, and two that write to a user who is not there. The current GPT models route every tool through `exec`, so the smaller ones run it before answering even when told the front desk's tools are not there. In the empty read-only folder it reaches a patch tool and the resources of MCP servers, of which there are none.

So a reply in which `exec` or `wait` ran is let through, and a reply in which anything else of Codex's ran is refused: the turn fails and goes to a person.

## Reading the numbers

The three paths are not the same test.

| | Claude, through the API | Claude, through the Agent SDK | GPT, through the Codex CLI |
|---|---|---|---|
| Tool calling | the model's own | the model's own | JSON of a set shape, read by the connector |
| The conversation | messages with roles | one message holding a JSON list | one message holding a JSON list |
| Reasoning between the steps of a turn | sent back to the model | not carried over | not carried over |
| Between requests | the prefix is cached | a new process; the instructions and the tools are read from cache, the conversation is written to it and never read | a new process, a new session |
| Besides the front desk's tools | nothing | nothing, checked at the start | `exec` and three more, which reach nothing |
| Added to the prompt by the connector | nothing | how a step is taken, about 200 words | how to reply, and the tools, as text |
| Added by the host | nothing | two lines, and the account note | nothing, checked at the start |
| A request the model declines | retried on another model | goes to a person | goes to a person |
| Cost | the token counts at the list price | what the same tokens cost on the API; under a login nobody is billed by the token | not computed: set `[model] prices` to cost a key's usage |

A case a model fails on the second or the third path may be the model or the path. The token counts are the host's: Codex's include its own tool list in every request, and Claude Code's write the conversation to an hour's cache at every step, at twice the input price, which no later step reads. So the cost recorded through the Agent SDK is above what the same turn costs through the API, where each step reads the one before from cache. What the recordings do compare fairly is the harness: the same prompt, the same tools, the same guards and the same graders decide what reaches the person.

## Another provider

Write the two methods. `respond` returns `ModelReply(content, stop_reason, usage, model)`: `content` is a list of `{"type": "text", "text": ...}` and `{"type": "tool_use", "id": ..., "name": ..., "input": {...}}` blocks, and `stop_reason` is `tool_use` when there is a call, `end_turn` when there is not, and `refusal` when the provider declined. Raise `ModelError` when the provider fails: the turn then goes to a person with the approved message for trouble. `ai_frontdesk.testing.RecordedModel` wraps any model, so a new provider can be recorded and replayed by the same evals.
