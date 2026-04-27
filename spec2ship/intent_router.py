from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Dict, List
from urllib import error, request


def _print_llm_prompt(*, tag: str, model: str, messages: list[dict]) -> None:
    print(f"\n--- LLM Prompt [{tag}] model={model} ---")
    print(json.dumps(messages, ensure_ascii=False, indent=2))


def _print_llm_response(*, tag: str, payload: dict) -> None:
    print(f"\n--- LLM Response [{tag}] ---")
    print(json.dumps(payload, ensure_ascii=False, indent=2))


@dataclass
class IntentDecision:
    intent: str
    confidence: float
    reason: str
    used_llm: bool
    error: str = ""


class IntentRouter:
    def route(self, user_message: str, history: List[Dict[str, str]], model: str) -> IntentDecision:
        text = user_message.strip()
        api_key = os.getenv("OPENAI_API_KEY", "").strip()
        if not api_key:
            return IntentDecision(
                intent="",
                confidence=0.0,
                reason="Intent routing blocked due to missing API key.",
                used_llm=False,
                error="OPENAI_API_KEY is not set.",
            )

        prompt = {
            "task": "Classify user intent for an engineering agent.",
            "format_requirement": "Output must be valid json.",
            "intent_choices": ["qa", "task_execute", "task_feedback"],
            "definitions": {
                "qa": "Informational / analytical requests: explain, analyze, review, summarize, compare, answer questions, read/interpret a file WITHOUT changing repo state.",
                "task_execute": "User wants the agent to CHANGE the codebase/repo/workspace: implement a feature, fix a bug, refactor, edit files, run project-specific build/test pipelines as part of delivery.",
                "task_feedback": "User is revising/continuing an in-flight implementation task (follow-up on changes, adjust plan, iterate).",
            },
            "rules": [
                "If the user only asks to analyze/split/understand a local text file and does NOT ask to modify/commit/deploy code, prefer qa.",
                "If the user asks to modify code/config or implement behavior, use task_execute.",
                "If the user references prior implementation feedback, use task_feedback.",
                "When uncertain between qa and task_execute, prefer qa unless explicit change-work is requested.",
            ],
            "output_schema": {
                "intent": "one of intent_choices",
                "confidence": "float in [0,1]",
                "reason": "short reason",
            },
            "user_message": text,
            "recent_history": history[-4:],
        }
        body = {
            "model": os.getenv("SPEC2SHIP_INTENT_MODEL", model),
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": "You are a strict intent classifier. Respond with json only."},
                {"role": "user", "content": json.dumps(prompt, ensure_ascii=True)},
            ],
        }
        _print_llm_prompt(tag="intent_router", model=str(body["model"]), messages=body["messages"])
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
            _print_llm_response(tag="intent_router", payload=payload)
            content = payload.get("choices", [{}])[0].get("message", {}).get("content", "{}")
            parsed = json.loads(content)
            intent = str(parsed.get("intent", "task_execute"))
            if intent == "meta_command":
                intent = "qa"
            if intent not in {"qa", "task_execute", "task_feedback"}:
                intent = "task_execute"
            confidence = float(parsed.get("confidence", 0.5))
            confidence = max(0.0, min(1.0, confidence))
            reason = str(parsed.get("reason", "Intent selected by classifier."))
            return IntentDecision(intent=intent, confidence=confidence, reason=reason, used_llm=True)
        except error.HTTPError as e:
            details = e.read().decode("utf-8", errors="ignore")[:300]
            return IntentDecision(
                intent="",
                confidence=0.0,
                reason="Intent routing failed.",
                used_llm=False,
                error=f"HTTP {e.code}: {details}",
            )
        except (error.URLError, TimeoutError, json.JSONDecodeError, ValueError) as e:
            return IntentDecision(
                intent="",
                confidence=0.0,
                reason="Intent routing failed.",
                used_llm=False,
                error=str(e),
            )

    def _chat_completions_url(self) -> str:
        base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        return f"{base_url}/chat/completions"

