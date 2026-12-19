import json
import unittest
from unittest import mock

import dab_client
import dab_tester
import dab.content  # noqa: F401 - required before importing conformance on main
import conformance
import dab.health_check
from dab_checker import DabChecker
from result_json import TestResult
from util.enforcement_manager import EnforcementManager


class FakeClock:
    """Deterministic monotonic clock advanced by fake sleep and probe steps."""

    def __init__(self, start=0.0):
        self.now = float(start)

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += max(0.0, float(seconds))


class FakePowerCycleClient:
    """Mock DAB client simulating power-off, broker disconnect, and recovery timelines."""

    def __init__(self, clock, *, offline_at=4.0, broker_up_at=None, discoverable_at=30.0, healthy_at=30.0):
        self.clock = clock
        self.offline_at = offline_at
        self.broker_up_at = broker_up_at
        self.discoverable_at = discoverable_at
        self.healthy_at = healthy_at
        self.recovery_zero = None
        self.phase = "online"  # online -> waiting_offline -> recovering
        self._last_code = 200
        self._last_response = json.dumps({"status": 200, "healthy": True})
        self.timeouts_seen = []
        self.ensure_connected_calls = []
        self.disconnect_calls = 0

    def disconnect(self):
        self.disconnect_calls += 1

    def start_recovery_window(self):
        self.phase = "recovering"
        self.recovery_zero = self.clock()

    def _is_online_now(self):
        if self.phase == "online":
            return True
        if self.phase == "waiting_offline":
            return self.offline_at is None or self.clock() < self.offline_at
        elapsed = self.clock() - self.recovery_zero
        return self.healthy_at is not None and elapsed >= self.healthy_at

    def _is_discoverable_now(self):
        if self.phase == "online":
            return True
        if self.phase == "waiting_offline":
            return self.offline_at is None or self.clock() < self.offline_at
        elapsed = self.clock() - self.recovery_zero
        return self.discoverable_at is not None and elapsed >= self.discoverable_at

    def ensure_connected(self, timeout=3.0, force=False):
        self.ensure_connected_calls.append((timeout, force))
        if self.phase != "recovering" or self.broker_up_at is None:
            return True
        elapsed = self.clock() - self.recovery_zero
        if elapsed >= self.broker_up_at:
            return True
        self.clock.sleep(min(float(timeout), 1.0))
        return False

    def discover_devices(self, attempts=1, wait_seconds=1.0):
        self.clock.sleep(min(float(wait_seconds), 1.0))
        if self._is_discoverable_now():
            return [{"deviceId": "mock-device-1", "ip": "10.99.57.99"}]
        return []

    def request(self, device_id, operation, msg="{}", timeout=90):
        self.timeouts_seen.append((operation, timeout))
        if operation == "operations/list":
            self._last_code = 200
            self._last_response = json.dumps({"status": 200, "operations": ["health-check/get", "system/restart"]})
            return
        if operation == "health-check/get":
            if self.phase == "online":
                self._last_code = 200
                self._last_response = json.dumps({"status": 200, "healthy": True})
                return
            if self._is_online_now():
                self._last_code = 200
                self._last_response = json.dumps({"status": 200, "healthy": True})
                return
            if self._is_discoverable_now():
                # Device visible on DAB, still initializing health-check
                self._last_code = 200
                self._last_response = json.dumps({"status": 200, "healthy": False})
                return
            self.clock.sleep(min(float(timeout), 1.0))
            self._last_code = 100
            self._last_response = ""
            return
        self._last_code = 200
        self._last_response = json.dumps({"status": 200})

    def response(self):
        return self._last_response

    def last_error_code(self):
        return self._last_code

    def last_error_msg(self):
        return self._last_response


def _make_mock_tester(fake_client):
    tester = dab_tester.DabTester.__new__(dab_tester.DabTester)
    tester.dab_client = fake_client
    tester.dab_checker = DabChecker(tester)
    tester.verbose = False
    tester.dab_version = "2.1"
    tester.override_dab_version = "2.1"
    tester.logger = dab_tester.LOGGER
    tester.valid_dab_topics = dab_tester.load_valid_dab_topics()
    tester._preflight_before_each_test_or_raise = lambda device_id: None
    tester.return_home_calls = 0

    def _count_home(device_id, logs=None, delay=0.5):
        tester.return_home_calls += 1

    tester.return_to_home_after_test = _count_home
    return tester


class ConformanceOrderingTests(unittest.TestCase):
    def test_system_restart_is_last_and_power_cycle_recovery_precedes_it(self):
        cases = conformance.CONFORMANCE_TEST_CASE
        self.assertGreaterEqual(len(cases), 2)

        last_case = cases[-1]
        second_last_case = cases[-2]

        self.assertEqual(last_case[0], "system/restart")
        self.assertEqual(last_case[4], "Conformance")

        self.assertEqual(second_last_case[0], "health-check/get")
        self.assertIs(second_last_case[2], dab.health_check.power_cycle_recovery)
        self.assertEqual(second_last_case[3], 120000)
        self.assertEqual(second_last_case[4], "Physical Power Cycle Recovery")
        self.assertEqual(second_last_case[5], "2.0")
        self.assertFalse(second_last_case[6])

        # Ensure system/restart only appears once (moved, not duplicated)
        restart_indices = [idx for idx, tc in enumerate(cases) if tc[0] == "system/restart"]
        self.assertEqual(restart_indices, [len(cases) - 1])


class PowerCycleRecoveryTests(unittest.TestCase):
    def setUp(self):
        em = EnforcementManager()
        em.supported_operations = set()

    def _new_result(self, response_dict=None):
        payload = response_dict if response_dict is not None else {"status": 200, "healthy": True}
        return TestResult(
            "HealthCheckGetPhysicalPowerCycleRecovery",
            "mock-device-1",
            "health-check/get",
            "{}",
            "UNKNOWN",
            json.dumps(payload),
            [],
        )

    def test_recovery_succeeds_automatically_within_120s_without_manual_verification(self):
        clock = FakeClock()
        client = FakePowerCycleClient(clock, offline_at=4.0, discoverable_at=85.0, healthy_at=95.0)
        client.phase = "waiting_offline"
        tester = _make_mock_tester(client)
        tr = self._new_result()

        prompts = []

        def fake_input(prompt_text=""):
            prompts.append(prompt_text)
            client.start_recovery_window()
            return ""

        ok = dab.health_check.power_cycle_recovery(
            tr,
            durationInMs=15,
            expectedLatencyMs=120000,
            tester=tester,
            input_fn=fake_input,
            sleep_fn=clock.sleep,
            clock_fn=clock,
        )

        self.assertTrue(ok)
        # Only one input() prompt to confirm physical power reconnected (no Y/N verification)
        self.assertEqual(len(prompts), 1)
        self.assertEqual(json.loads(tr.response), {"status": 200, "healthy": True})
        self.assertTrue(any("confirmed OFFLINE" in line for line in tr.logs))
        self.assertTrue(any("automatically recovered online" in line for line in tr.logs))
        # Short per-probe timeouts were passed rather than blocking 90s
        health_timeouts = [t for op, t in client.timeouts_seen if op == "health-check/get"]
        self.assertTrue(health_timeouts and all(t <= 3.0 for t in health_timeouts))

    def test_recovery_succeeds_with_on_device_broker_reconnecting(self):
        clock = FakeClock()
        client = FakePowerCycleClient(
            clock, offline_at=2.0, broker_up_at=14.0, discoverable_at=20.0, healthy_at=20.0
        )
        client.phase = "waiting_offline"
        tester = _make_mock_tester(client)
        tr = self._new_result()

        def fake_input(_prompt=""):
            client.start_recovery_window()
            return ""

        ok = dab.health_check.power_cycle_recovery(
            tr,
            expectedLatencyMs=120000,
            tester=tester,
            input_fn=fake_input,
            sleep_fn=clock.sleep,
            clock_fn=clock,
        )

        self.assertTrue(ok)
        self.assertEqual(client.disconnect_calls, 1)
        self.assertGreater(len(client.ensure_connected_calls), 1)
        # First call(s) force a fresh socket until broker comes back; once up, force=False.
        self.assertTrue(client.ensure_connected_calls[0][1])
        self.assertFalse(client.ensure_connected_calls[-1][1])

    def test_fails_when_device_does_not_recover_within_120s(self):
        clock = FakeClock()
        client = FakePowerCycleClient(clock, offline_at=2.0, discoverable_at=None, healthy_at=None)
        client.phase = "waiting_offline"
        tester = _make_mock_tester(client)
        tr = self._new_result()

        def fake_input(_prompt=""):
            client.start_recovery_window()
            return ""

        ok = dab.health_check.power_cycle_recovery(
            tr,
            expectedLatencyMs=120000,
            tester=tester,
            input_fn=fake_input,
            sleep_fn=clock.sleep,
            clock_fn=clock,
        )

        self.assertFalse(ok)
        self.assertEqual(tr.response, "")
        self.assertTrue(any("did NOT come online" in line for line in tr.logs))

    def test_fails_when_device_recovers_after_120s_deadline(self):
        clock = FakeClock()
        client = FakePowerCycleClient(clock, offline_at=2.0, discoverable_at=125.0, healthy_at=125.0)
        client.phase = "waiting_offline"
        tester = _make_mock_tester(client)
        tr = self._new_result()

        def fake_input(_prompt=""):
            client.start_recovery_window()
            return ""

        ok = dab.health_check.power_cycle_recovery(
            tr,
            expectedLatencyMs=120000,
            tester=tester,
            input_fn=fake_input,
            sleep_fn=clock.sleep,
            clock_fn=clock,
        )

        self.assertFalse(ok)

    def test_fails_when_power_is_never_disconnected(self):
        clock = FakeClock()
        client = FakePowerCycleClient(clock, offline_at=None)
        client.phase = "waiting_offline"
        tester = _make_mock_tester(client)
        tr = self._new_result()

        input_called = []
        ok = dab.health_check.power_cycle_recovery(
            tr,
            expectedLatencyMs=120000,
            tester=tester,
            offline_timeout_sec=10.0,
            input_fn=lambda p="": input_called.append(p) or "",
            sleep_fn=clock.sleep,
            clock_fn=clock,
        )

        self.assertFalse(ok)
        self.assertEqual(input_called, [])
        self.assertTrue(any("remained online" in line for line in tr.logs))

    def test_fails_immediately_when_initial_health_check_unhealthy(self):
        clock = FakeClock()
        client = FakePowerCycleClient(clock)
        tester = _make_mock_tester(client)
        tr = self._new_result({"status": 200, "healthy": False})

        ok = dab.health_check.power_cycle_recovery(tr, tester=tester, sleep_fn=clock.sleep, clock_fn=clock)
        self.assertFalse(ok)

    def test_handles_eof_on_non_interactive_stdin(self):
        clock = FakeClock()
        client = FakePowerCycleClient(clock, offline_at=2.0, discoverable_at=5.0, healthy_at=5.0)
        client.phase = "waiting_offline"
        tester = _make_mock_tester(client)
        tr = self._new_result()

        def eof_input(_prompt=""):
            client.start_recovery_window()
            raise EOFError()

        ok = dab.health_check.power_cycle_recovery(
            tr,
            expectedLatencyMs=120000,
            tester=tester,
            input_fn=eof_input,
            sleep_fn=clock.sleep,
            clock_fn=clock,
        )
        self.assertTrue(ok)

    def test_execute_wires_tester_and_skips_return_to_home_for_power_cycle_and_restart(self):
        clock = FakeClock()
        client = FakePowerCycleClient(clock, offline_at=2.0, discoverable_at=5.0, healthy_at=5.0)
        tester = _make_mock_tester(client)

        power_cycle_case = conformance.CONFORMANCE_TEST_CASE[-2]
        real_fn = dab.health_check.power_cycle_recovery

        def wrapped(tr, dur=0, exp=120000, tester=None):
            client.phase = "waiting_offline"

            def fake_input(_prompt=""):
                client.start_recovery_window()
                return ""

            return real_fn(
                tr, dur, exp, tester=tester, input_fn=fake_input, sleep_fn=clock.sleep, clock_fn=clock
            )

        wrapped.takes_tester = True
        wrapped.skip_return_to_home = True
        patched_case = (
            power_cycle_case[0],
            power_cycle_case[1],
            wrapped,
            power_cycle_case[3],
            power_cycle_case[4],
            power_cycle_case[5],
            power_cycle_case[6],
        )

        res = tester.Execute("mock-device-1", patched_case)
        self.assertEqual(res.test_result, "PASS")
        self.assertEqual(tester.return_home_calls, 0)

        # Also verify system/restart skips return_to_home_after_test
        restart_case = conformance.CONFORMANCE_TEST_CASE[-1]
        with mock.patch("dab.system.YesNoQuestion", return_value=True):
            res_restart = tester.Execute("mock-device-1", restart_case)
        self.assertEqual(res_restart.test_result, "PASS")
        self.assertEqual(tester.return_home_calls, 0)


class DabClientReconnectTests(unittest.TestCase):
    def _make_client_with_broker(self):
        client = dab_client.DabClient()
        client._broker_address = "10.0.0.10"
        client._broker_port = 1883
        return client

    def test_returns_true_without_probing_when_connected_and_not_forced(self):
        client = self._make_client_with_broker()
        fake_mqtt = mock.MagicMock()
        fake_mqtt.is_connected.return_value = True
        client._DabClient__client = fake_mqtt

        with mock.patch("dab_client.socket.create_connection") as mock_sock:
            self.assertTrue(client.ensure_connected(timeout=1.0, force=False))
            mock_sock.assert_not_called()

    def test_returns_false_immediately_when_broker_port_unreachable(self):
        client = self._make_client_with_broker()
        fake_mqtt = mock.MagicMock()
        fake_mqtt.is_connected.return_value = True
        client._DabClient__client = fake_mqtt

        with mock.patch("dab_client.socket.create_connection", side_effect=OSError("unreachable")), \
             mock.patch("dab_client.mqtt.Client") as mock_mqtt_cls:
            self.assertFalse(client.ensure_connected(timeout=1.0, force=True))
            mock_mqtt_cls.assert_not_called()
            # Stale half-open client is torn down immediately before waiting on reboot
            fake_mqtt.disconnect.assert_called_once()
            fake_mqtt.loop_stop.assert_called_once()
            self.assertIs(client._DabClient__client, fake_mqtt)

    def test_force_reconnect_replaces_half_open_client_and_closes_old(self):
        client = self._make_client_with_broker()
        old_mqtt = mock.MagicMock()
        old_mqtt.is_connected.return_value = True
        old_mqtt.disconnect.side_effect = OSError("broken pipe")
        client._DabClient__client = old_mqtt

        new_mqtt = mock.MagicMock()
        new_mqtt.is_connected.return_value = True

        with mock.patch("dab_client.socket.create_connection") as mock_sock, \
             mock.patch("dab_client.mqtt.Client", return_value=new_mqtt) as mock_mqtt_cls:
            self.assertTrue(client.ensure_connected(timeout=1.0, force=True))
            mock_sock.assert_called_once()
            # Fresh unique client ID prevents session takeover ping-pong on external brokers.
            self.assertTrue(mock_mqtt_cls.call_args[0][0].startswith("mqtt5_client_"))
            self.assertIs(client._DabClient__client, new_mqtt)
            old_mqtt.disconnect.assert_called_once()
            old_mqtt.loop_stop.assert_called_once()

    def test_failed_handshake_cleans_up_new_client_and_preserves_old(self):
        client = self._make_client_with_broker()
        old_mqtt = mock.MagicMock()
        old_mqtt.is_connected.return_value = False
        client._DabClient__client = old_mqtt

        new_mqtt = mock.MagicMock()
        new_mqtt.is_connected.return_value = False

        with mock.patch("dab_client.socket.create_connection"), \
             mock.patch("dab_client.mqtt.Client", return_value=new_mqtt), \
             mock.patch("dab_client.sleep"):
            self.assertFalse(client.ensure_connected(timeout=0.2, force=True))
            self.assertIs(client._DabClient__client, old_mqtt)
            new_mqtt.disconnect.assert_called_once()
            new_mqtt.loop_stop.assert_called_once()


if __name__ == "__main__":
    unittest.main()
