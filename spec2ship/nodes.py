from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List

from .state import Spec2ShipState


def parse_requirement(state: Spec2ShipState) -> Spec2ShipState:
    latest_user_message = state.get("latest_user_message", "").strip()
    requirement = state.get("requirement", "").strip()
    if not latest_user_message and not requirement:
        return {
            "errors": ["Empty requirement input."],
            "execution_log": ["parse_requirement: failed (empty input)"],
        }

    if not requirement:
        requirement = latest_user_message

    history = state.get("conversation_history", [])
    turn_index = state.get("turn_index", 1)
    selected_skills = (
        ", ".join(state.get("selected_skills", [])) or "baseline (skills loaded via tools if needed)"
    )
    analysis = (
        "Requirement analysis:\n"
        f"- Turn: {turn_index}\n"
        f"- Routed skills: {selected_skills}\n"
        f"- Original goal: {requirement}\n"
        f"- Latest feedback: {latest_user_message or 'N/A'}\n"
        f"- Context messages: {len(history)}\n"
        "- Scope: Detect impacted modules and expected output.\n"
        "- Risks: Missing acceptance criteria, unclear constraints, and regression risk.\n"
        "- Deliverables: Design proposal, implementation plan, and review checklist."
    )
    return {
        "requirement": requirement,
        "requirement_analysis": analysis,
        "execution_log": state.get("execution_log", []) + ["parse_requirement: success"],
    }


def generate_design(state: Spec2ShipState) -> Spec2ShipState:
    skill = state.get("skill_config", {})
    env = skill.get("env", {})
    build = skill.get("build", {})
    test = skill.get("test", {})
    env_setup_steps = env.get("setup_steps", [])
    env_health_checks = env.get("health_checks", [])

    latest_user_message = state.get("latest_user_message", "").strip()
    requirement = state.get("requirement", "").strip()
    skill_name = state.get("skill_name", "default")
    design = (
        "Design proposal:\n"
        f"- Active skill: {skill_name}\n"
        f"0) Goal baseline: {requirement or 'N/A'}\n"
        f"1) This turn focus: {latest_user_message or 'N/A'}\n"
        "2) Prepare isolated branch and environment.\n"
        f"3) Environment setup steps: {env_setup_steps or ['N/A']}\n"
        f"4) Environment health checks: {env_health_checks or ['N/A']}\n"
        f"5) Build command: {build.get('compile', 'N/A')}\n"
        f"6) Test command: {test.get('unit', 'N/A')}\n"
        "7) Produce patch + human review before commit.\n"
        "8) If user gives new feedback, regenerate this design on next turn."
    )
    return {
        "design_doc": design,
        "execution_log": state.get("execution_log", []) + ["generate_design: success"],
    }


def human_approve_design(state: Spec2ShipState) -> Spec2ShipState:
    approved = state.get("approved", False)
    comment = state.get("approval_comment", "")
    status = "approved" if approved else "rejected"
    return {
        "execution_log": state.get("execution_log", [])
        + [f"human_approve_design: {status} ({comment})"],
    }


def prepare_environment(state: Spec2ShipState) -> Spec2ShipState:
    skill = state.get("skill_config", {})
    repo = skill.get("repo", {})
    env = skill.get("env", {})
    setup_steps = [str(cmd) for cmd in env.get("setup_steps", [])]
    health_checks = [str(cmd) for cmd in env.get("health_checks", [])]
    repo_url = str(repo.get("url", "")).strip()
    project_dir = _resolve_project_dir(env, repo_url)
    env_log: List[str] = []

    # Clone repository only when target directory does not exist and repo URL is valid.
    if not project_dir.exists():
        if repo_url and "your-org/your-repo" not in repo_url:
            project_dir.parent.mkdir(parents=True, exist_ok=True)
            clone_cmd = f'git clone "{repo_url}" "{project_dir}"'
            ok, summary = _run_shell_command(clone_cmd, project_dir.parent)
            env_log.append(f"clone: {summary}")
            if not ok:
                return {
                    "errors": [f"Environment clone failed: {summary}"],
                    "environment_setup_steps": setup_steps,
                    "environment_health_checks": health_checks,
                    "target_repo_path": str(project_dir),
                    "environment_report": f"Clone failed for {repo_url}",
                    "execution_log": state.get("execution_log", []) + env_log,
                }
        else:
            return {
                "errors": [
                    "Target project directory does not exist and repo.url is missing or placeholder."
                ],
                "environment_setup_steps": setup_steps,
                "environment_health_checks": health_checks,
                "target_repo_path": str(project_dir),
                "environment_report": "Environment preparation failed before setup steps.",
                "execution_log": state.get("execution_log", []) + env_log,
            }

    for cmd in setup_steps:
        ok, summary = _run_shell_command(cmd, project_dir)
        env_log.append(f"setup: {summary}")
        if not ok:
            return {
                "errors": [f"Environment setup failed: {summary}"],
                "environment_setup_steps": setup_steps,
                "environment_health_checks": health_checks,
                "target_repo_path": str(project_dir),
                "environment_report": "Environment setup failed.",
                "execution_log": state.get("execution_log", []) + env_log,
            }

    for cmd in health_checks:
        ok, summary = _run_shell_command(cmd, project_dir)
        env_log.append(f"check: {summary}")
        if not ok:
            return {
                "errors": [f"Environment health check failed: {summary}"],
                "environment_setup_steps": setup_steps,
                "environment_health_checks": health_checks,
                "target_repo_path": str(project_dir),
                "environment_report": "Environment health checks failed.",
                "execution_log": state.get("execution_log", []) + env_log,
            }

    report = (
        "Environment preparation result\n"
        f"- Target directory: {project_dir}\n"
        f"- Setup steps executed: {len(setup_steps)}\n"
        f"- Health checks executed: {len(health_checks)}\n"
    )

    return {
        "environment_setup_steps": setup_steps,
        "environment_health_checks": health_checks,
        "target_repo_path": str(project_dir),
        "environment_report": report,
        "execution_log": state.get("execution_log", []) + env_log + ["prepare_environment: success"],
    }


def implementation_plan(state: Spec2ShipState) -> Spec2ShipState:
    setup_steps = state.get("environment_setup_steps", [])
    health_checks = state.get("environment_health_checks", [])
    plan: List[str] = [
        "Create feature branch from configured base branch.",
        f"Run environment setup steps ({len(setup_steps)}).",
        f"Run environment health checks ({len(health_checks)}).",
        "Implement minimal code changes following skill rules.",
        "Run compile and unit tests.",
        "Generate change report and request human review.",
    ]
    report = (
        "Spec2Ship report\n"
        f"- Requirement: {state.get('requirement', '')}\n"
        f"- Latest feedback: {state.get('latest_user_message', '')}\n"
        f"- Approved: {state.get('approved', False)}\n"
        f"- Environment setup steps: {len(setup_steps)}\n"
        f"- Environment health checks: {len(health_checks)}\n"
        f"- Steps: {len(plan)} planned\n"
    )
    return {
        "implementation_plan": plan,
        "final_report": report,
        "execution_log": state.get("execution_log", []) + ["implementation_plan: success"],
    }


def has_errors(state: Spec2ShipState) -> bool:
    return bool(state.get("errors"))


def approval_decision(state: Spec2ShipState) -> str:
    return "approved" if state.get("approved", False) else "draft"


def _resolve_project_dir(env: Dict[str, Any], repo_url: str) -> Path:
    configured = str(env.get("project_dir", "")).strip()
    if configured:
        return Path(configured).expanduser().resolve()
    default_root = Path.cwd() / ".spec2ship-workspace"
    name = _repo_name_from_url(repo_url) or "project"
    return (default_root / name).resolve()


def _repo_name_from_url(repo_url: str) -> str:
    if not repo_url:
        return ""
    cleaned = repo_url.rstrip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[: -len(".git")]
    if ":" in cleaned and "/" not in cleaned.split(":")[-1]:
        return ""
    if "/" in cleaned:
        candidate = cleaned.split("/")[-1]
    else:
        candidate = cleaned
    return re.sub(r"[^a-zA-Z0-9._-]", "-", candidate).strip("-")


def _run_shell_command(command: str, cwd: Path) -> tuple[bool, str]:
    try:
        completed = subprocess.run(
            ["bash", "-lc", command],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, f"'{command}' timed out after 180s"

    output = (completed.stdout or completed.stderr or "").strip().replace("\n", " ")
    output = output[:180]
    if completed.returncode != 0:
        return False, f"'{command}' failed (exit={completed.returncode}) {output}"
    return True, f"'{command}' ok {output}"
