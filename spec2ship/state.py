from typing import Any, Dict, List, Optional, TypedDict


class Spec2ShipState(TypedDict, total=False):
    requirement: str
    latest_user_message: str
    turn_index: int
    skill_name: str
    selected_skills: List[str]
    skill_scores: List[Dict[str, Any]]
    skill_selection_reason: str
    selected_model: str
    model_selection_reason: str
    intent: str
    intent_reason: str
    target_repo_path: str
    candidate_targets: List[Dict[str, Any]]
    selected_target: Dict[str, Any]
    target_resolution_reason: str
    current_phase: str
    analysis_result: Dict[str, Any]
    draft_operation: Dict[str, Any]
    approved_operation: Dict[str, Any]
    current_operation: Dict[str, Any]
    skill_config: Dict[str, Any]
    conversation_history: List[Dict[str, str]]
    requirement_analysis: str
    design_doc: str
    environment_setup_steps: List[str]
    environment_health_checks: List[str]
    environment_report: str
    approved: bool
    approval_comment: str
    implementation_plan: List[str]
    todos: List[Dict[str, Any]]
    execution_log: List[str]
    errors: List[str]
    final_report: Optional[str]
