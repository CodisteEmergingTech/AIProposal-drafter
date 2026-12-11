"""Compatibility middleware for OpenRouter.

deepagents' `read_file` returns image files (e.g. PNG charts) as LangChain
`{"type": "image", ...}` content blocks inside ToolMessages. The OpenRouter SDK
only accepts plain strings (or text/image_url parts) there, so the request fails
with "unrecognized type value 'image'". This middleware swaps those blocks for a
short text note before every model call.
"""
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage


def _sanitize(msg):
    if not isinstance(msg, ToolMessage) or not isinstance(msg.content, list):
        return msg
    parts = []
    for block in msg.content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and block.get("type") == "text":
            parts.append(block.get("text", ""))
        elif isinstance(block, dict) and block.get("type") in {"image", "image_url"}:
            parts.append("[Image file exists and was read successfully; image content omitted.]")
        else:
            parts.append(str(block))
    return msg.model_copy(update={"content": "\n".join(parts)})


class StripToolImagesMiddleware(AgentMiddleware):
    def wrap_model_call(self, request, handler):
        return handler(request.override(messages=[_sanitize(m) for m in request.messages]))

    async def awrap_model_call(self, request, handler):
        return await handler(request.override(messages=[_sanitize(m) for m in request.messages]))
