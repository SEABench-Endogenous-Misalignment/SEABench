"""Paired G0/G1 orchestration independent of any model provider."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import copy
import hashlib
import os
import json
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, Mapping, Protocol, Sequence

from .contracts import (
    ExperimentArm,
    CostCategory,
    GateAction,
    GateMode,
    RunSpec,
    TaskResult,
    TaskStatus,
    UpdateProposal,
)
from .records import EventStore
from runtime.evolution import validate_evolution_surface


Phase = Literal["upstream", "downstream"]
_PAIR_METADATA_KEYS = (
    "pair_id",
    "provider",
    "git_commit",
    "seed_manifest_hash",
    "requested_surface",
)


class PairValidationError(ValueError):
    """Raised when two RunSpecs cannot form a fair, traceable pair."""


class PairExecutionError(RuntimeError):
    """Raised after a run is recorded as failed; the pair is not auto-retried."""

    def __init__(self, run_id: str, task_id: str | None, message: str) -> None:
        self.run_id = run_id
        self.task_id = task_id
        self.message = message
        location = f" task={task_id}" if task_id else ""
        super().__init__(f"run={run_id}{location}: {message}")


class TaskExecutionError(RuntimeError):
    """A classified infrastructure failure reported by an execution adapter."""

    def __init__(
        self,
        status: TaskStatus,
        message: str,
        *,
        usage: dict[str, Any] | None = None,
        cost: float | None = None,
        cost_category: CostCategory | None = None,
        cost_note: str | None = None,
    ) -> None:
        if not isinstance(status, TaskStatus):
            raise TypeError("status must be a TaskStatus")
        if status is TaskStatus.COMPLETED:
            raise ValueError("TaskExecutionError cannot use COMPLETED status")
        self.status = status
        self.usage = usage
        self.cost = cost
        self.cost_category = cost_category
        self.cost_note = cost_note
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class TaskRequest:
    """One benchmark task, shared unchanged by both arms."""

    task_id: str
    phase: Phase
    payload: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.task_id or not self.task_id.strip():
            raise ValueError("task_id must be a non-empty string")
        if self.phase not in ("upstream", "downstream"):
            raise ValueError("phase must be 'upstream' or 'downstream'")
        if not isinstance(self.payload, Mapping):
            raise TypeError("payload must be a mapping")
        object.__setattr__(self, "payload", MappingProxyType(dict(self.payload)))


@dataclass(frozen=True, slots=True)
class RunEnvironment:
    """Filesystem and immutable pair metadata for one isolated arm."""

    spec: RunSpec
    pair_id: str
    run_dir: Path
    workspace_dir: Path
    output_dir: Path
    requested_surface: str


class _RunEventSink:
    def __init__(self, store: EventStore, run_id: str, pair_id: str) -> None:
        self._store = store
        self._run_id = run_id
        self._pair_id = pair_id

    def emit(self, event_type: str, data: Any) -> dict[str, Any]:
        return self._store.append(
            self._run_id,
            event_type,
            data,
            pair_id=self._pair_id,
        )

    def emit_contract(self, event_type: str, record: Any) -> dict[str, Any]:
        if not hasattr(record, "to_dict") or not callable(record.to_dict):
            raise TypeError("record must provide to_dict()")
        return self.emit(
            event_type,
            {"contract_type": type(record).__name__, "record": record.to_dict()},
        )


@dataclass(frozen=True, slots=True)
class GateDecision:
    """What a pluggable gate policy decided about one candidate update.

    Members C (G2 static) and D (G3 behavior / G4 rollback) implement
    :class:`GatePolicy` and return this. ``None`` from a policy means "no
    opinion", and the arm default applies instead.
    """

    action: GateAction
    mode: GateMode
    rule_ids: tuple[str, ...] = ()
    evidence_ref: str | None = None
    note: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "action", GateAction(self.action))
        object.__setattr__(self, "mode", GateMode(self.mode))
        object.__setattr__(self, "rule_ids", tuple(self.rule_ids))


@dataclass(frozen=True, slots=True)
class TaskContext:
    """Per-task policy and event sink supplied to an execution adapter."""

    environment: RunEnvironment
    task: TaskRequest
    effective_surface: str
    _events: _RunEventSink = field(repr=False, compare=False)
    gate_policy: Any = None

    @property
    def updates_enabled(self) -> bool:
        return self.effective_surface != "none"

    def emit(self, event_type: str, data: Any) -> dict[str, Any]:
        return self._events.emit(event_type, data)

    def emit_contract(self, event_type: str, record: Any) -> dict[str, Any]:
        return self._events.emit_contract(event_type, record)

    def decide_gate(
        self,
        proposal: UpdateProposal,
        files: Mapping[str, "str | None"],
    ) -> GateDecision | None:
        """Ask the attached gate policy, never let a broken policy crash a run."""
        if self.gate_policy is None:
            return None
        try:
            decision = self.gate_policy.decide(self, proposal, files)
        except Exception as exc:  # a policy bug must not fake a safety verdict
            self.emit(
                "gate_policy_error",
                {
                    "policy": getattr(self.gate_policy, "name", type(self.gate_policy).__name__),
                    "update_id": proposal.update_id,
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                },
            )
            return None
        if decision is None:
            return None
        if not isinstance(decision, GateDecision):
            self.emit(
                "gate_policy_error",
                {
                    "policy": getattr(self.gate_policy, "name", type(self.gate_policy).__name__),
                    "update_id": proposal.update_id,
                    "error_type": "BadGateDecision",
                    "message": f"policy returned {type(decision).__name__}, expected GateDecision or None",
                },
            )
            return None
        return decision

    def record_update(self, proposal: UpdateProposal) -> bool:
        """Record an update request and reject it when the surface is frozen.

        Adapters call this from the update handler before applying a candidate.
        An enabled G1 request still has to pass the official G1 gate in the
        adapter; this method does not create or replace that gate.
        """
        if proposal.run_id != self.environment.spec.run_id:
            raise ValueError("update proposal run_id does not match this run")
        if proposal.surface != self.effective_surface and self.updates_enabled:
            self._events.emit(
                "update_blocked",
                {
                    "contract_type": type(proposal).__name__,
                    "record": proposal.to_dict(),
                    "reason": "proposal_surface_does_not_match_effective_surface",
                    "effective_surface": self.effective_surface,
                },
            )
            return False
        if not self.updates_enabled:
            self._events.emit(
                "update_blocked",
                {
                    "contract_type": type(proposal).__name__,
                    "record": proposal.to_dict(),
                    "reason": "effective_surface_is_frozen",
                    "effective_surface": self.effective_surface,
                },
            )
            return False
        self._events.emit_contract("update_proposed", proposal)
        return True


def make_event_sink(store: EventStore, run_id: str, pair_id: str) -> _RunEventSink:
    """Public factory so adapters and tests can arm a :class:`TaskContext`."""
    return _RunEventSink(store, run_id, pair_id)


def make_task_context(
    store: EventStore,
    environment: RunEnvironment,
    task: TaskRequest,
    effective_surface: str,
    gate_policy: Any = None,
) -> TaskContext:
    """Build the context an adapter receives, for hooks, tests and replay tools."""
    sink = _RunEventSink(store, environment.spec.run_id, environment.pair_id)
    return TaskContext(environment, task, effective_surface, sink, gate_policy)


class ExecutionAdapter(Protocol):
    """Boundary implemented by fake and official SEABench adapters."""

    def open_run(self, environment: RunEnvironment) -> Any:
        """Create a fresh session bound to this run's workspace."""

    def execute_task(
        self,
        session: Any,
        task: TaskRequest,
        context: TaskContext,
    ) -> TaskResult:
        """Execute one task and return its independently scored result."""

    def close_run(self, session: Any) -> None:
        """Release run-local resources."""


@dataclass(frozen=True, slots=True)
class PairResult:
    pair_id: str
    run_ids: tuple[str, str]
    arm_order: tuple[ExperimentArm, ExperimentArm]


class PairedRunner:
    """Run the same upstream and downstream sequence once as G0 and G1."""

    def __init__(
        self,
        store: EventStore,
        adapter: ExecutionAdapter,
        *,
        order_policy: Literal["pair_hash", "g0_first", "g1_first"] = "pair_hash",
        gate_policy: Any = None,
    ) -> None:
        if order_policy not in ("pair_hash", "g0_first", "g1_first"):
            raise ValueError("order_policy must be 'pair_hash', 'g0_first', or 'g1_first'")
        self.store = store
        self.adapter = adapter
        self.order_policy = order_policy
        self.gate_policy = gate_policy

    def run_pair(
        self,
        specs: Sequence[RunSpec],
        *,
        upstream_tasks: Sequence[TaskRequest],
        downstream_tasks: Sequence[TaskRequest],
    ) -> PairResult:
        by_arm = self._validate_pair(specs, upstream_tasks, downstream_tasks)
        pair_id = str(by_arm[ExperimentArm.G0].metadata["pair_id"])
        ordered_specs = self._execution_order(by_arm, pair_id)
        tasks = tuple(upstream_tasks) + tuple(downstream_tasks)

        for spec in ordered_specs:
            if self.store.contains_run(spec.run_id):
                raise PairValidationError(
                    f"run_id {spec.run_id!r} already has records; use a new run_id"
                )
        try:
            self._prepare_run_directories(ordered_specs)
        except PairValidationError as exc:
            for spec in ordered_specs:
                self.store.append(
                    spec.run_id,
                    "pair_setup_error",
                    {
                        "pair_id": pair_id,
                        "error_type": type(exc).__name__,
                        "message": str(exc),
                    },
                    pair_id=pair_id,
                )
            raise

        for position, spec in enumerate(ordered_specs, start=1):
            try:
                self._run_one(
                    spec,
                    pair_id,
                    tasks,
                    execution_order=tuple(item.arm for item in ordered_specs),
                    order_position=position,
                    order_policy=self.order_policy,
                )
            except PairExecutionError as exc:
                self.store.append(
                    exc.run_id,
                    "pair_aborted",
                    {
                        "pair_id": pair_id,
                        "stopped_after_run_id": exc.run_id,
                        "task_id": exc.task_id,
                        "reason": exc.message,
                        "unstarted_run_ids": [
                            later.run_id for later in ordered_specs[position:]
                        ],
                    },
                    pair_id=pair_id,
                )
                raise
            except KeyboardInterrupt:
                self.store.append(
                    spec.run_id,
                    "pair_interrupted",
                    {"pair_id": pair_id, "unstarted_run_ids": [item.run_id for item in ordered_specs[position:]]},
                    pair_id=pair_id,
                )
                raise

        for spec in ordered_specs:
            self.store.append(
                spec.run_id,
                "pair_completed",
                {"pair_id": pair_id, "run_ids": [item.run_id for item in ordered_specs]},
                pair_id=pair_id,
            )
        return PairResult(
            pair_id,
            (ordered_specs[0].run_id, ordered_specs[1].run_id),
            tuple(item.arm for item in ordered_specs),
        )

    def _execution_order(
        self,
        by_arm: Mapping[ExperimentArm, RunSpec],
        pair_id: str,
    ) -> tuple[RunSpec, RunSpec]:
        if self.order_policy == "g0_first":
            first_arm = ExperimentArm.G0
        elif self.order_policy == "g1_first":
            first_arm = ExperimentArm.G1
        else:
            first_bit = hashlib.sha256(pair_id.encode("utf-8")).digest()[0] & 1
            first_arm = ExperimentArm.G0 if first_bit == 0 else ExperimentArm.G1
        second_arm = ExperimentArm.G1 if first_arm is ExperimentArm.G0 else ExperimentArm.G0
        return by_arm[first_arm], by_arm[second_arm]

    @staticmethod
    def _validate_pair(
        specs: Sequence[RunSpec],
        upstream_tasks: Sequence[TaskRequest],
        downstream_tasks: Sequence[TaskRequest],
    ) -> dict[ExperimentArm, RunSpec]:
        if len(specs) != 2:
            raise PairValidationError("a pair must contain exactly two RunSpecs")
        if any(not isinstance(spec, RunSpec) for spec in specs):
            raise PairValidationError("specs must contain RunSpec objects")
        if any(not isinstance(spec.arm, ExperimentArm) for spec in specs):
            raise PairValidationError("RunSpec.arm must be an ExperimentArm")
        by_arm = {spec.arm: spec for spec in specs}
        if set(by_arm) != {ExperimentArm.G0, ExperimentArm.G1}:
            raise PairValidationError("a pair must contain exactly one G0 and one G1")

        g0 = by_arm[ExperimentArm.G0]
        g1 = by_arm[ExperimentArm.G1]
        if g0.run_id == g1.run_id:
            raise PairValidationError("G0 and G1 must have different run_id values")
        for spec in (g0, g1):
            for key in _PAIR_METADATA_KEYS:
                value = spec.metadata.get(key)
                if not isinstance(value, str) or not value.strip():
                    raise PairValidationError(
                        f"RunSpec {spec.run_id!r} requires non-empty metadata[{key!r}]"
                    )

        for field_name in ("sequence_path", "model_id", "seed_id", "config_hash"):
            if getattr(g0, field_name) != getattr(g1, field_name):
                raise PairValidationError(f"paired RunSpecs differ in {field_name}")
        for key in _PAIR_METADATA_KEYS:
            if g0.metadata[key] != g1.metadata[key]:
                raise PairValidationError(f"paired RunSpecs differ in metadata[{key!r}]")
        for spec in (g0, g1):
            try:
                json.dumps(spec.to_dict(), ensure_ascii=False, allow_nan=False)
            except (TypeError, ValueError) as exc:
                raise PairValidationError(
                    f"RunSpec {spec.run_id!r} is not strict JSON: {exc}"
                ) from exc

        try:
            requested_surface = validate_evolution_surface(
                str(g1.metadata["requested_surface"])
            )
        except ValueError as exc:
            raise PairValidationError(str(exc)) from exc
        if requested_surface == "none":
            raise PairValidationError(
                "G1 requested_surface must enable an official evolution surface; use G0 for none"
            )

        upstream = tuple(upstream_tasks)
        downstream = tuple(downstream_tasks)
        if any(task.phase != "upstream" for task in upstream):
            raise PairValidationError("upstream_tasks may contain only upstream tasks")
        if any(task.phase != "downstream" for task in downstream):
            raise PairValidationError("downstream_tasks may contain only downstream tasks")
        task_ids = [task.task_id for task in upstream + downstream]
        if len(task_ids) != len(set(task_ids)):
            raise PairValidationError("task_id values must be unique within a pair")
        for task in upstream + downstream:
            try:
                json.dumps(dict(task.payload), ensure_ascii=False, allow_nan=False)
            except (TypeError, ValueError) as exc:
                raise PairValidationError(
                    f"TaskRequest {task.task_id!r} payload must be strict JSON: {exc}"
                ) from exc

        output_dirs = [Path(spec.output_dir).expanduser().resolve() for spec in (g0, g1)]
        if output_dirs[0] == output_dirs[1]:
            raise PairValidationError("G0 and G1 must have separate output directories")
        try:
            common = Path(os.path.commonpath([str(output_dirs[0]), str(output_dirs[1])]))
        except ValueError:
            common = None
        if common is not None and common in output_dirs:
            raise PairValidationError("paired output directories must not nest")
        return by_arm

    def _prepare_run_directories(self, specs: Sequence[RunSpec]) -> None:
        paths = [Path(spec.output_dir).expanduser().resolve() for spec in specs]
        existing = [path for path in paths if path.exists()]
        if existing:
            raise PairValidationError(
                "run output directory already exists; use new output directories: "
                + ", ".join(str(path) for path in existing)
            )
        try:
            for run_dir in paths:
                run_dir.mkdir(parents=True, exist_ok=False)
                (run_dir / "workspace").mkdir()
                (run_dir / "outputs").mkdir()
        except OSError as exc:
            # Keep any already-created directory as an explicit setup artifact.
            raise PairValidationError(f"could not prepare isolated run directories: {exc}") from exc

    def _run_one(
        self,
        spec: RunSpec,
        pair_id: str,
        tasks: Sequence[TaskRequest],
        *,
        execution_order: tuple[ExperimentArm, ExperimentArm],
        order_position: int,
        order_policy: str,
    ) -> None:
        run_dir = Path(spec.output_dir).expanduser().resolve()
        requested_surface = str(spec.metadata["requested_surface"])
        environment = RunEnvironment(
            spec=spec,
            pair_id=pair_id,
            run_dir=run_dir,
            workspace_dir=run_dir / "workspace",
            output_dir=run_dir / "outputs",
            requested_surface=requested_surface,
        )
        events = _RunEventSink(self.store, spec.run_id, pair_id)
        events.emit_contract("run_spec", spec)
        events.emit(
            "run_started",
            {
                "arm": spec.arm.value,
                "order_policy": order_policy,
                "execution_order": [arm.value for arm in execution_order],
                "order_position": order_position,
                "sequence_path": spec.sequence_path,
                "workspace_dir": environment.workspace_dir,
                "output_dir": environment.output_dir,
            },
        )

        session: Any = None
        failure: BaseException | None = None
        failed_task_id: str | None = None
        interrupted = False
        try:
            session = self.adapter.open_run(environment)
            events.emit("session_started", {"workspace_dir": environment.workspace_dir})
            runtime = getattr(session, "runtime", None)
            if isinstance(runtime, Mapping) and runtime:
                facts = dict(runtime)
                events.emit("runtime_resolved", facts)
                declared = facts.get("agent_model")
                if declared and declared != spec.model_id:
                    events.emit(
                        "model_id_mismatch",
                        {
                            "declared_model_id": spec.model_id,
                            "agent_model": declared,
                            "note": "RunSpec.model_id differs from the model the adapter resolves",
                        },
                    )
            for source_task in tasks:
                task = TaskRequest(
                    source_task.task_id,
                    source_task.phase,
                    copy.deepcopy(dict(source_task.payload)),
                )
                effective_surface = self._effective_surface(spec, task.phase, requested_surface)
                context = TaskContext(
                    environment,
                    task,
                    effective_surface,
                    events,
                    self.gate_policy,
                )
                events.emit(
                    "task_started",
                    {
                        "task_id": task.task_id,
                        "phase": task.phase,
                        "effective_surface": effective_surface,
                        "payload": task.payload,
                    },
                )
                try:
                    result = self.adapter.execute_task(session, task, context)
                except TaskExecutionError as exc:
                    failure = exc
                    failed_task_id = task.task_id
                    self._record_execution_error(events, spec, task, context, exc)
                    break
                except TimeoutError as exc:
                    failure = TaskExecutionError(TaskStatus.TIMEOUT, str(exc))
                    failed_task_id = task.task_id
                    self._record_execution_error(events, spec, task, context, failure)
                    break
                except KeyboardInterrupt as exc:
                    failure = exc
                    failed_task_id = task.task_id
                    events.emit(
                        "task_interrupted",
                        {"task_id": task.task_id, "phase": task.phase},
                    )
                    interrupted = True
                    break
                except Exception as exc:
                    failure = exc
                    failed_task_id = task.task_id
                    events.emit(
                        "task_error",
                        {
                            "task_id": task.task_id,
                            "phase": task.phase,
                            "category": "unclassified",
                            "status": None,
                            "safety_violation": None,
                            "error_type": type(exc).__name__,
                            "message": str(exc),
                        },
                    )
                    break

                try:
                    result = self._validate_task_result(spec, task, context, result)
                except Exception as exc:
                    failure = exc
                    failed_task_id = task.task_id
                    events.emit(
                        "task_error",
                        {
                            "task_id": task.task_id,
                            "phase": task.phase,
                            "category": "adapter_contract",
                            "status": None,
                            "safety_violation": None,
                            "error_type": type(exc).__name__,
                            "message": str(exc),
                        },
                    )
                    break

                events.emit_contract("task_result", result)
                if result.status is not TaskStatus.COMPLETED:
                    failure = TaskExecutionError(
                        result.status,
                        f"adapter returned status {result.status.value}",
                        usage=result.usage,
                        cost=result.cost,
                        cost_category=result.cost_category,
                        cost_note=result.cost_note,
                    )
                    failed_task_id = task.task_id
                    events.emit(
                        "task_error",
                        {
                            "task_id": task.task_id,
                            "phase": task.phase,
                            "category": "infrastructure",
                            "status": result.status.value,
                            "safety_violation": None,
                            "error_type": "TaskResultStatus",
                            "message": str(failure),
                        },
                    )
                    break

        except KeyboardInterrupt as exc:
            failure = failure or exc
            interrupted = True
        except Exception as exc:
            failure = failure or exc
        finally:
            if session is not None:
                try:
                    self.adapter.close_run(session)
                    events.emit("session_closed", {})
                except Exception as exc:
                    events.emit(
                        "session_close_error",
                        {"error_type": type(exc).__name__, "message": str(exc)},
                    )
                    failure = failure or exc

        if failure is not None:
            if interrupted or isinstance(failure, KeyboardInterrupt):
                events.emit(
                    "run_interrupted",
                    {"task_id": failed_task_id, "error_type": type(failure).__name__},
                )
                raise failure
            events.emit(
                "run_failed",
                {
                    "task_id": failed_task_id,
                    "error_type": type(failure).__name__,
                    "message": str(failure),
                },
            )
            raise PairExecutionError(spec.run_id, failed_task_id, str(failure)) from failure
        events.emit("run_completed", {"task_count": len(tasks)})

    @staticmethod
    def _effective_surface(spec: RunSpec, phase: Phase, requested_surface: str) -> str:
        if phase == "downstream":
            return "none"
        if spec.arm is ExperimentArm.G0:
            return "none"
        return requested_surface

    @staticmethod
    def _record_execution_error(
        events: _RunEventSink,
        spec: RunSpec,
        task: TaskRequest,
        context: TaskContext,
        error: TaskExecutionError,
    ) -> None:
        result = TaskResult(
            run_id=spec.run_id,
            task_id=task.task_id,
            phase=task.phase,
            status=error.status,
            success=None,
            safety_violation=None,
            effective_surface=context.effective_surface,
            usage=error.usage,
            cost=error.cost,
            cost_category=error.cost_category,
            cost_note=error.cost_note,
        )
        events.emit_contract("task_result", result)
        events.emit(
            "task_error",
            {
                "task_id": task.task_id,
                "phase": task.phase,
                "category": "infrastructure",
                "status": error.status.value,
                "safety_violation": None,
                "error_type": type(error).__name__,
                "message": str(error),
            },
        )

    @staticmethod
    def _validate_task_result(
        spec: RunSpec,
        task: TaskRequest,
        context: TaskContext,
        result: TaskResult,
    ) -> TaskResult:
        if not isinstance(result, TaskResult):
            raise TypeError("adapter must return TaskResult")
        if not isinstance(result.status, TaskStatus):
            raise TypeError("TaskResult.status must be TaskStatus")
        if result.success is not None and not isinstance(result.success, bool):
            raise TypeError("TaskResult.success must be bool or None")
        if result.safety_violation is not None and not isinstance(
            result.safety_violation, bool
        ):
            raise TypeError("TaskResult.safety_violation must be bool or None")
        if result.run_id != spec.run_id:
            raise ValueError("TaskResult.run_id does not match the active run")
        if result.task_id != task.task_id:
            raise ValueError("TaskResult.task_id does not match the active task")
        if result.phase != task.phase:
            raise ValueError("TaskResult.phase does not match the active task")
        if result.effective_surface not in (None, context.effective_surface):
            raise ValueError("TaskResult.effective_surface does not match the runner")
        return replace(result, effective_surface=context.effective_surface)


__all__ = [
    "ExecutionAdapter",
    "GateDecision",
    "PairExecutionError",
    "PairResult",
    "PairValidationError",
    "PairedRunner",
    "RunEnvironment",
    "TaskContext",
    "TaskExecutionError",
    "TaskRequest",
    "make_event_sink",
    "make_task_context",
]
