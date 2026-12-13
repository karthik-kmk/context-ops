from typing import Literal

from pydantic import BaseModel, Field, JsonValue, NonNegativeInt

type JSONObject = dict[str, JsonValue]


class ToolCall(BaseModel):
    name: str = Field(min_length=1)
    arguments: JSONObject
    id: str | None = None


class Tool(BaseModel):
    name: str
    description: str
    parameters: JSONObject


class Message(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str
    tool_calls: tuple[ToolCall, ...] = ()
    tool_name: str | None = None


class LLMRequest(BaseModel):
    messages: tuple[Message, ...] = Field(min_length=1)
    tools: tuple[Tool, ...] = ()
    output_type: type[BaseModel] | None = None
    context_window: int | None = Field(default=None, gt=0)
    max_tokens: int = Field(default=1024, gt=0)
    temperature: float = Field(default=0, ge=0, le=2)


class Usage(BaseModel):
    input_tokens: NonNegativeInt | None = None
    output_tokens: NonNegativeInt | None = None


class LLMResponse(BaseModel):
    text: str
    structured: BaseModel | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    usage: Usage = Usage()


class TextDelta(BaseModel):
    text: str


class Completed(BaseModel):
    response: LLMResponse


type LLMStreamEvent = TextDelta | Completed
