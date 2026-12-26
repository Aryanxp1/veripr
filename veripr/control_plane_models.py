from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from .models import CheckLabel, EvidenceTier, FindingStatus, HumanDecision, RegressionVerificationStatus, VerificationState

DeviceScope = Literal[
    "devices:read",
    "jobs:read",
    "jobs:create",
    "runs:read",
    "runs:decide",
    "runs:apply",
    "notifications:read",
    "worker:execute",
]

DevicePlatform = Literal["windows", "android", "ios", "macos", "linux", "web"]

JobType = Literal[
    "review_local",
    "review_remote_pr",
    "verify_sandbox",
    "decision",
    "apply_patch",
]

JobStatus = Literal["queued", "dispatched", "running", "completed", "failed", "cancelled"]

ExecutionTarget = Literal["local_desktop", "remote_worker"]


class DeviceCapabilities(BaseModel):
    git: bool = False
    docker: bool = False
    trajectdb: bool = False
    future_agi: bool = False
    secret_store: str = ""
    platform: str = ""
    app_version: str = "0.3.1"


class PairingStartRequest(BaseModel):
    device_name: str = Field(..., min_length=1, max_length=120)
    platform: DevicePlatform = "android"
    requested_scopes: list[DeviceScope] = Field(
        default_factory=lambda: [
            "devices:read",
            "jobs:read",
            "jobs:create",
            "runs:read",
            "runs:decide",
            "notifications:read",
        ]
    )
    ttl_seconds: int = Field(default=600, ge=60, le=3600)


class PairingStartResponse(BaseModel):
    pairing_id: str
    pairing_code: str
    device_name: str
    platform: DevicePlatform
    requested_scopes: list[DeviceScope]
    expires_at: str
    qr_payload: dict[str, Any]


class PairingCompleteRequest(BaseModel):
    pairing_code: str = Field(..., min_length=4, max_length=32)
    pairing_id: str = Field(default="", max_length=64)
    capabilities: DeviceCapabilities = Field(default_factory=DeviceCapabilities)
    allowed_repos: list[str] = Field(default_factory=list)
    approval_public_key_pem: str = Field(default="", max_length=4096)
    approval_key_algorithm: str = Field(default="", max_length=32)
    approval_require_biometric: bool = False
    approval_key_label: str = Field(default="", max_length=120)


class DeviceRecord(BaseModel):
    device_id: str
    owner_id: str
    device_name: str
    platform: DevicePlatform
    scopes: list[DeviceScope] = Field(default_factory=list)
    capabilities: DeviceCapabilities = Field(default_factory=DeviceCapabilities)
    allowed_repos: list[str] = Field(default_factory=list)
    online: bool = False
    last_seen_at: str = ""
    created_at: str = ""
    revoked_at: str | None = None


class PairingCompleteResponse(BaseModel):
    device: DeviceRecord
    device_token: str
    cloud_url: str = ""


class JobCreateRequest(BaseModel):
    job_type: JobType
    execution_target: ExecutionTarget = "local_desktop"
    target_device_id: str | None = None
    repo_path: str | None = None
    pr_ref: str | None = None
    mode: Literal["auto", "workspace", "staged", "range", "commit", "scan"] = "auto"
    model: str | None = None
    run_id: str | None = None
    finding_id: str | None = None
    decision: Literal["approved", "rejected"] | None = None
    reason: str = Field(default="", max_length=1000)
    approval_token: str = Field(default="", max_length=256)
    idempotency_key: str = Field(default="", max_length=128)


class JobEvent(BaseModel):
    seq: int
    kind: str
    message: str
    created_at: str
    data: dict[str, Any] = Field(default_factory=dict)


class JobRecord(BaseModel):
    job_id: str
    owner_id: str
    job_type: JobType
    execution_target: ExecutionTarget
    target_device_id: str | None = None
    status: JobStatus = "queued"
    attempt_count: int = 0
    max_attempts: int = 3
    payload: dict[str, Any] = Field(default_factory=dict)
    result_run_id: str | None = None
    error: str = ""
    events: list[JobEvent] = Field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""


class SyncedObservationSummary(BaseModel):
    obs_id: str
    tool_name: str
    target: str
    summary: str
    excerpt: str = ""
    ok: bool = True


class SyncedFindingSummary(BaseModel):
    id: str
    path: str
    title: str
    content: str
    category: str = "bug"
    severity: str = "medium"
    rule_matched: str = "default.md"
    status: FindingStatus = "verified"
    check_label: CheckLabel = "unverified"
    turing_used: bool = False
    faithfulness_score: float = 0.0
    groundedness_score: float = 0.0
    start_line: int = 0
    end_line: int = 0
    existing_code: str = ""
    suggestion_code: str = ""
    patch_diff: str = ""
    patch_valid: bool | None = None
    citations: list[str] = Field(default_factory=list)
    human_decision: HumanDecision = "pending"
    sandbox_ran: bool = False
    sandbox_ok: bool = False
    sandbox_status: VerificationState = "unverified"
    sandbox_mode: str = "unverified"
    sandbox_summary: str = ""
    filter_reason: str = ""
    evidence_tier: EvidenceTier = "plausible_risk"
    confidence: float = 0.5
    calibrated_confidence: float | None = None
    regression_verification_status: RegressionVerificationStatus = "not_run"


class SyncedRunPayload(BaseModel):
    run_id: str
    owner_id: str = "local"
    device_id: str = ""
    repo_name: str
    target_label: str
    created_at: str
    model: str
    eval_engine: str = "local"
    trace_id: str = ""
    verified_count: int = 0
    quarantined_count: int = 0
    total_tokens: int = 0
    estimated_cost_usd: float = 0.0
    duration_ms: float = 0.0
    summary_markdown: str = ""
    findings: list[SyncedFindingSummary] = Field(default_factory=list)
    observations: list[SyncedObservationSummary] = Field(default_factory=list)


class PushTokenRegisterRequest(BaseModel):
    expo_push_token: str = Field(..., min_length=8, max_length=256)
    platform: Literal["android", "ios"] = "android"
    device_id: str | None = None


class PushTokenRecord(BaseModel):
    token_id: str
    owner_id: str
    device_id: str | None = None
    platform: Literal["android", "ios"]
    expo_push_token: str
    created_at: str


class NotificationRecord(BaseModel):
    notification_id: str
    owner_id: str
    kind: str
    title: str
    body: str
    run_id: str | None = None
    job_id: str | None = None
    read: bool = False
    push_sent: bool = False
    created_at: str = ""


class DependencyCheckItem(BaseModel):
    id: str
    name: str
    ok: bool
    required: bool = True
    version: str = ""
    detail: str = ""
    fix_hint: str = ""


class DesktopDependenciesReport(BaseModel):
    setup_completed: bool = False
    provider_preset: str = ""
    model: str = ""
    base_url: str = ""
    allowed_repos: list[str] = Field(default_factory=list)
    secret_store_backend: str = ""
    configured_secrets: list[str] = Field(default_factory=list)
    dependencies: list[DependencyCheckItem] = Field(default_factory=list)
    cloud_bridge: dict[str, Any] = Field(default_factory=dict)


class DesktopSetupRequest(BaseModel):
    provider_preset: str = ""
    model: str = ""
    base_url: str = ""
    api_key: str | None = None
    fi_api_key: str | None = None
    fi_secret_key: str | None = None
    github_token: str | None = None
    allowed_repos: list[str] | None = None


class DesktopPairRequest(BaseModel):
    cloud_url: str = Field(..., min_length=8, max_length=512)
    pairing_code: str = Field(..., min_length=4, max_length=32)


class AllowedReposUpdateRequest(BaseModel):
    allowed_repos: list[str] = Field(default_factory=list)


class WsHelloFrame(BaseModel):
    type: Literal["hello"] = "hello"
    device_id: str
    capabilities: DeviceCapabilities = Field(default_factory=DeviceCapabilities)
    allowed_repos: list[str] = Field(default_factory=list)


class WsHeartbeatFrame(BaseModel):
    type: Literal["heartbeat"] = "heartbeat"
    device_id: str
    capabilities: DeviceCapabilities = Field(default_factory=DeviceCapabilities)
    allowed_repos: list[str] = Field(default_factory=list)


class WsJobDispatchFrame(BaseModel):
    type: Literal["job_dispatch"] = "job_dispatch"
    job_id: str
    job_type: JobType
    attempt: int = 1
    dispatch_token: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)


class WsJobProgressFrame(BaseModel):
    type: Literal["job_progress"] = "job_progress"
    job_id: str
    job_type: JobType | None = None
    attempt: int | None = None
    dispatch_token: str = ""
    event_id: str = ""
    kind: str = "step"
    message: str
    data: dict[str, Any] = Field(default_factory=dict)


class WsJobResultFrame(BaseModel):
    type: Literal["job_result"] = "job_result"
    job_id: str
    job_type: JobType | None = None
    attempt: int | None = None
    dispatch_token: str = ""
    ok: bool = True
    message: str = ""
    synced_run: SyncedRunPayload | None = None
    data: dict[str, Any] = Field(default_factory=dict)


class WsJobErrorFrame(BaseModel):
    type: Literal["job_error"] = "job_error"
    job_id: str
    job_type: JobType | None = None
    attempt: int | None = None
    dispatch_token: str = ""
    error: str
    code: str = "execution_error"


class WsJobCancelFrame(BaseModel):
    type: Literal["job_cancel"] = "job_cancel"
    job_id: str
