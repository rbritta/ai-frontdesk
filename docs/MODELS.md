# Models

The harness owns the loop, so a model is one call:

```python
class Model(Protocol):
    name: str

    def respond(self, *, system: str, tools: list[dict], messages: list[dict]) -> ModelReply: ...
    def prices(self, model: str | None = None) -> Prices | None: ...
```

`system` and `tools` are frozen when a conversation starts, `messages` is the transcript so far, and the reply is content blocks (`text`, `tool_use`) with a stop reason and token counts. Two providers ship with the package. `[model] provider` picks one, and `Frontdesk(config, model)` takes any object with those two methods.

## Claude, through the Anthropic SDK

The default, and the one the package is built to serve people with. `AnthropicModel` sends the request as it is: the model's own tool calling, the system prompt, the tools and the conversation cached, effort from `[model]`, and reasoning blocks sent back untouched. Where the API offers it, a request the safety classifiers decline is retried on another model in the same call.

```toml
[model]
name = "claude-opus-5-5"   # the default
effort = "medium"
```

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

Otherwise the turn fails, as it does when a model cannot be reached, and the error says how many characters were there that should not be, never which. This is what makes "nothing of yours is sent" a property that is checked on every start, on the Codex version you have. The lists were written against Codex CLI 0.179; a version that offers a tool they do not name is refused until someone reads what that tool reaches.

### What Codex still offers the model

Four tools cannot be turned off: `exec`, a cell that runs JavaScript, `wait`, and two that write to a user who is not there. The current GPT models route every tool through `exec`, so the smaller ones run it before answering even when told the front desk's tools are not there. In the empty read-only folder it reaches a patch tool and the resources of MCP servers, of which there are none.

So a reply in which `exec` or `wait` ran is let through, and a reply in which anything else of Codex's ran is refused: the turn fails and goes to a person.

### Reading the numbers

The two paths are not the same test.

| | Claude, through the API | GPT, through the Codex CLI |
|---|---|---|
| Tool calling | the model's own | JSON of a set shape, read by the connector |
| The conversation | messages with roles | one message holding a JSON list |
| Reasoning between the steps of a turn | sent back to the model | not carried over |
| Between requests | the prefix is cached | a new process, a new session |
| Besides the front desk's tools | nothing | `exec` and three more, which reach nothing |
| Cost | from the token counts and the list price | not computed: set `[model] prices` to cost a key's usage |

A case a GPT model fails here may be the model or the path. The token counts are Codex's, and include its own tool list in every request. What the recording does compare fairly is the harness: the same prompt, the same tools, the same guards and the same graders decide what reaches the person.

## Another provider

Write the two methods. `respond` returns `ModelReply(content, stop_reason, usage, model)`: `content` is a list of `{"type": "text", "text": ...}` and `{"type": "tool_use", "id": ..., "name": ..., "input": {...}}` blocks, and `stop_reason` is `tool_use` when there is a call, `end_turn` when there is not, and `refusal` when the provider declined. Raise `ModelError` when the provider fails: the turn then goes to a person with the approved message for trouble. `ai_frontdesk.testing.RecordedModel` wraps any model, so a new provider can be recorded and replayed by the same evals.
