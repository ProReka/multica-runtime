#!/usr/bin/env python3
"""Multica runtime autoscaler — task-driven, one runtime-role per service.

Why task-driven instead of board state
--------------------------------------
An agent needs its runtime awake for many trigger kinds: a direct message, an
@mention in a comment, a reply, or an issue assignment. Every one of those
creates an execution task server-side immediately, with a non-terminal status
(queued/dispatched/running) — even when no runtime is online to pick it up.
That pending task is the real scale-up signal.

Counting `issue list --status todo` misses DMs, mentions and replies, and counts
work that is not assigned to any agent. So this autoscaler looks at each
agent's task stream instead.

Model: one role per service
---------------------------
Multica binds an agent to a runtime via `agent.runtime_id`, and a runtime keeps
its id as long as its daemon keeps the same `MULTICA_DAEMON_ID`. Each role is
therefore a single service whose container pins a fixed daemon id and scales
`desiredCount` 0↔1. Parallelism inside a role comes from
`MULTICA_DAEMON_MAX_CONCURRENT_TASKS`, not from replicas: two containers sharing
one daemon id would collide on task claims.

Loop, per tick
--------------
    agents   = agent list            # agent -> runtime
    runtimes = runtime list          # daemon id -> runtime
    for each role:
        pending = non-terminal tasks of the agents bound to this role
        want    = 1 if pending > 0 else 0
        actual  = live desiredCount (read every tick, never trusted from memory)
        scale when want != actual, subject to the scale-down guards

Scale-down guards
-----------------
1. Cooldown — after a scale-down, wait AUTOSCALER_SCALEDOWN_COOLDOWN seconds
   before scaling down again. Stops up/down flapping.
2. Grace — pending must have been 0 continuously for AUTOSCALER_SCALEDOWN_GRACE
   seconds. Absorbs the gap between a finished task and the next one.
3. Active task — even with pending = 0, query the agents once more for a task
   in running/in_progress/claimed state. The daemon can mark a task terminal
   while the agent CLI is still streaming results; killing the runtime then
   loses work.

Stuck detection
---------------
A runtime can be up (container healthy, desiredCount 1) and still never claim
work, e.g. after an agent got bound to a stale runtime registration. The
healthcheck cannot see that. So for every role with replicas >= 1, the
autoscaler fingerprints the set of unclaimed tasks (queued/pending/dispatched).
When that set stays non-empty and unchanged for AUTOSCALER_STUCK_AFTER seconds,
the role is logged as STUCK. `running` tasks are not counted: a healthy long
task does not change status for an hour. With AUTOSCALER_ZOMBIE_RECYCLE=1 the
autoscaler also forces a new deployment of that service; that cuts whatever the
worker is doing, so it is opt-in.

Configuration
-------------
    AUTOSCALER_PLATFORM             ecs | swarm               (required)
    AUTOSCALER_RUNTIMES             JSON array, or a path to a JSON file
        [{"daemon_id": "multica-php", "service": "multica-php"}]
    AUTOSCALER_INTERVAL             seconds between ticks     (default 60)
    AUTOSCALER_SCALEDOWN_COOLDOWN   seconds                   (default 300)
    AUTOSCALER_SCALEDOWN_GRACE      seconds                   (default 120)
    AUTOSCALER_TASK_LIMIT           tasks fetched per agent   (default 20)
    AUTOSCALER_ECS_CLUSTER          ECS cluster               (required for ecs)
    AUTOSCALER_STUCK_AFTER          seconds; 0 disables       (default 900)
    AUTOSCALER_ZOMBIE_RECYCLE       1 = redeploy a stuck role (default 0)
    AUTOSCALER_METRICS              1 = CloudWatch metrics    (default 0)
    AUTOSCALER_METRIC_NAMESPACE     CloudWatch namespace      (default multica/autoscaler)
    MULTICA_TOKEN                   Multica personal token    (required)
    MULTICA_SERVER_URL              self-hosted Multica       (optional)
    MULTICA_WORKSPACE               CLI default workspace     (optional)

Legacy single-pool mode
-----------------------
When AUTOSCALER_RUNTIMES is unset, the autoscaler falls back to counting issues
at AUTOSCALER_PENDING_STATUSES (default "todo") and scaling one service by
ceil(pending / AUTOSCALER_TASKS_PER_WORKER). It is kept for existing
deployments; new deployments should use per-role mode.

Commands
--------
    multica-autoscaler                 # run the loop
    multica-autoscaler --once          # one tick, then exit
    multica-autoscaler --check         # validate config, exit 0/2
    multica-autoscaler --health        # heartbeat check, for HEALTHCHECK

Environment overrides: --dry-run also works via AUTOSCALER_DRY_RUN=1.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from math import ceil
from pathlib import Path
from typing import Any, Iterable

# Task statuses that mean "this agent still needs a runtime awake".
NON_TERMINAL = {"queued", "dispatched", "running", "pending", "in_progress", "claimed"}
# Task statuses that mean the agent CLI is executing right now.
ACTIVE_STATUSES = {"running", "in_progress", "claimed"}
# Task statuses no daemon has claimed yet. A live daemon takes these within
# seconds, so a set that never changes means the runtime is not taking work.
UNCLAIMED_STATUSES = {"queued", "pending", "dispatched"}

DEFAULT_HEALTH_FILE = "/tmp/multica-autoscaler.heartbeat"
CLI_TIMEOUT = 60


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def log(msg: str) -> None:
    print(f"[autoscaler] {msg}", file=sys.stderr, flush=True)


def env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


def env_int(name: str, default: int) -> int:
    try:
        return int(env(name, str(default)) or default)
    except (TypeError, ValueError):
        log(f"WARN: {name} is not an integer; using {default}")
        return default


def env_bool(name: str, default: bool = False) -> bool:
    value = (env(name) or "").strip().lower()
    if not value:
        return default
    return value in {"1", "true", "yes", "on"}


def run(cmd: list[str], timeout: int = CLI_TIMEOUT) -> subprocess.CompletedProcess[str]:
    """Run a command with a timeout; never let a hung CLI freeze the loop."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        log(f"WARN: `{cmd[0]} {cmd[1] if len(cmd) > 1 else ''}` timed out after {timeout}s")
        return subprocess.CompletedProcess(cmd, 124, "", "timeout")
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, "", f"{cmd[0]}: not found")


def run_json(cmd: list[str], timeout: int = CLI_TIMEOUT) -> Any:
    """Run a Multica CLI command and parse JSON stdout; None on failure."""
    result = run(cmd, timeout)
    if result.returncode != 0:
        log(f"WARN: `{' '.join(cmd)}` failed: {result.stderr.strip()}")
        return None
    try:
        return json.loads(result.stdout or "null")
    except json.JSONDecodeError:
        log(f"WARN: non-JSON output from `{' '.join(cmd)}`")
        return None


def as_list(data: Any, *keys: str) -> list[dict[str, Any]]:
    """Unwrap `{key: [...]}` envelopes, or accept a bare list."""
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        for key in keys:
            value = data.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
    return []


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Role:
    daemon_id: str
    service: str
    spot: bool = False


@dataclass(frozen=True)
class Settings:
    platform: str
    interval: int
    cooldown: int
    grace: int
    task_limit: int
    dry_run: bool
    once: bool
    health_file: str
    stuck_after: int = 0
    zombie_recycle: bool = False
    metrics: bool = False
    metric_namespace: str = "multica/autoscaler"
    spot_fallback_after: int = 180


def load_runtimes(raw: str | None) -> list[Role] | None:
    """Parse AUTOSCALER_RUNTIMES (inline JSON or a path to a JSON file)."""
    if not raw:
        return None
    text = raw
    if raw.lstrip().startswith(("/", "./", "~")):
        path = Path(raw).expanduser()
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ValueError(f"cannot read {path}: {exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"AUTOSCALER_RUNTIMES is not valid JSON: {exc}") from exc
    if not isinstance(data, list) or not data:
        raise ValueError("AUTOSCALER_RUNTIMES must be a non-empty JSON array")
    roles: list[Role] = []
    seen_daemons: set[str] = set()
    seen_services: set[str] = set()
    for item in data:
        if not isinstance(item, dict):
            raise ValueError("each AUTOSCALER_RUNTIMES entry must be an object")
        daemon_id = str(item.get("daemon_id") or "").strip()
        service = str(item.get("service") or "").strip()
        if not daemon_id or not service:
            raise ValueError('each entry needs "daemon_id" and "service"')
        if daemon_id in seen_daemons:
            raise ValueError(f"duplicate daemon_id: {daemon_id}")
        if service in seen_services:
            raise ValueError(f"duplicate service: {service}")
        seen_daemons.add(daemon_id)
        seen_services.add(service)
        roles.append(Role(daemon_id=daemon_id, service=service, spot=bool(item.get("spot", False))))
    return roles


def load_settings(args: argparse.Namespace) -> Settings:
    platform = env("AUTOSCALER_PLATFORM") or ""
    if platform not in {"ecs", "swarm"}:
        raise ValueError(f"AUTOSCALER_PLATFORM must be ecs or swarm (got {platform!r})")
    if platform == "ecs" and not env("AUTOSCALER_ECS_CLUSTER"):
        raise ValueError("AUTOSCALER_ECS_CLUSTER is required when AUTOSCALER_PLATFORM=ecs")
    return Settings(
        platform=platform,
        interval=max(5, env_int("AUTOSCALER_INTERVAL", 60)),
        cooldown=max(0, env_int("AUTOSCALER_SCALEDOWN_COOLDOWN", 300)),
        grace=max(0, env_int("AUTOSCALER_SCALEDOWN_GRACE", 120)),
        task_limit=max(1, env_int("AUTOSCALER_TASK_LIMIT", 20)),
        dry_run=bool(args.dry_run) or env_bool("AUTOSCALER_DRY_RUN"),
        once=bool(args.once) or env_bool("AUTOSCALER_ONCE"),
        health_file=env("AUTOSCALER_HEALTH_FILE", DEFAULT_HEALTH_FILE) or DEFAULT_HEALTH_FILE,
        stuck_after=max(0, env_int("AUTOSCALER_STUCK_AFTER", 900)),
        zombie_recycle=env_bool("AUTOSCALER_ZOMBIE_RECYCLE"),
        metrics=env_bool("AUTOSCALER_METRICS"),
        metric_namespace=env("AUTOSCALER_METRIC_NAMESPACE", "multica/autoscaler") or "multica/autoscaler",
        spot_fallback_after=max(0, env_int("AUTOSCALER_SPOT_FALLBACK_AFTER", 180)),
    )


# ---------------------------------------------------------------------------
# Multica state
# ---------------------------------------------------------------------------
def multica_login() -> bool:
    token = env("MULTICA_TOKEN")
    if not token:
        log("FATAL: MULTICA_TOKEN is not set")
        return False
    server = env("MULTICA_SERVER_URL")
    if server:
        run(["multica", "config", "set", "server_url", server])
    result = run(["multica", "login", "--token", token], timeout=30)
    if result.returncode != 0:
        log(f"FATAL: Multica login failed: {result.stderr.strip()}")
        return False
    workspace = env("MULTICA_WORKSPACE")
    if workspace:
        run(["multica", "workspace", "switch", workspace], timeout=30)
    log("Multica login OK")
    return True


def agents_by_runtime() -> dict[str, list[dict[str, Any]]]:
    """runtime_id -> agents bound to it."""
    agents = as_list(run_json(["multica", "agent", "list", "--output", "json"]), "agents")
    grouped: dict[str, list[dict[str, Any]]] = {}
    for agent in agents:
        runtime_id = agent.get("runtime_id")
        if runtime_id:
            grouped.setdefault(str(runtime_id), []).append(agent)
    return grouped


def runtime_id_for_daemon(
    daemon_id: str, by_runtime: dict[str, list[dict[str, Any]]]
) -> str | None:
    """Runtime id for a daemon, preferring the registration agents are bound to.

    A daemon registers one runtime per bundled AI CLI (claude + opencode share
    MULTICA_DAEMON_ID), and an agent is bound to exactly one of them. Picking
    blindly ("first match") can resolve to the CLI with no agents, report
    pending=0 forever, and scale the role down mid-work.
    """
    runtimes = as_list(run_json(["multica", "runtime", "list", "--output", "json"]), "runtimes")
    candidates = [
        str(rt["id"]) for rt in runtimes
        if rt.get("daemon_id") == daemon_id and rt.get("id")
    ]
    if not candidates:
        return None
    for runtime_id in candidates:
        if by_runtime.get(runtime_id):
            return runtime_id
    return candidates[0]


def agent_task_counts(agent_id: str, limit: int) -> tuple[int, bool, list[str]]:
    """(non-terminal count, has-actively-running-task, unclaimed ids) for one agent."""
    data = run_json(["multica", "agent", "tasks", agent_id, "--output", "json"])
    tasks = as_list(data, "tasks")
    if limit > 0:
        tasks = tasks[:limit]  # newest first; non-terminal tasks are recent
    pending = sum(
        1 for task in tasks
        if str(task.get("status", "")).lower() in NON_TERMINAL
    )
    running = any(
        str(task.get("status", "")).lower() in ACTIVE_STATUSES
        for task in tasks
    )
    unclaimed = [
        str(task.get("id")) for task in tasks
        if str(task.get("status", "")).lower() in UNCLAIMED_STATUSES
    ]
    return pending, running, unclaimed


def role_state(
    role: Role,
    by_runtime: dict[str, list[dict[str, Any]]],
    limit: int,
) -> tuple[int, bool, str]:
    """(pending, running, unclaimed fingerprint) across this role's agents."""
    runtime_id = runtime_id_for_daemon(role.daemon_id, by_runtime)
    if runtime_id is None:
        # The role has never registered, so nothing can be routed to it yet.
        # Zero is the only truthful answer; the first task will appear once the
        # runtime exists.
        return 0, False, ""
    pending = 0
    running = False
    unclaimed: list[str] = []
    for agent in by_runtime.get(runtime_id, []):
        agent_id = agent.get("id")
        if not agent_id:
            continue
        agent_pending, agent_running, agent_unclaimed = agent_task_counts(str(agent_id), limit)
        pending += agent_pending
        running = running or agent_running
        unclaimed += agent_unclaimed
    return pending, running, ",".join(sorted(unclaimed))


# ---------------------------------------------------------------------------
# Scaling decisions (pure, unit-tested)
# ---------------------------------------------------------------------------
def wanted_replicas(pending: int) -> int:
    return 1 if pending > 0 else 0


def scale_down_blocked(
    *,
    now: float,
    last_scaledown: float,
    zero_since: float | None,
    running: bool,
    cooldown: int,
    grace: int,
) -> str | None:
    """Return a human-readable reason to hold, or None when scaling down is safe."""
    if now - last_scaledown < cooldown:
        return f"cooldown {int(now - last_scaledown)}/{cooldown}s"
    if zero_since is None:
        return "grace clock not started"
    zero_for = now - zero_since
    if zero_for < grace:
        return f"grace {int(zero_for)}/{grace}s"
    if running:
        return "task still running"
    return None


def track_stuck(
    *,
    now: float,
    since: float | None,
    last_fingerprint: str,
    fingerprint: str,
    replicas: int,
) -> tuple[float | None, int]:
    """Advance the stuck clock; return (new since, seconds stuck).

    The clock runs only while a worker should be up and the same non-empty set
    of unclaimed tasks is seen tick after tick. Any claim or new arrival
    changes the fingerprint and restarts it.
    """
    if replicas < 1 or not fingerprint:
        return None, 0
    if since is None or fingerprint != last_fingerprint:
        return now, 0
    return since, int(now - since)


def metric_data(rows: list[tuple[str, str, str, float]]) -> list[dict[str, Any]]:
    """CloudWatch MetricData: one entry per (role, name, unit, value) + Heartbeat.

    Heartbeat has no dimension so one alarm with treat_missing_data=breaching
    also catches the autoscaler itself dying.
    """
    data: list[dict[str, Any]] = [
        {
            "MetricName": name,
            "Dimensions": [{"Name": "Role", "Value": role}],
            "Value": float(value),
            "Unit": unit,
        }
        for role, name, unit, value in rows
    ]
    data.append({"MetricName": "Heartbeat", "Value": 1.0, "Unit": "Count"})
    return data


def spot_fallback_decision(
    *,
    now: float,
    since: float | None,
    after: int,
    statuses: list[str],
    pending_ages: list[float],
) -> tuple[float | None, bool, str]:
    """Decide Spot fallback; return (new_since, due, reason).

    "No tasks" uses a clock (window since condition first seen).
    "All tasks PENDING and all pending ages >= after" triggers immediately from
    task createdAt (covers long-pending tasks and autoscaler restart mid-incident).
    """
    upper = [str(s).upper() for s in statuses]
    no_running = not any(s == "RUNNING" for s in upper)
    no_tasks = len(upper) == 0
    all_pending_over = bool(upper) and no_running and len(pending_ages) == len(upper) and all(
        age >= after for age in pending_ages
    )
    if not no_running or (not no_tasks and not all_pending_over):
        return None, False, ""
    if all_pending_over:
        oldest = int(max(pending_ages)) if pending_ages else 0
        return since, True, f"task PENDING {oldest}s on FARGATE_SPOT"
    # no tasks: wait for the condition window
    if since is None:
        since = now
    due = (now - since) >= after
    return since, due, "no tasks"


def ecs_task_ages(service: str, cluster: str) -> tuple[list[str], list[float]] | None:
    """Return (statuses, pending_ages_seconds) for service tasks, or None on error.

    pending_ages_seconds contains age(now-createdAt) for tasks whose lastStatus is PENDING.
    """
    listed = run(["aws", "ecs", "list-tasks", "--cluster", cluster, "--service-name", service,
                  "--desired-status", "RUNNING"])
    if listed.returncode != 0:
        log(f"WARN: ecs list-tasks {service} failed: {listed.stderr.strip()}")
        return None
    try:
        task_arns = (json.loads(listed.stdout or "{}") or {}).get("taskArns") or []
    except json.JSONDecodeError:
        log(f"WARN: ecs list-tasks {service}: non-JSON output")
        return None
    if not task_arns:
        return [], []
    described = run(["aws", "ecs", "describe-tasks", "--cluster", cluster, "--tasks", *task_arns])
    if described.returncode != 0:
        log(f"WARN: ecs describe-tasks {service} failed: {described.stderr.strip()}")
        return None
    try:
        tasks = (json.loads(described.stdout or "{}") or {}).get("tasks") or []
    except json.JSONDecodeError:
        log(f"WARN: ecs describe-tasks {service}: non-JSON output")
        return None
    now = time.time()
    statuses: list[str] = []
    pending_ages: list[float] = []
    for t in tasks:
        if not isinstance(t, dict):
            continue
        status = str(t.get("lastStatus") or "")
        statuses.append(status)
        if status.upper() == "PENDING":
            created = t.get("createdAt")
            age = 0.0
            if isinstance(created, (int, float)):
                # aws cli json may emit epoch seconds in some modes, epoch millis in others
                ts = float(created)
                if ts > 10_000_000_000:
                    ts = ts / 1000.0
                age = max(0.0, now - ts)
            elif isinstance(created, str):
                try:
                    ts = datetime.fromisoformat(created.replace("Z", "+00:00")).timestamp()
                    age = max(0.0, now - ts)
                except Exception:
                    age = 0.0
            pending_ages.append(age)
    return statuses, pending_ages


# ---------------------------------------------------------------------------
# Platform adapters
# ---------------------------------------------------------------------------
def scale_service(settings: Settings, service: str, replicas: int) -> bool:
    if settings.dry_run:
        log(f"[dry-run] would scale {service} → {replicas}")
        return True
    if settings.platform == "ecs":
        cluster = env("AUTOSCALER_ECS_CLUSTER") or ""
        result = run([
            "aws", "ecs", "update-service",
            "--cluster", cluster,
            "--service", service,
            "--desired-count", str(replicas),
        ])
        if result.returncode != 0:
            log(f"WARN: ecs update-service {service}={replicas} failed: {result.stderr.strip()}")
            return False
        return True
    result = run(["docker", "service", "scale", "--detach", f"{service}={replicas}"])
    if result.returncode != 0:
        log(f"WARN: swarm scale {service}={replicas} failed: {result.stderr.strip()}")
        return False
    return True


def update_ecs_service(settings: Settings, service: str, **kwargs: Any) -> bool:
    """Low-level ECS update-service wrapper."""
    cluster = env("AUTOSCALER_ECS_CLUSTER") or ""
    cmd = ["aws", "ecs", "update-service", "--cluster", cluster, "--service", service]
    if "desired_count" in kwargs and kwargs["desired_count"] is not None:
        cmd += ["--desired-count", str(int(kwargs["desired_count"]))]
    if "capacity_provider" in kwargs and kwargs["capacity_provider"]:
        provider = str(kwargs["capacity_provider"])
        cmd += ["--capacity-provider-strategy", f"capacityProvider={provider},weight=1,base=0"]
    if kwargs.get("force_new_deployment"):
        cmd.append("--force-new-deployment")
    if settings.dry_run:
        log(f"[dry-run] would run: {' '.join(cmd)}")
        return True
    result = run(cmd)
    if result.returncode != 0:
        log(f"WARN: ecs update-service {service} failed: {result.stderr.strip()}")
        return False
    return True


def set_capacity_provider(settings: Settings, service: str, provider: str, *, force_new_deployment: bool = False) -> bool:
    """Set ECS service capacity provider strategy (FARGATE or FARGATE_SPOT)."""
    return update_ecs_service(settings, service, capacity_provider=provider, force_new_deployment=force_new_deployment)


def recycle_service(settings: Settings, service: str) -> bool:
    """Replace a running-but-wedged worker with a fresh one."""
    if settings.dry_run:
        log(f"[dry-run] would force a new deployment of {service}")
        return True
    if settings.platform == "ecs":
        cmd = [
            "aws", "ecs", "update-service",
            "--cluster", env("AUTOSCALER_ECS_CLUSTER") or "",
            "--service", service, "--force-new-deployment",
        ]
    else:
        cmd = ["docker", "service", "update", "--detach", "--force", service]
    result = run(cmd)
    if result.returncode != 0:
        log(f"WARN: recycle {service} failed: {result.stderr.strip()}")
        return False
    return True


def publish_metrics(settings: Settings, rows: list[tuple[str, str, str, float]]) -> None:
    """One put-metric-data call per tick, so API calls stay flat as roles grow."""
    if not settings.metrics:
        return
    payload = json.dumps(metric_data(rows))
    if settings.dry_run:
        log(f"[dry-run] would put-metric-data {settings.metric_namespace}: {payload}")
        return
    result = run([
        "aws", "cloudwatch", "put-metric-data",
        "--namespace", settings.metric_namespace,
        "--metric-data", payload,
    ])
    if result.returncode != 0:
        log(f"WARN: put-metric-data failed: {result.stderr.strip()}")


def live_replicas(settings: Settings, service: str) -> int | None:
    """Read the service's current desired count; None when unreadable."""
    desired, _ = live_service_state(settings, service)
    return desired


def live_service_state(settings: Settings, service: str) -> tuple[int | None, str | None]:
    """Return (desiredCount, primary capacity provider) or (None, None)."""
    if settings.platform == "ecs":
        cluster = env("AUTOSCALER_ECS_CLUSTER") or ""
        result = run([
            "aws", "ecs", "describe-services",
            "--cluster", cluster, "--services", service,
        ])
        if result.returncode != 0:
            log(f"WARN: ecs describe-services {service} failed: {result.stderr.strip()}")
            return None, None
        try:
            data = json.loads(result.stdout or "null")
            services = (data or {}).get("services") if isinstance(data, dict) else None
            if not services:
                log(f"WARN: ecs describe-services {service}: service not found")
                return None, None
            svc = services[0]
            desired = int(svc.get("desiredCount"))
            provider = None
            strategy = svc.get("capacityProviderStrategy") or []
            if isinstance(strategy, list) and strategy:
                first = strategy[0]
                if isinstance(first, dict):
                    provider = str(first.get("capacityProvider") or "") or None
            return desired, provider
        except (json.JSONDecodeError, TypeError, ValueError):
            log(f"WARN: ecs describe-services {service}: unusable output")
            return None, None

    result = run([
        "docker", "service", "inspect",
        "--format", "{{.Spec.Mode.Replicated.Replicas}}", service,
    ])
    if result.returncode != 0:
        log(f"WARN: swarm inspect {service} failed: {result.stderr.strip()}")
        return None, None
    try:
        return int((result.stdout or "").strip()), None
    except (TypeError, ValueError):
        log(f"WARN: swarm inspect {service}: bad replica count")
        return None, None


# ---------------------------------------------------------------------------
# Per-role loop
# ---------------------------------------------------------------------------
@dataclass
class RoleRuntimeState:
    current: int = -1
    last_scaledown: float = 0.0
    zero_since: float | None = None
    scaled: int = 0
    stuck_since: float | None = None
    unclaimed: str = ""
    spot_fallback_since: float | None = None
    spot_fallback_active: bool = False


def heartbeat(settings: Settings, info: dict[str, Any] | None = None) -> None:
    payload = {"ts": time.time(), "platform": settings.platform}
    if info:
        payload.update(info)
    try:
        Path(settings.health_file).write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        pass


def check_health(settings: Settings) -> int:
    try:
        data = json.loads(Path(settings.health_file).read_text(encoding="utf-8"))
        age = time.time() - float(data.get("ts", 0))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        log(f"unhealthy: no heartbeat at {settings.health_file}")
        return 1
    limit = settings.interval * 3 + 30
    if age > limit:
        log(f"unhealthy: last heartbeat {int(age)}s ago (limit {limit}s)")
        return 1
    log(f"healthy: last heartbeat {int(age)}s ago")
    return 0


class Stopper:
    """Cooperative SIGTERM/SIGINT handling so we finish the tick and exit clean."""

    def __init__(self) -> None:
        self.requested = False

    def install(self) -> None:
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, self._handle)

    def _handle(self, signum: int, _frame: Any) -> None:
        log(f"received signal {signum}; finishing this tick")
        self.requested = True

    def sleep(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while not self.requested and time.monotonic() < deadline:
            time.sleep(min(1.0, deadline - time.monotonic()))


def run_tick(
    settings: Settings,
    roles: list[Role],
    state: dict[str, RoleRuntimeState],
) -> dict[str, int]:
    now = time.time()
    by_runtime = agents_by_runtime()
    summary: dict[str, int] = {}
    rows: list[tuple[str, str, str, float]] = []

    for role in roles:
        service = role.service
        role_state_entry = state[service]

        pending, running, unclaimed = role_state(role, by_runtime, settings.task_limit)
        want = wanted_replicas(pending)

        live, capacity_provider = live_service_state(settings, service)
        if live is not None:
            role_state_entry.current = live
        current = role_state_entry.current

        stuck_for = 0
        recycled_this_tick = False
        if settings.stuck_after > 0:
            role_state_entry.stuck_since, stuck_for = track_stuck(
                now=now,
                since=role_state_entry.stuck_since,
                last_fingerprint=role_state_entry.unclaimed,
                fingerprint=unclaimed,
                replicas=current,
            )
            role_state_entry.unclaimed = unclaimed
        rows.append((service, "PendingTasks", "Count", pending))
        rows.append((service, "StuckSeconds", "Seconds", stuck_for))

        fallback_triggered = False
        fallback_eligible = (
            settings.platform == "ecs"
            and role.spot
            and settings.spot_fallback_after > 0
            and current >= 1
            and want >= 1
        )
        if fallback_eligible:
            # Guard against repeated fallback (including after autoscaler restart).
            already_on_fargate = capacity_provider == "FARGATE" or role_state_entry.spot_fallback_active
            if already_on_fargate:
                role_state_entry.spot_fallback_active = True
                role_state_entry.spot_fallback_since = None
            else:
                ages = ecs_task_ages(service, env("AUTOSCALER_ECS_CLUSTER") or "")
                if ages is not None:
                    statuses, pending_ages = ages
                    role_state_entry.spot_fallback_since, due, reason_line = spot_fallback_decision(
                        now=now,
                        since=role_state_entry.spot_fallback_since,
                        after=settings.spot_fallback_after,
                        statuses=statuses,
                        pending_ages=pending_ages,
                    )
                    if due:
                        log(f"[{service}] spot fallback: {reason_line} → FARGATE")
                        if set_capacity_provider(settings, service, "FARGATE", force_new_deployment=True):
                            role_state_entry.spot_fallback_active = True
                            role_state_entry.spot_fallback_since = None
                            # fallback redeploys; don't also recycle as "stuck" same tick
                            role_state_entry.stuck_since = None
                            role_state_entry.unclaimed = ""
                            fallback_triggered = True
                # unreadable task state: keep clock as-is, don't guess
        else:
            if not (settings.platform == "ecs" and role.spot and settings.spot_fallback_after > 0):
                role_state_entry.spot_fallback_since = None

        if settings.stuck_after > 0 and stuck_for >= settings.stuck_after:
            count = len(unclaimed.split(","))
            log(f"[{service}] STUCK {stuck_for}s: {count} unclaimed task(s) while replicas={current}"
                " — runtime is up but not taking work")
            if not fallback_triggered and settings.zombie_recycle and recycle_service(settings, service):
                log(f"[{service}] recycled (force new deployment)")
                role_state_entry.stuck_since = None
                role_state_entry.unclaimed = ""
                role_state_entry.last_scaledown = now

        if pending > 0:
            role_state_entry.zero_since = None
        elif role_state_entry.zero_since is None:
            role_state_entry.zero_since = now

        summary[service] = want

        if current < 0:
            log(f"[{service}] pending={pending} desired={want} (service state unreadable; skipping)")
            continue

        if want == current:
            log(f"[{service}] pending={pending} running={int(running)} replicas={current} (unchanged)")
            continue

        if want < current:
            reason = scale_down_blocked(
                now=now,
                last_scaledown=role_state_entry.last_scaledown,
                zero_since=role_state_entry.zero_since,
                running=running,
                cooldown=settings.cooldown,
                grace=settings.grace,
            )
            if reason:
                log(f"[{service}] pending={pending} want=0 < replicas={current} — holding ({reason})")
                if reason == "task still running":
                    role_state_entry.zero_since = now
                continue

        log(f"[{service}] pending={pending} → scale {current} → {want}")
        if want == 0 and settings.platform == "ecs" and role.spot:
            # Restore Spot on scale-down to 0 in one call (ECS rejects capacity-provider
            # strategy change without force-new-deployment; desired 0 makes force safe).
            ok = update_ecs_service(
                settings, service,
                desired_count=0,
                capacity_provider="FARGATE_SPOT",
                force_new_deployment=True,
            )
            if not ok:
                log(f"[{service}] pending={pending} want=0 < replicas={current} — holding (spot restore/scale-down failed)")
                continue
            role_state_entry.last_scaledown = now
            role_state_entry.current = want
            role_state_entry.scaled += 1
            role_state_entry.spot_fallback_active = False
            role_state_entry.spot_fallback_since = None
            continue

        if scale_service(settings, service, want):
            if want < current:
                role_state_entry.last_scaledown = now
            role_state_entry.current = want
            role_state_entry.scaled += 1

    publish_metrics(settings, rows)
    heartbeat(settings, {"roles": {k: v for k, v in summary.items()}})
    return summary


def run_per_role(settings: Settings, roles: list[Role], stopper: Stopper) -> int:
    log(
        "per-role mode: "
        + ", ".join(f"{role.daemon_id}→{role.service}" for role in roles)
        + f" | interval={settings.interval}s cooldown={settings.cooldown}s"
        + f" grace={settings.grace}s dry_run={int(settings.dry_run)}"
        + f" stuck_after={settings.stuck_after}s recycle={int(settings.zombie_recycle)}"
        + f" metrics={int(settings.metrics)}"
    )
    state = {
        role.service: RoleRuntimeState(last_scaledown=time.time())
        for role in roles
    }
    while not stopper.requested:
        run_tick(settings, roles, state)
        if settings.once:
            break
        stopper.sleep(settings.interval)
    log("stopped")
    return 0


# ---------------------------------------------------------------------------
# Legacy single-pool mode
# ---------------------------------------------------------------------------
def legacy_pending_count() -> int:
    statuses = [
        status.strip()
        for status in (env("AUTOSCALER_PENDING_STATUSES", "todo") or "todo").split(",")
        if status.strip()
    ]
    total = 0
    for status in statuses:
        data = run_json([
            "multica", "issue", "list",
            "--status", status, "--output", "json", "--limit", "200",
        ])
        total += len(as_list(data, "issues"))
    return total


def legacy_desired(pending: int) -> int:
    per_worker = max(1, env_int("AUTOSCALER_TASKS_PER_WORKER", 2))
    minimum = max(0, env_int("AUTOSCALER_MIN_WORKERS", 0))
    maximum = max(minimum, env_int("AUTOSCALER_MAX_WORKERS", 10))
    wanted = ceil(pending / per_worker) if pending > 0 else 0
    return max(minimum, min(maximum, wanted))


def run_legacy(settings: Settings, stopper: Stopper) -> int:
    service = (
        env("AUTOSCALER_ECS_SERVICE")
        or env("AUTOSCALER_SWARM_SERVICE", "multica-worker")
        or "multica-worker"
    )
    log(f"legacy single-pool mode: service={service}")
    current = -1
    last_scaledown = time.time()
    while not stopper.requested:
        pending = legacy_pending_count()
        want = legacy_desired(pending)
        live = live_replicas(settings, service)
        if live is not None:
            current = live
        if want == current:
            log(f"pending={pending} want={want} (unchanged)")
        else:
            blocked = want < current and (time.time() - last_scaledown) < settings.cooldown
            if blocked:
                log(f"pending={pending} want={want} < current={current} — holding (cooldown)")
            else:
                log(f"pending={pending} → scale {service} {current} → {want}")
                if scale_service(settings, service, want):
                    if want < current:
                        last_scaledown = time.time()
                    current = want
        heartbeat(settings, {"pending": pending, "mode": "legacy"})
        if settings.once:
            break
        stopper.sleep(settings.interval)
    log("stopped")
    return 0


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------
def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="multica-autoscaler",
        description="Scale Multica runtime services from pending agent tasks.",
    )
    parser.add_argument("--once", action="store_true", help="run one tick and exit")
    parser.add_argument("--dry-run", action="store_true", help="log decisions, change nothing")
    parser.add_argument("--check", action="store_true", help="validate configuration and exit")
    parser.add_argument("--health", action="store_true", help="check the heartbeat file and exit")
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        settings = load_settings(args)
        roles = load_runtimes(env("AUTOSCALER_RUNTIMES"))
    except ValueError as exc:
        log(f"FATAL: {exc}")
        return 2

    if args.health:
        return check_health(settings)

    if args.check:
        log(
            f"config OK: platform={settings.platform} interval={settings.interval}s "
            f"cooldown={settings.cooldown}s grace={settings.grace}s "
            f"mode={'per-role' if roles else 'legacy'} roles={len(roles or [])}"
        )
        return 0

    if not multica_login():
        return 2

    stopper = Stopper()
    stopper.install()
    if roles:
        return run_per_role(settings, roles, stopper)
    log("AUTOSCALER_RUNTIMES unset — falling back to legacy single-pool mode")
    return run_legacy(settings, stopper)


if __name__ == "__main__":
    sys.exit(main())
