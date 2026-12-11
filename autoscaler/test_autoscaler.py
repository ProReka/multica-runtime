#!/usr/bin/env python3
"""Unit tests for the autoscaler's pure decision logic.

Run with:

    python3 -m unittest discover -s autoscaler -p 'test_*.py' -v

These deliberately avoid Multica, AWS and Docker: the parts that touch live
infrastructure are thin adapters around the functions tested here.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

import autoscaler as a


class WantedReplicasTests(unittest.TestCase):
    def test_any_pending_task_wakes_one_runtime(self) -> None:
        self.assertEqual(a.wanted_replicas(1), 1)
        self.assertEqual(a.wanted_replicas(7), 1)

    def test_no_pending_task_sleeps(self) -> None:
        self.assertEqual(a.wanted_replicas(0), 0)


class ScaleDownGuardTests(unittest.TestCase):
    def call(self, **overrides):
        values = {
            "now": 1_000.0,
            "last_scaledown": 0.0,
            "zero_since": 500.0,
            "running": False,
            "cooldown": 300,
            "grace": 120,
        }
        values.update(overrides)
        return a.scale_down_blocked(**values)

    def test_allows_when_every_guard_is_clear(self) -> None:
        self.assertIsNone(self.call())

    def test_cooldown_wins(self) -> None:
        reason = self.call(last_scaledown=900.0)
        self.assertIsNotNone(reason)
        self.assertIn("cooldown", reason or "")

    def test_grace_wins(self) -> None:
        reason = self.call(zero_since=950.0)
        self.assertIsNotNone(reason)
        self.assertIn("grace", reason or "")

    def test_missing_zero_timestamp_holds(self) -> None:
        reason = self.call(zero_since=None)
        self.assertEqual(reason, "grace clock not started")

    def test_running_task_wins(self) -> None:
        self.assertEqual(self.call(running=True), "task still running")

    def test_zero_grace_is_allowed(self) -> None:
        self.assertIsNone(self.call(zero_since=1_000.0, grace=0))


class StuckTrackerTests(unittest.TestCase):
    def call(self, **overrides):
        values = {
            "now": 1_000.0,
            "since": 100.0,
            "last_fingerprint": "t1,t2",
            "fingerprint": "t1,t2",
            "replicas": 1,
        }
        values.update(overrides)
        return a.track_stuck(**values)

    def test_same_unclaimed_set_counts_up(self) -> None:
        self.assertEqual(self.call(), (100.0, 900))

    def test_claim_or_arrival_restarts_clock(self) -> None:
        self.assertEqual(self.call(fingerprint="t2"), (1_000.0, 0))

    def test_first_sighting_starts_clock(self) -> None:
        self.assertEqual(self.call(since=None, last_fingerprint=""), (1_000.0, 0))

    def test_no_unclaimed_work_is_not_stuck(self) -> None:
        self.assertEqual(self.call(fingerprint=""), (None, 0))

    def test_scaled_to_zero_is_not_stuck(self) -> None:
        self.assertEqual(self.call(replicas=0), (None, 0))


class MetricDataTests(unittest.TestCase):
    def test_role_dimension_and_heartbeat(self) -> None:
        data = a.metric_data([("svc-a", "StuckSeconds", "Seconds", 42)])
        self.assertEqual(data[0], {
            "MetricName": "StuckSeconds",
            "Dimensions": [{"Name": "Role", "Value": "svc-a"}],
            "Value": 42.0,
            "Unit": "Seconds",
        })
        self.assertEqual(data[-1], {"MetricName": "Heartbeat", "Value": 1.0, "Unit": "Count"})

    def test_heartbeat_even_without_roles(self) -> None:
        self.assertEqual([d["MetricName"] for d in a.metric_data([])], ["Heartbeat"])


class LoadRuntimesTests(unittest.TestCase):
    def test_parses_inline_json(self) -> None:
        roles = a.load_runtimes(
            '[{"daemon_id":"multica-php","service":"multica-php"}]'
        )
        self.assertEqual(len(roles or []), 1)
        self.assertEqual(roles[0].daemon_id, "multica-php")  # type: ignore[index]
        self.assertFalse(roles[0].spot)

    def test_parses_spot_flag(self) -> None:
        roles = a.load_runtimes(
            '[{"daemon_id":"multica-php","service":"multica-php","spot":true}]'
        )
        self.assertTrue(roles[0].spot)  # type: ignore[index]

    def test_parses_a_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "roles.json"
            path.write_text(
                json.dumps([{"daemon_id": "a", "service": "svc-a"}]),
                encoding="utf-8",
            )
            roles = a.load_runtimes(str(path))
        self.assertEqual(roles, [a.Role("a", "svc-a")])

    def test_unset_means_legacy_mode(self) -> None:
        self.assertIsNone(a.load_runtimes(None))
        self.assertIsNone(a.load_runtimes(""))

    def test_rejects_empty_array(self) -> None:
        with self.assertRaises(ValueError):
            a.load_runtimes("[]")

    def test_rejects_missing_fields(self) -> None:
        with self.assertRaises(ValueError):
            a.load_runtimes('[{"daemon_id":"a"}]')

    def test_rejects_duplicates(self) -> None:
        with self.assertRaises(ValueError):
            a.load_runtimes(
                '[{"daemon_id":"a","service":"x"},{"daemon_id":"a","service":"y"}]'
            )

    def test_rejects_duplicate_services(self) -> None:
        with self.assertRaises(ValueError):
            a.load_runtimes(
                '[{"daemon_id":"a","service":"x"},{"daemon_id":"b","service":"x"}]'
            )

    def test_rejects_bad_json(self) -> None:
        with self.assertRaises(ValueError):
            a.load_runtimes("{not json")


class AsListTests(unittest.TestCase):
    def test_accepts_bare_list(self) -> None:
        self.assertEqual(a.as_list([{"id": 1}], "agents"), [{"id": 1}])

    def test_unwraps_envelope(self) -> None:
        self.assertEqual(a.as_list({"agents": [{"id": 1}]}, "agents"), [{"id": 1}])

    def test_ignores_non_dict_items(self) -> None:
        self.assertEqual(a.as_list({"agents": [{"id": 1}, "x", None]}, "agents"), [{"id": 1}])

    def test_unknown_shape_is_empty(self) -> None:
        self.assertEqual(a.as_list({"nope": 1}, "agents"), [])
        self.assertEqual(a.as_list(None, "agents"), [])


class LegacyDesiredTests(unittest.TestCase):
    def setUp(self) -> None:
        self._saved = {k: os.environ.get(k) for k in (
            "AUTOSCALER_TASKS_PER_WORKER",
            "AUTOSCALER_MIN_WORKERS",
            "AUTOSCALER_MAX_WORKERS",
        )}

    def tearDown(self) -> None:
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_zero_pending_scales_to_zero(self) -> None:
        self.assertEqual(a.legacy_desired(0), 0)

    def test_ceil_division(self) -> None:
        os.environ["AUTOSCALER_TASKS_PER_WORKER"] = "2"
        self.assertEqual(a.legacy_desired(5), 3)

    def test_clamped_to_max(self) -> None:
        os.environ["AUTOSCALER_TASKS_PER_WORKER"] = "1"
        os.environ["AUTOSCALER_MAX_WORKERS"] = "2"
        self.assertEqual(a.legacy_desired(9), 2)

    def test_minimum_is_respected(self) -> None:
        os.environ["AUTOSCALER_MIN_WORKERS"] = "2"
        self.assertEqual(a.legacy_desired(0), 2)

class SpotFallbackLogicTests(unittest.TestCase):
    def test_no_tasks_triggers_when_over_threshold(self) -> None:
        since, due = a.spot_fallback_blocked(
            now=1000.0, since=700.0, after=180,
            no_running=True, has_pending_over=False, no_tasks=True,
        )
        self.assertEqual(since, 700.0)
        self.assertTrue(due)

    def test_pending_over_threshold_triggers(self) -> None:
        since, due = a.spot_fallback_blocked(
            now=1000.0, since=700.0, after=180,
            no_running=True, has_pending_over=True, no_tasks=False,
        )
        self.assertTrue(due)

    def test_pending_under_threshold_waits(self) -> None:
        since, due = a.spot_fallback_blocked(
            now=800.0, since=700.0, after=180,
            no_running=True, has_pending_over=True, no_tasks=False,
        )
        self.assertEqual(since, 700.0)
        self.assertFalse(due)

    def test_running_task_clears_window(self) -> None:
        since, due = a.spot_fallback_blocked(
            now=1000.0, since=700.0, after=180,
            no_running=False, has_pending_over=True, no_tasks=False,
        )
        self.assertIsNone(since)
        self.assertFalse(due)

    def test_condition_starts_clock(self) -> None:
        since, due = a.spot_fallback_blocked(
            now=1000.0, since=None, after=180,
            no_running=True, has_pending_over=False, no_tasks=True,
        )
        self.assertEqual(since, 1000.0)
        self.assertFalse(due)


class EcsSpotFallbackStateTests(unittest.TestCase):
    def test_no_tasks(self) -> None:
        no_running, no_tasks, over, reason = a.ecs_spot_fallback_state([], [], 180)
        self.assertTrue(no_running)
        self.assertTrue(no_tasks)
        self.assertFalse(over)
        self.assertIn("no tasks", reason)

    def test_all_pending_over(self) -> None:
        no_running, no_tasks, over, reason = a.ecs_spot_fallback_state(["PENDING", "PENDING"], [200.0, 240.0], 180)
        self.assertTrue(no_running)
        self.assertFalse(no_tasks)
        self.assertTrue(over)

    def test_pending_under(self) -> None:
        no_running, no_tasks, over, reason = a.ecs_spot_fallback_state(["PENDING"], [30.0], 180)
        self.assertTrue(no_running)
        self.assertFalse(over)

    def test_running_blocks(self) -> None:
        no_running, no_tasks, over, reason = a.ecs_spot_fallback_state(["RUNNING", "PENDING"], [300.0], 180)
        self.assertFalse(no_running)


class RunTickSpotFallbackTests(unittest.TestCase):
    def setUp(self) -> None:
        self._saved = {k: os.environ.get(k) for k in (
            "AUTOSCALER_PLATFORM", "AUTOSCALER_ECS_CLUSTER", "AUTOSCALER_RUNTIMES",
            "AUTOSCALER_SPOT_FALLBACK_AFTER",
        )}
        os.environ["AUTOSCALER_PLATFORM"] = "ecs"
        os.environ["AUTOSCALER_ECS_CLUSTER"] = "test-cluster"
        os.environ["AUTOSCALER_RUNTIMES"] = '[{"daemon_id":"d","service":"svc","spot":true}]'
        os.environ["AUTOSCALER_SPOT_FALLBACK_AFTER"] = "180"

    def tearDown(self) -> None:
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _settings(self, **kw):
        base = dict(
            platform="ecs", interval=60, cooldown=300, grace=120, task_limit=20,
            dry_run=False, once=False, health_file="/tmp/x", stuck_after=0,
            zombie_recycle=False, metrics=False, metric_namespace="m",
            spot_fallback_after=180,
        )
        base.update(kw)
        return a.Settings(**base)

    def _role(self, spot=True):
        return a.Role("d", "svc", spot=spot)

    def test_no_tasks_over_threshold_falls_back(self) -> None:
        # No ECS tasks at all, but Multica has pending work (want==1) so service should stay up.
        settings = self._settings()
        role = self._role()
        st = {role.service: a.RoleRuntimeState(current=1, zero_since=None)}
        calls = []
        orig_run = a.run
        orig_time = a.time.time
        def fake_run(cmd, timeout=a.CLI_TIMEOUT):
            calls.append(cmd)
            if cmd[:3] == ["aws","ecs","list-tasks"]:
                return a.subprocess.CompletedProcess(cmd, 0, '{"taskArns":[]}', "")
            if cmd[:3] == ["aws","ecs","describe-services"]:
                return a.subprocess.CompletedProcess(cmd, 0, '{"services":[{"desiredCount":1}]}', "")
            if cmd[:3] == ["aws","ecs","update-service"]:
                return a.subprocess.CompletedProcess(cmd, 0, "{}", "")
            return a.subprocess.CompletedProcess(cmd, 0, "", "")
        a.run = fake_run
        a.agents_by_runtime = lambda: {"rt1": [{"id": "agent1"}]}
        a.runtime_id_for_daemon = lambda *_: "rt1"
        a.agent_task_counts = lambda *_args, **_kw: (1, False, [])
        try:
            a.time.time = lambda: 100.0
            a.run_tick(settings, [role], st)  # starts clock
            self.assertEqual(st["svc"].spot_fallback_since, 100.0)
            self.assertFalse(st["svc"].spot_fallback_active)
            a.time.time = lambda: 400.0
            a.run_tick(settings, [role], st)  # past threshold
        finally:
            a.run = orig_run
            a.time.time = orig_time
        updates = [c for c in calls if c[:3] == ["aws","ecs","update-service"] and any("capacityProvider=FARGATE,weight=1" in x for x in c)]
        self.assertTrue(updates)
        self.assertTrue(any("--force-new-deployment" in c for c in updates))
        self.assertTrue(st["svc"].spot_fallback_active)

    def test_pending_over_threshold_falls_back(self) -> None:
        settings = self._settings()
        role = self._role()
        st = {role.service: a.RoleRuntimeState(current=1, zero_since=None, spot_fallback_since=100.0)}
        calls = []
        def fake_run(cmd, timeout=a.CLI_TIMEOUT):
            calls.append(cmd)
            if cmd[:3] == ["aws","ecs","list-tasks"]:
                return a.subprocess.CompletedProcess(cmd, 0, '{"taskArns":["arn:1"]}', "")
            if cmd[:3] == ["aws","ecs","describe-tasks"]:
                return a.subprocess.CompletedProcess(cmd, 0, '{"tasks":[{"lastStatus":"PENDING","createdAt":100}]}', "")
            if cmd[:3] == ["aws","ecs","describe-services"]:
                return a.subprocess.CompletedProcess(cmd, 0, '{"services":[{"desiredCount":1}]}', "")
            if cmd[:3] == ["aws","ecs","update-service"]:
                return a.subprocess.CompletedProcess(cmd, 0, "{}", "")
            return a.subprocess.CompletedProcess(cmd, 0, "", "")
        orig_run = a.run
        orig_time = a.time.time
        a.run = fake_run
        a.time.time = lambda: 500.0
        a.agents_by_runtime = lambda: {"rt1":[{"id":"a1"}]}
        a.runtime_id_for_daemon = lambda *_: "rt1"
        a.agent_task_counts = lambda *_a, **_k: (1, False, [])
        try:
            a.run_tick(settings, [role], st)
        finally:
            a.run = orig_run
            a.time.time = orig_time
        updates = [c for c in calls if c[:3] == ["aws","ecs","update-service"] and any("capacityProvider=FARGATE,weight=1" in x for x in c)]
        self.assertTrue(updates)

    def test_pending_under_threshold_no_fallback(self) -> None:
        settings = self._settings()
        role = self._role()
        st = {role.service: a.RoleRuntimeState(current=1, zero_since=None, spot_fallback_since=100.0)}
        calls = []
        def fake_run(cmd, timeout=a.CLI_TIMEOUT):
            calls.append(cmd)
            if cmd[:3] == ["aws","ecs","list-tasks"]:
                return a.subprocess.CompletedProcess(cmd, 0, '{"taskArns":["arn:1"]}', "")
            if cmd[:3] == ["aws","ecs","describe-tasks"]:
                # created 50s ago (< 180)
                return a.subprocess.CompletedProcess(cmd, 0, '{"tasks":[{"lastStatus":"PENDING","createdAt":450}]}', "")
            if cmd[:3] == ["aws","ecs","describe-services"]:
                return a.subprocess.CompletedProcess(cmd, 0, '{"services":[{"desiredCount":1}]}', "")
            return a.subprocess.CompletedProcess(cmd, 0, "", "")
        orig_run = a.run
        orig_time = a.time.time
        a.run = fake_run
        a.time.time = lambda: 500.0
        a.agents_by_runtime = lambda: {"rt1":[{"id":"a1"}]}
        a.runtime_id_for_daemon = lambda *_: "rt1"
        a.agent_task_counts = lambda *_a, **_k: (1, False, [])
        try:
            a.run_tick(settings, [role], st)
        finally:
            a.run = orig_run
            a.time.time = orig_time
        updates = [c for c in calls if c[:3] == ["aws","ecs","update-service"]]
        self.assertEqual(updates, [])

    def test_spot_false_never_fallback(self) -> None:
        settings = self._settings(cooldown=0, grace=0)
        role = self._role(spot=False)
        st = {role.service: a.RoleRuntimeState(current=1, zero_since=0.0, spot_fallback_since=100.0, last_scaledown=0.0)}
        calls = []
        def fake_run(cmd, timeout=a.CLI_TIMEOUT):
            calls.append(cmd)
            if cmd[:3] == ["aws","ecs","describe-services"]:
                return a.subprocess.CompletedProcess(cmd, 0, '{"services":[{"desiredCount":1}]}', "")
            if cmd[:3] == ["aws","ecs","update-service"]:
                return a.subprocess.CompletedProcess(cmd, 0, "{}", "")
            return a.subprocess.CompletedProcess(cmd, 0, "", "")
        orig_run = a.run
        orig_time = a.time.time
        a.run = fake_run
        a.time.time = lambda: 1000.0
        a.agents_by_runtime = lambda: {}
        a.runtime_id_for_daemon = lambda *_: "rt1"
        try:
            a.run_tick(settings, [role], st)
        finally:
            a.run = orig_run
            a.time.time = orig_time
        self.assertFalse(any(c[:3] == ["aws","ecs","list-tasks"] for c in calls))
        updates = [c for c in calls if c[:3] == ["aws","ecs","update-service"]]
        # scale-down may happen, but never a capacity-provider change
        self.assertFalse(any("--capacity-provider-strategy" in c for c in updates))

    def test_fallback_disabled_when_zero(self) -> None:
        settings = self._settings(spot_fallback_after=0)
        role = self._role()
        st = {role.service: a.RoleRuntimeState(current=1, zero_since=0.0, spot_fallback_since=100.0)}
        calls = []
        def fake_run(cmd, timeout=a.CLI_TIMEOUT):
            calls.append(cmd)
            if cmd[:3] == ["aws","ecs","describe-services"]:
                return a.subprocess.CompletedProcess(cmd, 0, '{"services":[{"desiredCount":1}]}', "")
            return a.subprocess.CompletedProcess(cmd, 0, "", "")
        orig_run = a.run
        a.run = fake_run
        a.agents_by_runtime = lambda: {}
        a.runtime_id_for_daemon = lambda *_: "rt1"
        try:
            a.run_tick(settings, [role], st)
        finally:
            a.run = orig_run
        self.assertFalse(any(c[:3] == ["aws","ecs","list-tasks"] for c in calls))

    def test_scale_down_to_zero_restores_spot(self) -> None:
        settings = self._settings(cooldown=0, grace=0)
        role = self._role()
        st = {role.service: a.RoleRuntimeState(current=1, zero_since=0.0, last_scaledown=0.0)}
        calls = []
        def fake_run(cmd, timeout=a.CLI_TIMEOUT):
            calls.append(cmd)
            if cmd[:3] == ["aws","ecs","list-tasks"]:
                return a.subprocess.CompletedProcess(cmd, 0, '{"taskArns":["arn:1"]}', "")
            if cmd[:3] == ["aws","ecs","describe-tasks"]:
                # running task exists -> no fallback; but we want scale-down path
                return a.subprocess.CompletedProcess(cmd, 0, '{"tasks":[{"lastStatus":"RUNNING","createdAt":100}]}', "")
            if cmd[:3] == ["aws","ecs","describe-services"]:
                return a.subprocess.CompletedProcess(cmd, 0, '{"services":[{"desiredCount":1}]}', "")
            if cmd[:3] == ["aws","ecs","update-service"]:
                return a.subprocess.CompletedProcess(cmd, 0, "{}", "")
            return a.subprocess.CompletedProcess(cmd, 0, "", "")
        orig_run = a.run
        orig_time = a.time.time
        a.run = fake_run
        a.time.time = lambda: 1000.0
        a.agents_by_runtime = lambda: {}
        a.runtime_id_for_daemon = lambda *_: "rt1"
        try:
            a.run_tick(settings, [role], st)
        finally:
            a.run = orig_run
            a.time.time = orig_time
        updates = [c for c in calls if c[:3] == ["aws","ecs","update-service"]]
        # first update should set FARGATE_SPOT, second scale to 0
        self.assertTrue(any(any("capacityProvider=FARGATE_SPOT" in x for x in c) for c in updates))
        self.assertTrue(any("--desired-count" in c and "0" in c for c in updates))
        spot_idx = next(i for i,c in enumerate(updates) if any("FARGATE_SPOT" in x for x in c))
        scale_idx = next(i for i,c in enumerate(updates) if "--desired-count" in c)
        self.assertLess(spot_idx, scale_idx)

    def test_dry_run_does_not_call_update_service(self) -> None:
        settings = self._settings(dry_run=True, cooldown=0, grace=0)
        role = self._role()
        st = {role.service: a.RoleRuntimeState(current=1, zero_since=0.0, last_scaledown=0.0, spot_fallback_since=100.0)}
        calls = []
        def fake_run(cmd, timeout=a.CLI_TIMEOUT):
            calls.append(cmd)
            if cmd[:3] == ["aws","ecs","list-tasks"]:
                return a.subprocess.CompletedProcess(cmd, 0, '{"taskArns":[]}', "")
            if cmd[:3] == ["aws","ecs","describe-services"]:
                return a.subprocess.CompletedProcess(cmd, 0, '{"services":[{"desiredCount":1}]}', "")
            return a.subprocess.CompletedProcess(cmd, 0, "", "")
        orig_run = a.run
        orig_time = a.time.time
        a.run = fake_run
        a.time.time = lambda: 500.0
        a.agents_by_runtime = lambda: {}
        a.runtime_id_for_daemon = lambda *_: "rt1"
        try:
            a.run_tick(settings, [role], st)
        finally:
            a.run = orig_run
            a.time.time = orig_time
        self.assertFalse(any(c[:3] == ["aws","ecs","update-service"] for c in calls))



if __name__ == "__main__":
    unittest.main()
