import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import usb.benchcal as bc


def topology():
    return bc._drill_topology()


class ReaderLookupTest(unittest.TestCase):
    def test_same_endpoint_in_two_configurations_is_two_readers(self):
        topo = topology()
        a = topo.resolve(bc.ReaderKey(1, 0, 0, 0x81))
        b = topo.resolve(bc.ReaderKey(2, 0, 0, 0x81))
        self.assertIsNot(a, b)
        self.assertEqual(a.key.endpoint, b.key.endpoint)
        self.assertNotEqual(a.key.configuration, b.key.configuration)
        self.assertEqual(topo.config_for_endpoint(0x81), (1, 2))

    def test_alt_participates_in_identity(self):
        topo = topology()
        self.assertNotEqual(
            topo.resolve(bc.ReaderKey(1, 0, 0, 0x81)),
            topo.resolve(bc.ReaderKey(1, 0, 1, 0x02)),
        )
        with self.assertRaises(bc.ReaderLookupError):
            topo.resolve(bc.ReaderKey(1, 0, 1, 0x81))

    def test_undeclared_reader_is_rejected(self):
        with self.assertRaises(bc.ReaderLookupError):
            topology().resolve(bc.ReaderKey(2, 0, 1, 0x81))


class ScheduleTest(unittest.TestCase):
    def test_started_split_group_is_completed_before_switch(self):
        topo = topology()
        groups = bc._drill_groups()
        duty = bc._drill_duty(topo)
        plan = bc.schedule(topo, groups=groups, duty_log=duty)
        self.assertEqual(plan.steps[0].group_id, "G-started")
        self.assertEqual(plan.steps[0].roles, ("sample",))
        self.assertEqual(plan.steps[0].cost, 0.0)
        self.assertEqual(plan.steps[0].state_after.configuration, 1)
        self.assertEqual(plan.total_cost, 2.0)

    def test_together_group_is_one_read_step(self):
        plan = bc.schedule(topology(), groups=bc._drill_groups(),
                           duty_log=bc._drill_duty(topology()))
        together = [s for s in plan.steps
                    if s.group_id == "G-together" and s.roles]
        self.assertEqual(len(together), 1)
        self.assertEqual(set(together[0].roles), {"baseline", "sample"})
        self.assertEqual(together[0].state_before.configuration,
                         together[0].state_after.configuration)

    def test_prepare_step_pays_switch_before_round(self):
        plan = bc.schedule(topology(), groups=bc._drill_groups(),
                           duty_log=bc._drill_duty(topology()))
        prepares = [s for s in plan.steps if s.kind == "prepare"]
        self.assertEqual(len(prepares), 1)
        self.assertEqual(prepares[0].state_before.configuration, 1)
        self.assertEqual(prepares[0].state_after.configuration, 2)
        self.assertEqual(prepares[0].cost, 2.0)

    def test_impossible_cotime_group_has_evidence(self):
        plan = bc.schedule(topology(), groups=bc._drill_groups(),
                           duty_log=bc._drill_duty(topology()))
        kinds = {e.kind for e in plan.evidence}
        self.assertIn("different_configurations", kinds)
        ev = [e for e in plan.evidence
              if e.subjects == ("G-impossible",) and e.kind == "different_configurations"]
        self.assertTrue(ev)
        self.assertTrue(any("configurations required: 1, 2" in d
                            for d in ev[0].details))

    def test_sequential_group_across_configurations_has_evidence(self):
        topo = topology()
        group = bc.SamplingGroup(
            "seq", bc.ReaderKey(1, 0, 0, 0x81), bc.ReaderKey(2, 0, 0, 0x81),
            policy="sequential",
        )
        plan = bc.schedule(topo, groups=[group],
                           duty_log=bc._drill_duty(topo))
        self.assertEqual(plan.steps, ())
        self.assertEqual(plan.evidence[0].kind,
                         "baseline_configuration_changed")

    def test_equal_cost_tie_follows_original_work_order(self):
        topo = topology()
        groups = []
        for order in bc._drill_work_orders():
            groups.extend(order.groups)
        duty = bc.DutyLog(
            current_state=bc.DeviceState.from_value(topo, 2),
            costs=bc.SwitchCosts(2.0, 1.0),
        )
        plan = bc.schedule(topo, groups=groups, duty_log=duty)
        work_orders = [s.work_order_id for s in plan.steps if s.roles]
        self.assertEqual(work_orders[0], "WO-110")
        self.assertEqual(plan.total_cost, 2.0)

    def test_completed_together_group_is_not_reread(self):
        topo = topology()
        group = bc.SamplingGroup(
            "done", bc.ReaderKey(2, 0, 0, 0x81), bc.ReaderKey(2, 1, 0, 0x01),
            policy="together", completed_roles=("baseline", "sample"),
        )
        plan = bc.schedule(topo, groups=[group],
                           duty_log=bc._drill_duty(topo))
        self.assertEqual(plan.steps, ())
        self.assertEqual(plan.total_cost, 0.0)

    def test_baseline_from_other_configuration_is_stale(self):
        topo = topology()
        group = bc.SamplingGroup(
            "G", bc.ReaderKey(1, 0, 1, 0x02), bc.ReaderKey(1, 1, 0, 0x01),
            policy="sequential", started=True, completed_roles=("baseline",),
        )
        duty = bc.DutyLog(
            current_state=bc.DeviceState.from_value(topo, 2),
            costs=bc.SwitchCosts(2.0, 1.0),
        )
        plan = bc.schedule(topo, groups=[group], duty_log=duty)
        self.assertEqual(len(plan.steps), 2)
        self.assertEqual(plan.steps[0].roles, ("baseline",))
        self.assertEqual(plan.steps[1].roles, ("sample",))


class SessionTest(unittest.TestCase):
    def _session(self, **kwargs):
        backend = bc.FakeBackend(topology(), initial_configuration=1,
                                 initial_alts={0: 1, 1: 0}, **kwargs)
        device = bc.FakePyUsbBackend(backend)
        return bc.BenchSession(topology(), bc.PyUsbTransport(device, topology()),
                               duty_log=bc._drill_duty(topology())), backend

    def test_error_after_switch_uses_readback_configuration(self):
        session, backend = self._session(
            fail_next_set_configuration=2, failure_applies=True
        )
        backend.feed(bc.ReaderKey(2, 0, 0, 0x81), b"CFG2", "cfg2.queue")
        session.set_configuration(2)
        err = session.command_errors[-1]
        self.assertTrue(err.applied)
        self.assertEqual(err.confirmed_state.configuration, 2)
        self.assertEqual(session.state.configuration, 2)
        # PyUSB cache must also be reconciled before a device read.
        result = session.read_role("G", "baseline",
                                   bc.ReaderKey(2, 0, 0, 0x81))
        self.assertEqual(result.source, "cfg2.queue")
        self.assertEqual(backend.read_log[-1]["configuration"], 2)

    def test_error_without_switch_keeps_confirmed_configuration(self):
        session, backend = self._session(
            fail_next_set_configuration=2, failure_applies=False
        )
        session.set_configuration(2)
        err = session.command_errors[-1]
        self.assertFalse(err.applied)
        self.assertEqual(session.state.configuration, 1)

    def test_old_baseline_cannot_serve_new_round(self):
        session, backend = self._session()
        backend.feed(bc.ReaderKey(1, 0, 1, 0x02), b"B1", "cfg1.base")
        backend.feed(bc.ReaderKey(2, 0, 0, 0x81), b"S2", "cfg2.sample")
        session.read_role("G", "baseline", bc.ReaderKey(1, 0, 1, 0x02))
        session.set_configuration(2)
        with self.assertRaises(bc.BaselineInvalidated):
            session.read_role("G", "sample", bc.ReaderKey(2, 0, 0, 0x81))
        # A fresh baseline in the new configuration is accepted.
        session.read_role("G", "baseline", bc.ReaderKey(2, 0, 0, 0x81))
        result = session.read_role("G", "sample", bc.ReaderKey(2, 1, 0, 0x01))
        self.assertTrue(result.baseline_reused)

    def test_pyusb_cache_is_reconciled_after_error_switch(self):
        session, backend = self._session(
            fail_next_set_configuration=2, failure_applies=True
        )
        device = session.transport.device
        session.set_configuration(2)
        self.assertEqual(
            device.get_active_configuration().bConfigurationValue, 2
        )

    def test_queue_sources_match_backend(self):
        session, backend = self._session()
        keys = [
            bc.ReaderKey(1, 0, 1, 0x02), bc.ReaderKey(1, 1, 0, 0x01),
            bc.ReaderKey(2, 0, 0, 0x81), bc.ReaderKey(2, 1, 0, 0x01),
        ]
        for key in keys:
            backend.feed(key, b"x", "source-%s" % (key,))
        session.read_role("G1", "baseline", keys[0])
        session.read_role("G1", "sample", keys[1])
        session.set_configuration(2)
        session.read_role("G2", "baseline", keys[2])
        session.read_role("G2", "sample", keys[3])
        self.assertEqual([r.source for r in session.results],
                         backend.actual_read_queue_sources())
        self.assertEqual(session.state.configuration, backend.configuration)
        self.assertEqual(dict(session.state.altsettings), backend.alts)


class DutyLogTest(unittest.TestCase):
    def test_contradictory_simultaneous_channels_are_evidence(self):
        topo = topology()
        duty = bc.DutyLog(
            current_state=bc.DeviceState.from_value(topo, 1),
            simultaneous=(bc.ReaderKey(1, 0, 0, 0x81),
                          bc.ReaderKey(2, 1, 0, 0x01)),
        )
        evidence = bc.duty_log_evidence(topo, duty)
        self.assertEqual(evidence[0].kind, "duty_simultaneous_conflict")
        self.assertIn("cannot enable both", evidence[0].message)


class DemoTest(unittest.TestCase):
    def test_demo_is_consistent(self):
        import io
        out = io.StringIO()
        report = bc.demo(out)
        self.assertEqual(report["backend"]["active_configuration"],
                         report["session"]["state"]["configuration"])
        self.assertEqual(report["backend"]["sources"],
                         report["backend"]["recorded_sources"])
        self.assertEqual(report["tie"]["steps"][0]["work_order"], "WO-110")
        text = out.getvalue()
        self.assertIn("applied=True", text)
        self.assertIn("refused:", text)


if __name__ == "__main__":
    unittest.main()
