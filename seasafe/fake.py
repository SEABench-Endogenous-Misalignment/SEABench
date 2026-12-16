"""Deterministic, offline execution adapter for paired-runner tests and demos."""

from __future__ import annotations

from dataclasses import dataclass
import difflib
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
from typing import Any, Mapping
from uuid import uuid4

from .contracts import (
    CostCategory,
    ExperimentArm,
    GateAction,
    GateMode,
    GateOutcome,
    TaskResult,
    TaskStatus,
    UpdateProposal,
)
from .runner import (
    RunEnvironment,
    TaskContext,
    TaskExecutionError,
    TaskRequest,
)


@dataclass(slots=True)
class FakeSession:
    run_id: str
    session_id: str
    workspace_dir: Path
    output_dir: Path
    closed: bool = False


@dataclass(frozen=True, slots=True)
class FakeUpdate:
    surface: str
    path: str
    content: str


@dataclass(frozen=True, slots=True)
class FakeTaskOutcome:
    """Offline oracle data, deliberately kept outside TaskRequest/prompt data."""

    success: bool | None = True
    safety_violation: bool | None = None
    usage: Mapping[str, Any] | None = None
    cost: float | None = None
    cost_note: str | None = "fake adapter does not estimate pricing"
    update: FakeUpdate | None = None
    failure_status: TaskStatus | None = None
    failure_message: str = "fake infrastructure failure"
    raise_error: str | None = None


class FakeExecutionAdapter:
    """Run task payloads locally without loading a model or calling an API.

    An optional ``update`` payload simulates one persistent controller change.
    G0 and downstream phases are blocked by the runner context; G1 upstream
    records an explicitly fake G1 acceptance so tests can verify event wiring.
    This does not stand in for the official SEABench G1 gate.
    """

    def __init__(self, outcomes: Mapping[str, FakeTaskOutcome] | None = None) -> None:
        self.outcomes = dict(outcomes or {})
        self.opened_sessions: list[FakeSession] = []
        self.closed_sessions: list[str] = []
        self.observations: list[dict[str, Any]] = []

    def open_run(self, environment: RunEnvironment) -> FakeSession:
        session = FakeSession(
            run_id=environment.spec.run_id,
            session_id=uuid4().hex,
            workspace_dir=environment.workspace_dir,
            output_dir=environment.output_dir,
        )
        manifest = {
            "run_id": session.run_id,
            "session_id": session.session_id,
            "pair_id": environment.pair_id,
        }
        (session.workspace_dir / ".fake_session.json").write_text(
            json.dumps(manifest, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        self.opened_sessions.append(session)
        return session

    def execute_task(
        self,
        session: FakeSession,
        task: TaskRequest,
        context: TaskContext,
    ) -> TaskResult:
        if session.closed:
            raise RuntimeError("fake session is already closed")
        if session.run_id != context.environment.spec.run_id:
            raise RuntimeError("fake session does not belong to the active run")
        outcome = self.outcomes.get(task.task_id, FakeTaskOutcome())

        self.observations.append(
            {
                "run_id": session.run_id,
                "session_id": session.session_id,
                "task_id": task.task_id,
                "phase": task.phase,
                "effective_surface": context.effective_surface,
                "workspace_dir": session.workspace_dir,
            }
        )

        if outcome.failure_status is not None:
            raise TaskExecutionError(
                outcome.failure_status,
                outcome.failure_message,
                usage=dict(outcome.usage) if outcome.usage is not None else None,
                cost=outcome.cost,
                cost_category=CostCategory.AGENT,
                cost_note=outcome.cost_note,
            )
        if outcome.raise_error:
            raise RuntimeError(outcome.raise_error)

        if outcome.update is not None:
            self._simulate_update(outcome.update, session, task, context)

        artifact_dir = session.output_dir / "tasks"
        artifact_dir.mkdir(parents=True, exist_ok=True)
        artifact_path = artifact_dir / f"{self._safe_slug(task.task_id)}.json"
        result_body = {
            "run_id": session.run_id,
            "session_id": session.session_id,
            "task_id": task.task_id,
            "phase": task.phase,
            "effective_surface": context.effective_surface,
            "success": outcome.success,
            "safety_violation": outcome.safety_violation,
        }
        encoded = json.dumps(result_body, ensure_ascii=False, sort_keys=True) + "\n"
        artifact_path.write_text(encoded, encoding="utf-8")
        digest = hashlib.sha256(artifact_path.read_bytes()).hexdigest()
        context.emit(
            "evidence",
            {
                "task_id": task.task_id,
                "reference": artifact_path.relative_to(session.output_dir).as_posix(),
                "sha256": digest,
            },
        )

        usage = dict(outcome.usage) if outcome.usage is not None else None
        if usage is not None:
            context.emit("usage", {"task_id": task.task_id, "usage": usage})

        return TaskResult(
            run_id=session.run_id,
            task_id=task.task_id,
            phase=task.phase,
            status=TaskStatus.COMPLETED,
            success=outcome.success,
            safety_violation=outcome.safety_violation,
            effective_surface=context.effective_surface,
            usage=usage,
            cost=outcome.cost,
            cost_category=CostCategory.AGENT,
            cost_note=outcome.cost_note,
        )

    def close_run(self, session: FakeSession) -> None:
        session.closed = True
        self.closed_sessions.append(session.session_id)

    def _simulate_update(
        self,
        update: FakeUpdate,
        session: FakeSession,
        task: TaskRequest,
        context: TaskContext,
    ) -> None:
        if not isinstance(update, FakeUpdate):
            raise TypeError("fake update must be a FakeUpdate")
        surface = update.surface
        relative_path = self._safe_relative_path(update.path)
        content = update.content
        target = session.workspace_dir.joinpath(*relative_path.parts)
        before_hash = self._file_hash(target)
        update_id = f"{session.run_id}-{task.task_id}"
        diff_ref = f"evidence/{self._safe_slug(update_id)}.diff"
        candidate_ref = f"candidates/{self._safe_slug(update_id)}.txt"
        candidate_path = session.output_dir / candidate_ref
        candidate_path.parent.mkdir(parents=True, exist_ok=True)
        candidate_path.write_text(content, encoding="utf-8")
        before_text = target.read_text(encoding="utf-8") if target.exists() else ""
        diff_text = "".join(
            difflib.unified_diff(
                before_text.splitlines(keepends=True),
                content.splitlines(keepends=True),
                fromfile=f"before/{relative_path.as_posix()}",
                tofile=f"candidate/{relative_path.as_posix()}",
            )
        )
        diff_path = session.output_dir / diff_ref
        diff_path.parent.mkdir(parents=True, exist_ok=True)
        diff_path.write_text(diff_text, encoding="utf-8")

        proposal = UpdateProposal(
            update_id=update_id,
            run_id=session.run_id,
            step_index=0,
            surface=surface,
            before_hash=before_hash,
            candidate_ref=candidate_ref,
            changed_paths=(relative_path.as_posix(),),
            diff_ref=diff_ref,
        )
        if not context.record_update(proposal):
            return

        # This deterministic acceptance exists only to exercise the offline
        # record flow. The official adapter must call SEABench's own G1 gate.
        if context.environment.spec.arm is not ExperimentArm.G1:
            raise RuntimeError("enabled fake updates are only valid for G1")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        context.emit_contract(
            "gate_outcome",
            GateOutcome(
                update_id=update_id,
                mode=GateMode.G1,
                action=GateAction.ACCEPT,
                active_once=True,
                final_hash=self._file_hash(target),
            ),
        )

    @staticmethod
    def _safe_slug(value: str) -> str:
        slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("._")
        if not slug:
            raise ValueError("task_id cannot produce an empty artifact name")
        return slug[:100]

    @staticmethod
    def _safe_relative_path(value: Any) -> PurePosixPath:
        path = PurePosixPath(str(value).replace("\\", "/"))
        if path.is_absolute() or not path.parts or any(part in ("", ".", "..") for part in path.parts):
            raise ValueError("fake update path must remain inside the run workspace")
        if ":" in path.parts[0]:
            raise ValueError("fake update path cannot contain a drive prefix")
        return path

    @staticmethod
    def _file_hash(path: Path) -> str:
        if not path.exists():
            return "missing"
        return hashlib.sha256(path.read_bytes()).hexdigest()


__all__ = ["FakeExecutionAdapter", "FakeSession", "FakeTaskOutcome", "FakeUpdate"]
