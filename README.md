# Spec2Ship

Spec2Ship is a local, requirement-driven engineering agent scaffold built with LangGraph.

This starter focuses on:

- a clear state machine workflow
- human approval gates
- skill-based runtime configuration
- safe extension points for tools (git/shell/db)

## Quick Start

1. Create a virtual environment.
2. Install dependencies.
3. Configure LLM environment variables (required).
4. Run the CLI demo.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
cp .env.example .env
# edit .env first
set -a
source .env
set +a
python -m spec2ship.main
```

## Current Workflow

`parse_requirement -> generate_design -> human_approve_design -> implementation_plan`

If design approval is rejected, the flow loops back to `generate_design`.

## Project Layout

- `spec2ship/main.py`: local CLI entrypoint
- `spec2ship/workflow.py`: LangGraph graph definition
- `spec2ship/state.py`: shared state schema
- `spec2ship/nodes.py`: node implementations
- `spec2ship/tools.py`: extension point for controlled tool access
- `spec2ship/config/skills/`: skills (`.yaml/.yml/.md`) for repo/build/test policy

## Skill File Formats

Skills support `.yaml/.yml/.md` and are loaded from these directories (in order):

1. `SPEC2SHIP_PROJECT_SKILLS_DIR` (if set)
2. `./skills` under current working directory
3. `spec2ship/config/skills/` (built-in fallback)

Supported file formats:

- `name.yaml` / `name.yml`: YAML object.
- `name.md`: Markdown skill.
  - Recommended: YAML front matter + Markdown body.
  - The body is loaded into `instructions_markdown`.
- Files starting with `_` are treated as meta/router policy files and are not selectable as executable skills.

## Skill Routing

- Skills are selected per user message (turn-level routing), not fixed for the whole session.
- Router sends the current user message and available skill summaries to an LLM.
- Router returns skill scores and selected skills.
- Runner applies selected skills as a merged configuration (Top1 has highest priority for display).
- You can tune selection with `SPEC2SHIP_SKILL_SELECTION_THRESHOLD` (default `0.55`).
- If `OPENAI_API_KEY` is missing or routing fails, the runner surfaces the error and stops that turn.
- If no skill clears the selection threshold, the runner continues with an empty baseline skill config.

## Environment Setup via Skill

- Skills can define `env.project_dir`, `env.setup_steps`, and `env.health_checks`.
- `prepare_environment` executes setup and health-check commands in the target project directory.
- If `env.project_dir` is missing, default target is `./.spec2ship-workspace/<repo-name>`.
- If target directory does not exist and `repo.url` is valid, runner executes `git clone` automatically.

## Model Routing

- Models are selected per user message as well.
- Default candidate models come from `SPEC2SHIP_CANDIDATE_MODELS`.
- Use `/model auto` to enable automatic routing.
- Use `/model <name>` to force manual model selection for next messages.
- If routing fails, runner falls back to `SPEC2SHIP_DEFAULT_MODEL`.

## Intent Routing

- Each user message is classified into intent before execution.
- `qa` intent goes to direct conversational answering.
- `task_execute`/`task_feedback` intents go through the workflow pipeline.
- Commands (for example `/model ...`) are treated as `meta_command`.

## LLM Provider Settings

- `OPENAI_API_KEY`: API key for OpenAI-compatible providers.
- `OPENAI_BASE_URL`: OpenAI-compatible base URL, default is `https://api.openai.com/v1`.
- For Qwen compatible mode, set base URL to `https://dashscope.aliyuncs.com/compatible-mode/v1`.
- `SPEC2SHIP_CANDIDATE_MODELS`: required, comma-separated candidate model list.
- `SPEC2SHIP_DEFAULT_MODEL`: required, must be inside `SPEC2SHIP_CANDIDATE_MODELS`.
- `SPEC2SHIP_MODEL_ROUTER_MODEL`: optional, if set must be in candidates.
- `SPEC2SHIP_SKILL_MODEL`: optional, if set must be in candidates.
- `SPEC2SHIP_TARGET_REPO`: optional, used to resolve ambiguous file targets (for example, `README` -> `<target_repo>/README.md`).
- Runner starts only when required model config is present.

## Next Steps

- Add git and shell tool adapters with strict allowlists.
- Add persistent checkpointer (SQLite/Postgres).
- Add RAG memory (pgvector or any vector store).
- Add PR and CI integrations.
