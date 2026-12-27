from __future__ import annotations

import hashlib
from typing import Any, Literal
from pydantic import BaseModel, Field


class DiffLine(BaseModel):
    kind: Literal["context", "added", "deleted"]
    old_line: int | None = None
    new_line: int | None = None
    content: str


class Hunk(BaseModel):
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    header: str = ""
    lines: list[DiffLine] = Field(default_factory=list)


class DiffFile(BaseModel):
    old_path: str
    new_path: str
    status: Literal["modified", "added", "deleted", "renamed"] = "modified"
    raw_diff: str = ""
    hunks: list[Hunk] = Field(default_factory=list)
    new_content: str = ""
    old_content: str = ""
    is_binary: bool = False

    @property
    def display_path(self) -> str:
        return self.new_path if self.new_path and self.new_path != "/dev/null" else self.old_path


class ObservationRecord(BaseModel):
    obs_id: str
    tool_name: str
    target: str
    summary: str
    excerpt: str = ""
    ok: bool = True
    error_class: str = ""


class AnchorResult(BaseModel):
    anchored: bool = False
    anchor_side: Literal["new_hunk", "new_file", "old_hunk", "relocated", "none"] = "none"
    resolved_path: str = ""
    start_line: int = 0
    end_line: int = 0
    relocated: bool = False
    relocation_retried: bool = False
    reason: str = ""


VerificationState = Literal["verified", "partially_verified", "unverified", "unavailable", "failed"]
CheckLabel = Literal["turing", "local fallback", "unverified"]


class EvalVerdict(BaseModel):
    faithfulness_score: float = 0.0
    groundedness_score: float = 0.0
    contradiction_score: float = 0.0
    citation_valid: bool = False
    engine: str = "local"
    passed: bool = False
    verification_status: VerificationState = "failed"
    check_label: CheckLabel = "unverified"
    turing_used: bool = False
    fallback_reason: str = ""
    reasons: list[str] = Field(default_factory=list)
    details: dict[str, Any] = Field(default_factory=dict)


class SandboxVerificationResult(BaseModel):
    ran: bool = False
    ok: bool = False
    verification_status: VerificationState = "unverified"
    sandbox_mode: Literal["docker", "unverified", "disabled_public"] = "unverified"
    docker_image: str = ""
    checks_run: list[str] = Field(default_factory=list)
    checks_skipped: list[str] = Field(default_factory=list)
    command: str = ""
    exit_code: int = 0
    output: str = ""
    summary: str = ""
    duration_ms: float = 0.0


FindingStatus = Literal[
    "verified",
    "quarantined_ungrounded",
    "quarantined_citation",
    "quarantined_fact_check",
    "quarantined_eval",
    "suppressed_memory",
]

HumanDecision = Literal["pending", "approved", "rejected", "applied"]

ApprovalSource = Literal[
    "none",
    "studio_ui",
    "desktop_ui",
    "cloud_ui",
    "mcp_agent",
    "legacy",
]

TRUSTED_HUMAN_APPROVAL_SOURCES = frozenset({"studio_ui", "desktop_ui", "cloud_ui"})


def compute_finding_patch_hash(path: str, patch_diff: str) -> str:
    """Compute canonical SHA-256 binding a target path to its exact unified patch diff."""
    payload = f"{(path or '').strip()}\0{patch_diff or ''}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def compute_patch_hash(finding: "Finding") -> str:
    """Compute canonical SHA-256 for a Finding's resolved target path and exact patch diff."""
    resolved = finding.anchor.resolved_path or finding.path
    return compute_finding_patch_hash(resolved, finding.patch_diff)


class PatchOverrideAudit(BaseModel):
    used: bool = False
    reason: str = ""
    actor: str = ""
    timestamp: str = ""
    sandbox_status_at_override: str = ""


EvidenceTier = Literal["reproduced_regression", "confirmed_bug", "plausible_risk", "speculative"]
RegressionVerificationStatus = Literal[
    "reproduced_fail_to_pass",
    "failed_on_buggy_only",
    "passed_on_buggy",
    "rejected_unsafe_patch",
    "unsupported",
    "unavailable",
    "not_run",
]


class ApprovalProofPayload(BaseModel):
    proof_type: Literal["webauthn", "device_key"]
    credential_id: str = Field(..., min_length=1, max_length=256)
    signature_b64: str = Field(..., min_length=1, max_length=4096)
    authenticator_data_b64: str = Field(default="", max_length=4096)
    client_data_json_b64: str = Field(default="", max_length=4096)
    user_presence_confirmed: bool = False
    confirmation_method: Literal["biometric", "hardware_key", ""] = ""


class Finding(BaseModel):
    id: str
    path: str
    title: str
    content: str
    category: Literal[
        "bug",
        "security",
        "performance",
        "maintainability",
        "test",
        "style",
        "documentation",
        "other",
    ] = "bug"
    severity: Literal["critical", "high", "medium", "low"] = "medium"
    rule_matched: str = "default.md"
    existing_code: str = ""
    suggestion_code: str = ""
    patch_diff: str = ""
    patch_valid: bool | None = None
    patch_verification_status: VerificationState = "unavailable"
    citations: list[str] = Field(default_factory=list)
    anchor: AnchorResult = Field(default_factory=AnchorResult)
    eval_verdict: EvalVerdict = Field(default_factory=EvalVerdict)
    status: FindingStatus = "verified"
    human_decision: HumanDecision = "pending"
    human_decision_source: ApprovalSource = "none"
    human_decision_actor: str = ""
    human_decision_at: str = ""
    human_decision_reason: str = ""
    approved_patch_hash: str = ""
    approval_credential_id: str = ""
    approval_proof_type: str = ""
    evidence_tier: EvidenceTier = "plausible_risk"
    confidence: float = 0.5
    calibrated_confidence: float | None = None
    behavioral_contract: str = ""
    regression_test_code: str = ""
    regression_verification_status: RegressionVerificationStatus = "not_run"
    regression_verification_detail: str = ""
    agent_recommended_decision: Literal["none", "approved", "rejected"] = "none"
    agent_recommendation_reason: str = ""
    filter_reason: str = ""
    sandbox_verification: SandboxVerificationResult | None = None
    patch_override_audit: PatchOverrideAudit | None = None


class TraceSpanSummary(BaseModel):
    trace_id: str
    span_id: str
    parent_span_id: str | None = None
    name: str
    start_ns: int
    end_ns: int
    duration_ms: float
    status: str = "OK"
    attributes: dict[str, Any] = Field(default_factory=dict)


class ReviewMetrics(BaseModel):
    files_changed: int = 0
    rules_applied: int = 0
    total_candidates: int = 0
    verified_count: int = 0
    quarantined_ungrounded: int = 0
    quarantined_citation: int = 0
    quarantined_fact_check: int = 0
    quarantined_eval: int = 0
    suppressed_memory: int = 0
    avg_faithfulness: float = 0.0
    avg_groundedness: float = 0.0
    turing_eval_count: int = 0
    local_fallback_eval_count: int = 0
    unavailable_eval_count: int = 0
    llm_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_prompt_tokens: int = 0
    cache_prefix_breaks: int = 0
    prompt_cache_hit_ratio: float = 0.0
    total_tokens: int = 0
    estimated_cost_usd: float = 0.0
    duration_ms: float = 0.0


class TrajectoryStepCheckpoint(BaseModel):
    step_index: int
    kind: str
    name: str
    label: str
    obs_count: int = 0
    candidate_count: int = 0
    messages_snapshot: list[dict[str, Any]] = Field(default_factory=list)
    tokens: int = 0
    duration_ms: float = 0.0
    status: str = "OK"
    attributes: dict[str, Any] = Field(default_factory=dict)


class ReviewRun(BaseModel):
    run_id: str
    owner_id: str = "local"
    repo_path: str
    target_label: str
    created_at: str
    model: str
    eval_engine: str = "local"
    fact_check_status: Literal["verified", "skipped", "unavailable"] = "skipped"
    trace_id: str = ""
    parent_run_id: str | None = None
    branch_name: str = "main"
    branch_from_step: int | None = None
    branch_rule_override: str | None = None
    branch_prompt_override: str | None = None
    trajectdb_synced: bool = False
    trajectdb_error: str = ""
    rules_matched: dict[str, str] = Field(default_factory=dict)
    diff_files: list[DiffFile] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)
    observations: list[ObservationRecord] = Field(default_factory=list)
    spans: list[TraceSpanSummary] = Field(default_factory=list)
    checkpoints: list[TrajectoryStepCheckpoint] = Field(default_factory=list)
    summary_markdown: str = ""
    summary_citations_valid: bool = True
    warnings: list[str] = Field(default_factory=list)
    metrics: ReviewMetrics = Field(default_factory=ReviewMetrics)
