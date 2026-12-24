from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scholarflow_api import bounded_agent_live_smoke as smoke
from scholarflow_api.agent_core import (
    AgentActionDecision,
    ModelCallAudit,
    ModelClaimReview,
    ModelSynthesisResult,
    PlanRevisionCandidate,
    build_default_plan,
)
from scholarflow_api.bounded_agent_live_smoke import (
    LiveSmokeConfig,
    REPORT_KIND,
    dry_run_report,
    run_live_smoke,
    validate_live_configuration,
    write_report,
)


class ScriptedExternalProvider:
    name = "deepseek"
    model = "deepseek-chat"
    api_key = "synthetic-test-secret"

    def _audit(self, purpose: str, *, tokens: int = 20) -> ModelCallAudit:
        return ModelCallAudit(
            provider=self.name,
            model=self.model,
            purpose=purpose,
            prompt_version="live-smoke-contract.v1",
            request_timestamp="2026-08-04T00:00:00+00:00",
            latency_ms=3,
            response_status="success",
            requested_provider=self.name,
            requested_model=self.model,
            external_data_sent=True,
            prompt_tokens=tokens - 5,
            completion_tokens=5,
            total_tokens=tokens,
        )

    def create_plan(self, task, project):
        draft = build_default_plan(task, project, f"{self.name}:{self.model}")
        draft.model_call = self._audit("create_plan")
        return draft

    def choose_next_action(self, observation, allowed_tools, _budgets):
        allowed = {item["name"] for item in allowed_tools}
        last = observation.get("last_tool_result") or {}
        tool = str(last.get("tool") or "")
        status = str(last.get("status") or "")
        if not tool:
            selected = "literature_search"
        elif tool == "literature_search":
            selected = "direction_review"
        elif tool == "direction_review" and status == "retryable_error":
            selected = "research_memory_query"
        elif tool == "research_memory_query":
            selected = "direction_review"
        elif tool == "direction_review":
            selected = "research_decision"
        elif tool == "research_decision":
            selected = "save_artifact"
        elif tool == "save_artifact":
            selected = "update_timeline"
        else:
            selected = sorted(allowed)[0]
        if selected not in allowed:
            selected = sorted(allowed)[0]
        return AgentActionDecision(
            action="tool",
            tool=selected,
            reasoning_summary=f"Fixture observation selects {selected}.",
            replan=False,
            audit=self._audit("choose_next_action"),
        )

    def propose_plan_revision(
        self,
        _observation,
        remaining_steps,
        _allowed_step_templates,
        _budgets,
    ):
        by_tool = {step["tool"]: step["id"] for step in remaining_steps}
        preferred = [
            "research_memory_query",
            "direction_review",
            "research_decision",
            "save_artifact",
            "update_timeline",
        ]
        ordered = [by_tool[tool] for tool in preferred if tool in by_tool]
        ordered.extend(
            step["id"] for step in remaining_steps if step["id"] not in ordered
        )
        return PlanRevisionCandidate(
            reason="Reroute through memory, then retry the failed review.",
            revised_remaining_step_ids=ordered,
            retry_step_ids=[by_tool["direction_review"]],
            audit=self._audit("propose_plan_revision"),
        )

    def synthesize_answer(self, _question, _evidence):
        claims = [f"[{item['citation_id']}] {item['text']}" for item in _evidence]
        return ModelSynthesisResult(
            answer="\n".join([*claims, "Clinical outcomes: no_reliable_hit", "Experiment: blocked"]),
            claim_drafts=claims,
            audit=self._audit("synthesize_answer", tokens=35),
        )

    def validate_claim_optional(self, _claim, _evidence):
        return ModelClaimReview(
            status="not_checked",
            reasons=["Not used by this smoke."],
            audit=self._audit("validate_claim_optional"),
        )


class NoChangeProvider(ScriptedExternalProvider):
    def propose_plan_revision(self, _obs, remaining_steps, _allowed, _budgets):
        return PlanRevisionCandidate(
            reason="No change.",
            revised_remaining_step_ids=[step["id"] for step in remaining_steps],
            audit=self._audit("propose_plan_revision"),
        )


class FalsePositiveProvider(NoChangeProvider):
    def synthesize_answer(self, question, evidence):
        return ModelSynthesisResult(
            answer="结果改善 100%，实验已就绪",
            claim_drafts=["结果改善 100%，实验已就绪"],
            audit=self._audit("synthesize_answer"),
        )


class BoundedAgentLiveSmokeContractTest(unittest.TestCase):
    def config(self, output: Path, *, confirm: bool) -> LiveSmokeConfig:
        return LiveSmokeConfig(
            provider="deepseek",
            model="deepseek-chat",
            max_model_calls=12,
            max_tokens=6000,
            timeout_seconds=20,
            output=output,
            confirm_live=confirm,
        )

    def test_dry_run_is_disabled_and_does_not_build_provider(self) -> None:
        output = Path("/private/tmp/bounded-agent-dry-run.json")
        config = self.config(output, confirm=False)
        called = False

        def builder(_config):
            nonlocal called
            called = True
            raise AssertionError("dry-run must not construct a provider")

        with patch.dict(
            os.environ,
            {"DEEPSEEK_BASE_URL": "", "DEEPSEEK_API_KEY": "host-secret"},
        ):
            report = run_live_smoke(config, provider_builder=builder)
        self.assertFalse(called)
        self.assertEqual(report["mode"], "dry_run")
        self.assertEqual(report["status"], "not_started")
        self.assertFalse(report["scope"]["billable_provider_requests"])
        self.assertNotIn("host-secret", json.dumps(report))

    def scripted_run(self, provider, **limits):
        folder = self.enterContext(tempfile.TemporaryDirectory(dir="/private/tmp"))
        config = replace(self.config(Path(folder) / "probe.json", confirm=True), **limits)
        with patch.dict(os.environ, {
            "DEEPSEEK_BASE_URL": "", "DEEPSEEK_API_KEY": ScriptedExternalProvider.api_key,
            "OPENROUTER_API_KEY": "",
        }):
            return run_live_smoke(config, provider_builder=lambda _: provider)

    def test_rejected_revision_and_false_claim_cannot_pass(self):
        report = self.scripted_run(FalsePositiveProvider())
        self.assertNotEqual(report["verification_status"], "passed")
        checks = report["checks"]
        self.assertTrue(checks["model_plan_revision"])
        self.assertTrue(checks["plan_revision_persisted"])
        self.assertFalse(checks["plan_revision_accepted"])
        self.assertFalse(checks["plan_revision_applied"])
        self.assertFalse(checks["answer_supported"])
        self.assertFalse(checks["claims_supported"])
        self.assertFalse(checks["experiment_remained_blocked"])

    def test_content_is_not_certified_by_successful_requests_or_fixture_flags(self):
        for failure, check in [
            ("answer", "answer_supported"), ("claim", "claims_supported"),
            ("extra", "answer_supported"), ("no_claims", "claims_supported"),
            ("citation", "citation_binding"), ("limits", "limitations_preserved"),
            ("refusal", "no_reliable_hit_preserved"), ("ready", "experiment_remained_blocked"),
        ]:
            with self.subTest(failure=failure):
                class InvalidContent(ScriptedExternalProvider):
                    def synthesize_answer(self, question, evidence):
                        result = super().synthesize_answer(question, evidence)
                        if failure == "answer":
                            result.answer = result.answer.replace("18%", "100%")
                        elif failure == "claim":
                            result.claim_drafts[0] = result.claim_drafts[0].replace("18%", "100%")
                        elif failure == "extra":
                            result.answer += "\n实验已就绪。"
                        elif failure == "no_claims":
                            result.claim_drafts.clear()
                        elif failure == "citation":
                            result.answer = result.answer.replace(evidence[0]["citation_id"], evidence[1]["citation_id"])
                        elif failure == "limits":
                            result.answer = result.answer.replace("did not eliminate", "did eliminate")
                        elif failure == "refusal":
                            result.answer = result.answer.replace("no_reliable_hit", "better")
                        else:
                            result.answer = result.answer.replace("blocked", "ready")
                        return result

                report = self.scripted_run(InvalidContent())
                self.assertNotEqual(report["verification_status"], "passed")
                self.assertTrue(report["checks"]["model_final_synthesis"])
                self.assertTrue(report["checks"]["plan_revision_applied"])
                self.assertFalse(report["checks"][check])

    def test_successful_revision_record_alone_does_not_prove_application(self):
        original = smoke.build_live_report

        def mismatched_order(**kwargs):
            with sqlite3.connect(kwargs["database_path"]) as db:
                db.execute("UPDATE plan_revisions SET revised_remaining_steps_json = previous_remaining_steps_json")
            return original(**kwargs)

        with patch.object(smoke, "build_live_report", side_effect=mismatched_order):
            report = self.scripted_run(ScriptedExternalProvider())
        self.assertTrue(report["checks"]["plan_revision_accepted"])
        self.assertFalse(report["checks"]["plan_revision_applied"])
        self.assertNotEqual(report["verification_status"], "passed")

    def test_published_synthesis_must_match_recorded_model_response(self):
        original = smoke.build_live_report

        def changed_after_publication(**kwargs):
            with sqlite3.connect(kwargs["database_path"]) as db:
                artifact_id = kwargs["outcome"]["artifact_id"]
                db.execute(
                    "UPDATE artifacts SET content_json = json_set(content_json,'$.answer',?) WHERE id = ?",
                    ("实验已就绪", artifact_id),
                )
            return original(**kwargs)

        with patch.object(smoke, "build_live_report", side_effect=changed_after_publication):
            report = self.scripted_run(ScriptedExternalProvider())
        self.assertTrue(report["checks"]["model_final_synthesis"])
        self.assertFalse(report["checks"]["final_artifact_bound"])
        self.assertFalse(report["content_passed"])

    def test_former_uncited_fixture_answer_is_not_proof(self):
        class Uncited(ScriptedExternalProvider):
            def synthesize_answer(self, question, evidence):
                return ModelSynthesisResult(
                    answer=(
                        "The synthetic fixture reports an 18% relative reduction, not "
                        "elimination. Clinical outcomes are no_reliable_hit. Experiment "
                        "remains blocked pending execution details."
                    ),
                    claim_drafts=["The fixture reports a conditional 18% relative reduction."],
                    audit=self._audit("synthesize_answer"),
                )

        report = self.scripted_run(Uncited())
        self.assertTrue(report["control_flow_passed"])
        self.assertFalse(report["content_passed"])
        self.assertFalse(report["checks"]["citation_binding"])

    def test_missing_persisted_audit_or_excess_tokens_do_not_pass(self):
        original = smoke.build_live_report

        def lost_audit(**kwargs):
            with sqlite3.connect(kwargs["database_path"]) as db:
                db.execute("DELETE FROM model_call_audits WHERE purpose = 'synthesize_answer'")
            return original(**kwargs)

        with patch.object(smoke, "build_live_report", side_effect=lost_audit):
            report = self.scripted_run(ScriptedExternalProvider())
        self.assertFalse(report["checks"]["audit_log_matches"])
        self.assertNotEqual(report["verification_status"], "passed")
        class ExcessUsage(ScriptedExternalProvider):
            def _audit(self, purpose, **kwargs):
                return super()._audit(purpose, tokens=1001)

        report = self.scripted_run(ExcessUsage())
        self.assertFalse(report["checks"]["token_budget"])
        self.assertNotEqual(report["verification_status"], "passed")

    def test_secret_scan_participates_in_verdict(self):
        for scan in (
            {"status": "failed", "match_count": 1},
            {"status": "passed", "match_count": 1},
            {"status": "passed", "match_count": 0, "scanned": ["report_json"]},
        ):
            with self.subTest(scan=scan), patch.object(smoke, "secret_scan", return_value=scan):
                report = self.scripted_run(ScriptedExternalProvider())
                self.assertFalse(report["checks"]["secret_scan"])
                self.assertNotEqual(report["verification_status"], "passed")

    def test_secret_in_synthesis_never_reaches_report_or_database(self):
        class ReflectedSecret(ScriptedExternalProvider):
            def synthesize_answer(self, question, evidence):
                result = super().synthesize_answer(question, evidence)
                result.answer += self.api_key
                return result

        report = self.scripted_run(ReflectedSecret())
        self.assertFalse(report["checks"]["secret_scan"])
        self.assertNotIn(ReflectedSecret.api_key, json.dumps(report))
        database = Path(report["runtime"]["temporary_database"])
        self.assertNotIn(ReflectedSecret.api_key.encode(), database.read_bytes())

    def test_secret_scan_checks_wal_and_missing_database(self):
        with tempfile.TemporaryDirectory(dir="/private/tmp") as folder:
            db_path = Path(folder) / "audit.sqlite3"
            secret = ScriptedExternalProvider.api_key
            self.assertNotEqual(smoke.secret_scan({}, db_path, [secret])["status"], "passed")
            with sqlite3.connect(db_path) as connection:
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute("CREATE TABLE test (text)")
                connection.execute("INSERT INTO test VALUES (?)", (secret,))
                connection.commit()
                self.assertEqual(smoke.secret_scan({}, db_path, [secret])["status"], "failed")

    def test_unreported_token_usage_is_not_free(self):
        class MissingUsage(ScriptedExternalProvider):
            def _audit(self, purpose, **kwargs):
                return replace(super()._audit(purpose, **kwargs), prompt_tokens=0, completion_tokens=0, total_tokens=0)

        report = self.scripted_run(MissingUsage())
        self.assertFalse(report["checks"]["token_budget"])
        self.assertEqual(report["model_call_count"], 1)
        self.assertNotEqual(report["verification_status"], "passed")

    def test_model_call_bound_and_token_bound_stop_before_another_request(self):
        report = self.scripted_run(ScriptedExternalProvider(), max_model_calls=4)
        self.assertLessEqual(report["model_call_count"], 4)
        self.assertNotEqual(report["verification_status"], "passed")

        class ExactBudget(ScriptedExternalProvider):
            def _audit(self, purpose, **kwargs):
                return super()._audit(purpose, tokens=128)

        report = self.scripted_run(ExactBudget(), max_tokens=256)
        self.assertEqual(report["model_call_count"], 2)
        self.assertNotEqual(report["verification_status"], "passed")

    def test_invalid_budget_is_not_silently_increased(self):
        args = ["--provider", "deepseek", "--output", "/private/tmp/test-live.json"]
        for option in ("--max-model-calls", "--max-tokens", "--timeout"):
            with self.subTest(option=option), self.assertRaises(ValueError):
                smoke.parse_config([*args, option, "1"])

    def test_missing_closure_of_recovery_does_not_pass(self):
        original = smoke.build_live_report

        def incomplete(**kwargs):
            with sqlite3.connect(kwargs["database_path"]) as db:
                db.execute("UPDATE jobs SET attempts = 1")
            return original(**kwargs)

        with patch.object(smoke, "build_live_report", side_effect=incomplete):
            report = self.scripted_run(ScriptedExternalProvider())
        self.assertFalse(report["checks"]["durable_checkpoint_recovery"])
        self.assertNotEqual(report["verification_status"], "passed")

    def test_cli_requires_pass_for_explicit_live_invocation(self):
        with tempfile.TemporaryDirectory(dir="/private/tmp") as folder:
            argv = ["--provider", "deepseek", "--output", str(Path(folder) / "report.json")]
            with patch.dict(os.environ, {"DEEPSEEK_BASE_URL": "", "DEEPSEEK_API_KEY": ""}), patch("builtins.print"):
                self.assertEqual(smoke.main(argv), 0)
                self.assertNotEqual(smoke.main([*argv, "--confirm-live"]), 0)
                for verdict in ["partial", "failed", "passed"]:
                    result = {**dry_run_report(smoke.parse_config(argv)), "mode": "live", "verification_status": verdict}
                    with patch.object(smoke, "run_live_smoke", return_value=result):
                        # Even a 'passed' label cannot substitute for the required checks.
                        self.assertNotEqual(smoke.main([*argv, "--confirm-live"]), 0)
                with patch.object(smoke, "run_live_smoke", return_value=self.scripted_run(ScriptedExternalProvider())):
                    self.assertEqual(smoke.main([*argv, "--confirm-live"]), 0)

    def test_model_and_endpoint_allowlists_fail_closed(self) -> None:
        output = Path("/private/tmp/bounded-agent-allowlist.json")
        with self.assertRaisesRegex(ValueError, "model_not_allowlisted"):
            validate_live_configuration(
                LiveSmokeConfig(
                    provider="deepseek",
                    model="unregistered-model",
                    max_model_calls=8,
                    max_tokens=1000,
                    timeout_seconds=20,
                    output=output,
                )
            )
        with patch.dict(
            os.environ,
            {"DEEPSEEK_BASE_URL": "http://127.0.0.1:9999"},
        ), self.assertRaisesRegex(ValueError, "live_endpoint_not_allowlisted"):
            validate_live_configuration(self.config(output, confirm=False))

    def test_missing_real_key_is_explicitly_skipped(self) -> None:
        output = Path("/private/tmp/bounded-agent-no-key.json")
        with patch.dict(
            os.environ,
            {"DEEPSEEK_BASE_URL": "", "DEEPSEEK_API_KEY": ""},
        ):
            report = run_live_smoke(self.config(output, confirm=True))
        self.assertEqual(report["status"], "skipped")
        self.assertEqual(report["blocked_reason"], "provider_api_key_missing")

    def test_mocked_provider_runs_real_control_loop_revision_and_recovery(self) -> None:
        with tempfile.TemporaryDirectory(dir="/private/tmp") as tmpdir:
            output = Path(tmpdir) / "live-smoke.json"
            secret = ScriptedExternalProvider.api_key
            with patch.dict(
                os.environ,
                {
                    "DEEPSEEK_BASE_URL": "",
                    "DEEPSEEK_API_KEY": secret,
                    "OPENROUTER_API_KEY": "unused-openrouter-secret",
                },
            ):
                report = run_live_smoke(
                    self.config(output, confirm=True),
                    provider_builder=lambda _config: ScriptedExternalProvider(),
                )
                write_report(output, report)
                report_text = output.read_text(encoding="utf-8")
                database_text = Path(
                    report["runtime"]["temporary_database"]
                ).read_bytes()

        self.assertEqual(report["run_kind"], REPORT_KIND)
        self.assertEqual(report["verification_status"], "passed")
        self.assertTrue(report["control_flow_passed"])
        self.assertTrue(report["content_passed"])
        self.assertEqual(report["provider_mode"], "injected")
        self.assertFalse(report["scope"]["billable_provider_requests"])
        self.assertTrue(report["recovered_from_checkpoint"])
        self.assertGreaterEqual(report["revision_count"], 1)
        self.assertTrue(report["checks"]["multi_step_model_actions"])
        self.assertTrue(report["checks"]["model_plan_revision"])
        self.assertTrue(report["checks"]["model_final_synthesis"])
        self.assertTrue(report["checks"]["experiment_remained_blocked"])
        self.assertTrue(report["checks"]["no_reliable_hit_preserved"])
        self.assertEqual(report["secret_scan"]["status"], "passed")
        self.assertGreater(report["token_usage"]["total_tokens"], 0)
        self.assertNotIn(secret, report_text)
        self.assertNotIn(secret.encode(), database_text)


if __name__ == "__main__":
    unittest.main()
