from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib import error, request


def agent_trace_enabled() -> bool:
    """Print model rounds + tool I/O when SPEC2SHIP_DEBUG_AGENT=1 (or true/yes/on)."""
    return os.getenv("SPEC2SHIP_DEBUG_AGENT", "").strip().lower() in {"1", "true", "yes", "on"}


def agent_trace_format_tool_result(name: str, result: Any, *, max_snip: int = 1200) -> str:
    """Short printable summary; avoids dumping entire files into the terminal."""
    if not isinstance(result, dict):
        return (str(result))[:max_snip]
    if result.get("ok") is False:
        return json.dumps({"ok": False, "error": result.get("error", "")}, ensure_ascii=False)
    if name == "read_file":
        body = str(result.get("content", ""))
        head = {
            "ok": True,
            "path": result.get("path"),
            "chars": result.get("chars"),
            "truncated": result.get("truncated"),
        }
        snip = body[:max_snip] + ("..." if len(body) > max_snip else "")
        return json.dumps(head, ensure_ascii=False) + "\n--- content preview ---\n" + snip
    if name == "run_commands":
        slim = {k: result.get(k) for k in ("ok", "cwd", "logs", "error", "output_excerpt") if k in result}
        return json.dumps(slim, ensure_ascii=False)
    return json.dumps(result, ensure_ascii=False)[:max_snip]


def chat_completions_url() -> str:
    base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    return f"{base_url}/chat/completions"


def print_llm_prompt(*, tag: str, model: str, messages: list[dict[str, Any]]) -> None:
    print(f"\n--- LLM Prompt [{tag}] model={model} ---")
    print(json.dumps(messages, ensure_ascii=False, indent=2))


def print_llm_response(*, tag: str, payload: dict[str, Any]) -> None:
    print(f"\n--- LLM Response [{tag}] ---")
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def workspace_roots(target_repo_path: str) -> list[Path]:
    roots: list[Path] = [Path.cwd().resolve()]
    if target_repo_path.strip():
        repo = Path(target_repo_path).expanduser().resolve()
        if repo.exists() and repo not in roots:
            roots.append(repo)
    return roots


def is_under_root(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def execute_read_file(file_path: str, target_repo_path: str) -> dict[str, Any]:
    import os

    roots = workspace_roots(target_repo_path)
    candidate = Path(file_path).expanduser()
    if not candidate.is_absolute():
        resolved: Optional[Path] = None
        for root in roots:
            trial = (root / candidate).resolve()
            if trial.exists():
                resolved = trial
                break
        if resolved is None:
            return {"ok": False, "error": f"File not found: {file_path}"}
        candidate = resolved
    else:
        candidate = candidate.resolve()

    if not any(is_under_root(candidate, root) for root in roots):
        return {"ok": False, "error": "Path is outside allowed workspace roots."}
    if not candidate.is_file():
        return {"ok": False, "error": f"Not a file: {candidate}"}

    max_chars = int(os.getenv("SPEC2SHIP_TOOL_READ_MAX_CHARS", "120000").strip() or "120000")
    max_chars = max(2000, min(max_chars, 500000))
    try:
        text = candidate.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"ok": False, "error": f"Read failed: {exc}"}
    truncated = len(text) > max_chars
    body = text if not truncated else text[:max_chars]
    return {
        "ok": True,
        "path": str(candidate),
        "chars": len(text),
        "truncated": truncated,
        "content": body,
    }


def execute_run_commands(commands: list[str], cwd: str, target_repo_path: str) -> dict[str, Any]:
    import os
    import subprocess

    roots = workspace_roots(target_repo_path)
    workdir = Path(cwd).expanduser() if cwd.strip() else Path.cwd()
    if not workdir.is_absolute():
        workdir = (Path.cwd() / workdir).resolve()
    else:
        workdir = workdir.resolve()

    if not any(is_under_root(workdir, root) for root in roots):
        return {"ok": False, "error": "cwd is outside allowed workspace roots."}

    if not commands:
        return {"ok": False, "error": "commands is empty"}

    max_chars = int(os.getenv("SPEC2SHIP_TOOL_CMD_LOG_MAX_CHARS", "8000").strip() or "8000")
    max_chars = max(1000, min(max_chars, 200000))
    logs: list[str] = []
    workdir.mkdir(parents=True, exist_ok=True)

    for command in commands:
        try:
            completed = subprocess.run(
                ["bash", "-lc", command],
                cwd=str(workdir),
                capture_output=True,
                text=True,
                timeout=int(os.getenv("SPEC2SHIP_TOOL_CMD_TIMEOUT", "300").strip() or "300"),
                check=False,
            )
        except subprocess.TimeoutExpired:
            logs.append(f"timeout: {command}")
            return {"ok": False, "cwd": str(workdir), "logs": logs, "error": f"Command timeout: {command}"}

        output = (completed.stdout or completed.stderr or "").strip().replace("\n", " ")
        output = output[:400]
        if completed.returncode != 0:
            logs.append(f"fail(exit={completed.returncode}): {command} :: {output}")
            return {
                "ok": False,
                "cwd": str(workdir),
                "logs": logs,
                "error": f"Command failed: {command}",
                "output_excerpt": output[:max_chars],
            }
        logs.append(f"ok: {command} :: {output}")

    return {"ok": True, "cwd": str(workdir), "logs": logs}


def tool_definitions_task() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "Read a utf-8 text file under allowed workspace roots. Function arguments are json.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "file_path": {"type": "string"},
                    },
                    "required": ["file_path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "run_commands",
                "description": "Run shell commands with bash -lc under cwd (must stay in allowed roots).",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "cwd": {"type": "string"},
                        "commands": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["cwd", "commands"],
                },
            },
        },
    ]


def run_tool_loop(
    *,
    api_key: str,
    model: str,
    system: str,
    user_payload: dict[str, Any],
    loader: Any,
    target_repo_path: str,
    max_rounds: int,
) -> tuple[str, list[dict[str, Any]]]:
    """Returns (final_text, transcript_tail)."""
    messages: List[Dict[str, Any]] = [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
    ]
    tools = tool_definitions_task()
    transcript: list[dict[str, Any]] = []

    for round_idx in range(max_rounds):
        body: dict[str, Any] = {
            "model": model,
            "temperature": 0.1,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
        }
        print_llm_prompt(tag=f"run_tool_loop#{round_idx + 1}", model=model, messages=messages)
        req = request.Request(
            url=chat_completions_url(),
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=120) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            print_llm_response(tag=f"run_tool_loop#{round_idx + 1}", payload=payload)
        except error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="ignore")[:800]
            return f"模型 HTTP 错误: {exc.code}: {detail}", transcript
        except (error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            return f"模型调用失败: {exc}", transcript

        choice = payload.get("choices", [{}])[0]
        message = choice.get("message", {}) or {}
        content = message.get("content", None)
        assistant_msg: dict[str, Any] = {"role": "assistant", "content": content if content is not None else ""}
        if message.get("tool_calls"):
            assistant_msg["tool_calls"] = message["tool_calls"]
        messages.append(assistant_msg)

        tool_calls = message.get("tool_calls") or []
        transcript.append({"round": round_idx + 1, "tool_calls": tool_calls, "content": content})

        if agent_trace_enabled():
            print(f"\n--- [DEBUG] run_tool_loop 第 {round_idx + 1}/{max_rounds} 轮 model={model!r} ---")
            c = content if isinstance(content, str) else ""
            if c.strip():
                print(f"assistant_text:\n{c[:2000]}{'...' if len(c) > 2000 else ''}")
            else:
                print("assistant_text: (空)")
            if tool_calls:
                for i, call in enumerate(tool_calls, 1):
                    fn = call.get("function") or {}
                    raw_a = str(fn.get("arguments", "") or "")
                    print(f"  tool_call[{i}] id={call.get('id')!r} name={fn.get('name')!r}")
                    print(f"    arguments: {raw_a[:900]}{'...' if len(raw_a) > 900 else ''}")
            else:
                print("  tool_calls: (无，本轮为最终文本)")

        if not tool_calls:
            return str(message.get("content", "")).strip() or "（无输出）", transcript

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
                result = execute_read_file(str(args.get("file_path", "")), target_repo_path)
            elif name == "run_commands":
                cmds = args.get("commands", [])
                cmd_list = [str(c).strip() for c in cmds if str(c).strip()] if isinstance(cmds, list) else []
                result = execute_run_commands(cmd_list, str(args.get("cwd", "")), target_repo_path)
            else:
                result = {"ok": False, "error": f"Unknown tool: {name or 'empty'}"}

            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": json.dumps(result, ensure_ascii=False),
                }
            )
            if agent_trace_enabled():
                print(f"\n--- [DEBUG] 执行工具 name={name!r} call_id={call_id!r} ---")
                print(f"  arguments: {json.dumps(args, ensure_ascii=False)[:900]}")
                print("  结果摘要:")
                print(agent_trace_format_tool_result(name, result))

    return "工具轮次用尽：模型持续发起 tool_calls 或未给出最终文本。", transcript
