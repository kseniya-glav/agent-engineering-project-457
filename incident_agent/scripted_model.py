"""Prepared model responses; all tool work is performed by the real Runner."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from agents import Model, ModelResponse, Usage
from openai.types.responses import (
    ResponseFunctionToolCall,
    ResponseOutputMessage,
    ResponseOutputText,
)
from openai.types.responses.response_stream_event import ResponseStreamEvent


class ScriptedModel(Model):
    """Replays model.replies through the same SDK Runner; loops on exhaustion."""

    def __init__(self, replies: list[dict[str, Any]]) -> None:
        self.replies = replies or []
        self.index = 0
        self.turn = 0

    async def get_response(self, *args: Any, **kwargs: Any) -> ModelResponse:
        if not self.replies:
            raise RuntimeError("EMPTY_MODEL_REPLY")
        step = self.replies[min(self.index, len(self.replies) - 1)]
        self.index += 1
        self.turn += 1
        if step.get("calls"):
            output = []
            for i, item in enumerate(step["calls"]):
                output.append(
                    ResponseFunctionToolCall(
                        type="function_call",
                        call_id=f"scripted-{self.turn}-{i}",
                        name=item["name"],
                        arguments=json.dumps(item.get("arguments", {})),
                        status="completed",
                    )
                )
            return ModelResponse(output=output, usage=Usage(), response_id=None)
        report = step.get("report")
        if not report:
            raise RuntimeError("EMPTY_MODEL_REPLY")
        text = json.dumps(report, ensure_ascii=False)
        return ModelResponse(
            output=[
                ResponseOutputMessage(
                    id=f"scripted-final-{self.turn}",
                    type="message",
                    role="assistant",
                    status="completed",
                    content=[ResponseOutputText(type="output_text", text=text, annotations=[])],
                )
            ],
            usage=Usage(),
            response_id=None,
        )

    async def stream_response(
        self, *args: Any, **kwargs: Any
    ) -> AsyncIterator[ResponseStreamEvent]:
        raise NotImplementedError("STREAMING_NOT_USED")
        yield  # This async generator has the interface required by Model.
