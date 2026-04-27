from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import List
from urllib import error, request


def _print_llm_prompt(*, tag: str, model: str, messages: list[dict]) -> None:
    print(f"\n--- LLM Prompt [{tag}] model={model} ---")
    print(json.dumps(messages, ensure_ascii=False, indent=2))


def _print_llm_response(*, tag: str, payload: dict) -> None:
    print(f"\n--- LLM Response [{tag}] ---")
    print(json.dumps(payload, ensure_ascii=False, indent=2))


@dataclass
class ModelSelection:
    model: str
    reason: str
    used_llm: bool
    error: str = ""


class ModelRouter:
    def __init__(self, candidates: List[str], default_model: str):
        self.candidates = candidates
        self.default_model = default_model

    def select(self, user_message: str, mode: str = "auto", manual_model: str = "") -> ModelSelection:
        if mode == "manual" and manual_model in self.candidates:
            return ModelSelection(
                model=manual_model,
                reason="Manual model mode enabled by user.",
                used_llm=False,
                error="",
            )

        api_key = os.getenv("OPENAI_API_KEY", "").strip()
        if not api_key:
            return ModelSelection(
                model=self.default_model,
                reason="Model routing blocked due to missing API key.",
                used_llm=False,
                error="OPENAI_API_KEY is not set.",
            )

        router_model = os.getenv("SPEC2SHIP_MODEL_ROUTER_MODEL", self.default_model)
        prompt = {
            "task": "Choose the best model for this user request.",
            "format_requirement": "Output must be valid json.",
            "user_message": user_message,
            "candidate_models": self.candidates,
            "instructions": [
                "Return json only.",
                "Choose exactly one model from candidate_models.",
                "Prefer cheaper/faster model for simple requests.",
                "Prefer stronger model for ambiguous, complex, or high-risk requests.",
            ],
            "output_schema": {"model": "candidate model name", "reason": "short reason"},
        }
        body = {
            "model": router_model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": "You are a strict model router. Respond with json only."},
                {"role": "user", "content": json.dumps(prompt, ensure_ascii=True)},
            ],
        }
        _print_llm_prompt(tag="model_router", model=router_model, messages=body["messages"])
        req = request.Request(
            url=self._chat_completions_url(),
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=20) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            _print_llm_response(tag="model_router", payload=payload)
            content = (
                payload.get("choices", [{}])[0]
                .get("message", {})
                .get("content", "{}")
                .strip()
            )
            parsed = json.loads(content)
            chosen = parsed.get("model", "")
            if chosen not in self.candidates:
                raise ValueError("invalid model")
            return ModelSelection(
                model=chosen,
                reason=parsed.get("reason", "Selected by LLM routing."),
                used_llm=True,
            )
        except error.HTTPError as e:
            details = e.read().decode("utf-8", errors="ignore")[:300]
            return ModelSelection(
                model="",
                reason="Model routing failed.",
                used_llm=False,
                error=f"HTTP {e.code}: {details}",
            )
        except (error.URLError, TimeoutError, json.JSONDecodeError, ValueError) as e:
            return ModelSelection(
                model="",
                reason="Model routing failed.",
                used_llm=False,
                error=str(e),
            )

    def _chat_completions_url(self) -> str:
        base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        return f"{base_url}/chat/completions"

