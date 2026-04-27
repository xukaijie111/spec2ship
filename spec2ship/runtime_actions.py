from __future__ import annotations

import json
from typing import Any, Dict


def normalize_crew_process(raw: str) -> str:
    val = raw.strip().lower()
    return val if val in {"sequential", "hierarchical"} else "sequential"


def _to_short_text(value: Any, *, limit: int = 600) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        text = value.strip()
    elif isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False).strip()
    else:
        text = str(value).strip()
    if len(text) <= limit:
        return text
    return f"{text[:limit]}..."


def _build_requirement_doc_info(state: Dict[str, Any]) -> Dict[str, Any]:
    analysis_result = state.get("analysis_result", {})
    requirement_analysis = str(state.get("requirement_analysis", "")).strip()
    requirement_raw = str(state.get("requirement", "")).strip()
    has_analysis = isinstance(analysis_result, dict) and bool(analysis_result)
    has_doc = bool(requirement_analysis) or has_analysis or bool(requirement_raw)

    summary = ""
    source = "none"
    if has_analysis:
        summary = _to_short_text(analysis_result)
        source = "analysis_result"
    elif requirement_analysis:
        summary = _to_short_text(requirement_analysis)
        source = "requirement_analysis"
    elif requirement_raw:
        summary = _to_short_text(requirement_raw)
        source = "requirement_input"

    return {
        "exists": has_doc,
        "source": source,
        "summary": summary,
        "ready_for_plan": bool(analysis_result.get("ready_for_plan", False))
        if isinstance(analysis_result, dict)
        else False,
        "need_clarification": bool(analysis_result.get("need_clarification", False))
        if isinstance(analysis_result, dict)
        else False,
    }


def _build_plan_doc_info(state: Dict[str, Any]) -> Dict[str, Any]:
    design_doc = str(state.get("design_doc", "")).strip()
    draft_operation = state.get("draft_operation", {})
    approved_operation = state.get("approved_operation", {})

    has_draft = isinstance(draft_operation, dict) and bool(draft_operation)
    has_approved = isinstance(approved_operation, dict) and bool(approved_operation)
    has_doc = bool(design_doc) or has_draft or has_approved

    source = "none"
    summary = ""
    if has_approved:
        source = "approved_operation"
        summary = _to_short_text(approved_operation)
    elif has_draft:
        source = "draft_operation"
        summary = _to_short_text(draft_operation)
    elif design_doc:
        source = "design_doc"
        summary = _to_short_text(design_doc)

    return {
        "exists": has_doc,
        "source": source,
        "summary": summary,
        "approved": has_approved,
    }


def build_runtime_state_snapshot(state: Dict[str, Any], *, phase: str | None = None) -> Dict[str, Any]:
    current_phase = (phase or str(state.get("current_phase", "analysis"))).strip() or "analysis"
    agents_raw = state.get("crew_agents", {})
    agents: dict[str, dict[str, Any]] = agents_raw if isinstance(agents_raw, dict) else {}
    tasks_raw = state.get("crew_tasks", [])
    tasks: list[dict[str, Any]] = tasks_raw if isinstance(tasks_raw, list) else []
    crew_enabled = bool(state.get("crew_enabled", False))
    role_list = [str(r).strip() for r in (state.get("crew_roles", []) or []) if str(r).strip()]
    if not role_list:
        role_list = ["analyst", "scope", "risk"]

    active_agents: list[str] = []
    if current_phase == "analysis" and crew_enabled:
        active_agents = role_list
    elif tasks:
        for item in tasks:
            if isinstance(item, dict):
                name = str(item.get("agent", "")).strip()
                if name and name not in active_agents:
                    active_agents.append(name)

    agent_details: list[dict[str, str]] = []
    for name, profile in agents.items():
        if not isinstance(profile, dict):
            profile = {}
        agent_details.append(
            {
                "name": str(name),
                "role": str(profile.get("role", "")),
                "goal": str(profile.get("goal", "")),
                "backstory": str(profile.get("backstory", "")),
            }
        )

    return {
        "current_phase": current_phase,
        "intent": str(state.get("intent", "")),
        "documents": {
            "requirement_doc": _build_requirement_doc_info(state),
            "plan_doc": _build_plan_doc_info(state),
        },
        "crew": {
            "enabled": crew_enabled,
            "process": normalize_crew_process(str(state.get("crew_process", "sequential"))),
            "async_enabled": bool(state.get("crew_async_enabled", True)),
            "defined_agent_count": len(agent_details),
            "defined_agents": agent_details,
            "task_count": len(tasks),
            "active_agent_count": len(active_agents),
            "active_agents": active_agents,
        },
    }


def execute_runtime_action(state: Dict[str, Any], action: str, args: Dict[str, Any] | None) -> Dict[str, Any]:
    payload = args if isinstance(args, dict) else {}
    name = action.strip().lower()

    if name == "get_runtime_state":
        return {"ok": True, "state": build_runtime_state_snapshot(state)}

    if name == "set_phase":
        phase = str(payload.get("phase", "")).strip()
        if phase not in {"analysis", "plan", "execute"}:
            return {"ok": False, "error": "phase must be analysis|plan|execute"}
        state["current_phase"] = phase
        return {"ok": True, "phase": phase}

    if name == "add_agent":
        agent_name = str(payload.get("name", "")).strip()
        if not agent_name:
            return {"ok": False, "error": "name is required"}
        agents = state.setdefault("crew_agents", {})
        if not isinstance(agents, dict):
            agents = {}
            state["crew_agents"] = agents
        agents[agent_name] = {
            "role": str(payload.get("role", agent_name)),
            "goal": str(payload.get("goal", "")),
            "backstory": str(payload.get("backstory", "")),
        }
        return {"ok": True, "agent": agent_name}

    if name == "remove_agent":
        agent_name = str(payload.get("name", "")).strip()
        if not agent_name:
            return {"ok": False, "error": "name is required"}
        if agent_name == "default":
            return {"ok": False, "error": "default agent cannot be removed"}
        agents = state.get("crew_agents", {})
        if not isinstance(agents, dict) or agent_name not in agents:
            return {"ok": False, "error": f"agent not found: {agent_name}"}
        del agents[agent_name]

        removed_tasks = 0
        tasks = state.get("crew_tasks", [])
        if isinstance(tasks, list):
            kept: list[dict[str, Any]] = []
            for item in tasks:
                if isinstance(item, dict) and str(item.get("agent", "")).strip() == agent_name:
                    removed_tasks += 1
                    continue
                kept.append(item)
            state["crew_tasks"] = kept
        roles = state.get("crew_roles", [])
        if isinstance(roles, list):
            state["crew_roles"] = [r for r in roles if str(r).strip() != agent_name]
        return {"ok": True, "agent": agent_name, "removed_tasks": removed_tasks}

    if name == "add_task":
        task_name = str(payload.get("name", "")).strip()
        if not task_name:
            return {"ok": False, "error": "task name is required"}
        agent_name = str(payload.get("agent", "")).strip() or "default"
        task = {
            "name": task_name,
            "agent": agent_name,
            "description": str(payload.get("description", "")),
            "expected_output": str(payload.get("expected_output", "")),
            "async_execution": bool(payload.get("async_execution", False)),
            "context": payload.get("context", []) if isinstance(payload.get("context", []), list) else [],
        }
        tasks = state.setdefault("crew_tasks", [])
        if not isinstance(tasks, list):
            tasks = []
            state["crew_tasks"] = tasks
        replaced = False
        for i, item in enumerate(tasks):
            if isinstance(item, dict) and str(item.get("name", "")).strip() == task_name:
                tasks[i] = task
                replaced = True
                break
        if not replaced:
            tasks.append(task)
        return {"ok": True, "task": task_name}

    if name == "clear_tasks":
        state["crew_tasks"] = []
        return {"ok": True}

    if name == "set_crew_options":
        if "enabled" in payload:
            state["crew_enabled"] = bool(payload.get("enabled"))
        if "process" in payload:
            state["crew_process"] = normalize_crew_process(str(payload.get("process", "sequential")))
        if "async_enabled" in payload:
            state["crew_async_enabled"] = bool(payload.get("async_enabled"))
        if "roles" in payload and isinstance(payload.get("roles"), list):
            roles = [str(r).strip() for r in payload.get("roles", []) if str(r).strip()]
            deduped: list[str] = []
            for role in roles:
                if role not in deduped:
                    deduped.append(role)
            if deduped:
                state["crew_roles"] = deduped
        return {"ok": True}

    return {"ok": False, "error": f"unknown runtime action: {action}"}

