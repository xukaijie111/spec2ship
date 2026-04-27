from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
from typing import Any, Dict, List

import yaml


@dataclass
class SkillLoader:
    base_dirs: List[Path]

    def resolve_path(self, skill_name: str) -> Path:
        return self._resolve_path(skill_name)

    def load(self, skill_name: str) -> Dict[str, Any]:
        if not skill_name.strip():
            raise ValueError("Skill name must not be empty.")

        path = self._resolve_path(skill_name)
        if path.suffix in {".yaml", ".yml"}:
            return self._load_yaml(path)
        if path.suffix == ".md":
            return self._load_markdown(path)
        raise ValueError(f"Unsupported skill file extension: {path.suffix}")

    def list_skills(self) -> List[str]:
        names = set()
        for base_dir in self.base_dirs:
            if not base_dir.exists() or not base_dir.is_dir():
                continue
            for path in base_dir.iterdir():
                if not path.is_file():
                    continue
                if path.suffix not in {".yaml", ".yml", ".md"}:
                    continue
                if path.stem.startswith("_"):
                    continue
                names.add(path.stem)
        return sorted(names)

    def _resolve_path(self, skill_name: str) -> Path:
        for base_dir in self.base_dirs:
            direct = base_dir / skill_name
            if direct.exists():
                return direct

            for ext in (".yaml", ".yml", ".md"):
                candidate = base_dir / f"{skill_name}{ext}"
                if candidate.exists():
                    return candidate

        raise FileNotFoundError(
            f"Skill not found for '{skill_name}' in {[str(p) for p in self.base_dirs]} "
            "(supported: .yaml, .yml, .md)"
        )

    def _load_yaml(self, path: Path) -> Dict[str, Any]:
        with path.open("r", encoding="utf-8") as fp:
            return yaml.safe_load(fp) or {}

    def _load_markdown(self, path: Path) -> Dict[str, Any]:
        text = path.read_text(encoding="utf-8")
        match = re.match(r"^---\n(.*?)\n---\n?(.*)$", text, flags=re.DOTALL)
        if not match:
            return {"name": path.stem, "instructions_markdown": text.strip()}

        front_matter, body = match.groups()
        data = yaml.safe_load(front_matter) or {}
        if not isinstance(data, dict):
            raise ValueError(f"Markdown front matter must be a mapping: {path}")
        data["instructions_markdown"] = body.strip()
        data.setdefault("name", path.stem)
        return data


def default_skill_loader() -> SkillLoader:
    project_skills = Path.cwd() / "skills"
    env_skills = os.getenv("SPEC2SHIP_PROJECT_SKILLS_DIR", "").strip()

    base_dirs: List[Path] = []
    if env_skills:
        base_dirs.append(Path(env_skills).expanduser().resolve())
    if project_skills not in base_dirs:
        base_dirs.append(project_skills)

    return SkillLoader(base_dirs=base_dirs)
