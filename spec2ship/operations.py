from __future__ import annotations

import json
import os
from typing import Any, Dict
from urllib import error, request


def _chat_completions_url() -> str:
    base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    return f"{base_url}/chat/completions"


def _print_llm_prompt(*, tag: str, model: str, messages: list[dict[str, Any]]) -> None:
    print(f"\n--- LLM Prompt [{tag}] model={model} ---")
    print(json.dumps(messages, ensure_ascii=False, indent=2))


def _print_llm_response(*, tag: str, payload: dict[str, Any]) -> None:
    print(f"\n--- LLM Response [{tag}] ---")
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def propose_operation(
    *,
    user_message: str,
    model: str,
    conversation_history: list[dict[str, str]],
    selected_skills: list[str],
    skill_config: Dict[str, Any],
    target_repo_path: str,
    selected_target: Dict[str, Any],
    environment_report: str,
    runtime_state: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """Ask model for a structured operation json."""
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        return {
            "status": "error",
            "error": "Missing OPENAI_API_KEY for operation planning.",
        }

    prompt = {
        "task": "Propose exactly one next operation for the runtime to execute.",
        "format_requirement": "Output must be valid json object only.",
        "rules": [
            "Use one of operation types: run_commands, setup_environment, modify_file_plan, clarify.",
            "If user asks about environment preparation or setup, prefer run_commands.",
            "If user asks to modify/refine code/docs, use modify_file_plan.",
            (
                "Phase guardrail: if runtime_state.current_phase is analysis, do not jump to direct code-change execution. "
                "Prefer clarify to explain the 3-phase workflow (analysis -> plan -> execute), and guide what info the user should provide now. "
                "In analysis phase, run_commands/setup_environment is allowed only for code preparation when necessary."
            ),
            "If required info is missing, use clarify and ask one concise Chinese question.",
            "Do not include markdown; json only.",
        ],
        "operation_schema": {
            "type": "run_commands | setup_environment | modify_file_plan | clarify",
            "reason": "string",
            "payload": {
                "goal": "string",
                "target_path": "string, optional",
                "purpose": "string, optional (e.g. code_preparation)",
                "cwd": "string, optional",
                "commands": ["string"],
                "plan_steps": ["string"],
                "clarification_question": "string",
            },
        },
        "context": {
            "user_message": user_message,
            "selected_skills": selected_skills,
            "skill_config": skill_config,
            "target_repo_path": target_repo_path,
            "selected_target": selected_target,
            "environment_report": environment_report,
            "recent_history": conversation_history[-8:],
            "runtime_state": runtime_state or {},
        },
    }

    body = {
        "model": model,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": "You are an operation planner. Respond with json only."},
            {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
        ],
    }
    _print_llm_prompt(tag="propose_operation", model=model, messages=body["messages"])
    req = request.Request(
        url=_chat_completions_url(),
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with request.urlopen(req, timeout=30) as resp:
            response_payload = json.loads(resp.read().decode("utf-8"))
        _print_llm_response(tag="propose_operation", payload=response_payload)
        content = response_payload.get("choices", [{}])[0].get("message", {}).get("content", "{}")
        parsed = json.loads(content)
    except (error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        return {
            "status": "error",
            "error": f"Operation planning failed: {exc}",
        }

    op_type = str(parsed.get("type", "")).strip()
    reason = str(parsed.get("reason", "")).strip()
    payload = parsed.get("payload", {})
    if not isinstance(payload, dict):
        payload = {}

    if op_type not in {"run_commands", "setup_environment", "modify_file_plan", "clarify"}:
        return {
            "status": "error",
            "error": f"Invalid operation type from model: {op_type or 'empty'}",
        }

    return {
        "status": "ok",
        "operation": {
            "type": op_type,
            "reason": reason,
            "payload": payload,
        },
    }


def analyze_requirement(
    *,
    user_message: str,
    model: str,
    conversation_history: list[dict[str, str]],
    selected_skills: list[str],
    skill_config: Dict[str, Any],
    target_repo_path: str,
    selected_target: Dict[str, Any],
    runtime_state: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """Run requirement analysis for the analysis stage."""
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        return {
            "status": "error",
            "error": "Missing OPENAI_API_KEY for requirement analysis.",
        }

    prompt = {
        "task": "Analyze requirement and decide if information is sufficient for planning.",
        "format_requirement": "Output must be valid json object only.",
        "output_schema": {
            "ready_for_plan": True,
            "need_clarification": False,
            "clarification_question": "string",
            "analysis_summary": {
                "goal": "string",
                "scope": "string",
                "constraints": ["string"],
                "acceptance": ["string"],
            },
            "reason": "string",
        },
        "context": {
            "user_message": user_message,
            "selected_skills": selected_skills,
            "skill_config": skill_config,
            "target_repo_path": target_repo_path,
            "selected_target": selected_target,
            "recent_history": conversation_history[-8:],
            "runtime_state": runtime_state or {},
        },
        "rules": [
            "If required information is missing, set need_clarification=true and ask one concise Chinese question.",
            "If enough information, set ready_for_plan=true with concise summary.",
            (
                "Phase guardrail: this node is for analysis. If user directly asks to modify code immediately, "
                "do not output execution instructions; keep need_clarification=true and provide a Chinese guidance "
                "that explains current phase limits and what to provide to move to planning."
            ),
            "json only.",
        ],
    }
    body = {
        "model": model,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": "You are a requirement analyst. Respond with json only."},
            {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
        ],
    }
    _print_llm_prompt(tag="analyze_requirement", model=model, messages=body["messages"])
    req = request.Request(
        url=_chat_completions_url(),
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with request.urlopen(req, timeout=30) as resp:
            response_payload = json.loads(resp.read().decode("utf-8"))
        _print_llm_response(tag="analyze_requirement", payload=response_payload)
        content = response_payload.get("choices", [{}])[0].get("message", {}).get("content", "{}")
        parsed = json.loads(content)
    except (error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        return {
            "status": "error",
            "error": f"Requirement analysis failed: {exc}",
        }

    need_clarification = bool(parsed.get("need_clarification", False))
    ready_for_plan = bool(parsed.get("ready_for_plan", False))
    question = str(parsed.get("clarification_question", "")).strip()
    summary = parsed.get("analysis_summary", {})
    reason = str(parsed.get("reason", "")).strip()
    if not isinstance(summary, dict):
        summary = {}

    if need_clarification and not question:
        question = "请补充目标范围或约束。"
    if not need_clarification and not ready_for_plan:
        need_clarification = True
        question = question or "请补充必要信息后我再进入方案输出阶段。"

    return {
        "status": "ok",
        "analysis": {
            "ready_for_plan": ready_for_plan and not need_clarification,
            "need_clarification": need_clarification,
            "clarification_question": question,
            "analysis_summary": summary,
            "reason": reason,
        },
    }
