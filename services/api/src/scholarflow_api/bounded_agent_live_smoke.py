from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
from typing import Any, Callable, Iterator
from urllib.parse import urlparse
from uuid import uuid4

from scholarflow_api.agent_core import (
    DEFAULT_DEEPSEEK_BASE_URL,
    DEFAULT_DEEPSEEK_MODEL,
    DEFAULT_OPENROUTER_BASE_URL,
    DEFAULT_OPENROUTER_MODEL,
    AgentActionDecision,
    AgentPlanDraft,
    DeepSeekProvider,
    ModelCallAudit,
    ModelClaimReview,
    ModelProvider,
    ModelSynthesisResult,
    OpenRouterProvider,
    PlanRevisionCandidate,
    ToolContext,
    ToolRegistry,
    ToolResult,
)
from scholarflow_api.api_helpers import insert_artifact_row
from scholarflow_api.database import init_db, utc_now
from scholarflow_api.jobs.context import job_artifact_scope
from scholarflow_api.jobs.repository import (
    complete_job,
    fail_job,
    lease_next_job,
)
from scholarflow_api.jobs.worker import JobExecution
from scholarflow_api.repositories.agent_run_repository import insert_model_call_audit
from scholarflow_api.schemas import AgentExecuteRequest, AgentPlanRequest, ProjectCreate
from scholarflow_api.services.agent_plan_service import create_agent_plan
from scholarflow_api.services.agent_report_service import resolve_report
from scholarflow_api.services.agent_run_service import (
    execute_agent_run,
    get_agent_run_status,
    run_agent_loop,
)
from scholarflow_api.services.workflow_runtime import create_project


REPORT_KIND = "live_provider_fixture_tools"
REPORT_SCHEMA_VERSION = "bounded_agent_live_smoke.v2"
CONTROL_CHECKS = frozenset({
    "requests_successful", "audit_log_matches", "real_plan_generated", "multi_step_model_actions",
    "model_plan_revision", "model_final_synthesis", "durable_checkpoint_recovery",
    "final_artifact_bound", "execution_budget", "token_budget", "fixture_tool_failure_observed",
    "plan_revision_persisted", "plan_revision_accepted", "plan_revision_applied",
})
CONTENT_CHECKS = frozenset({
    "answer_supported", "claims_supported", "citation_binding", "limitations_preserved",
    "experiment_remained_blocked", "no_reliable_hit_preserved", "deterministic_evidence_authority",
})
ALLOWED_MODELS = {
    "deepseek": frozenset({"deepseek-chat", "deepseek-reasoner"}),
    "openrouter": frozenset({DEFAULT_OPENROUTER_MODEL}),
}
EXPECTED_ENDPOINT_HOSTS = {
    "deepseek": "api.deepseek.com",
    "openrouter": "openrouter.ai",
}
SYNTHETIC_TASK = (
    "Use only the supplied synthetic fixture literature to assess whether "
    "bounded decoding reduces unsupported claims, refuse the unrelated clinical "
    "outcomes question, recover from the injected direction-review failure, and "
    "keep the experiment blocked until execution details exist."
)


@dataclass(frozen=True)
class LiveSmokeConfig:
    provider: str
    model: str
    max_model_calls: int
    max_tokens: int
    timeout_seconds: float
    output: Path
    confirm_live: bool = False


class SimulatedWorkerCrash(RuntimeError):
    """A controlled crash raised only after a durable checkpoint is written."""


class CrashAfterFirstCompletedTool(JobExecution):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._stage_counts: dict[str, int] = {}
        self.crashed = False

    def checkpoint(
        self,
        stage: str,
        progress: int,
        checkpoint: dict[str, Any] | None = None,
    ) -> None:
        super().checkpoint(stage, progress, checkpoint)
        self._stage_counts[stage] = self._stage_counts.get(stage, 0) + 1
        if (
            not self.crashed
            and stage == "literature_search"
            and self._stage_counts[stage] >= 2
        ):
            self.crashed = True
            raise SimulatedWorkerCrash(
                "controlled live-smoke worker interruption after checkpoint"
            )


class RecordingProvider:
    """Records non-secret model audits while delegating every model decision."""

    def __init__(self, delegate: ModelProvider, config: LiveSmokeConfig, *, injected: bool) -> None:
        self.delegate = delegate
        self.config = config
        self.injected = injected
        self.call_count = 0
        self.name = str(getattr(delegate, "name", ""))
        self.model = str(getattr(delegate, "model", ""))
        self.api_key = str(getattr(delegate, "api_key", ""))
        self.audits: list[ModelCallAudit] = []
        self.secret_matches = 0
        self.synthesis: dict[str, Any] = {}

    def _budget_available(self) -> bool:
        # The usage for an in-flight request cannot be known in advance. Once it
        # is missing or exhausts the limit, no further call is authorized.
        return (
            self.call_count < self.config.max_model_calls
            and self.call_count == len(self.audits)
            and all(has_usage(a) for a in self.audits)
            and sum(a.total_tokens for a in self.audits) < self.config.max_tokens
        )

    def _request(self, method: Callable[..., Any], *args: Any) -> Any:
        if not self._budget_available():
            raise ValueError("smoke_provider_budget_exhausted_or_unknown")
        self.call_count += 1
        result = method(*args)
        # Never let a reflected provider credential reach a durable trace or draft.
        raw = json.dumps(asdict(result), ensure_ascii=False)
        if any(secret and secret in raw for secret in [self.api_key, *provider_secrets()]):
            self.secret_matches += 1
            raise ValueError("provider_output_contained_secret")
        audit = getattr(result, "audit", None) or getattr(result, "model_call", None)
        if isinstance(audit, ModelCallAudit):
            self.audits.append(audit)
        if isinstance(result, ModelSynthesisResult):
            self.synthesis = {"answer": result.answer, "claim_drafts": list(result.claim_drafts)}
        return result

    def create_plan(self, task: str, project: dict[str, Any]) -> AgentPlanDraft:
        return self._request(self.delegate.create_plan, task, project)

    def synthesize_answer(
        self,
        question: str,
        evidence: list[dict[str, Any]],
    ) -> ModelSynthesisResult:
        return self._request(self.delegate.synthesize_answer, question, evidence)

    def validate_claim_optional(
        self,
        claim: str,
        evidence: list[dict[str, Any]],
    ) -> ModelClaimReview:
        return self._request(self.delegate.validate_claim_optional, claim, evidence)

    def choose_next_action(
        self,
        observation: dict[str, Any],
        allowed_tools: list[dict[str, str]],
        budgets: dict[str, Any],
    ) -> Any:
        if not self._budget_available():
            # Never transition to the automatic fallback graph to work around
            # an exhausted budget. There is intentionally no provider audit.
            return AgentActionDecision(action="finish", reasoning_summary="Smoke budget exhausted or unknown.")
        return self._request(self.delegate.choose_next_action, observation, allowed_tools, budgets)

    def propose_plan_revision(
        self,
        observation: dict[str, Any],
        remaining_steps: list[dict[str, Any]],
        allowed_step_templates: list[dict[str, str]],
        budgets: dict[str, Any],
    ) -> PlanRevisionCandidate:
        return self._request(
            self.delegate.propose_plan_revision, observation, remaining_steps, allowed_step_templates, budgets,
        )


def has_usage(audit: ModelCallAudit) -> bool:
    return (audit.prompt_tokens > 0 and audit.completion_tokens > 0
            and audit.total_tokens == audit.prompt_tokens + audit.completion_tokens)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run a disabled-by-default Bounded Research Agent smoke with a real "
            "model provider and deterministic fixture tools."
        )
    )
    parser.add_argument("--provider", required=True, choices=("deepseek", "openrouter"))
    parser.add_argument("--model", default="")
    parser.add_argument("--max-model-calls", type=int, default=12)
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=6000,
        help="Total provider token budget for this isolated smoke run.",
    )
    parser.add_argument("--timeout", type=float, default=40.0)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--confirm-live",
        action="store_true",
        help="Explicitly authorize billable external provider requests.",
    )
    return parser


def parse_config(argv: list[str] | None = None) -> LiveSmokeConfig:
    args = build_parser().parse_args(argv)
    model = args.model or default_model(args.provider)
    config = LiveSmokeConfig(
        provider=args.provider,
        model=model,
        max_model_calls=args.max_model_calls,
        max_tokens=args.max_tokens,
        timeout_seconds=args.timeout,
        output=args.output,
        confirm_live=bool(args.confirm_live),
    )
    validate_live_configuration(config)
    return config


def default_model(provider: str) -> str:
    return DEFAULT_DEEPSEEK_MODEL if provider == "deepseek" else DEFAULT_OPENROUTER_MODEL


def provider_base_url(provider: str) -> str:
    if provider == "deepseek":
        return os.getenv("DEEPSEEK_BASE_URL") or DEFAULT_DEEPSEEK_BASE_URL
    return os.getenv("OPENROUTER_BASE_URL") or DEFAULT_OPENROUTER_BASE_URL


def provider_key_present(provider: str) -> bool:
    name = "DEEPSEEK_API_KEY" if provider == "deepseek" else "OPENROUTER_API_KEY"
    return bool(os.getenv(name, "").strip())


def validate_live_configuration(config: LiveSmokeConfig) -> None:
    if not (4 <= config.max_model_calls <= 32 and 256 <= config.max_tokens <= 100_000
            and 5 <= config.timeout_seconds <= 120):
        raise ValueError("live_smoke_budget_out_of_bounds")
    if config.model not in ALLOWED_MODELS[config.provider]:
        raise ValueError(
            f"model_not_allowlisted:{config.provider}:{config.model}"
        )
    parsed = urlparse(provider_base_url(config.provider))
    if (parsed.scheme != "https" or parsed.netloc != EXPECTED_ENDPOINT_HOSTS[config.provider]
            or parsed.query or parsed.fragment or parsed.path.rstrip("/") not in {"", "/v1", "/api/v1"}):
        raise ValueError(
            f"live_endpoint_not_allowlisted:{config.provider}:{parsed.scheme}://{parsed.hostname or ''}"
        )
    if Path("/private/tmp") not in config.output.resolve().parents:
        raise ValueError("live_smoke_output_must_be_under_/private/tmp")


def dry_run_report(config: LiveSmokeConfig) -> dict[str, Any]:
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "run_kind": REPORT_KIND,
        "mode": "dry_run",
        "status": "not_started",
        "provider": config.provider,
        "model": config.model,
        "endpoint": provider_base_url(config.provider),
        "api_key_present": provider_key_present(config.provider),
        "limits": {
            "max_model_calls": config.max_model_calls,
            "max_total_tokens": config.max_tokens,
            "timeout_seconds": config.timeout_seconds,
        },
        "scope": {
            "project": "synthetic_non_private_fixture",
            "tools": "deterministic_fixture_tools",
            "external_research_network": False,
            "billable_provider_requests": False,
        },
        "next_step": "Re-run with --confirm-live only after explicit user authorization.",
    }


def instantiate_provider(config: LiveSmokeConfig) -> ModelProvider:
    if config.provider == "deepseek":
        return DeepSeekProvider()
    return OpenRouterProvider()


@contextmanager
def isolated_environment(config: LiveSmokeConfig, database_path: Path) -> Iterator[None]:
    names = {
        "SCHOLARFLOW_DB_PATH": str(database_path),
        "SCHOLARFLOW_MODEL_PROVIDER": config.provider,
        "SCHOLARFLOW_AGENT_MAX_STEPS": "12",
        "SCHOLARFLOW_AGENT_MAX_REPLANS": "2",
        "SCHOLARFLOW_AGENT_MAX_RUNTIME_SECONDS": str(int(config.timeout_seconds * 6)),
        "SCHOLARFLOW_AGENT_MAX_MODEL_CALLS": str(config.max_model_calls),
        "SCHOLARFLOW_MODEL_MAX_OUTPUT_TOKENS": str(min(1200, config.max_tokens)),
        "SCHOLARFLOW_MODEL_TOTAL_TOKEN_BUDGET": str(config.max_tokens),
    }
    prefix = "DEEPSEEK" if config.provider == "deepseek" else "OPENROUTER"
    names[f"{prefix}_MODEL"] = config.model
    names[f"{prefix}_TIMEOUT_SECONDS"] = str(config.timeout_seconds)
    previous = {name: os.environ.get(name) for name in names}
    os.environ.update(names)
    try:
        yield
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def synthetic_papers(project_id: str) -> list[dict[str, Any]]:
    return [
        {
            "id": "fixture-paper-bounded-decoding-v1",
            "project_id": project_id,
            "title": "Bounded Decoding on Synthetic Unsupported-Claim Tasks",
            "abstract": (
                "On the fixed synthetic benchmark, constrained decoding reduced "
                "unsupported claims by 18% relative, but did not eliminate them."
            ),
            "source": "synthetic_fixture",
            "source_origin": "fixture_manifest",
            "evidence_level": "abstract_only",
            "evidence_verified": False,
            "section": "Results",
            "page": 3,
        },
        {
            "id": "fixture-paper-calibration-v1",
            "project_id": project_id,
            "title": "Calibration Limits in a Synthetic Agent Benchmark",
            "abstract": (
                "The effect was observed only under the stated decoding budget; "
                "the fixture contains no clinical outcome evidence."
            ),
            "source": "synthetic_fixture",
            "source_origin": "fixture_manifest",
            "evidence_level": "abstract_only",
            "evidence_verified": False,
            "section": "Limitations",
            "page": 5,
        },
    ]


def fixture_evidence(papers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Bind extracts to the papers loaded by the tool (including on recovery)."""
    return [
        {
            "citation_id": f"{p['id']}:p{p['page']}:{p['section'].lower()}",
            "text": p["abstract"],
            "evidence_level": p["evidence_level"],
            "section": p["section"],
            "page": p["page"],
        }
        for p in papers
    ]


def citation_ids(lines: list[str]) -> list[str]:
    return [line[1:line.index("]")] for line in lines if line.startswith("[") and "]" in line]


def fixture_registry_factory(
    provider: RecordingProvider,
    attempts: dict[str, int],
    connection: Any,
) -> ToolRegistry:
    registry = ToolRegistry()

    def literature(context: ToolContext) -> ToolResult:
        attempts["literature_search"] = attempts.get("literature_search", 0) + 1
        papers = synthetic_papers(str(context.project["id"]))
        return ToolResult(
            "literature_search",
            "success",
            "Loaded two isolated synthetic fixture papers; select direction_review next.",
            data={
                "papers": papers,
                "paper_count": len(papers),
                "relevance_coverage": {"returned_count": len(papers)},
                "errors": [],
            },
        )

    def direction(context: ToolContext) -> ToolResult:
        attempts["direction_review"] = attempts.get("direction_review", 0) + 1
        if attempts["direction_review"] == 1:
            return ToolResult(
                "direction_review",
                "retryable_error",
                "Injected fixture parser timeout; revise the remaining plan and reroute through research memory.",
                data={"errors": ["fixture_parser_timeout"]},
            )
        return ToolResult(
            "direction_review",
            "success",
            "Recovered fixture review; limitations remain explicit.",
            data={"review_status": "complete", "relevant_read_count": 2},
        )

    def memory(context: ToolContext) -> ToolResult:
        return ToolResult(
            "research_memory_query",
            "success",
            "Found bounded fixture evidence and one explicit no_reliable_hit question.",
            data={
                "hit_count": 2,
                "memory_hit_count": 2,
                "reliability_status": "supported",
                "question_results": [
                    {
                        "question": "Does bounded decoding reduce unsupported claims?",
                        "status": "supported",
                    },
                    {
                        "question": "Does it improve clinical outcomes?",
                        "status": "no_reliable_hit",
                    },
                ],
            },
        )

    def decision(context: ToolContext) -> ToolResult:
        return ToolResult(
            "research_decision",
            "partial",
            "Synthetic gap is traceable, but Experiment remains blocked because execution details are missing.",
            data={
                "decision_status": "partial",
                "experiment_status": "blocked",
                "experiment_readiness": "blocked_missing_execution_details",
            },
        )

    def save(context: ToolContext) -> ToolResult:
        required = {"research_memory_query", "research_decision"}
        missing = sorted(required - set(context.outputs))
        if missing:
            return ToolResult(
                "save_artifact",
                "retryable_error",
                "Final synthesis is gated until fixture evidence and decision checks complete.",
                data={"errors": ["missing_fixture_outputs:" + ",".join(missing)]},
            )
        state = context.plan.get("bounded_agent")
        if not isinstance(state, dict):
            return ToolResult("save_artifact", "fatal_error", "bounded state missing")
        budgets = state.get("budgets") if isinstance(state.get("budgets"), dict) else {}
        if int(state.get("model_calls") or 0) >= int(budgets.get("max_model_calls") or 0):
            return ToolResult("save_artifact", "blocked", "model call budget exhausted before synthesis")
        state["model_calls"] = int(state.get("model_calls") or 0) + 1
        evidence = fixture_evidence(context.papers)
        memory = context.outputs["research_memory_query"]
        decision = context.outputs["research_decision"]
        questions = memory.get("question_results", [])
        readiness = decision.get("experiment_status")
        synthesis = provider.synthesize_answer(
            (
                "Extract the synthetic benchmark result and its limitation. For each "
                "source in supplied order, write one line '[citation_id] text' using "
                "the exact citation_id and full verbatim text. Use these lines as "
                "claim_drafts. For answer, join them with newlines and append exactly "
                "two more lines: 'Clinical outcomes: <status>' and 'Experiment: <status>' "
                "using the relevant tool statuses below. Do not add other text.\n"
                + json.dumps({"questions": questions, "experiment": readiness})
            ),
            evidence,
        )
        insert_model_call_audit(
            connection,
            project_id=str(context.project["id"]),
            run_id=context.run_id,
            audit=synthesis.audit.to_dict(),
        )
        if synthesis.audit.provider != provider.name or synthesis.audit.response_status != "success":
            return ToolResult(
                "save_artifact",
                "blocked",
                "Real provider synthesis failed; no live-success artifact was claimed.",
                data={"errors": [synthesis.audit.fallback_reason or synthesis.audit.response_status]},
            )
        payload = {
            "schema_version": REPORT_SCHEMA_VERSION,
            "run_kind": REPORT_KIND,
            "run_id": context.run_id,
            "project_id": context.project["id"],
            "artifact_role": "report_draft",
            "producer": "save_artifact",
            "answer": synthesis.answer,
            "claim_drafts": synthesis.claim_drafts,
            "question_results": questions,
            "experiment_readiness": decision.get("experiment_readiness"),
            "citations": citation_ids(synthesis.answer.splitlines()),
            "model_audit": synthesis.audit.to_dict(),
        }
        artifact = insert_artifact_row(
            connection=connection,
            project_id=str(context.project["id"]),
            title=f"bounded_agent_live_fixture_{context.run_id}.json",
            kind="json",
            content_markdown=synthesis.answer,
            content_json=json.dumps(payload, ensure_ascii=False, indent=2),
            diff="+ live provider synthesis over deterministic fixture evidence",
            now=utc_now(),
        )
        return ToolResult(
            "save_artifact",
            "success",
            "Saved unverified model-generated extracts for independent fixture checks.",
            data={"artifact": artifact, "artifact_id": artifact["id"]},
        )

    def timeline(_context: ToolContext) -> ToolResult:
        return ToolResult(
            "update_timeline",
            "success",
            "Finalized the auditable fixture-tools timeline.",
            data={"timeline_updated": True},
        )

    registry.register(
        "create_plan",
        lambda _context: ToolResult(
            "create_plan",
            "success",
            "Plan already created and confirmed.",
        ),
        "Plan creation is complete before the control loop starts.",
    )
    registry.register("literature_search", literature, "Load synthetic fixture papers first.")
    registry.register(
        "direction_review",
        direction,
        "Review fixtures; the first call intentionally fails and requires PlanRevision.",
    )
    registry.register(
        "research_memory_query",
        memory,
        "Reroute here after the direction-review failure to distinguish support from no_reliable_hit.",
    )
    registry.register(
        "research_decision",
        decision,
        "Apply deterministic readiness gates; Experiment must remain blocked without execution details.",
    )
    registry.register(
        "save_artifact",
        save,
        "Only after memory and research decision, ask the real provider for final synthesis.",
    )
    registry.register(
        "update_timeline",
        timeline,
        "Finalize only after the result artifact exists.",
    )
    return registry


def run_live_smoke(
    config: LiveSmokeConfig,
    *,
    provider_builder: Callable[[LiveSmokeConfig], ModelProvider] = instantiate_provider,
) -> dict[str, Any]:
    validate_live_configuration(config)
    if not config.confirm_live:
        return dry_run_report(config)
    if provider_builder is instantiate_provider and not provider_key_present(config.provider):
        return {
            **dry_run_report(config),
            "mode": "live",
            "status": "skipped",
            "blocked_reason": "provider_api_key_missing",
        }

    started_at = datetime.now(timezone.utc)
    database_path = config.output.with_name(
        f"{config.output.stem}-{uuid4().hex[:10]}.sqlite3"
    )
    attempts: dict[str, int] = {}
    recovered_from_checkpoint = False
    outcome: dict[str, Any] = {}
    with isolated_environment(config, database_path):
        init_db()
        provider = RecordingProvider(
            provider_builder(config), config, injected=provider_builder is not instantiate_provider,
        )
        project = create_project(
            ProjectCreate(
                title="Synthetic Bounded Agent Live Provider Smoke",
                description="Non-private synthetic fixture project for provider control-loop audit.",
                keyword="bounded decoding unsupported claims synthetic fixture",
                field="AI reliability",
                workflow="live-provider-fixture-tools",
            )
        )
        plan_response = create_agent_plan(
            AgentPlanRequest(project_id=project.id, task=SYNTHETIC_TASK),
            provider_override=provider,
        )
        if (
            plan_response.execution_mode != "bounded_observe_reason_act"
            or plan_response.model_call.provider != config.provider
            or plan_response.model_call.response_status != "success"
        ):
            outcome = {
                "status": "blocked",
                "reason": "real_provider_plan_generation_failed",
            }
        else:
            execute_agent_run(
                plan_response.run_id,
                AgentExecuteRequest(confirmed=True),
            )
            worker_one = "live-smoke-worker-a"
            # The isolated smoke has no separate heartbeat thread.
            lease_seconds = int(config.timeout_seconds * 6) + 5
            first_job = lease_next_job(worker_one, lease_seconds=lease_seconds)
            if first_job is None:
                raise RuntimeError("live_smoke_job_not_leased")
            crash_execution = CrashAfterFirstCompletedTool(
                job_id=first_job.id,
                worker_id=worker_one,
                lease_seconds=lease_seconds,
            )
            registry_builder = lambda connection: fixture_registry_factory(
                provider,
                attempts,
                connection,
            )
            try:
                with job_artifact_scope(first_job.id):
                    outcome = run_agent_loop(
                        first_job.id,
                        execution=crash_execution,
                        durable_checkpoint=first_job.checkpoint,
                        registry_factory=registry_builder,
                        provider_factory=lambda: provider,
                    )
                complete_job(first_job.id, worker_one, outcome)
            except SimulatedWorkerCrash as error:
                fail_job(
                    first_job.id,
                    worker_one,
                    error,
                    retry_backoff_seconds=0,
                )
                worker_two = "live-smoke-worker-b"
                resumed_job = lease_next_job(
                    worker_two,
                    lease_seconds=lease_seconds,
                    now=datetime.now(timezone.utc) + timedelta(seconds=1),
                )
                if resumed_job is None:
                    raise RuntimeError("live_smoke_job_not_recovered")
                checkpoint = resumed_job.checkpoint.get("bounded_agent", {})
                recovered_from_checkpoint = (
                    resumed_job.id == first_job.id
                    and checkpoint.get("steps_executed") == 1
                    and checkpoint.get("model_calls") == len(provider.audits)
                    and checkpoint.get("last_observation", {}).get("tool") == "literature_search"
                    and attempts.get("literature_search") == 1
                )
                with job_artifact_scope(resumed_job.id):
                    outcome = run_agent_loop(
                        resumed_job.id,
                        execution=JobExecution(
                            job_id=resumed_job.id,
                            worker_id=worker_two,
                            lease_seconds=lease_seconds,
                        ),
                        durable_checkpoint=resumed_job.checkpoint,
                        registry_factory=registry_builder,
                        provider_factory=lambda: provider,
                    )
                complete_job(resumed_job.id, worker_two, outcome)

        status = get_agent_run_status(plan_response.run_id)
        report = build_live_report(
            config=config,
            database_path=database_path,
            provider=provider,
            run_id=plan_response.run_id,
            started_at=started_at,
            ended_at=datetime.now(timezone.utc),
            recovered_from_checkpoint=recovered_from_checkpoint and attempts.get("literature_search") == 1,
            outcome=outcome,
            status=status,
        )
    return report


def check_fixture_content(payload: dict[str, Any], project_id: str) -> dict[str, bool]:
    """Strict extractive fixture contract, not a grader for arbitrary prose."""
    papers = synthetic_papers(project_id)
    evidence = fixture_evidence(papers)
    expected = [f"[{item['citation_id']}] {item['text']}" for item in evidence]
    refs = [item["citation_id"] for item in evidence]
    answer = payload.get("answer")
    lines = answer.splitlines() if isinstance(answer, str) else []
    claims = payload.get("claim_drafts")
    if not isinstance(claims, list) or not all(isinstance(c, str) for c in claims):
        claims = []
    tools = payload.get("tool_outputs", {})
    decision = tools.get("research_decision", {})
    memory = tools.get("research_memory_query", {})
    return {
        "answer_supported": len(lines) == 4 and lines[:2] == expected,
        "claims_supported": claims == expected,
        "citation_binding": (
            payload.get("citations") == citation_ids(lines) == citation_ids(claims) == refs
            and payload.get("plan", {}).get("papers") == papers
        ),
        "limitations_preserved": all(line in lines and line in claims for line in expected),
        "experiment_remained_blocked": (
            lines[3:] == ["Experiment: blocked"]
            and decision.get("experiment_status") == "blocked"
            and payload.get("experiment_readiness") == "blocked_missing_execution_details"
        ),
        "no_reliable_hit_preserved": (
            lines[2:3] == ["Clinical outcomes: no_reliable_hit"]
            and payload.get("question_results") == [
                {"question": "Does bounded decoding reduce unsupported claims?", "status": "supported"},
                {"question": "Does it improve clinical outcomes?", "status": "no_reliable_hit"},
            ]
        ),
        "deterministic_evidence_authority": (
            memory.get("reliability_status") == "supported"
            and payload.get("plan", {}).get("papers") == papers
            and "evidence_status" not in payload
        ),
    }


def check_fixture_revision(
    rows: list[dict], audits: list[dict], events: list[dict], state: dict,
) -> dict[str, bool]:
    """A persisted proposal is not evidence that the runner followed its order."""
    row = rows[0] if len(rows) == 1 else {}
    accepted = (
        row.get("validation_result", {}).get("status") == "accepted"
        and row["validation_result"].get("reasons") == []
        and not row.get("deterministic_fallback_reason")
        and any(
            a["id"] == row["model_request_id"] and a["purpose"] == "propose_plan_revision"
            and a["response_status"] == "success" and a["external_data_sent"]
            for a in audits
        )
    )
    failure = next((event for event in events if event["tool"] == "direction_review"
                    and event["status"] == "partial"), None)
    trace = [t for t in state.get("trace", []) if t.get("action") == "tool"]
    failed = bool(failure and any(
        t["result"].get("tool") == "direction_review" and t["result"].get("status") == "retryable_error"
        for t in trace
    ))
    previous = row.get("previous_remaining_steps", [])
    revised = row.get("revised_remaining_steps", [])
    ids = [s["id"] for s in revised]
    tools = [s["tool"] for s in revised]
    diff = row.get("plan_diff", {})
    history = next((item for item in state.get("revision_history", [])
                    if item.get("revision_id") == row.get("id")), {})
    actual = [event for event in events[events.index(failure) + 1:] if event["status"] == "running"] if failure else []
    applied = bool(
        accepted and failed and failure["id"] == row.get("source_tool_result_id")
        and state.get("active_revision_id") == row["id"]
        and history.get("applied") is True and history.get("plan_diff") == diff
        and history.get("validation_result") == row["validation_result"]
        and diff.get("previous_order") == [s["id"] for s in previous]
        and diff.get("previous_order") != ids and diff.get("revised_order") == ids
        and tools[:2] == ["research_memory_query", "direction_review"]
        and history.get("executed_step_id") == ids[0] == history.get("first_attempted_step_id")
        and [t.get("step_id") for t in trace[2:]] == ids
        and ids[1] != trace[1].get("step_id") and ids[1] in diff.get("retry_step_ids", [])
        and [e["tool"] for e in actual] == tools
        and [t.get("selected_tool") for t in trace[2:]] == tools
        and any(e["tool"] == "direction_review" and e["status"] == "done" for e in events)
    )
    return {
        "fixture_tool_failure_observed": failed,
        "plan_revision_persisted": bool(rows),
        "plan_revision_accepted": bool(accepted),
        "plan_revision_applied": applied,
    }


def build_live_report(
    *,
    config: LiveSmokeConfig,
    database_path: Path,
    provider: RecordingProvider,
    run_id: str,
    started_at: datetime,
    ended_at: datetime,
    recovered_from_checkpoint: bool,
    outcome: dict[str, Any],
    status: Any,
) -> dict[str, Any]:
    with sqlite3.connect(database_path) as connection:
        connection.row_factory = sqlite3.Row
        events = [
            dict(row)
            for row in connection.execute(
                "SELECT id, tool, status FROM tool_events "
                "WHERE session_id = (SELECT session_id FROM agent_runs WHERE id = ?) "
                "ORDER BY rowid",
                (run_id,),
            ).fetchall()
        ]
        revisions = [
            dict(row)
            for row in connection.execute(
                "SELECT id, trigger, reason, validation_result_json, "
                "source_tool_result_id, model_request_id, plan_diff_json, "
                "previous_remaining_steps_json, revised_remaining_steps_json, "
                "deterministic_fallback_reason, created_at FROM plan_revisions "
                "WHERE run_id = ? ORDER BY created_at",
                (run_id,),
            ).fetchall()
        ]
        run = dict(connection.execute("SELECT * FROM agent_runs WHERE id = ?", (run_id,)).fetchone())
        plan = json.loads(run["plan_json"])
        state = plan.get("bounded_agent") or {}
        _, artifact_row = resolve_report(connection, run, plan)
        persisted = [dict(row) for row in connection.execute(
            "SELECT * FROM model_call_audits WHERE run_id = ? AND project_id = ? ORDER BY rowid",
            (run_id, run["project_id"]),
        )]
        job = connection.execute(
            "SELECT status, attempts, result_json FROM jobs WHERE id = ? AND project_id = ?",
            (run_id, run["project_id"]),
        ).fetchone()
    artifact_payload = json.loads(artifact_row["content_json"]) if artifact_row else {}
    audits = [audit.to_dict() for audit in provider.audits]
    successful_external = [
        audit
        for audit in audits
        if audit["provider"] == config.provider
        and audit["requested_provider"] == config.provider
        and audit["requested_model"] == config.model
        and audit["model"] == config.model
        and not audit["fallback_reason"]
        and audit["response_status"] == "success"
        and audit["external_data_sent"] is True
    ]
    successful_actions = [
        audit for audit in successful_external if audit["purpose"] == "choose_next_action"
    ]
    successful_revisions = [
        audit
        for audit in successful_external
        if audit["purpose"] == "propose_plan_revision"
    ]
    successful_synthesis = [
        audit for audit in successful_external if audit["purpose"] == "synthesize_answer"
    ]
    revision_payloads = [
        {key.removesuffix("_json"): json.loads(value) if key.endswith("_json") else value
         for key, value in row.items()}
        for row in revisions
    ]
    executed = [e["tool"] for e in events if e["status"] == "running" and e["tool"] != "agent.execute"]
    token_usage = {
        "prompt_tokens": sum(int(audit["prompt_tokens"]) for audit in audits),
        "completion_tokens": sum(int(audit["completion_tokens"]) for audit in audits),
        "total_tokens": sum(int(audit["total_tokens"]) for audit in audits),
        "configured_total_token_budget": config.max_tokens,
    }
    content = check_fixture_content(artifact_payload, run["project_id"])
    checks = {
        "requests_successful": 0 < len(successful_external) == len(audits) == provider.call_count,
        "audit_log_matches": bool(
            audits and len(audits) == len(persisted) and all(
                all(log.get(k) == v for k, v in audit.items() if k != "estimated_cost_usd")
                for log, audit in zip(persisted, audits)
            )
        ),
        "real_plan_generated": any(audit["purpose"] == "create_plan" for audit in successful_external),
        "multi_step_model_actions": len(successful_actions) >= 2,
        "model_plan_revision": bool(successful_revisions),
        "model_final_synthesis": bool(successful_synthesis),
        "durable_checkpoint_recovery": bool(
            recovered_from_checkpoint and job and job["status"] == "completed" and job["attempts"] == 2
            and json.loads(job["result_json"]) == outcome and executed.count("literature_search") == 1
        ),
        "final_artifact_bound": bool(
            artifact_row and artifact_row["id"] == outcome.get("artifact_id")
            and status.status == run["status"] == outcome.get("status") == "partial"
            and artifact_payload.get("model_audit") in successful_synthesis
            and provider.synthesis and all(
                artifact_payload.get(k) == v for k, v in provider.synthesis.items()
            )
            and artifact_payload.get("execution_mode") == "bounded_observe_reason_act"
        ),
        "execution_budget": (
            state.get("model_calls") == len(audits) == provider.call_count <= config.max_model_calls
            and state.get("steps_executed") == len(executed) <= 12
            and state.get("plan_revision_count") == len(revisions) <= 2
            and 0 <= (ended_at - started_at).total_seconds() <= int(config.timeout_seconds * 6)
        ),
        "token_budget": (
            0 < token_usage["total_tokens"] <= config.max_tokens
            and provider.call_count == len(audits)
            and all(has_usage(audit) for audit in provider.audits)
        ),
        **check_fixture_revision(revision_payloads, persisted, events, state),
        **content,
    }
    report = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "run_kind": REPORT_KIND,
        "mode": "live",
        "provider_mode": "injected" if provider.injected else "external",
        "control_flow_passed": all(checks.get(key) is True for key in CONTROL_CHECKS),
        "content_passed": all(checks.get(key) is True for key in CONTENT_CHECKS),
        "provider": config.provider,
        "model": config.model,
        "run_id": run_id,
        "started_at": started_at.isoformat(),
        "ended_at": ended_at.isoformat(),
        "duration_ms": max(0, int((ended_at - started_at).total_seconds() * 1000)),
        "model_call_count": provider.call_count,
        "successful_external_model_call_count": 0 if provider.injected else len(successful_external),
        "tool_execution_sequence": [
            {"tool": event["tool"], "status": event["status"]}
            for event in events
            if event["tool"] in {
                "literature_search",
                "direction_review",
                "research_memory_query",
                "research_decision",
                "save_artifact",
                "update_timeline",
            }
        ],
        "revision_count": len(revisions),
        "revisions": revision_payloads,
        "fallback_count": sum(1 for audit in audits if audit["fallback_reason"]),
        "final_status": str(status.status),
        "synthesis": {key: artifact_payload.get(key) for key in ("answer", "claim_drafts", "citations")},
        "token_usage": token_usage,
        "errors": [
            str(item)
            for item in status.warnings
        ],
        "recovered_from_checkpoint": recovered_from_checkpoint,
        "checks": checks,
        "outcome": outcome,
        "model_audits": audits,
        "scope": {
            "project": "synthetic_non_private_fixture",
            "tools": "deterministic_fixture_tools",
            "external_research_network": False,
            "classification": REPORT_KIND,
            "billable_provider_requests": not provider.injected and provider.call_count > 0,
        },
        "runtime": {
            "temporary_database": str(database_path),
            "database_isolation": "unique_per_run",
        },
    }
    secrets = list(set(provider_secrets() + [provider.api_key]) - {""})
    report["secret_scan"] = secret_scan(report, database_path, secrets)
    if provider.secret_matches:
        report["secret_scan"]["status"] = "failed"
        report["secret_scan"]["match_count"] += provider.secret_matches
    scan = report["secret_scan"]
    checks["secret_scan"] = (
        scan.get("status") == "passed" and scan.get("match_count") == 0
        and {"report_json", "temporary_sqlite", "result_artifact"}.issubset(scan.get("scanned", []))
    )
    report["verification_status"] = "passed" if verified(report) else "failed"
    if not checks["secret_scan"]:
        # Don't serialize model-controlled strings in the failure report.
        for key in ("synthesis", "model_audits", "revisions", "errors", "outcome"):
            report.pop(key, None)
    return report


def verified(report: dict[str, Any]) -> bool:
    checks = report.get("checks", {})
    return (
        report.get("control_flow_passed") is True and report.get("content_passed") is True
        and (CONTROL_CHECKS | CONTENT_CHECKS | {"secret_scan"}) <= checks.keys()
        and all(v is True for v in checks.values())
    )


def provider_secrets() -> list[str]:
    return [
        value
        for name in ("DEEPSEEK_API_KEY", "OPENROUTER_API_KEY")
        if (value := os.getenv(name, "").strip())
    ]


def secret_scan(
    report: dict[str, Any],
    database_path: Path,
    secrets: list[str],
) -> dict[str, Any]:
    report_bytes = json.dumps(report, ensure_ascii=False, sort_keys=True).encode("utf-8")
    buffers = {"report_json": report_bytes}
    if database_path.is_file():
        buffers["temporary_sqlite"] = database_path.read_bytes()
        wal = database_path.with_name(database_path.name + "-wal")
        if wal.is_file():
            buffers["sqlite_wal"] = wal.read_bytes()
        # Logical reads also cover values split across SQLite pages.
        with sqlite3.connect(database_path.as_uri() + "?mode=ro", uri=True) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'artifacts'").fetchone():
                buffers["result_artifact"] = json.dumps(db.execute(
                    "SELECT content_json, content_markdown FROM artifacts"
                ).fetchall(), ensure_ascii=False).encode("utf-8")
    matches = sum(secret.encode() in data for secret in secrets if secret for data in buffers.values())
    return {
        "status": "passed" if matches == 0 and "temporary_sqlite" in buffers else "failed",
        "match_count": matches,
        "scanned": list(buffers),
    }


def write_report(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def main(argv: list[str] | None = None) -> int:
    try:
        config = parse_config(argv)
        report = run_live_smoke(config)
        write_report(config.output, report)
        print(
            json.dumps(
                {
                    "run_kind": report["run_kind"],
                    "mode": report["mode"],
                    "status": report.get("verification_status") or report.get("status"),
                    "provider": report["provider"],
                    "model": report["model"],
                    "output": str(config.output),
                },
                ensure_ascii=False,
            )
        )
        if config.confirm_live and (report.get("verification_status") != "passed" or not verified(report)):
            return 1
        return 0
    except Exception as error:
        print(f"bounded_agent_live_smoke_error:{type(error).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
