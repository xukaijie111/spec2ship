from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, Dict

def execute_operation(state: Dict[str, Any], operation: Dict[str, Any]) -> Dict[str, Any]:
    """Validate operation shape and execute supported operation types."""
    op_type = str(operation.get("type", "")).strip()
    payload = operation.get("payload", {})
    if not isinstance(payload, dict):
        payload = {}

    if op_type == "clarify":
        question = str(payload.get("clarification_question", "")).strip() or "请补充更具体的信息。"
        return {
            "status": "clarify",
            "assistant_message": question,
            "execution_log": state.get("execution_log", []) + ["operation.clarify: requested"],
        }

    if op_type in {"run_commands", "setup_environment"}:
        command_spec = _build_command_spec(state, op_type, payload)
        ok, cmd_log, message, todos = _run_commands(command_spec["commands"], command_spec["cwd"])
        state_patch = {
            "target_repo_path": command_spec["cwd"],
            "execution_log": state.get("execution_log", []) + cmd_log,
            "todos": todos,
        }
        if op_type in {"setup_environment", "run_commands"}:
            state_patch["environment_report"] = message
            state_patch["environment_setup_steps"] = command_spec["commands"]
        if not ok:
            return {
                "status": "error",
                "assistant_message": message,
                "state_patch": state_patch,
                "execution_log": state_patch["execution_log"],
            }
        return {
            "status": "done",
            "assistant_message": message,
            "state_patch": state_patch,
            "execution_log": state_patch["execution_log"],
        }

    if op_type == "modify_file_plan":
        goal = str(payload.get("goal", "")).strip() or state.get("latest_user_message", "")
        target_path = str(payload.get("target_path", "")).strip()
        raw_steps = payload.get("plan_steps", [])
        plan_steps = [str(step).strip() for step in raw_steps if str(step).strip()] if isinstance(raw_steps, list) else []
        if not plan_steps:
            plan_steps = [
                "Read target file and collect local context.",
                "Draft minimal changes aligned with selected skills.",
                "Run checks and summarize diff for review.",
            ]

        lines = ["实施计划（结构化操作）", f"- 目标: {goal or 'N/A'}"]
        if target_path:
            lines.append(f"- 目标文件: {target_path}")
        lines.append("- 步骤:")
        lines.extend([f"  {idx}. {step}" for idx, step in enumerate(plan_steps, start=1)])
        plan_text = "\n".join(lines)

        return {
            "status": "done",
            "assistant_message": plan_text,
            "state_patch": {
                "implementation_plan": plan_steps,
                "final_report": plan_text,
                "execution_log": state.get("execution_log", []) + ["operation.modify_file_plan: generated"],
            },
            "execution_log": state.get("execution_log", []) + ["operation.modify_file_plan: generated"],
        }

    return {
        "status": "error",
        "assistant_message": f"Unsupported operation type: {op_type or 'empty'}",
        "execution_log": state.get("execution_log", []) + ["operation: unsupported"],
    }


def _build_command_spec(state: Dict[str, Any], op_type: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    raw_commands = payload.get("commands", [])
    commands = [str(cmd).strip() for cmd in raw_commands if str(cmd).strip()] if isinstance(raw_commands, list) else []

    cwd = str(payload.get("cwd", "")).strip() or str(state.get("target_repo_path", "")).strip()
    if not cwd:
        cwd = str((Path.cwd() / ".spec2ship-workspace").resolve())

    # Backward-compatible fallback: if old setup_environment operation has no commands,
    # derive commands from current skill config.
    if not commands and op_type == "setup_environment":
        skill = state.get("skill_config", {})
        repo = skill.get("repo", {})
        env = skill.get("env", {})
        repo_url = str(repo.get("url", "")).strip()
        if repo_url and "your-org/your-repo" not in repo_url:
            commands.append(f'git clone "{repo_url}" "{cwd}"')
        setup_steps = env.get("setup_steps", [])
        health_checks = env.get("health_checks", [])
        commands.extend([str(item).strip() for item in setup_steps if str(item).strip()])
        commands.extend([str(item).strip() for item in health_checks if str(item).strip()])

    return {"commands": commands, "cwd": cwd}


def _run_commands(commands: list[str], cwd: str) -> tuple[bool, list[str], str, list[Dict[str, Any]]]:
    if not commands:
        return False, [], "没有可执行命令。", []
    workdir = Path(cwd).expanduser().resolve()
    workdir.mkdir(parents=True, exist_ok=True)

    logs: list[str] = []
    todos: list[Dict[str, Any]] = [
        {"id": f"cmd-{idx}", "content": command, "status": "pending"}
        for idx, command in enumerate(commands, start=1)
    ]
    for idx, command in enumerate(commands):
        todos[idx]["status"] = "in_progress"
        try:
            completed = subprocess.run(
                ["bash", "-lc", command],
                cwd=str(workdir),
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
        except subprocess.TimeoutExpired:
            logs.append(f"command: timeout '{command}'")
            todos[idx]["status"] = "blocked"
            for rest in range(idx + 1, len(todos)):
                todos[rest]["status"] = "cancelled"
            return False, logs, f"命令超时: {command}", todos

        output = (completed.stdout or completed.stderr or "").strip().replace("\n", " ")
        output = output[:180]
        if completed.returncode != 0:
            logs.append(f"command: fail '{command}' exit={completed.returncode} {output}")
            todos[idx]["status"] = "blocked"
            for rest in range(idx + 1, len(todos)):
                todos[rest]["status"] = "cancelled"
            return False, logs, f"命令失败: {command}", todos
        logs.append(f"command: ok '{command}' {output}")
        todos[idx]["status"] = "completed"

    return True, logs, f"命令执行完成，共 {len(commands)} 条。目录: {workdir}", todos
