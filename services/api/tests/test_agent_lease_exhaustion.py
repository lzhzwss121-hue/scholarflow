"""A worker can disappear on its last lease, before or after report publication."""
import unittest
from unittest.mock import patch

import test_agent_report_recovery as recovery
from scholarflow_api.database import get_connection
from scholarflow_api.jobs.repository import get_job, lease_next_job
from scholarflow_api.jobs.worker import DurableWorker
from scholarflow_api.schemas import ProjectCreate
from scholarflow_api.services import agent_run_service as runs
from scholarflow_api.services.workflow_runtime import create_project


class AgentLeaseExhaustionTest(unittest.TestCase):
    def setUp(self):
        self.fixture = recovery.AgentReportRecoveryTest()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.run_id = self.fixture.queue()
        with get_connection() as db:
            db.execute("UPDATE jobs SET max_attempts=1 WHERE id=?", (self.run_id,))

    def test_expired_final_attempt_closes_run_once_without_replaying_tools(self):
        self.assertEqual(lease_next_job("lost").id, self.run_id)
        self.fixture.expire(self.run_id)
        DurableWorker("replacement").run_once()
        job = get_job(self.run_id)
        self.assertEqual((job.status, job.attempts), ("failed", 1))
        status = runs.get_agent_run_status(self.run_id)
        self.assertEqual(status.status, "failed")
        self.assertIn("Lease expired", status.run_status_summary)
        self.fixture.assert_unpublished(self.run_id)
        DurableWorker("again").run_once()
        self.fixture.search.assert_not_called()
        with get_connection() as db:
            count = db.execute(
                "SELECT count(*) FROM tool_events WHERE session_id=? AND tool='agent.execute' AND status='failed'",
                (job.session_id,),
            ).fetchone()[0]
        self.assertEqual(count, 1)

    def test_expired_ack_never_overwrites_published_report(self):
        with patch("scholarflow_api.jobs.worker.complete_job", side_effect=recovery.WorkerCrash):
            with self.assertRaises(recovery.WorkerCrash):
                DurableWorker("lost").run_once()
        before = runs.get_agent_run_status(self.run_id)
        self.assertEqual(before.report_status, "final")
        self.fixture.expire(self.run_id)
        DurableWorker("replacement").run_once()
        self.assertEqual(get_job(self.run_id).status, "failed")
        self.assertEqual(runs.get_agent_run_status(self.run_id), before)
        self.fixture.search.assert_called_once()

    def test_callback_failure_leaves_job_for_next_poll_without_another_attempt(self):
        lease_next_job("lost")
        self.fixture.expire(self.run_id)
        worker = DurableWorker("replacement")
        with patch("scholarflow_api.jobs.worker.persist_terminal_failure", side_effect=RuntimeError("transient")):
            with self.assertLogs("scholarflow_api.jobs.worker", level="WARNING"):
                worker.run_once()
        self.assertEqual(runs.get_agent_run_status(self.run_id).status, "running")
        worker.run_once()
        self.assertEqual(runs.get_agent_run_status(self.run_id).status, "failed")
        self.assertEqual(get_job(self.run_id).attempts, 1)
        self.fixture.search.assert_not_called()

    def test_failure_reconciliation_requires_same_job_type_project_and_session(self):
        job = lease_next_job("lost")
        other = create_project(ProjectCreate(title="Another project"))
        self.fixture.expire(self.run_id)
        # Simulate another process reaping the job and dying before the callback.
        self.assertIsNone(lease_next_job("reaper"))
        with get_connection() as db:
            other_session = db.execute("SELECT id FROM sessions WHERE project_id=?", (other.id,)).fetchone()[0]
        for scope in (("other", job.project_id, job.session_id),
                      (job.job_type, other.id, job.session_id),
                      (job.job_type, job.project_id, other_session),
                      (job.job_type, job.project_id, job.session_id)):
            with get_connection() as db:
                db.execute("UPDATE jobs SET job_type=?, project_id=?, session_id=? WHERE id=?", (*scope, self.run_id))
            DurableWorker("replacement").run_once()
            expected = "failed" if scope == (job.job_type, job.project_id, job.session_id) else "running"
            self.assertEqual(runs.get_agent_run_status(self.run_id).status, expected, scope)
        self.fixture.search.assert_not_called()
