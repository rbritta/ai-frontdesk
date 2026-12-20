"""ai-frontdesk: the front desk of an appointment-based business, as an agent with its guardrails in code."""

__version__ = "0.1.0"

from .agenda import Agenda, AgendaError, McpAgenda, open_agenda  # noqa: E402
from .agent_sdk import AgentSdkModel  # noqa: E402
from .agent import Frontdesk, Inbound, Outbound  # noqa: E402
from .config import Config, ConfigError, load_config, parse_config  # noqa: E402
from .files import Attachment  # noqa: E402
from .knowledge import Knowledge, Passage, RecallKnowledge  # noqa: E402
from .codex import CodexModel  # noqa: E402
from .model import AnthropicModel, Model, ModelError, ModelReply, Usage, open_model  # noqa: E402
from .operator import Notice, Operator, Recorder, Waiting  # noqa: E402
from .store import Store  # noqa: E402

__all__ = [
    "Agenda",
    "AgendaError",
    "AgentSdkModel",
    "AnthropicModel",
    "Attachment",
    "CodexModel",
    "Config",
    "ConfigError",
    "Frontdesk",
    "Inbound",
    "Knowledge",
    "McpAgenda",
    "Model",
    "ModelError",
    "ModelReply",
    "Notice",
    "Operator",
    "Outbound",
    "Passage",
    "RecallKnowledge",
    "Recorder",
    "Store",
    "Usage",
    "Waiting",
    "load_config",
    "open_agenda",
    "open_model",
    "parse_config",
]
