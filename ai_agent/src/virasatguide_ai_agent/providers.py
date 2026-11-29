"""Vultr chat generation shared by stories, tour answers and trip plans."""

import os

import httpx
from langchain_core.prompts import ChatPromptTemplate
from langchain_openai import ChatOpenAI
from openai import (
    APIConnectionError, APIResponseValidationError, APIStatusError, APITimeoutError,
    ContentFilterFinishReasonError, LengthFinishReasonError,
)
from pydantic import BaseModel, ValidationError

VULTR_API_BASE = "https://api.vultrinference.com/v1"
VULTR_CHAT_MODEL = "qwen3.8-flash-next"
VULTR_KEY_NAME = "VULTR_INFERENCE_API_KEY"


class GenerationError(Exception):
    """A safe model error and its corresponding HTTP status."""

    def __init__(self, message: str, status_code: int = 503):
        """Keep upstream response bodies and credentials out of the API error."""
        super().__init__(message)
        self.status_code = status_code


def vultr_api_key() -> str:
    """Read the production credential, accepting the previously supplied spelling."""
    return os.getenv(VULTR_KEY_NAME, "").strip() or os.getenv("VULTr_INFERENCE_API_KEY", "").strip()


def generation_config() -> dict:
    """Record the active model for readiness and cache identity without any secret."""
    return {"vultr_model": VULTR_CHAT_MODEL if vultr_api_key() else None}


async def generate(instruction: str, context: str, *, schema: type[BaseModel] | None = None,
                   max_tokens: int = 5000, temperature: float = 0.2) -> str | BaseModel:
    """Invoke Vultr through LangChain and validate structured outputs locally."""
    key = vultr_api_key()
    if not key:
        raise GenerationError(f"Set {VULTR_KEY_NAME} to enable Vultr generation")
    prompt = ChatPromptTemplate.from_messages([("system", "{instruction}"), ("human", "{context}")])
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(60, connect=5)) as client:
            model = ChatOpenAI(
                model=VULTR_CHAT_MODEL, base_url=VULTR_API_BASE, api_key=key,
                temperature=temperature, max_tokens=max_tokens, max_retries=0,
                timeout=60, http_async_client=client, use_responses_api=False,
                extra_body={"reasoning": {"enabled": False}},
            )
            if schema:
                model = model.bind(response_format={
                    "type": "json_schema",
                    "json_schema": {"name": schema.__name__, "schema": schema.model_json_schema()},
                })
            message = await (prompt | model).ainvoke({"instruction": instruction, "context": context})
    except APITimeoutError as exc:
        raise GenerationError("Vultr generation timed out; please retry", 504) from exc
    except (APIConnectionError, APIStatusError) as exc:
        raise GenerationError("Vultr generation is unavailable; check the inference subscription and key") from exc
    except (APIResponseValidationError, ContentFilterFinishReasonError, LengthFinishReasonError, ValueError) as exc:
        raise GenerationError("Vultr returned invalid chat output", 502) from exc

    if message.response_metadata.get("finish_reason") != "stop" or not message.text.strip():
        raise GenerationError("Vultr returned incomplete or empty chat output", 502)
    if schema:
        try:
            return schema.model_validate_json(message.text)
        except ValidationError as exc:
            raise GenerationError("Vultr returned invalid structured output", 502) from exc
    return message.text.strip()
