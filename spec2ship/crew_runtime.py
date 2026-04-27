from __future__ import annotations

from concurrent.futures import Future
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import Enum
from typing import Callable


class Process(str, Enum):
    sequential = "sequential"
    hierarchical = "hierarchical"


class CrewValidationError(ValueError):
    pass


@dataclass
class TaskSpec:
    name: str
    agent: str
    prompt: str
    async_execution: bool = False
    context: list[str] | None = None
    kind: str = "evidence"


@dataclass
class TaskResult:
    name: str
    agent: str
    output: str
    async_execution: bool
    error: str = ""


def validate_tasks(tasks: list[TaskSpec]) -> None:
    if not tasks:
        raise CrewValidationError("Crew must include at least one task.")

    final_async_count = 0
    for task in reversed(tasks):
        if task.async_execution:
            final_async_count += 1
        else:
            break
    if final_async_count > 1:
        raise CrewValidationError("The crew must end with at most one asynchronous task.")

    name_to_idx = {task.name: i for i, task in enumerate(tasks)}
    for i, task in enumerate(tasks):
        ctx = task.context or []
        for dep in ctx:
            if dep not in name_to_idx:
                continue
            dep_idx = name_to_idx[dep]
            if dep_idx > i:
                raise CrewValidationError(
                    f"Task '{task.name}' has a context dependency on a future task '{dep}'."
                )
            if task.async_execution and tasks[dep_idx].async_execution:
                for j in range(i - 1, -1, -1):
                    if j == dep_idx:
                        raise CrewValidationError(
                            f"Task '{task.name}' is asynchronous and cannot include "
                            "other sequential asynchronous tasks in its context."
                        )
                    if not tasks[j].async_execution:
                        break


def execute_tasks(
    *,
    tasks: list[TaskSpec],
    process: Process,
    runner: Callable[[TaskSpec, dict[str, str]], str],
    max_workers: int = 4,
) -> list[TaskResult]:
    """crewAI-like execution: sequential/hierarchical with async batch + barrier flush."""
    validate_tasks(tasks)
    if process not in {Process.sequential, Process.hierarchical}:
        raise NotImplementedError(f"Unsupported process: {process}")

    outputs_by_name: dict[str, str] = {}
    results: list[TaskResult] = []
    futures: list[tuple[TaskSpec, Future[str]]] = []
    pool_workers = max(1, min(max_workers, 16))

    def _run_one(task: TaskSpec) -> TaskResult:
        ctx = {name: outputs_by_name[name] for name in (task.context or []) if name in outputs_by_name}
        try:
            out = runner(task, ctx)
            outputs_by_name[task.name] = out
            return TaskResult(
                name=task.name,
                agent=task.agent,
                output=out,
                async_execution=task.async_execution,
            )
        except Exception as exc:  # pragma: no cover - defensive runtime boundary
            return TaskResult(
                name=task.name,
                agent=task.agent,
                output="",
                async_execution=task.async_execution,
                error=str(exc),
            )

    def _flush_async() -> None:
        nonlocal futures
        if not futures:
            return
        pending = futures
        futures = []
        for task, fut in pending:
            try:
                out = fut.result()
                outputs_by_name[task.name] = out
                results.append(
                    TaskResult(
                        name=task.name,
                        agent=task.agent,
                        output=out,
                        async_execution=True,
                    )
                )
            except Exception as exc:  # pragma: no cover
                results.append(
                    TaskResult(
                        name=task.name,
                        agent=task.agent,
                        output="",
                        async_execution=True,
                        error=str(exc),
                    )
                )

    with ThreadPoolExecutor(max_workers=pool_workers) as executor:
        for task in tasks:
            if task.kind == "conditional":
                _flush_async()
                continue
            if task.async_execution:
                ctx = {name: outputs_by_name[name] for name in (task.context or []) if name in outputs_by_name}
                futures.append((task, executor.submit(runner, task, ctx)))
            else:
                _flush_async()
                results.append(_run_one(task))
        _flush_async()

    return results

