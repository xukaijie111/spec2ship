from __future__ import annotations

import json
import os
import sys
import re
from pathlib import Path
from typing import Any, Dict
from urllib import error, request

SYSTEM_PROMPT_PATH = Path(__file__).resolve().parent / "config" / "prompts" / "system.md"
_SYSTEM_PROMPT_CACHE: str | None = None

try:
    from .crew_runtime import CrewValidationError
    from .crew_runtime import Process
    from .crew_runtime import TaskSpec
    from .crew_runtime import execute_tasks as execute_crew_tasks
    from .executor import execute_operation
    from .intent_router import IntentRouter
    from .model_router import ModelRouter
    from .openai_tools import agent_trace_enabled
    from .openai_tools import agent_trace_format_tool_result
    from .openai_tools import execute_read_file
    from .openai_tools import run_tool_loop
    from .openai_tools import workspace_roots
    from .operations import analyze_requirement
    from .operations import propose_operation
    from .persistence import load_runtime_state
    from .persistence import save_runtime_state
    from .runtime_actions import build_runtime_state_snapshot
    from .runtime_actions import execute_runtime_action
    from .tools import default_skill_loader
except ImportError:
    # Allow `python spec2ship/main.py` direct execution.
    project_root = Path(__file__).resolve().parents[1]
    root_str = str(project_root)
    if root_str not in sys.path:
        sys.path.insert(0, root_str)
    from spec2ship.crew_runtime import CrewValidationError
    from spec2ship.crew_runtime import Process
    from spec2ship.crew_runtime import TaskSpec
    from spec2ship.crew_runtime import execute_tasks as execute_crew_tasks
    from spec2ship.executor import execute_operation
    from spec2ship.intent_router import IntentRouter
    from spec2ship.model_router import ModelRouter
    from spec2ship.openai_tools import agent_trace_enabled
    from spec2ship.openai_tools import agent_trace_format_tool_result
    from spec2ship.openai_tools import execute_read_file
    from spec2ship.openai_tools import run_tool_loop
    from spec2ship.openai_tools import workspace_roots
    from spec2ship.operations import analyze_requirement
    from spec2ship.operations import propose_operation
    from spec2ship.persistence import load_runtime_state
    from spec2ship.persistence import save_runtime_state
    from spec2ship.runtime_actions import build_runtime_state_snapshot
    from spec2ship.runtime_actions import execute_runtime_action
    from spec2ship.tools import default_skill_loader


def _load_env_file_plain(path: Path) -> None:
    """Minimal `.env` parser (no third-party deps). Does not override keys already in os.environ."""
    if not path.is_file():
        return
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.lower().startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, _, rest = line.partition("=")
        key = key.strip()
        if not key:
            continue
        val = rest.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
            val = val[1:-1]
        if key in os.environ:
            continue
        os.environ[key] = val


def _load_dotenv_files() -> None:
    """Load `.env` from repo root then cwd; never overrides variables already set in the process env."""
    paths = [
        Path(__file__).resolve().parent.parent / ".env",
        Path.cwd() / ".env",
    ]
    try:
        from dotenv import load_dotenv
    except ImportError:
        for path in paths:
            _load_env_file_plain(path)
        return
    for path in paths:
        if path.is_file():
            load_dotenv(path, override=False)


def _load_model_config() -> tuple[list[str], str]:
    required_keys = (
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "SPEC2SHIP_CANDIDATE_MODELS",
        "SPEC2SHIP_DEFAULT_MODEL",
    )
    missing = [name for name in required_keys if not os.getenv(name, "").strip()]
    if missing:
        print(
            "启动失败：缺少以下环境变量（需要 OpenAI 兼容的 Chat Completions API）：\n"
            + "\n".join(f"  - {name}" for name in missing)
            + "\n\n在终端里可先设置（示例，请按你的供应商修改）：\n"
            "  export OPENAI_API_KEY='你的密钥'\n"
            "  export OPENAI_BASE_URL='https://api.openai.com/v1'\n"
            "  export SPEC2SHIP_CANDIDATE_MODELS='gpt-4o-mini,gpt-4o'\n"
            "  export SPEC2SHIP_DEFAULT_MODEL='gpt-4o-mini'\n"
            "\n或在仓库根目录使用 `.env`（启动时会自动加载；未安装 `python-dotenv` 时使用内置解析）。\n",
            file=sys.stderr,
        )
        raise SystemExit(2)

    raw_candidates = os.getenv("SPEC2SHIP_CANDIDATE_MODELS", "").strip()
    candidate_models = [m.strip() for m in raw_candidates.split(",") if m.strip()]
    if not candidate_models:
        raise RuntimeError("SPEC2SHIP_CANDIDATE_MODELS must contain at least one model.")

    default_model = os.getenv("SPEC2SHIP_DEFAULT_MODEL", "").strip()
    if default_model not in candidate_models:
        raise RuntimeError(
            "SPEC2SHIP_DEFAULT_MODEL must be included in SPEC2SHIP_CANDIDATE_MODELS."
        )

    # Optional overrides still must be valid if provided.
    router_model = os.getenv("SPEC2SHIP_MODEL_ROUTER_MODEL", "").strip()
    if router_model and router_model not in candidate_models:
        raise RuntimeError(
            "SPEC2SHIP_MODEL_ROUTER_MODEL must be included in SPEC2SHIP_CANDIDATE_MODELS."
        )
    skill_model = os.getenv("SPEC2SHIP_SKILL_MODEL", "").strip()
    if skill_model and skill_model not in candidate_models:
        raise RuntimeError(
            "SPEC2SHIP_SKILL_MODEL must be included in SPEC2SHIP_CANDIDATE_MODELS."
        )

    return candidate_models, default_model


def _default_system_prompt_template() -> str:
    return "\n".join(
        [
            "You are {agent_role}.",
            (
                "Primary mission: use a main Agent as the orchestration core, split complex requests into "
                "executable sub-tasks by workflow/dependencies, and collaborate with specialized sub-agents "
                "to deliver end-to-end automated task processing."
            ),
            "{phase_line}",
            "{tool_rules}",
            "{policy_rules}",
            "",
            "Spec2Ship runtime workflow snapshot (authoritative):",
            "{runtime_snapshot}",
            "",
            "Agent skills context (preloaded):",
            "{skills_context}",
        ]
    )


def _resolve_project_id(target_repo_path: str) -> str:
    explicit = os.getenv("SPEC2SHIP_PROJECT_ID", "").strip()
    if explicit:
        return explicit
    if target_repo_path.strip():
        return str(Path(target_repo_path).expanduser().resolve())
    return str(Path.cwd().resolve())


def _load_system_prompt_template() -> str:
    global _SYSTEM_PROMPT_CACHE
    if _SYSTEM_PROMPT_CACHE is not None:
        return _SYSTEM_PROMPT_CACHE
    try:
        content = SYSTEM_PROMPT_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        content = ""
    _SYSTEM_PROMPT_CACHE = content or _default_system_prompt_template()
    return _SYSTEM_PROMPT_CACHE


def _render_system_prompt(
    *,
    agent_role: str,
    phase: str | None,
    tool_rules: str,
    policy_rules: str,
    runtime_info: Dict[str, Any],
    skill_context: str,
) -> str:
    phase_line = f"Phase: {phase}" if phase else ""
    return _load_system_prompt_template().format(
        agent_role=agent_role,
        phase_line=phase_line,
        tool_rules=tool_rules,
        policy_rules=policy_rules,
        runtime_snapshot=json.dumps(runtime_info, ensure_ascii=False),
        skills_context=skill_context,
    )


def _ensure_system_message(
    messages: list[dict[str, Any]],
    *,
    system_content: str,
) -> list[dict[str, Any]]:
    if not messages:
        return [{"role": "system", "content": system_content}]
    first = messages[0]
    if first.get("role") == "system":
        updated = list(messages)
        updated[0] = {"role": "system", "content": system_content}
        return updated
    return [{"role": "system", "content": system_content}, *messages]


def _ask_bool(prompt: str) -> bool:
    text = input(prompt).strip().lower()
    return text in {"y", "yes", "1", "true"}


def _append_history(state: Dict[str, Any], role: str, content: str) -> None:
    history = state.setdefault("conversation_history", [])
    history.append({"role": role, "content": content})


def _merge_skill_configs(loader: Any, selected_skills: list[str]) -> Dict[str, Any]:
    def merge(left: Any, right: Any) -> Any:
        if isinstance(left, dict) and isinstance(right, dict):
            out = dict(left)
            for key, value in right.items():
                if key in out:
                    out[key] = merge(out[key], value)
                else:
                    out[key] = value
            return out
        if isinstance(left, list) and isinstance(right, list):
            merged = list(left)
            for item in right:
                if item not in merged:
                    merged.append(item)
            return merged
        return right

    merged: Dict[str, Any] = {}
    for skill_name in selected_skills:
        merged = merge(merged, loader.load(skill_name))
    return merged


def _chat_completions_url() -> str:
    base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    return f"{base_url}/chat/completions"


def _print_llm_prompt(*, tag: str, model: str, messages: list[dict[str, Any]]) -> None:
    print(f"\n--- LLM Prompt [{tag}] model={model} ---")
    print(json.dumps(messages, ensure_ascii=False, indent=2))


def _print_llm_response(*, tag: str, payload: dict[str, Any]) -> None:
    print(f"\n--- LLM Response [{tag}] ---")
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _extract_target_keywords(user_text: str) -> list[str]:
    # Extract file-like tokens and common generic targets.
    tokens = re.findall(r"[A-Za-z0-9_./-]+\.[A-Za-z0-9]+", user_text)
    lowered = user_text.lower()
    if "readme" in lowered:
        tokens.append("README.md")
    if "index.js" in lowered:
        tokens.append("index.js")
    return list(dict.fromkeys(tokens))


def _collect_candidate_targets(user_text: str, target_repo_path: str) -> list[dict[str, Any]]:
    if not target_repo_path:
        return []
    root = Path(target_repo_path).expanduser().resolve()
    if not root.exists() or not root.is_dir():
        return []

    keywords = _extract_target_keywords(user_text)
    if not keywords:
        return []

    candidates: list[dict[str, Any]] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = str(path.relative_to(root))
        basename = path.name.lower()
        for keyword in keywords:
            k = keyword.lower()
            if k == basename or k in rel.lower():
                candidates.append(
                    {
                        "type": "file",
                        "path": rel,
                        "basename": path.name,
                    }
                )
                break
        if len(candidates) >= 20:
            break
    return candidates


def _resolve_target_with_llm(
    *,
    user_text: str,
    model: str,
    conversation_history: list[dict[str, str]],
    target_repo_path: str,
    candidate_targets: list[dict[str, Any]],
) -> dict[str, Any]:
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        return {
            "need_clarification": len(candidate_targets) != 1,
            "selected_target": candidate_targets[0] if len(candidate_targets) == 1 else {},
            "clarification_question": "请明确要修改的具体文件路径。",
            "reason": "No API key for target resolution.",
        }

    prompt = {
        "task": "Resolve which target file should be modified.",
        "format_requirement": "Output must be valid json.",
        "rules": [
            "Use candidate targets when possible.",
            "If unclear, ask one concise clarification question in Chinese.",
            "Return json only.",
        ],
        "output_schema": {
            "need_clarification": True,
            "selected_target_path": "relative/path/or_empty",
            "clarification_question": "string",
            "reason": "string",
        },
        "user_message": user_text,
        "target_repo_path": target_repo_path,
        "candidate_targets": candidate_targets,
        "recent_history": conversation_history[-6:],
    }
    body = {
        "model": model,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": "You are a strict target resolver. Respond with json only."},
            {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
        ],
    }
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
            payload = json.loads(resp.read().decode("utf-8"))
        _print_llm_response(tag="resolve_target", payload=payload)
        content = payload.get("choices", [{}])[0].get("message", {}).get("content", "{}")
        parsed = json.loads(content)
    except (error.URLError, TimeoutError, json.JSONDecodeError):
        parsed = {}

    selected_path = str(parsed.get("selected_target_path", "")).strip()
    selected_target = {}
    if selected_path:
        for item in candidate_targets:
            if item.get("path") == selected_path:
                selected_target = item
                break

    need_clarification = bool(parsed.get("need_clarification", False))
    if not selected_target and len(candidate_targets) == 1:
        selected_target = candidate_targets[0]
        need_clarification = False
    if not selected_target and len(candidate_targets) > 1:
        need_clarification = True

    return {
        "need_clarification": need_clarification,
        "selected_target": selected_target,
        "clarification_question": str(parsed.get("clarification_question", "请明确你要修改的文件路径。")),
        "reason": str(parsed.get("reason", "Target resolved by model.")),
    }


def _run_task_tool_evidence(
    *,
    phase: str,
    user_text: str,
    model: str,
    loader: Any,
    conversation_history: list[dict[str, str]],
    target_repo_path: str,
    selected_skills: list[str],
    skill_config: Dict[str, Any],
    selected_target: Dict[str, Any],
    runtime_state: Dict[str, Any] | None = None,
) -> str:
    """OpenCode-like tool loop for task phases (analysis/plan): gather evidence via tools."""
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        return ""

    max_rounds = int(os.getenv("SPEC2SHIP_TASK_TOOL_ROUNDS", "4").strip() or "4")
    max_rounds = max(1, min(max_rounds, 10))

    roots = workspace_roots(target_repo_path)
    runtime_info = runtime_state or {}
    skill_context = _skills_prompt_context(loader, selected_skills)
    system = _render_system_prompt(
        agent_role="Spec2Ship task agent (OpenCode-aligned tool loop)",
        phase=phase,
        tool_rules=(
            "Use native function tools: read_file, run_commands, runtime_action. "
            "Function arguments must be valid json objects."
        ),
        policy_rules=(
            "Goal: gather enough evidence from the local workspace to support downstream planning/analysis. "
            "Only run_commands when necessary (e.g., clone/setup). Prefer read_file for text evidence. "
            "Prefer reading repository docs/rules directly via read_file. "
            "When done, reply with a normal assistant message in Chinese summarizing key findings (no tool_calls)."
        ),
        runtime_info=runtime_info,
        skill_context=skill_context,
    )

    payload = {
        "task": "Collect evidence for the user's engineering task.",
        "user_message": user_text,
        "runtime_state": runtime_state or {},
        "selected_skills": selected_skills,
        "skill_config_summary": {
            "repo": skill_config.get("repo", {}),
            "env": skill_config.get("env", {}),
            "rules": skill_config.get("rules", {}),
        },
        "selected_target": selected_target,
        "recent_history": conversation_history[-6:],
    }

    text, _transcript = run_tool_loop(
        api_key=api_key,
        model=model,
        system=system,
        user_payload=payload,
        loader=loader,
        target_repo_path=target_repo_path,
        max_rounds=max_rounds,
    )
    return text.strip()


def _skills_prompt_context(loader: Any, selected_skills: list[str]) -> str:
    names = [str(s).strip() for s in selected_skills if str(s).strip()]
    if not names:
        names = loader.list_skills()
    chunks: list[str] = []
    for name in names:
        try:
            data = loader.load(name)
        except Exception:
            continue
        role = str(data.get("name", name)).strip() or name
        instructions = str(data.get("instructions_markdown", "")).strip()
        excerpt = instructions[:1600]
        chunks.append(f"[Skill: {role}]\n{excerpt}")
    if not chunks:
        return "No skills configured."
    return "\n\n".join(chunks)


def _execute_read_tool(file_path: str, target_repo_path: str) -> dict[str, Any]:
    return execute_read_file(file_path, target_repo_path)


_QA_FILE_PATH_HINT = re.compile(
    r"[\w./\\-]+\.(?:txt|md|py|yaml|yml|json|toml|rs|go|ts|tsx|js|jsx|css|html)\b",
    re.IGNORECASE,
)


def _qa_user_names_likely_workspace_file(user_text: str) -> bool:
    """Heuristic: user message names a path-like file under the workspace."""
    return bool(_QA_FILE_PATH_HINT.search(user_text))


def _qa_tool_definitions() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": (
                    "Read a utf-8 text file under allowed workspace roots. "
                    "When the user names or implies a local file (e.g. pref.txt), call this first "
                    "with file_path relative to a root or absolute inside roots. Use json arguments."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "file_path": {
                            "type": "string",
                            "description": "Path relative to a workspace root, or an absolute path inside allowed roots.",
                        }
                    },
                    "required": ["file_path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "runtime_action",
                "description": (
                    "Read or update workflow runtime state. "
                    "Actions: get_runtime_state, set_phase, add_agent, remove_agent, add_task, clear_tasks, set_crew_options."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string"},
                        "args": {"type": "object"},
                    },
                    "required": ["action"],
                },
            },
        },
    ]


def _trim_qa_message_history(messages: list[dict[str, Any]], keep: int) -> list[dict[str, Any]]:
    if keep <= 0 or len(messages) <= keep:
        return messages
    return messages[-keep:]


def _run_qa_opencode_style(
    *,
    user_text: str,
    model: str,
    loader: Any,
    qa_message_history: list[dict[str, Any]],
    target_repo_path: str,
    max_history_messages: int = 40,
    runtime_state: Dict[str, Any] | None = None,
    runtime_actions_state: Dict[str, Any] | None = None,
) -> tuple[str, list[str], list[dict[str, Any]]]:
    """OpenAI-compatible tool_calls + tool messages. Returns (answer, trace, updated_messages)."""
    tool_trace: list[str] = []
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        return "当前未配置模型 API key，无法执行问答模式。请先配置环境变量。", tool_trace, qa_message_history

    max_rounds = int(os.getenv("SPEC2SHIP_QA_TOOL_ROUNDS", "6").strip() or "6")
    max_rounds = max(1, min(max_rounds, 12))

    _roots = workspace_roots(target_repo_path)
    runtime_info = runtime_state or {}
    skill_context = _skills_prompt_context(loader, runtime_info.get("selected_skills", []))
    system = _render_system_prompt(
        agent_role="Spec2Ship QA agent aligned with OpenCode behavior",
        phase=None,
        tool_rules=(
            "Use native function tools: read_file, runtime_action. "
            "Function arguments must be valid json objects (OpenAI tool calling convention)."
        ),
        policy_rules=(
            "OpenCode-style policy (must follow): "
            "If you are not sure about file contents or the user names a file in the workspace, call read_file first. "
            "Do NOT guess or make up file contents; do NOT ask the user to paste files if they can be read via read_file. "
            "Keep going with tools until the question can be answered from evidence, then answer concisely in Chinese. "
            "Prefer reading repository docs/rules directly via read_file. "
            "After you have enough evidence, respond with a normal assistant message in Chinese (no more tool calls)."
        ),
        runtime_info=runtime_info,
        skill_context=skill_context,
    )

    messages: list[dict[str, Any]] = _ensure_system_message(
        list(qa_message_history),
        system_content=system,
    )
    messages.append(
        {
            "role": "user",
            "content": json.dumps(
                {
                    "user_message": user_text,
                    "runtime_state": runtime_state or {},
                },
                ensure_ascii=False,
            ),
        }
    )
    tools = _qa_tool_definitions()

    files_read_ok = 0
    nudged_read_file = False

    if agent_trace_enabled():
        print("\n--- [DEBUG] QA 工具循环开始 ---")
        print(f"model={model!r} max_rounds={max_rounds} target_repo_path={target_repo_path!r}")
        print(f"user_message: {user_text[:500]}{'...' if len(user_text) > 500 else ''}")

    for qa_round in range(1, max_rounds + 1):
        body: dict[str, Any] = {
            "model": model,
            "temperature": 0.1,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
        }
        _print_llm_prompt(tag=f"qa#{qa_round}", model=model, messages=messages)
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
            with request.urlopen(req, timeout=90) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            _print_llm_response(tag=f"qa#{qa_round}", payload=payload)
        except error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="ignore")[:800]
            trimmed = _trim_qa_message_history(messages, max_history_messages)
            return f"问答模型 HTTP 错误: {exc.code}: {detail}", tool_trace, trimmed
        except (error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            trimmed = _trim_qa_message_history(messages, max_history_messages)
            return f"问答模型调用失败: {exc}", tool_trace, trimmed

        choice = payload.get("choices", [{}])[0]
        message = choice.get("message", {}) or {}
        finish_reason = str(choice.get("finish_reason", "") or "")

        content = message.get("content", None)
        if agent_trace_enabled():
            print(f"\n--- [DEBUG] QA 第 {qa_round}/{max_rounds} 轮 ← 模型 HTTP 返回 ---")
            print(f"finish_reason={finish_reason!r}")
            c = content if isinstance(content, str) else ""
            if c.strip():
                print(f"assistant_text:\n{c[:2000]}{'...' if len(c) > 2000 else ''}")
            else:
                print("assistant_text: (空)")
        assistant_msg: dict[str, Any] = {"role": "assistant", "content": content if content is not None else ""}
        if message.get("tool_calls"):
            assistant_msg["tool_calls"] = message["tool_calls"]
        messages.append(assistant_msg)

        tool_calls = message.get("tool_calls") or []
        if agent_trace_enabled():
            if tool_calls:
                for i, call in enumerate(tool_calls, 1):
                    fn = call.get("function") or {}
                    raw_a = str(fn.get("arguments", "") or "")
                    print(f"  tool_call[{i}] id={call.get('id')!r} name={fn.get('name')!r}")
                    print(f"    arguments: {raw_a[:900]}{'...' if len(raw_a) > 900 else ''}")
            else:
                print("  tool_calls: (无)")
        if not tool_calls:
            if (
                files_read_ok == 0
                and _qa_user_names_likely_workspace_file(user_text)
                and not nudged_read_file
            ):
                nudged_read_file = True
                tool_trace.append(
                    f"第 {qa_round} 轮：模型未下发 tool_calls；runtime 已注入纠偏（要求先 read_file），继续下一轮。"
                )
                if agent_trace_enabled():
                    print("\n--- [DEBUG] 未调用工具：注入「必须先 read_file」纠偏 user 消息，继续下一轮 ---")
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Mandatory correction: the user referred to a local workspace file by name. "
                            "You must call read_file now (file_path relative to a workspace root, e.g. pref.txt) "
                            "instead of asking them to paste contents, then answer in Chinese."
                        ),
                    }
                )
                continue
            if agent_trace_enabled():
                print("\n--- [DEBUG] QA 结束：本轮无 tool_calls，返回最终 assistant 文本 ---")
            trimmed = _trim_qa_message_history(messages, max_history_messages)
            return str(message.get("content", "")).strip() or "（无回复）", tool_trace, trimmed

        if finish_reason and finish_reason not in {"tool_calls", "stop"}:
            # Some providers surface unusual finish reasons; still attempt to parse tool calls if present.
            pass

        for call in tool_calls:
            call_id = str(call.get("id", "")).strip()
            func = call.get("function") or {}
            name = str(func.get("name", "")).strip()
            raw_args = str(func.get("arguments", "") or "{}")
            try:
                args = json.loads(raw_args)
            except json.JSONDecodeError:
                args = {}

            if name == "read_file":
                arg_path = str(args.get("file_path", ""))
                result = _execute_read_tool(arg_path, target_repo_path)
                if isinstance(result, dict) and result.get("ok"):
                    files_read_ok += 1
                    tool_trace.append(
                        f"第 {qa_round} 轮：模型下发 read_file({arg_path!r}) → runtime 已读盘 → ok，"
                        f"解析路径 {result.get('path')!r}，约 {result.get('chars')} 字符"
                    )
                else:
                    err = result.get("error", "unknown") if isinstance(result, dict) else "invalid result"
                    tool_trace.append(
                        f"第 {qa_round} 轮：模型下发 read_file({arg_path!r}) → runtime 已执行 → 失败：{err}"
                    )
            elif name == "runtime_action":
                action = str(args.get("action", "")).strip()
                action_args = args.get("args", {})
                if runtime_actions_state is None:
                    result = {"ok": False, "error": "runtime_actions_state is unavailable"}
                else:
                    result = execute_runtime_action(
                        runtime_actions_state,
                        action,
                        action_args if isinstance(action_args, dict) else {},
                    )
                if isinstance(result, dict) and result.get("ok"):
                    tool_trace.append(f"第 {qa_round} 轮：模型下发 runtime_action({action!r}) → 已执行 → ok")
                else:
                    err = result.get("error", "unknown") if isinstance(result, dict) else "invalid result"
                    tool_trace.append(
                        f"第 {qa_round} 轮：模型下发 runtime_action({action!r}) → 已执行 → 失败：{err}"
                    )
            else:
                result = {"ok": False, "error": f"Unknown tool: {name or 'empty'}"}
                tool_trace.append(f"第 {qa_round} 轮：模型下发未知工具 {name!r} → 已拒绝")

            if agent_trace_enabled():
                print(f"\n--- [DEBUG] 执行工具 name={name!r} call_id={call_id!r} ---")
                print(f"  arguments: {json.dumps(args, ensure_ascii=False)[:900]}")
                print("  结果摘要:")
                print(agent_trace_format_tool_result(name, result))

            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": json.dumps(result, ensure_ascii=False),
                }
            )

        if agent_trace_enabled():
            print(f"--- [DEBUG] QA 第 {qa_round} 轮工具已全部执行，准备再请求模型 ---")

    trimmed = _trim_qa_message_history(messages, max_history_messages)
    return "问答工具轮次用尽：模型持续发起 tool_calls 或未返回最终文本答案。", tool_trace, trimmed


def _ask_target_clarification_with_llm(
    *,
    user_text: str,
    model: str,
    conversation_history: list[dict[str, str]],
    target_repo_path: str,
) -> str:
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        return "你想改哪个具体文件？请提供完整路径（例如 `src/index.js` 或 `README.md`）。"

    prompt = {
        "task": "User request may be ambiguous. Ask one concise clarification question in Chinese.",
        "rules": [
            "Do not assume a file path when multiple targets are possible.",
            "Ask for one concrete path or project scope.",
            "Keep answer in one sentence.",
        ],
        "user_message": user_text,
        "target_repo_path": target_repo_path,
        "recent_history": conversation_history[-6:],
    }
    body = {
        "model": model,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": "You are a precise clarification assistant."},
            {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
        ],
    }
    _print_llm_prompt(tag="target_clarify", model=model, messages=body["messages"])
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
            payload = json.loads(resp.read().decode("utf-8"))
        _print_llm_response(tag="target_clarify", payload=payload)
        content = payload.get("choices", [{}])[0].get("message", {}).get("content", "").strip()
        if os.getenv("SPEC2SHIP_DEBUG_LLM", "").strip() == "1":
            print("\n--- DEBUG LLM RAW (clarification) ---")
            print(json.dumps(payload, ensure_ascii=False)[:1200])
        return content or "请明确你要修改的文件路径。"
    except (error.URLError, TimeoutError, json.JSONDecodeError):
        return "你想改哪个具体文件？请提供完整路径（例如 `src/index.js` 或 `README.md`）。"


def _print_help(candidate_models: list[str]) -> None:
    print("\n=== Spec2Ship 使用说明 ===")
    print("`You:` 后面可以输入：")
    print("1) 新需求")
    print("2) 对上一轮设计的反馈")
    print("\n示例：")
    print("- 给 parser 增加边界条件单测，并修复失败逻辑。")
    print("- 反馈：缩小范围，只修改 parser.py 和 tests。")
    print("\n命令：")
    print("- /help          查看帮助")
    print("- /model auto    开启自动模型路由")
    print(f"- /model <name>  手动指定模型，可选：{', '.join(candidate_models)}")
    print("- /crew on|off   开关需求阶段多 Agent 协同取证")
    print("- /crew status   查看当前协同状态")
    print("- /crew roles a,b,c   设置协同角色（逗号分隔）")
    print("- /crew process sequential|hierarchical   设置协同编排模式")
    print("- /crew async on|off   设置角色任务是否异步批处理")
    print('- /agent add {"name":"researcher","role":"Researcher","goal":"...","backstory":"..."}')
    print("- /agent remove <name>   删除 agent 并清理其任务")
    print("- /agent list    查看已定义 agents")
    print('- /task add {"name":"t1","agent":"researcher","description":"...","expected_output":"...","async_execution":true,"context":["t0"]}')
    print("- /task list|clear   查看/清空 task 编排")
    print("- /crew kickoff  按已定义 agent+task 执行一次 crew")
    print("- Skill：默认预加载为文档上下文（CrewAI 风格），减少运行时选择开销")
    print("- 可选：SPEC2SHIP_DEBUG_AGENT=1 打印 QA / 任务工具循环里每轮模型输出与工具执行摘要")
    print("- 三阶段：需求分析 -> 方案输出 -> 具体执行")
    print("- 统一执行工具：run_commands（setup_environment 为兼容别名）")
    print("- /phase        查看当前阶段")
    print("- /to analysis  切换到需求分析")
    print("- /to plan      切换到方案输出")
    print("- /to execute   切换到具体执行")
    print("- exit / quit    退出程序")
    print("\n每轮流程：")
    print("你输入 -> intent/model 路由 -> 问答模式 或 任务模式（skill 默认按需工具加载）")
    print("如果拒绝，继续输入反馈进入下一轮。")


def _is_code_prepare_operation(operation: Dict[str, Any]) -> bool:
    op_type = str(operation.get("type", "")).strip()
    payload = operation.get("payload", {})
    if not isinstance(payload, dict):
        payload = {}
    purpose = str(payload.get("purpose", "")).strip().lower()
    return op_type in {"setup_environment", "run_commands"} and (
        purpose in {"code_preparation", "environment_setup", ""} or op_type == "setup_environment"
    )


def _preview_todos_for_operation(state: Dict[str, Any], operation: Dict[str, Any]) -> list[dict[str, str]]:
    payload = operation.get("payload", {})
    if not isinstance(payload, dict):
        payload = {}
    commands = payload.get("commands", [])
    if isinstance(commands, list):
        command_list = [str(cmd).strip() for cmd in commands if str(cmd).strip()]
    else:
        command_list = []
    if not command_list and str(operation.get("type", "")).strip() == "setup_environment":
        skill = state.get("skill_config", {})
        repo = skill.get("repo", {})
        env = skill.get("env", {})
        repo_url = str(repo.get("url", "")).strip()
        cwd = str(payload.get("cwd", "")).strip() or str(state.get("target_repo_path", "")).strip()
        if not cwd:
            cwd = str((Path.cwd() / ".spec2ship-workspace").resolve())
        if repo_url and "your-org/your-repo" not in repo_url:
            command_list.append(f'git clone "{repo_url}" "{cwd}"')
        command_list.extend([str(item).strip() for item in env.get("setup_steps", []) if str(item).strip()])
        command_list.extend([str(item).strip() for item in env.get("health_checks", []) if str(item).strip()])
    return [{"id": f"cmd-{idx}", "content": command, "status": "pending"} for idx, command in enumerate(command_list, start=1)]


def _print_todos(todos: list[dict[str, Any]], title: str = "TODO") -> None:
    if not todos:
        return
    icon = {
        "pending": "[ ]",
        "in_progress": "[~]",
        "completed": "[x]",
        "blocked": "[!]",
        "cancelled": "[-]",
    }
    print(f"\n--- {title} ---")
    for item in todos:
        status = str(item.get("status", "pending"))
        marker = icon.get(status, "[ ]")
        print(f"{marker} {item.get('content', '')}")


def _resolve_target_readme(user_text: str) -> tuple[str, str]:
    text = user_text.strip()
    if "readme" not in text.lower():
        return text, ""
    # If the user already gave an explicit path, keep it.
    if "/" in text or "\\" in text or ".md" in text.lower():
        return text, ""

    target_repo = os.getenv("SPEC2SHIP_TARGET_REPO", "").strip()
    if target_repo:
        clarified = f"{text}（目标文件：{target_repo}/README.md）"
        return clarified, f"已按目标工程解释为：`{target_repo}/README.md`。"
    return (
        text,
        "你的请求里只写了 README，存在歧义。请补充具体路径（例如 `xxx/README.md`），"
        "或先设置环境变量 `SPEC2SHIP_TARGET_REPO`。",
    )


def _normalize_crew_roles(text: str) -> list[str]:
    roles = [item.strip() for item in text.split(",") if item.strip()]
    deduped: list[str] = []
    for role in roles:
        if role not in deduped:
            deduped.append(role)
    return deduped


def _normalize_crew_process(raw: str) -> str:
    val = raw.strip().lower()
    return val if val in {"sequential", "hierarchical"} else "sequential"


def _parse_json_payload(text: str) -> dict[str, Any] | None:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _agent_profile_prompt(profile: dict[str, Any]) -> str:
    role = str(profile.get("role", "")).strip() or "Generalist"
    goal = str(profile.get("goal", "")).strip() or "Complete the assigned task accurately."
    backstory = str(profile.get("backstory", "")).strip() or "You are a practical software engineer."
    return (
        "[Agent Profile]\n"
        f"role: {role}\n"
        f"goal: {goal}\n"
        f"backstory: {backstory}\n"
    )


def _default_crew_agent() -> dict[str, str]:
    return {
        "role": "Default Lead Engineer",
        "goal": "Understand the task and produce a practical, verifiable outcome.",
        "backstory": "A reliable default agent used when no explicit agent is configured.",
    }


def _run_crewai_like_kickoff(
    *,
    state: Dict[str, Any],
    loader: Any,
    user_text_fallback: str,
) -> tuple[str, list[str]]:
    agents = state.get("crew_agents", {})
    if not isinstance(agents, dict):
        agents = {}
    # CrewAI-like fallback: always have a usable default agent.
    if "default" not in agents:
        agents["default"] = _default_crew_agent()
    state["crew_agents"] = agents

    tasks_raw = state.get("crew_tasks", [])
    if not isinstance(tasks_raw, list):
        tasks_raw = []
    if not tasks_raw:
        tasks_raw = [
            {
                "name": "default_task",
                "agent": "default",
                "description": user_text_fallback or "请执行该任务。",
                "expected_output": "",
                "async_execution": False,
                "context": [],
            }
        ]
        state["crew_tasks"] = tasks_raw

    tasks: list[TaskSpec] = []
    for i, item in enumerate(tasks_raw, start=1):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", f"task_{i}")).strip() or f"task_{i}"
        agent = str(item.get("agent", "")).strip() or "default"
        if agent not in agents:
            raise CrewValidationError(f"Task '{name}' 引用了未定义 agent: {agent}")
        description = str(item.get("description", "")).strip() or user_text_fallback
        expected = str(item.get("expected_output", "")).strip()
        prompt = description if not expected else f"{description}\n\n[Expected Output]\n{expected}"
        context = item.get("context", [])
        context_names = [str(x).strip() for x in context] if isinstance(context, list) else []
        tasks.append(
            TaskSpec(
                name=name,
                agent=agent,
                prompt=prompt,
                async_execution=bool(item.get("async_execution", False)),
                context=context_names,
            )
        )

    process = _normalize_crew_process(str(state.get("crew_process", "sequential")))
    process_mode = Process.hierarchical if process == "hierarchical" else Process.sequential
    max_workers = int(os.getenv("SPEC2SHIP_CREW_MAX_WORKERS", "4").strip() or "4")
    max_workers = max(1, min(max_workers, 16))
    model = str(state.get("selected_model", "")).strip() or os.getenv("SPEC2SHIP_DEFAULT_MODEL", "").strip()
    if not model:
        raise CrewValidationError("缺少可用模型。请先配置 SPEC2SHIP_DEFAULT_MODEL。")

    trace: list[str] = []

    def _runner(task: TaskSpec, context_outputs: dict[str, str]) -> str:
        profile = agents.get(task.agent, {})
        profile_prompt = _agent_profile_prompt(profile)
        context_blob = ""
        if context_outputs:
            chunks = [f"[{k}]\n{v}" for k, v in context_outputs.items() if str(v).strip()]
            if chunks:
                context_blob = "\n\n[Task Context]\n" + "\n\n".join(chunks)
        evidence_prompt = (
            f"{profile_prompt}\n"
            f"[Task Name]\n{task.name}\n\n"
            f"[Task Instruction]\n{task.prompt}"
            f"{context_blob}"
        )
        return _run_task_tool_evidence(
            phase=str(state.get("current_phase", "analysis")),
            user_text=evidence_prompt,
            model=model,
            loader=loader,
            conversation_history=state.get("conversation_history", []),
            target_repo_path=state.get("target_repo_path", ""),
            selected_skills=state.get("selected_skills", []),
            skill_config=state.get("skill_config", {}),
            selected_target=state.get("selected_target", {}),
            runtime_state=build_runtime_state_snapshot(state),
        ).strip()

    results = execute_crew_tasks(
        tasks=tasks,
        process=process_mode,
        runner=_runner,
        max_workers=max_workers,
    )
    outputs = []
    for result in results:
        status = "ok" if not result.error else f"error={result.error}"
        trace.append(
            f"{result.name}({result.agent}) async={result.async_execution} -> {status}"
        )
        if result.output.strip():
            outputs.append(f"[{result.name}/{result.agent}]\n{result.output.strip()}")
    summary = "\n\n".join(outputs).strip()
    return summary or "Crew 执行完成，但未产生文本输出。", trace


def _run_analysis_crew_evidence(
    *,
    user_text: str,
    model: str,
    loader: Any,
    conversation_history: list[dict[str, str]],
    target_repo_path: str,
    selected_skills: list[str],
    skill_config: Dict[str, Any],
    selected_target: Dict[str, Any],
    runtime_state: Dict[str, Any] | None,
    roles: list[str],
    process: str,
    async_enabled: bool,
) -> tuple[str, list[str]]:
    role_list = roles or ["analyst", "scope", "risk"]
    trace: list[str] = []
    tasks: list[TaskSpec] = []
    for i, role in enumerate(role_list, start=1):
        tasks.append(
            TaskSpec(
                name=f"role_{i}_{role}",
                agent=role,
                prompt=(
                    f"[SubAgent role={role}] 请聚焦该角色视角做证据提取，避免泛泛总结。\n"
                    f"{user_text}"
                ),
                async_execution=async_enabled,
            )
        )
    tasks.append(
        TaskSpec(
            name="synth_summary",
            agent="synthesizer",
            prompt="请汇总多角色证据，保留冲突点和未确认点。",
            async_execution=False,
            context=[task.name for task in tasks],
            kind="synthesis",
        )
    )

    def _runner(task: TaskSpec, context_outputs: dict[str, str]) -> str:
        if task.kind == "synthesis":
            parts = []
            for key in task.context or []:
                body = context_outputs.get(key, "").strip()
                if body:
                    parts.append(f"[{key}] {body}")
            return "\n\n".join(parts).strip()
        return _run_task_tool_evidence(
            phase="analysis",
            user_text=task.prompt,
            model=model,
            loader=loader,
            conversation_history=conversation_history,
            target_repo_path=target_repo_path,
            selected_skills=selected_skills,
            skill_config=skill_config,
            selected_target=selected_target,
            runtime_state=runtime_state,
        ).strip()

    workers = int(os.getenv("SPEC2SHIP_CREW_MAX_WORKERS", "4").strip() or "4")
    workers = max(1, min(workers, 16))
    process_mode = Process.hierarchical if process == "hierarchical" else Process.sequential
    results = execute_crew_tasks(
        tasks=tasks,
        process=process_mode,
        runner=_runner,
        max_workers=workers,
    )

    synth = ""
    for res in results:
        status = "ok" if not res.error else f"error={res.error}"
        trace.append(
            f"{res.name}({res.agent}) async={res.async_execution} -> {status}"
        )
        if res.name == "synth_summary":
            synth = res.output.strip()
    if not synth:
        snippets = []
        for res in results:
            if res.name == "synth_summary":
                continue
            if res.output.strip():
                snippets.append(f"[{res.agent}] {res.output.strip()}")
        synth = "\n\n".join(snippets).strip()
    return synth, trace


def _can_enter_phase(state: Dict[str, Any], target: str) -> tuple[bool, str]:
    if target == "analysis":
        return True, ""
    if target == "plan":
        analysis = state.get("analysis_result", {})
        if not isinstance(analysis, dict) or not analysis:
            return False, "还没有完成需求分析。请先在 analysis 阶段跑出分析结果。"
        if analysis.get("need_clarification", False):
            return False, "需求分析仍需澄清，先补充信息并重新分析。"
        if not analysis.get("ready_for_plan", False):
            return False, "需求分析尚未达到可出方案状态（ready_for_plan=false）。"
        return True, ""
    if target == "execute":
        approved = state.get("approved_operation", {})
        if not isinstance(approved, dict) or not approved:
            return False, "还没有确认方案。请先在 plan 阶段确认方案，再进入 execute。"
        return True, ""
    return False, "阶段只能是：analysis / plan / execute"


def run() -> None:
    _load_dotenv_files()
    candidate_models, default_model = _load_model_config()
    loader = default_skill_loader()
    intent_router = IntentRouter()
    model_router = ModelRouter(candidate_models, default_model)
    model_mode = "auto"
    manual_model = default_model
    state: Dict[str, Any] = {
        "requirement": "",
        "latest_user_message": "",
        "turn_index": 0,
        "skill_name": "baseline",
        "selected_skills": [],
        "skill_scores": [],
        "skill_selection_reason": "默认注入已配置 skills 上下文（CrewAI 风格）。",
        "selected_model": default_model,
        "model_selection_reason": "Initial default model.",
        "intent": "task_execute",
        "intent_reason": "Initial default intent.",
        "target_repo_path": os.getenv("SPEC2SHIP_TARGET_REPO", "").strip(),
        "candidate_targets": [],
        "selected_target": {},
        "target_resolution_reason": "",
        "skill_config": {},
        "approved": False,
        "approval_comment": "",
        "execution_log": [],
        "conversation_history": [],
        "qa_message_history": [],
        "current_phase": "analysis",
        "analysis_result": {},
        "draft_operation": {},
        "approved_operation": {},
        "current_operation": {},
        "todos": [],
        "crew_enabled": False,
        "crew_roles": ["analyst", "scope", "risk"],
        "crew_process": "sequential",
        "crew_async_enabled": True,
        "crew_agents": {"default": _default_crew_agent()},
        "crew_tasks": [],
    }
    project_id = _resolve_project_id(state.get("target_repo_path", ""))
    state["project_id"] = project_id
    persisted_state = load_runtime_state(project_id)
    if isinstance(persisted_state, dict) and persisted_state:
        state.update(persisted_state)
    state["project_id"] = _resolve_project_id(state.get("target_repo_path", ""))
    if not isinstance(state.get("crew_agents"), dict) or not state.get("crew_agents"):
        state["crew_agents"] = {"default": _default_crew_agent()}
    if not isinstance(state.get("crew_tasks"), list):
        state["crew_tasks"] = []

    while True:
        save_runtime_state(str(state.get("project_id", project_id)), state)
        user_text = input("\nYou: ").strip()
        if user_text.lower() in {"exit", "quit"}:
            print("已退出。")
            break
        if user_text == "/help":
            _print_help(candidate_models)
            continue
        if user_text == "/phase":
            print(f"当前阶段：{state.get('current_phase', 'analysis')}")
            continue
        if user_text.startswith("/to "):
            target = user_text[len("/to ") :].strip()
            allowed, reason = _can_enter_phase(state, target)
            if not allowed:
                print(f"无法切换到 {target}：{reason}")
                continue
            state["current_phase"] = target
            print(f"已切换阶段：{target}")
            continue
        if user_text.startswith("/model "):
            requested = user_text[len("/model ") :].strip()
            if requested == "auto":
                model_mode = "auto"
                print("模型模式已切换为自动。")
            elif requested in candidate_models:
                model_mode = "manual"
                manual_model = requested
                print(f"模型模式已切换为手动：{requested}")
            else:
                print(f"未知模型 '{requested}'。可选：{', '.join(candidate_models)}")
            continue
        if user_text.startswith("/agent add "):
            payload = _parse_json_payload(user_text[len("/agent add ") :].strip())
            if not payload:
                print('格式错误。示例：/agent add {"name":"researcher","role":"Researcher","goal":"...","backstory":"..."}')
                continue
            result = execute_runtime_action(state, "add_agent", payload)
            if result.get("ok"):
                print(f"已添加/更新 agent: {result.get('agent', '')}")
            else:
                print(f"添加 agent 失败：{result.get('error', 'unknown')}")
            continue
        if user_text.startswith("/agent remove "):
            name = user_text[len("/agent remove ") :].strip()
            if not name:
                print("用法：/agent remove <name>")
                continue
            result = execute_runtime_action(state, "remove_agent", {"name": name})
            if result.get("ok"):
                print(
                    f"已删除 agent: {name}；已清理关联 tasks: {int(result.get('removed_tasks', 0) or 0)}"
                )
            else:
                print(f"删除 agent 失败：{result.get('error', 'unknown')}")
            continue
        if user_text == "/agent list":
            agents = state.get("crew_agents", {})
            if not isinstance(agents, dict) or not agents:
                print("当前没有已定义 agents。")
                continue
            print("\n--- Agents ---")
            for name, profile in agents.items():
                if not isinstance(profile, dict):
                    continue
                print(
                    f"- {name}: role={profile.get('role','')}, "
                    f"goal={str(profile.get('goal',''))[:80]}"
                )
            continue
        if user_text.startswith("/task add "):
            payload = _parse_json_payload(user_text[len("/task add ") :].strip())
            if not payload:
                print(
                    '格式错误。示例：/task add {"name":"t1","agent":"researcher","description":"...","expected_output":"...","async_execution":true,"context":[]}'
                )
                continue
            name = str(payload.get("name", "")).strip()
            if not name:
                print("task name 不能为空。")
                continue
            result = execute_runtime_action(state, "add_task", payload)
            if result.get("ok"):
                print(f"已添加/更新 task: {name}")
            else:
                print(f"添加 task 失败：{result.get('error', 'unknown')}")
            continue
        if user_text == "/task list":
            tasks = state.get("crew_tasks", [])
            if not isinstance(tasks, list) or not tasks:
                print("当前没有已定义 tasks。")
                continue
            print("\n--- Tasks ---")
            for item in tasks:
                if not isinstance(item, dict):
                    continue
                print(
                    f"- {item.get('name','?')}: agent={item.get('agent','?')}, "
                    f"async={bool(item.get('async_execution', False))}, "
                    f"context={item.get('context', [])}"
                )
            continue
        if user_text == "/task clear":
            result = execute_runtime_action(state, "clear_tasks", {})
            if result.get("ok"):
                print("已清空 tasks。")
            else:
                print(f"清空 tasks 失败：{result.get('error', 'unknown')}")
            continue
        if user_text.startswith("/crew"):
            arg = user_text[len("/crew") :].strip()
            if arg == "kickoff":
                try:
                    summary, trace = _run_crewai_like_kickoff(
                        state=state,
                        loader=loader,
                        user_text_fallback=state.get("latest_user_message", "") or "请执行该任务。",
                    )
                except CrewValidationError as exc:
                    print(f"Crew 校验失败：{exc}")
                    continue
                print("\n--- Crew 执行轨迹 ---")
                if trace:
                    for line in trace:
                        print(f"  • {line}")
                else:
                    print("  • 无轨迹")
                print("\n--- Crew 输出 ---")
                print(summary)
                _append_history(state, "assistant", summary)
                continue
            if not arg or arg == "status":
                enabled = bool(state.get("crew_enabled", False))
                roles = state.get("crew_roles", [])
                if not isinstance(roles, list):
                    roles = []
                role_text = ", ".join(str(r) for r in roles if str(r).strip()) or "N/A"
                process = _normalize_crew_process(str(state.get("crew_process", "sequential")))
                async_on = bool(state.get("crew_async_enabled", True))
                print(
                    f"多 Agent 协同：{'开启' if enabled else '关闭'}\n"
                    f"角色: {role_text}\n"
                    f"Process: {process}\n"
                    f"Async 批处理: {'开启' if async_on else '关闭'}\n"
                    "说明: 仅在 analysis 阶段生效，用于并行取证后汇总。"
                )
                continue
            if arg in {"on", "enable", "enabled"}:
                state["crew_enabled"] = True
                print("已开启多 Agent 协同取证（analysis 阶段）。")
                continue
            if arg in {"off", "disable", "disabled"}:
                state["crew_enabled"] = False
                print("已关闭多 Agent 协同取证。")
                continue
            if arg.startswith("roles "):
                roles_text = arg[len("roles ") :].strip()
                roles = _normalize_crew_roles(roles_text)
                if not roles:
                    print("角色不能为空。示例：/crew roles analyst,scope,risk")
                else:
                    state["crew_roles"] = roles
                    print(f"已更新协同角色：{', '.join(roles)}")
                continue
            if arg.startswith("process "):
                requested_process = _normalize_crew_process(arg[len("process ") :].strip())
                state["crew_process"] = requested_process
                print(f"已设置协同 process：{requested_process}")
                continue
            if arg == "async on":
                state["crew_async_enabled"] = True
                print("已开启协同异步批处理。")
                continue
            if arg == "async off":
                state["crew_async_enabled"] = False
                print("已关闭协同异步批处理。")
                continue
            print(
                "用法：/crew on | /crew off | /crew status | "
                "/crew roles analyst,scope,risk | "
                "/crew process sequential|hierarchical | "
                "/crew async on|off | /crew kickoff"
            )
            continue
        if not user_text:
            print("请输入需求或反馈内容。")
            continue

        state["turn_index"] = int(state.get("turn_index", 0)) + 1
        state["latest_user_message"] = user_text
        state["approved"] = False
        state["approval_comment"] = ""
        _append_history(state, "user", user_text)

        model_selection = model_router.select(
            user_message=user_text,
            mode=model_mode,
            manual_model=manual_model,
        )
        if model_selection.error:
            print("\n--- 模型路由错误 ---")
            print(model_selection.error)
            _append_history(state, "assistant", f"模型路由错误: {model_selection.error}")
            continue
        state["selected_model"] = model_selection.model
        state["model_selection_reason"] = model_selection.reason

        intent_decision = intent_router.route(
            user_message=user_text,
            history=state.get("conversation_history", []),
            model=state["selected_model"],
        )
        if intent_decision.error:
            print("\n--- 意图路由错误 ---")
            print(intent_decision.error)
            _append_history(state, "assistant", f"意图路由错误: {intent_decision.error}")
            continue
        state["intent"] = intent_decision.intent
        state["intent_reason"] = intent_decision.reason

        if state.get("intent") == "qa":
            if agent_trace_enabled():
                print(
                    f"\n--- [DEBUG] 路由完成 → 进入 QA："
                    f"selected_model={state.get('selected_model', '')!r} "
                    f"(模型路由/意图路由各 1 次 HTTP，此处不打印原始 JSON) ---"
                )
            state["todos"] = []
            state["candidate_targets"] = []
            state["selected_target"] = {}
            state["target_resolution_reason"] = ""

            state["skill_name"] = "baseline"
            state["selected_skills"] = loader.list_skills()
            state["skill_scores"] = []
            state["skill_selection_reason"] = (
                "默认注入已配置 skills 上下文（CrewAI 风格）。"
            )
            state["skill_config"] = {}

            print(
                "\n--- 意图路由 ---\n"
                f"意图: {state.get('intent', 'N/A')}\n"
                f"原因: {state.get('intent_reason', 'N/A')}"
            )
            print(
                "\n--- 模型选择 ---\n"
                f"模型: {state.get('selected_model', 'N/A')}\n"
                f"原因: {state.get('model_selection_reason', 'N/A')}"
            )
            qa_history = state.get("qa_message_history", [])
            if not isinstance(qa_history, list):
                qa_history = []
            max_history_messages = int(os.getenv("SPEC2SHIP_QA_HISTORY_MESSAGES", "40").strip() or "40")
            max_history_messages = max(10, min(max_history_messages, 120))
            answer, qa_tool_trace, updated_qa_history = _run_qa_opencode_style(
                user_text=user_text,
                model=state["selected_model"],
                loader=loader,
                qa_message_history=qa_history,
                target_repo_path=state.get("target_repo_path", ""),
                max_history_messages=max_history_messages,
                runtime_state=build_runtime_state_snapshot(state),
                runtime_actions_state=state,
            )
            state["qa_message_history"] = updated_qa_history
            print("\n--- 本轮 QA 工具 / 纠偏 ---")
            if qa_tool_trace:
                for line in qa_tool_trace:
                    print(f"  • {line}")
            else:
                print(
                    "  • 全程未记录 read_file/runtime_action：模型未下发 tool_calls，runtime 也未触发纠偏；"
                    "下方答复为模型直接生成的文本。"
                )
            print("\n--- 问答回复 ---")
            print(answer)
            _append_history(state, "assistant", answer)
            continue

        # File-target disambiguation is only for task execution flows.
        if state.get("intent") in {"task_execute", "task_feedback"}:
            candidates = _collect_candidate_targets(user_text, state.get("target_repo_path", ""))
            state["candidate_targets"] = candidates
            if candidates:
                resolution = _resolve_target_with_llm(
                    user_text=user_text,
                    model=state["selected_model"],
                    conversation_history=state.get("conversation_history", []),
                    target_repo_path=state.get("target_repo_path", ""),
                    candidate_targets=candidates,
                )
                state["target_resolution_reason"] = resolution.get("reason", "")
                state["selected_target"] = resolution.get("selected_target", {})
                if resolution.get("need_clarification", False) and state.get("current_phase") == "analysis":
                    question = resolution.get("clarification_question", "请明确你要修改的文件路径。")
                    print("\n--- 目标澄清 ---")
                    print(question)
                    _append_history(state, "assistant", question)
                    continue
        else:
            state["candidate_targets"] = []
            state["selected_target"] = {}
            state["target_resolution_reason"] = ""

        state["skill_name"] = "baseline"
        state["selected_skills"] = loader.list_skills()
        state["skill_scores"] = []
        state["skill_selection_reason"] = (
            "默认注入已配置 skills 上下文（CrewAI 风格）。"
        )
        state["skill_config"] = _merge_skill_configs(loader, state["selected_skills"])

        print(
            "\n--- 意图路由 ---\n"
            f"意图: {state.get('intent', 'N/A')}\n"
            f"原因: {state.get('intent_reason', 'N/A')}"
        )
        if state.get("selected_target"):
            print(
                "\n--- 目标解析 ---\n"
                f"目标: {state['selected_target'].get('path', 'N/A')}\n"
                f"原因: {state.get('target_resolution_reason', 'N/A')}"
            )
        print(
            "\n--- 模型选择 ---\n"
            f"模型: {state.get('selected_model', 'N/A')}\n"
            f"原因: {state.get('model_selection_reason', 'N/A')}"
        )
        phase = state.get("current_phase", "analysis")
        effective_user_text = user_text
        tool_phases_raw = os.getenv("SPEC2SHIP_TASK_TOOL_PHASES", "analysis,plan").strip()
        tool_phases = {p.strip() for p in tool_phases_raw.split(",") if p.strip()}
        task_tool_evidence_on = os.getenv("SPEC2SHIP_TASK_TOOL_EVIDENCE", "1").strip() not in {
            "0",
            "false",
            "False",
            "no",
            "No",
        }
        if (
            task_tool_evidence_on
            and phase in tool_phases
            and state.get("intent") != "qa"
        ):
            print("\n--- 任务工具取证（OpenCode 风格） ---")
            crew_enabled = bool(state.get("crew_enabled", False))
            crew_roles = state.get("crew_roles", [])
            if not isinstance(crew_roles, list):
                crew_roles = []
            role_list = [str(role).strip() for role in crew_roles if str(role).strip()]
            if not role_list:
                role_list = ["analyst", "scope", "risk"]

            if phase == "analysis" and crew_enabled:
                process = _normalize_crew_process(str(state.get("crew_process", "sequential")))
                async_enabled = bool(state.get("crew_async_enabled", True))
                print(
                    f"多 Agent 协同已开启：roles={', '.join(role_list)} "
                    f"process={process} async={'on' if async_enabled else 'off'}"
                )
                evidence, crew_trace = _run_analysis_crew_evidence(
                    user_text=user_text,
                    model=state["selected_model"],
                    loader=loader,
                    conversation_history=state.get("conversation_history", []),
                    target_repo_path=state.get("target_repo_path", ""),
                    selected_skills=state.get("selected_skills", []),
                    skill_config=state.get("skill_config", {}),
                    selected_target=state.get("selected_target", {}),
                    runtime_state=build_runtime_state_snapshot(state, phase=phase),
                    roles=role_list,
                    process=process,
                    async_enabled=async_enabled,
                )
                state["crew_last_trace"] = crew_trace
                if crew_trace:
                    print("--- Crew 执行轨迹 ---")
                    for item in crew_trace:
                        print(f"  • {item}")
            else:
                evidence = _run_task_tool_evidence(
                    phase=phase,
                    user_text=user_text,
                    model=state["selected_model"],
                    loader=loader,
                    conversation_history=state.get("conversation_history", []),
                    target_repo_path=state.get("target_repo_path", ""),
                    selected_skills=state.get("selected_skills", []),
                    skill_config=state.get("skill_config", {}),
                    selected_target=state.get("selected_target", {}),
                    runtime_state=build_runtime_state_snapshot(state, phase=phase),
                )
            state["task_tool_evidence"] = evidence
            if evidence.strip():
                max_chars = int(os.getenv("SPEC2SHIP_TASK_TOOL_MAX_CHARS", "24000").strip() or "24000")
                max_chars = max(4000, min(max_chars, 200000))
                pack = evidence.strip()
                truncated = len(pack) > max_chars
                if truncated:
                    pack = pack[:max_chars]
                suffix_lines = [
                    "",
                    "[系统附加：任务工具取证摘要，供本回合分析与方案使用]",
                    pack,
                ]
                if truncated:
                    suffix_lines.append(f"(已截断到 {max_chars} 字符)")
                effective_user_text = user_text + "\n" + "\n".join(suffix_lines)
                preview = pack.replace("\n", " ")[:360]
                print(preview + ("..." if len(pack) > len(preview) else ""))
            else:
                print("（本轮未产生取证文本；将继续使用原始用户输入。）")

        if phase == "analysis":
            state["todos"] = []
            pre_op = propose_operation(
                user_message=effective_user_text,
                model=state["selected_model"],
                conversation_history=state.get("conversation_history", []),
                selected_skills=state.get("selected_skills", []),
                skill_config=state.get("skill_config", {}),
                target_repo_path=state.get("target_repo_path", ""),
                selected_target=state.get("selected_target", {}),
                environment_report=state.get("environment_report", ""),
                runtime_state=build_runtime_state_snapshot(state, phase=phase),
            )
            if pre_op.get("status") == "ok":
                pre_operation = pre_op.get("operation", {})
                if isinstance(pre_operation, dict) and _is_code_prepare_operation(pre_operation):
                    print("\n--- 需求分析阶段：代码准备 ---")
                    print("检测到需要先准备代码环境，开始执行命令工具。")
                    _print_todos(_preview_todos_for_operation(state, pre_operation), "环境准备 TODO")
                    execution = execute_operation(state, pre_operation)
                    state_patch = execution.get("state_patch", {})
                    if isinstance(state_patch, dict):
                        state.update(state_patch)
                    _print_todos(state.get("todos", []), "环境准备结果")
                    assistant_message = execution.get("assistant_message", "")
                    if execution.get("status") == "error":
                        print(assistant_message or "代码准备失败。")
                        _append_history(state, "assistant", assistant_message or "代码准备失败。")
                        continue
                    print(assistant_message or "代码准备完成。")
                    _append_history(state, "assistant", assistant_message or "代码准备完成。")

            analysis_result = analyze_requirement(
                user_message=effective_user_text,
                model=state["selected_model"],
                conversation_history=state.get("conversation_history", []),
                selected_skills=state.get("selected_skills", []),
                skill_config=state.get("skill_config", {}),
                target_repo_path=state.get("target_repo_path", ""),
                selected_target=state.get("selected_target", {}),
                runtime_state=build_runtime_state_snapshot(state, phase=phase),
            )
            if analysis_result.get("status") != "ok":
                error_msg = analysis_result.get("error", "Requirement analysis failed.")
                print("\n--- 需求分析错误 ---")
                print(error_msg)
                _append_history(state, "assistant", f"需求分析错误: {error_msg}")
                continue
            analysis = analysis_result.get("analysis", {})
            if not isinstance(analysis, dict):
                analysis = {}
            state["analysis_result"] = analysis
            print("\n--- 需求分析 ---")
            print(json.dumps(analysis.get("analysis_summary", {}), ensure_ascii=False, indent=2))
            if analysis.get("need_clarification", False):
                question = analysis.get("clarification_question", "请补充必要信息。")
                print("\n--- 需求澄清 ---")
                print(question)
                _append_history(state, "assistant", question)
                continue
            if analysis.get("ready_for_plan", False):
                reason = str(analysis.get("reason", "")).strip()
                if reason:
                    print(f"进入方案输出建议：{reason}")
                if _ask_bool("是否进入方案输出阶段？ [y/N]: "):
                    state["current_phase"] = "plan"
                    msg = "已进入方案输出阶段。"
                    print(msg)
                    _append_history(state, "assistant", msg)
                else:
                    msg = "保持在需求分析阶段，你可以继续补充。"
                    print(msg)
                    _append_history(state, "assistant", msg)
                continue
            print("当前信息仍不足，请继续补充。")
            continue

        if phase == "plan":
            state["todos"] = []
            planning = propose_operation(
                user_message=effective_user_text,
                model=state["selected_model"],
                conversation_history=state.get("conversation_history", []),
                selected_skills=state.get("selected_skills", []),
                skill_config=state.get("skill_config", {}),
                target_repo_path=state.get("target_repo_path", ""),
                selected_target=state.get("selected_target", {}),
                environment_report=state.get("environment_report", ""),
                runtime_state=build_runtime_state_snapshot(state, phase=phase),
            )
            if planning.get("status") != "ok":
                error_msg = planning.get("error", "Operation planning failed.")
                print("\n--- 方案输出错误 ---")
                print(error_msg)
                _append_history(state, "assistant", f"方案输出错误: {error_msg}")
                continue
            operation = planning.get("operation", {})
            if not isinstance(operation, dict):
                operation = {}

            if _is_code_prepare_operation(operation):
                print("\n--- 方案输出阶段：代码准备 ---")
                print("该轮先执行命令工具以便后续基于代码出方案。")
                _print_todos(_preview_todos_for_operation(state, operation), "环境准备 TODO")
                execution = execute_operation(state, operation)
                state_patch = execution.get("state_patch", {})
                if isinstance(state_patch, dict):
                    state.update(state_patch)
                _print_todos(state.get("todos", []), "环境准备结果")
                assistant_message = execution.get("assistant_message", "")
                if execution.get("status") == "error":
                    print(assistant_message or "代码准备失败。")
                    _append_history(state, "assistant", assistant_message or "代码准备失败。")
                    continue
                print(assistant_message or "代码准备完成。")
                _append_history(state, "assistant", assistant_message or "代码准备完成。")
                continue

            state["draft_operation"] = operation
            print(
                "\n--- 方案输出 ---\n"
                f"类型: {operation.get('type', 'N/A')}\n"
                f"原因: {operation.get('reason', 'N/A')}\n"
                f"参数: {json.dumps(operation.get('payload', {}), ensure_ascii=False)}"
            )
            if _ask_bool("是否确认该方案并进入具体执行阶段？ [y/N]: "):
                state["approved_operation"] = operation
                state["current_phase"] = "execute"
                msg = "已进入具体执行阶段。"
                print(msg)
                _append_history(state, "assistant", msg)
            else:
                msg = "方案未确认，保持在方案输出阶段，可继续修改方案。"
                print(msg)
                _append_history(state, "assistant", msg)
            continue

        if phase == "execute":
            planning = propose_operation(
                user_message=effective_user_text,
                model=state["selected_model"],
                conversation_history=state.get("conversation_history", []),
                selected_skills=state.get("selected_skills", []),
                skill_config=state.get("skill_config", {}),
                target_repo_path=state.get("target_repo_path", ""),
                selected_target=state.get("selected_target", {}),
                environment_report=state.get("environment_report", ""),
                runtime_state=build_runtime_state_snapshot(state, phase=phase),
            )
            if planning.get("status") != "ok":
                error_msg = planning.get("error", "Execution operation planning failed.")
                print("\n--- 具体执行错误 ---")
                print(error_msg)
                _append_history(state, "assistant", f"具体执行错误: {error_msg}")
                continue
            operation = planning.get("operation", {})
            if not isinstance(operation, dict):
                operation = {}
            state["current_operation"] = operation
            print(
                "\n--- 具体执行（操作） ---\n"
                f"类型: {operation.get('type', 'N/A')}\n"
                f"原因: {operation.get('reason', 'N/A')}"
            )
            _print_todos(_preview_todos_for_operation(state, operation), "执行 TODO")
            execution = execute_operation(state, operation)
            state_patch = execution.get("state_patch", {})
            if isinstance(state_patch, dict):
                state.update(state_patch)
            _print_todos(state.get("todos", []), "执行结果 TODO")

            assistant_message = execution.get("assistant_message", "")
            status = execution.get("status", "error")
            if status == "clarify":
                print("\n--- 执行阶段澄清 ---")
                print(assistant_message)
                _append_history(state, "assistant", assistant_message)
                continue
            if status == "error":
                print("\n--- 具体执行失败 ---")
                print(assistant_message or "未知错误")
                _append_history(state, "assistant", assistant_message or "具体执行失败。")
                continue

            print("\n--- 具体执行结果 ---")
            print(assistant_message or "执行完成。")
            _append_history(state, "assistant", assistant_message or "执行完成。")

            print("\n--- 执行日志 ---")
            for line in state.get("execution_log", [])[-12:]:
                print(f"- {line}")
            continue


if __name__ == "__main__":
    run()
