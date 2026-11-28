from typing import TYPE_CHECKING, Sequence, Union, List
from unittest import TestCase
from types import ModuleType
from unittest.mock import MagicMock

from transitions import Machine
from transitions.experimental.utils import generate_base_model
from transitions.experimental.utils import add_transitions, transition, event, with_model_definitions
from transitions.extensions import HierarchicalMachine
from transitions.extensions.markup import MarkupMachine

from .utils import Stuff

if TYPE_CHECKING:
    from transitions.core import MachineConfig, TransitionConfig
    from typing import Type


def import_code(code: str, name: str) -> ModuleType:
    module = ModuleType(name)
    exec(code, module.__dict__)
    return module


class TestExperimental(TestCase):

    def setUp(self) -> None:
        self.machine_cls = Machine  # type: Type[Machine]
        self.create_trigger_class()

    def create_trigger_class(self):
        @with_model_definitions
        class TriggerMachine(self.machine_cls):  # type: ignore
            pass

        self.trigger_machine = TriggerMachine

    def test_model_override(self):

        class Model:

            def trigger(self, name: str) -> bool:
                raise RuntimeError("Should be overridden")

            def is_A(self) -> bool:
                raise RuntimeError("Should be overridden")

            def is_C(self) -> bool:
                raise RuntimeError("Should be overridden")

        model = Model()
        machine = self.machine_cls(model, states=["A", "B"], initial="A", model_override=True)
        self.assertTrue(model.is_A())
        with self.assertRaises(AttributeError):
            model.to_B()  # Should not be assigned to model since its not declared
        self.assertTrue(model.trigger("to_B"))
        self.assertFalse(model.is_A())
        with self.assertRaises(RuntimeError):
            model.is_C()  # not overridden yet
        machine.add_state("C")
        self.assertFalse(model.is_C())  # now it is!
        self.assertTrue(model.trigger("to_C"))
        self.assertTrue(model.is_C())

    def test_generate_base_model(self):
        simple_config = {
            "states": ["A", "B"],
            "transitions": [
                ["go", "A", "B"],
                ["back", "*", "A"]
            ],
            "initial": "A",
            "model_override": True
        }  # type: MachineConfig

        mod = import_code(generate_base_model(simple_config), "base_module")
        model = mod.BaseModel()
        machine = self.machine_cls(model, **simple_config)
        self.assertTrue(model.is_A())
        self.assertTrue(model.go())
        self.assertTrue(model.is_B())
        self.assertTrue(model.back())
        self.assertTrue(model.state == "A")
        with self.assertRaises(AttributeError):
            model.is_C()

    def test_generate_base_model_from_machine(self):
        simple_config = {
            "states": ["A", "B"],
            "transitions": [
                ["go", "A", "B"],
                ["back", "*", "A"]
            ],
            "initial": "A",
            "model_override": True
        }  # type: MachineConfig

        # Cannot generate base model from a Machine instance
        with self.assertRaises(ValueError):
            generate_base_model(Machine(**simple_config))  # type: ignore

        mod = import_code(generate_base_model(MarkupMachine(**simple_config)), "base_module")
        model = mod.BaseModel()
        machine = self.machine_cls(model, **simple_config)
        self.assertTrue(model.is_A())
        self.assertTrue(model.go())
        self.assertTrue(model.is_B())
        self.assertTrue(model.back())
        self.assertTrue(model.state == "A")
        with self.assertRaises(AttributeError):
            model.is_C()

    def test_generate_base_model_callbacks(self):
        simple_config = {
            "states": ["A", "B"],
            "transitions": [
                ["go", "A", "B"],
            ],
            "initial": "A",
            "model_override": True,
            "before_state_change": "call_this"
        }  # type: MachineConfig

        mod = import_code(generate_base_model(simple_config), "base_module")
        mock = MagicMock()

        class Model(mod.BaseModel):  # type: ignore

            @staticmethod
            def call_this() -> None:
                mock()

        model = Model()
        machine = self.machine_cls(model, **simple_config)
        self.assertTrue(model.is_A())
        self.assertTrue(model.go())
        self.assertTrue(mock.called)

    def test_generate_model_no_auto(self):
        simple_config: MachineConfig = {
            "states": ["A", "B"],
            "auto_transitions": False,
            "model_override": True,
            "transitions": [
                ["go", "A", "B"],
                ["back", "*", "A"]
            ],
            "initial": "A"
        }
        mod = import_code(generate_base_model(simple_config), "base_module")
        model = mod.BaseModel()
        machine = self.machine_cls(model, **simple_config)
        self.assertTrue(model.is_A())
        self.assertTrue(model.go())
        with self.assertRaises(AttributeError):
            model.to_B()

    def test_decorator(self):

        class Model:

            state: str = ""

            def is_B(self) -> bool:
                return False

            @add_transitions(transition(source="A", dest="B"))
            @add_transitions([["A", "B"], "C"])
            def go(self) -> bool:
                raise RuntimeError("Should be overridden!")

        model = Model()
        machine = self.trigger_machine(model, states=["A", "B", "C"], initial="A")
        self.assertEqual("A", model.state)
        self.assertTrue(machine.is_state("A", model))
        self.assertTrue(model.go())
        with self.assertRaises(AttributeError):
            model.is_A()
        self.assertEqual("B", model.state)
        self.assertTrue(model.is_B())
        self.assertTrue(model.go())
        self.assertFalse(model.is_B())
        self.assertEqual("C", model.state)

    def test_decorator_complex(self):

        class Model:

            state: str = ""

            def check_param(self, param: bool) -> bool:
                return param

            @add_transitions(transition(source="A", dest="B"),
                             transition(source="B", dest="C", unless=Stuff.this_passes),
                             transition(source="B", dest="A", conditions=Stuff.this_passes, unless=Stuff.this_fails))
            def go(self) -> bool:
                raise RuntimeError("Should be overridden")

            @add_transitions({"source": "A", "dest": "B", "conditions": "check_param"})
            def event(self, param) -> bool:
                raise RuntimeError("Should be overridden")

        model = Model()
        machine = self.trigger_machine(model, states=["A", "B"], initial="A")
        self.assertTrue(model.go())
        self.assertTrue(model.state == "B")
        self.assertTrue(model.go())
        self.assertTrue(model.state == "A")
        self.assertFalse(model.event(param=False))
        self.assertTrue(model.state == "A")
        self.assertTrue(model.event(param=True))
        self.assertTrue(model.state == "B")

    def test_event_definition(self):

        class Model:

            state: str = ""

            def is_B(self) -> bool:
                return False

            go = event(transition(source="A", dest="B"), [["A", "B"], "C"], {"source": "*", "dest": None})

        model = Model()
        machine = self.trigger_machine(model, states=["A", "B", "C"], initial="A")
        self.assertEqual("A", model.state)
        self.assertTrue(machine.is_state("A", model))
        self.assertTrue(model.go())
        with self.assertRaises(AttributeError):
            model.is_A()
        self.assertEqual("B", model.state)
        self.assertTrue(model.is_B())
        self.assertTrue(model.go())
        self.assertFalse(model.is_B())
        self.assertEqual("C", model.state)

    def test_event_definition_complex(self):

        class Model:

            state: str = ""

            go = event(transition(source="A", dest="B"),
                       transition(source="B", dest="C", unless=Stuff.this_passes),
                       transition(source="B", dest="A", conditions=Stuff.this_passes, unless=Stuff.this_fails))

            event = event({"source": "A", "dest": "B", "conditions": "check_param"})

            def check_param(self, param: bool) -> bool:
                return param

        model = Model()
        machine = self.trigger_machine(model, states=["A", "B"], initial="A")
        self.assertTrue(model.go())
        self.assertTrue(model.state == "B")
        self.assertTrue(model.go())
        self.assertTrue(model.state == "A")
        self.assertFalse(model.event(param=False))
        self.assertTrue(model.state == "A")
        self.assertTrue(model.event(param=True))
        self.assertTrue(model.state == "B")


class TestHSMExperimental(TestExperimental):

    def setUp(self):
        self.machine_cls = HierarchicalMachine  # type: Type[HierarchicalMachine]
        self.create_trigger_class()


class TestModelDefinitionScopes(TestCase):

    def setUp(self) -> None:
        @with_model_definitions
        class PluginMachine(Machine):
            pass

        self.machine_cls = PluginMachine

    def test_scoped_definitions_queued(self):
        legal_batches = {"old", "new", "b1", "b2", "base1", "base2", "supok", "a-check"}
        generic_handled = []

        class PluginBase:

            def __init__(self):
                self.prepared = []
                self.accepted_batches = []
                self.callback_runs = 0

            # placeholders to be taken over by the machine
            def trigger(self, name) -> bool:
                raise RuntimeError("Should be overridden")

            def may_trigger(self, name) -> bool:
                raise RuntimeError("Should be overridden")

            def is_pending(self) -> bool:
                raise RuntimeError("Should be overridden")

            def is_accepted(self) -> bool:
                raise RuntimeError("Should be overridden")

            def may_probe(self) -> bool:
                raise RuntimeError("Should be overridden")

            def may_accept(self, batch) -> bool:
                raise RuntimeError("Should be overridden")

            def is_legal(self, batch) -> bool:
                return batch in legal_batches

            def record_accept(self, batch) -> None:
                self.accepted_batches.append(batch)

            probe = event(transition(source="pending", dest=None))
            accept = event(transition(source="pending", dest="accepted",
                                      conditions="is_legal", after="record_accept"))

        class Plugin(PluginBase):

            accept = event(
                transition(source="pending", dest="accepted",
                           prepare="prepare_reject", conditions="never"),
                transition(source="pending", dest="accepted",
                           conditions="is_legal",
                           after=["record_accept", "acceptance_callback"]))

            def prepare_reject(self, batch) -> None:
                self.prepared.append(batch)

            def never(self, batch) -> bool:
                return False

            def acceptance_callback(self, batch) -> None:
                self.callback_runs += 1
                hook = getattr(self, "on_first_accept", None)
                if hook is not None:
                    self.on_first_accept = None
                    hook()

        class ThirdParty:

            def __init__(self):
                self.own_accepted = []

            def trigger(self, name) -> bool:
                raise RuntimeError("Should be overridden")

            def may_trigger(self, name) -> bool:
                raise RuntimeError("Should be overridden")

            def accept(self, batch):
                self.own_accepted.append(batch)
                return "own"

        machine = self.machine_cls(states=["pending", "accepted"], initial="pending",
                                   queued=True, model=None)
        a, b, base, third = Plugin(), Plugin(), PluginBase(), ThirdParty()
        machine.add_model([a, b, base, third])

        # operations temporarily open a generic acceptance rule
        machine.add_transition("accept", "pending", "accepted",
                               conditions=lambda batch: batch.startswith("sup"),
                               after=lambda batch: generic_handled.append(batch))

        # inherited declarations work for subclass and parent instances
        self.assertTrue(a.probe())
        self.assertTrue(base.probe())
        self.assertEqual(a.state, "pending")

        # the subclass runs the prepare of its rejecting candidate exactly once per check
        self.assertTrue(a.may_accept("a-check"))
        self.assertEqual(a.prepared, ["a-check"])

        # the parent instance uses its own acceptance and never the subclass candidates
        self.assertTrue(base.accept("base1"))
        self.assertTrue(base.is_accepted())
        self.assertEqual(base.accepted_batches, ["base1"])
        self.assertEqual(base.prepared, [])

        # the third party keeps its plain accept method but can use the machine by name
        self.assertEqual(third.accept("t1"), "own")
        self.assertEqual(third.own_accepted, ["t1"])
        self.assertTrue(third.may_trigger("accept", "sup-1"))
        self.assertTrue(third.trigger("accept", "sup-1"))
        self.assertEqual(third.state, "accepted")
        self.assertEqual(generic_handled, ["sup-1"])

        # plugin candidates are tried first; the generic rule is a fallback
        self.assertTrue(b.may_accept("sup-9"))
        self.assertEqual(b.prepared, ["sup-9"])
        self.assertEqual(generic_handled, ["sup-1"])
        late = Plugin()
        machine.add_model(late)
        self.assertTrue(late.accept("supok"))  # legal and supplementary
        self.assertEqual(late.accepted_batches, ["supok"])  # handled by the plugin candidate
        self.assertEqual(late.prepared, ["supok"])
        self.assertEqual(generic_handled, ["sup-1"])

        # entries collected by operations before the generic rule is taken down
        a_accept, a_trigger = a.accept, a.trigger
        a_may_accept, a_may_trigger = a.may_accept, a.may_trigger
        b_accept = b.accept

        enqueued = []

        def ops():
            # enqueue batch 'old' with A's current accept ...
            enqueued.append(a.accept("old"))
            # ... disconnect A which drops its queued events ...
            machine.remove_model(a)
            # ... take down the generic rule but keep the plugin rules ...
            machine.remove_transition("accept", source="pending", dest="accepted")
            # ... reconnect the same A object ...
            machine.add_model(a, initial="pending")
            # ... and enqueue batch 'new' with its current trigger
            enqueued.append(a.trigger("accept", "new"))

        b.on_first_accept = ops
        self.assertTrue(b.accept("b1"))
        # queue entry booleans indicate whether the requests have been enqueued
        self.assertEqual(enqueued, [True, True])

        # B's acceptance callback ran exactly once during this queue round
        self.assertEqual(b.callback_runs, 1)
        self.assertEqual(b.state, "accepted")
        self.assertEqual(b.accepted_batches, ["b1"])
        self.assertEqual(b.prepared, ["sup-9", "b1"])

        # A only accepted 'new'; 'old' was dropped with not even a prepare record
        self.assertEqual(a.state, "accepted")
        self.assertEqual(a.accepted_batches, ["new"])
        self.assertEqual(a.prepared, ["a-check", "new"])
        self.assertEqual(generic_handled, ["sup-1"])
        # the generic rule is gone but the plugin rules with the same name survived
        self.assertEqual(len(machine.get_transitions("accept", "pending", "accepted")), 3)

        # entries from A's first registration refuse and do not run prepare actions
        self.assertFalse(a_accept("old"))
        self.assertFalse(a_trigger("accept", "new"))
        self.assertFalse(a_may_accept("new"))
        self.assertFalse(a_may_trigger("accept", "new"))
        self.assertEqual(a.prepared, ["a-check", "new"])
        self.assertEqual(a.accepted_batches, ["new"])

        # B's declarative entry collected before the removal still works
        machine.set_state("pending", b)
        self.assertTrue(b_accept("b2"))
        self.assertEqual(b.state, "accepted")
        self.assertEqual(b.accepted_batches, ["b1", "b2"])
        self.assertEqual(b.prepared, ["sup-9", "b1", "b2"])

        # the parent instance can still use its own acceptance
        machine.set_state("pending", base)
        self.assertTrue(base.may_accept("base2"))
        self.assertEqual(base.prepared, [])

        # the third party's plain accept still works but supplementary
        # processing through the machine is refused now
        self.assertEqual(third.accept("t2"), "own")
        self.assertEqual(third.own_accepted, ["t1", "t2"])
        machine.set_state("pending", third)
        self.assertFalse(third.may_trigger("accept", "sup-2"))
        self.assertTrue(third.trigger("accept", "sup-2"))  # enqueued but rejected
        self.assertEqual(third.state, "pending")
        self.assertEqual(generic_handled, ["sup-1"])

    def test_scoped_definitions_follow_models(self):
        class PluginA:

            def trigger(self, name) -> bool:
                raise RuntimeError("Should be overridden")

            def may_trigger(self, name) -> bool:
                raise RuntimeError("Should be overridden")

            go = event(transition(source="pending", dest="accepted"))

        class PluginB:

            def trigger(self, name) -> bool:
                raise RuntimeError("Should be overridden")

            def may_trigger(self, name) -> bool:
                raise RuntimeError("Should be overridden")

            go = event(transition(source="pending", dest="accepted"))

        machine = self.machine_cls(states=["pending", "accepted"], initial="pending", model=None)
        first, second = PluginA(), PluginB()
        machine.add_model([first, second])
        self.assertEqual(len(machine.get_transitions("go")), 2)

        first_go = first.go
        machine.remove_model(first)
        # declarations of the disconnected plugin are taken down as well
        self.assertEqual(len(machine.get_transitions("go")), 1)
        self.assertFalse(first_go())
        self.assertFalse(first.trigger("go"))
        # the remaining plugin is unaffected
        self.assertTrue(second.go())
        self.assertEqual(second.state, "accepted")

        # reconnecting the same object restores its rules with fresh bindings
        machine.add_model(first, initial="pending")
        self.assertEqual(len(machine.get_transitions("go")), 2)
        self.assertFalse(first_go())  # still the stale entry
        self.assertTrue(first.go())
        self.assertEqual(first.state, "accepted")
