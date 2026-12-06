r"""usb.benchcal - offline bench calibration scheduling and review.

This module sits beside the PyUSB transfer API.  It does not assume that an
endpoint address identifies a reader: a reader is identified by the active
configuration value, the interface number, the alternate setting and the
endpoint address.  Two configurations are therefore allowed to reuse the same
endpoint address.

The two entry points are:

``schedule``
    Build an offline, minimal-switch route through a set of work orders.

``BenchSession``
    Execute/review a route against a live or simulated backend, re-confirming
    the device state after every configuration/interface command and refusing
    to reuse a baseline that a configuration change may have invalidated.

The module also contains a small :class:`FakeBackend` and a ``demo`` command
that reproduces the bench acceptance scenario.

Command line::

    python -m usb.benchcal demo
    python -m usb.benchcal plan --topology topo.json \
        --work-orders orders.json --duty-log duty.json
"""

from __future__ import annotations

import argparse
import array
import json
import re
import sys
from dataclasses import dataclass, field, replace
from typing import Mapping

__all__ = [
    "ReaderKey",
    "Reader",
    "EndpointDef",
    "InterfaceAlt",
    "ConfigurationDef",
    "DeviceTopology",
    "SamplingGroup",
    "WorkOrder",
    "DutyLog",
    "SwitchCosts",
    "DeviceState",
    "Evidence",
    "PlanStep",
    "Plan",
    "schedule",
    "run_review",
    "cannot_cotime",
    "duty_log_evidence",
    "BenchSession",
    "BenchmarkError",
    "ReaderLookupError",
    "StateMismatch",
    "DeviceCommandError",
    "BaselineInvalidated",
    "ReadResult",
    "FakeBackend",
    "PyUsbTransport",
    "demo",
    "main",
]

_ROLES = ("baseline", "sample")
_POLICIES = ("together", "sequential", "as_required")


class BenchmarkError(Exception):
    """Base class for bench-calibration errors."""


class ReaderLookupError(BenchmarkError, ValueError):
    """A reader key did not identify exactly one declared endpoint."""


class StateMismatch(BenchmarkError):
    """The device did not reach the state required by the plan."""


class DeviceCommandError(BenchmarkError):
    """A configuration/interface command failed.

    ``confirmed_state`` is the state read back from the device after the
    failure (``None`` if it could not be read back).  ``applied`` is true when
    the read-back proves the command did take effect despite the error.
    """

    def __init__(self, message, operation=None, value=None, confirmed_state=None,
                 applied=None, original=None):
        super().__init__(message)
        self.operation = operation
        self.value = value
        self.confirmed_state = confirmed_state
        self.applied = applied
        self.original = original


class BaselineInvalidated(BenchmarkError):
    """The recorded baseline is not valid in the current device state."""


def _work_order_number(value, fallback):
    numbers = re.findall(r"\d+", str(value))
    if numbers:
        return int(numbers[-1])
    return int(fallback)


def _norm_intf(value):
    value = int(value)
    if value < 0 or value > 255:
        raise ValueError("interface number out of range: %r" % (value,))
    return value


def _norm_alt(value):
    value = int(value)
    if value < 0 or value > 255:
        raise ValueError("alternate setting out of range: %r" % (value,))
    return value


def _norm_ep(value):
    if isinstance(value, str):
        value = int(value, 0)
    value = int(value)
    if value < 0 or value > 255:
        raise ValueError("endpoint address out of range: %r" % (value,))
    return value


def _norm_config(value):
    value = int(value)
    if value < 0 or value > 255:
        raise ValueError("configuration value out of range: %r" % (value,))
    return value


@dataclass(frozen=True, order=True)
class ReaderKey:
    """The exact address of a reader.

    ``configuration`` is the real ``bConfigurationValue``, not the logical
    descriptor index.  Endpoint addresses are only unique inside one
    configuration, so the configuration value is part of the key.
    """

    configuration: int
    interface: int
    alt: int
    endpoint: int

    def __post_init__(self):
        object.__setattr__(self, "configuration", _norm_config(self.configuration))
        object.__setattr__(self, "interface", _norm_intf(self.interface))
        object.__setattr__(self, "alt", _norm_alt(self.alt))
        object.__setattr__(self, "endpoint", _norm_ep(self.endpoint))

    @classmethod
    def from_value(cls, value):
        if isinstance(value, cls):
            return value
        if isinstance(value, Mapping):
            return cls(
                value.get("configuration", value.get("bConfigurationValue")),
                value["interface"],
                value.get("alt", value.get("bAlternateSetting", 0)),
                value["endpoint"],
            )
        if isinstance(value, (list, tuple)) and len(value) == 4:
            return cls(*value)
        raise ReaderLookupError("cannot read reader key from %r" % (value,))

    def as_dict(self):
        return {
            "configuration": self.configuration,
            "interface": self.interface,
            "alt": self.alt,
            "endpoint": self.endpoint,
        }

    def __str__(self):
        return "cfg=%d if=%d alt=%d ep=0x%02x" % (
            self.configuration, self.interface, self.alt, self.endpoint)


@dataclass(frozen=True)
class EndpointDef:
    address: int
    name: str = ""
    transfer_type: str = "bulk"
    direction: str = ""

    def __post_init__(self):
        object.__setattr__(self, "address", _norm_ep(self.address))
        if not self.direction:
            object.__setattr__(self, "direction", "in" if self.address & 0x80 else "out")

    @property
    def is_in(self):
        return bool(self.address & 0x80)

    @classmethod
    def from_value(cls, value):
        if isinstance(value, cls):
            return value
        if isinstance(value, Mapping):
            return cls(
                value.get("address", value.get("bEndpointAddress")),
                value.get("name", ""),
                value.get("transfer_type", value.get("type", "bulk")),
                value.get("direction", ""),
            )
        return cls(value)


@dataclass(frozen=True)
class InterfaceAlt:
    number: int
    alt: int
    endpoints: tuple[EndpointDef, ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "number", _norm_intf(self.number))
        object.__setattr__(self, "alt", _norm_alt(self.alt))
        object.__setattr__(
            self, "endpoints",
            tuple(EndpointDef.from_value(e) for e in self.endpoints)
        )

    @classmethod
    def from_value(cls, value):
        if isinstance(value, cls):
            return value
        if isinstance(value, Mapping):
            return cls(
                value.get("number", value.get("bInterfaceNumber")),
                value.get("alt", value.get("bAlternateSetting", 0)),
                value.get("endpoints", ()),
            )
        raise TypeError("cannot read interface/alt from %r" % (value,))


@dataclass(frozen=True)
class ConfigurationDef:
    value: int
    interfaces: tuple[InterfaceAlt, ...] = ()
    name: str = ""

    def __post_init__(self):
        object.__setattr__(self, "value", _norm_config(self.value))
        object.__setattr__(
            self, "interfaces",
            tuple(InterfaceAlt.from_value(i) for i in self.interfaces)
        )

    @classmethod
    def from_value(cls, value):
        if isinstance(value, cls):
            return value
        if isinstance(value, Mapping):
            return cls(
                value.get("value", value.get("bConfigurationValue")),
                value.get("interfaces", ()),
                value.get("name", ""),
            )
        raise TypeError("cannot read configuration from %r" % (value,))


@dataclass(frozen=True)
class Reader:
    key: ReaderKey
    name: str = ""
    transfer_type: str = "bulk"

    def __str__(self):
        return "%s %s" % (self.key, self.name or "(unnamed)")

    @property
    def configuration(self):
        return self.key.configuration

    @property
    def interface(self):
        return self.key.interface

    @property
    def alt(self):
        return self.key.alt

    @property
    def endpoint(self):
        return self.key.endpoint


class DeviceTopology:
    """Declared configurations, interfaces, alts and endpoints."""

    def __init__(self, configurations, name="", id_vendor=None, id_product=None):
        self.name = name
        self.id_vendor = id_vendor
        self.id_product = id_product
        self.configurations = tuple(
            sorted((ConfigurationDef.from_value(c) for c in configurations),
                   key=lambda c: c.value)
        )
        if not self.configurations:
            raise ValueError("topology needs at least one configuration")
        self._configs = {}
        self._readers = {}
        self._intf_alts = {}
        for cfg in self.configurations:
            if cfg.value in self._configs:
                raise ValueError("duplicate configuration value %d" % cfg.value)
            self._configs[cfg.value] = cfg
            intf_alts = {}
            for intf in cfg.interfaces:
                if intf.number in intf_alts and intf.alt in intf_alts[intf.number]:
                    raise ValueError(
                        "duplicate interface %d alt %d in configuration %d"
                        % (intf.number, intf.alt, cfg.value)
                    )
                intf_alts.setdefault(intf.number, {})[intf.alt] = intf
                for ep in intf.endpoints:
                    key = ReaderKey(cfg.value, intf.number, intf.alt, ep.address)
                    if key in self._readers:
                        raise ValueError("duplicate reader %s" % key)
                    self._readers[key] = Reader(
                        key=key,
                        name=ep.name or "ep%02x" % ep.address,
                        transfer_type=ep.transfer_type,
                    )
            self._intf_alts[cfg.value] = intf_alts

    @classmethod
    def from_value(cls, value):
        if isinstance(value, cls):
            return value
        if isinstance(value, Mapping):
            return cls(
                value.get("configurations", ()),
                value.get("name", ""),
                value.get("id_vendor", value.get("idVendor")),
                value.get("id_product", value.get("idProduct")),
            )
        return cls(value)

    @property
    def configuration_values(self):
        return tuple(sorted(self._configs))

    def configuration(self, value):
        try:
            return self._configs[int(value)]
        except (KeyError, TypeError, ValueError):
            raise ReaderLookupError("configuration %r is not declared" % (value,))

    def interface_alts(self, config_value):
        cfg = self.configuration(config_value)
        return self._intf_alts[cfg.value]

    def interface_numbers(self, config_value):
        return tuple(sorted(self.interface_alts(config_value)))

    def default_alt(self, config_value, interface):
        alts = self.interface_alts(config_value).get(_norm_intf(interface), {})
        if not alts:
            raise ReaderLookupError(
                "interface %d is not declared in configuration %d"
                % (interface, config_value)
            )
        return min(alts)

    def declared_alts(self, config_value, interface):
        return tuple(sorted(self.interface_alts(config_value).get(_norm_intf(interface), {})))

    def resolve(self, key):
        key = ReaderKey.from_value(key)
        try:
            return self._readers[key]
        except KeyError:
            raise ReaderLookupError("no declared reader for %s" % key)

    def resolve_parts(self, configuration, interface, alt, endpoint):
        return self.resolve(ReaderKey(configuration, interface, alt, endpoint))

    def endpoint_def(self, key):
        key = ReaderKey.from_value(key)
        cfg = self.configuration(key.configuration)
        for intf in cfg.interfaces:
            if intf.number != key.interface or intf.alt != key.alt:
                continue
            for ep in intf.endpoints:
                if ep.address == key.endpoint:
                    return ep
        raise ReaderLookupError("no declared endpoint for %s" % key)

    def readers(self):
        return tuple(self._readers[k] for k in sorted(self._readers))

    def state(self, configuration, altsettings=None):
        return DeviceState.from_value(self, configuration, altsettings)

    def config_for_endpoint(self, endpoint):
        """Return configuration values containing an endpoint address."""
        endpoint = _norm_ep(endpoint)
        return tuple(sorted({
            key.configuration for key in self._readers if key.endpoint == endpoint
        }))

    def describe_reader(self, key):
        key = ReaderKey.from_value(key)
        reader = self.resolve(key)
        return "%s (%s)" % (reader.key, reader.name)


@dataclass(frozen=True)
class DeviceState:
    """One active configuration and one alternate setting per interface."""

    configuration: int
    altsettings: tuple[tuple[int, int], ...]

    def __post_init__(self):
        object.__setattr__(self, "configuration", _norm_config(self.configuration))
        normalized = tuple(sorted((_norm_intf(i), _norm_alt(a)) for i, a in self.altsettings))
        seen = set()
        for i, _ in normalized:
            if i in seen:
                raise ValueError("interface %d appears twice in state" % i)
            seen.add(i)
        object.__setattr__(self, "altsettings", normalized)

    @classmethod
    def from_value(cls, topology, configuration, altsettings=None):
        topology = DeviceTopology.from_value(topology)
        configuration = _norm_config(configuration)
        topology.configuration(configuration)
        if altsettings is None:
            alts = {i: topology.default_alt(configuration, i)
                    for i in topology.interface_numbers(configuration)}
        elif isinstance(altsettings, Mapping):
            alts = {int(k): _norm_alt(v) for k, v in altsettings.items()}
            for i in topology.interface_numbers(configuration):
                alts.setdefault(i, topology.default_alt(configuration, i))
        else:
            alts = {_norm_intf(i): _norm_alt(a) for i, a in altsettings}
            for i in topology.interface_numbers(configuration):
                alts.setdefault(i, topology.default_alt(configuration, i))
        for i, alt in alts.items():
            if alt not in topology.declared_alts(configuration, i):
                raise ReaderLookupError(
                    "interface %d alt %d is not declared in configuration %d"
                    % (i, alt, configuration)
                )
        return cls(configuration, tuple(sorted(alts.items())))

    def alt(self, interface):
        return dict(self.altsettings).get(_norm_intf(interface))

    def as_dict(self):
        return {
            "configuration": self.configuration,
            "altsettings": {str(i): a for i, a in self.altsettings},
        }

    def __str__(self):
        alts = ", ".join("%d:%d" % (i, a) for i, a in self.altsettings)
        return "cfg=%d [%s]" % (self.configuration, alts)

    def reader_available(self, reader):
        key = ReaderKey.from_value(reader.key if isinstance(reader, Reader) else reader)
        return (
            key.configuration == self.configuration
            and self.alt(key.interface) == key.alt
        )


@dataclass(frozen=True)
class SwitchCosts:
    """Cost model taken from the duty log.

    A configuration change always costs ``configuration``.  An alternate
    setting change costs ``alternate_setting`` per interface.  A configuration
    change re-establishes non-default alts, so those are charged as
    alternate-setting changes as well.
    """

    configuration: float = 1.0
    alternate_setting: float = 1.0

    @classmethod
    def from_value(cls, value):
        if isinstance(value, cls):
            return value
        if value is None:
            return cls()
        if isinstance(value, Mapping):
            return cls(
                float(value.get("configuration", value.get("config", 1.0))),
                float(value.get("alternate_setting",
                               value.get("alt", value.get("interface", 1.0)))),
            )
        return cls(float(value))

    def transition(self, topology, old_state, new_state):
        topology = DeviceTopology.from_value(topology)
        new_state = DeviceState.from_value(topology, new_state.configuration, new_state.altsettings)
        if old_state is None:
            return 0.0
        old_state = DeviceState.from_value(topology, old_state.configuration, old_state.altsettings)
        if old_state == new_state:
            return 0.0
        if old_state.configuration != new_state.configuration:
            total = self.configuration
            for intf in topology.interface_numbers(new_state.configuration):
                if new_state.alt(intf) != topology.default_alt(new_state.configuration, intf):
                    total += self.alternate_setting
            return total
        total = 0.0
        for intf in topology.interface_numbers(new_state.configuration):
            if old_state.alt(intf) != new_state.alt(intf):
                total += self.alternate_setting
        return total

    def as_dict(self):
        return {
            "configuration": self.configuration,
            "alternate_setting": self.alternate_setting,
        }


@dataclass(frozen=True)
class SamplingGroup:
    group_id: str
    baseline: ReaderKey
    sample: ReaderKey
    policy: str = "as_required"
    read_order: tuple[str, ...] = _ROLES
    work_order_id: str = ""
    order_index: int = 0
    started: bool = False
    completed_roles: tuple[str, ...] = ()
    note: str = ""

    def __post_init__(self):
        if self.policy not in _POLICIES:
            raise ValueError("unknown sampling policy %r" % (self.policy,))
        roles = tuple(self.read_order)
        if len(roles) != 2 or set(roles) != set(_ROLES):
            raise ValueError("read_order must contain baseline and sample exactly once")
        object.__setattr__(self, "baseline", ReaderKey.from_value(self.baseline))
        object.__setattr__(self, "sample", ReaderKey.from_value(self.sample))
        object.__setattr__(self, "read_order", roles)
        object.__setattr__(self, "completed_roles", tuple(self.completed_roles))

    @classmethod
    def from_value(cls, value, work_order_id="", order_index=0):
        if isinstance(value, cls):
            if value.work_order_id or work_order_id in ("", None):
                return value
            return replace(value, work_order_id=str(work_order_id),
                           order_index=int(order_index))
        if isinstance(value, Mapping):
            policy = value.get("policy", value.get("mode", "as_required"))
            policy = {
                "same_configuration": "together",
                "same_round": "together",
                "simultaneous": "together",
                "separate": "sequential",
                "orderly": "sequential",
                "split": "sequential",
            }.get(policy, policy)
            return cls(
                group_id=str(value.get("group_id", value.get("id", ""))),
                baseline=value.get("baseline",
                                   value.get("reference", value.get("baseline_reader"))),
                sample=value.get("sample", value.get("test", value.get("sample_reader"))),
                policy=policy,
                read_order=tuple(value.get("read_order", _ROLES)),
                work_order_id=str(value.get("work_order_id",
                                           value.get("work_order", work_order_id))),
                order_index=int(value.get("order_index", order_index)),
                started=bool(value.get("started", False)),
                completed_roles=tuple(value.get("completed_roles", ())),
                note=str(value.get("note", "")),
            )
        raise TypeError("cannot read sampling group from %r" % (value,))

    @property
    def readers(self):
        return (self.baseline, self.sample)

    def reader_for(self, role):
        if role == "baseline":
            return self.baseline
        if role == "sample":
            return self.sample
        raise ValueError("unknown role %r" % (role,))


@dataclass(frozen=True)
class WorkOrder:
    order_id: str
    order_index: int
    groups: tuple[SamplingGroup, ...] = ()
    note: str = ""

    def __post_init__(self):
        object.__setattr__(self, "groups", tuple(SamplingGroup.from_value(
            g, work_order_id=self.order_id, order_index=self.order_index
        ) for g in self.groups))

    @classmethod
    def from_value(cls, value, order_index=0):
        if isinstance(value, cls):
            return value
        if isinstance(value, Mapping):
            groups_raw = value.get("groups")
            if groups_raw is None:
                groups_raw = (value,)
            oid = str(value.get("order_id",
                                value.get("work_order_id",
                                          value.get("id",
                                                    value.get("work_order", order_index)))))
            raw_index = value.get("order_index")
            if raw_index is None:
                oi = _work_order_number(oid, order_index)
            else:
                oi = int(raw_index)
            return cls(
                order_id=oid,
                order_index=oi,
                groups=tuple(
                    SamplingGroup.from_value(g, work_order_id=oid,
                                             order_index=oi)
                    for g in groups_raw
                ),
                note=str(value.get("note", "")),
            )
        raise TypeError("cannot read work order from %r" % (value,))


@dataclass(frozen=True)
class DutyLog:
    """The shift record used as scheduler input.

    ``current_state`` is what the bench is set to now; ``simultaneous`` lists
    the channels the shift record says can be open at once; ``read_order`` is
    the raw order in which data was taken; ``costs`` is the loss per switch.
    """

    current_state: DeviceState
    simultaneous: tuple[ReaderKey, ...] = ()
    read_order: tuple[str, ...] = ()
    costs: SwitchCosts = field(default_factory=SwitchCosts)
    note: str = ""

    @classmethod
    def from_value(cls, value, topology, current_state=None):
        topology = DeviceTopology.from_value(topology)
        value = value or {}
        if isinstance(value, cls):
            return value
        if not isinstance(value, Mapping):
            raise TypeError("cannot read duty log from %r" % (value,))
        raw_state = value.get("current_state", value.get("current_settings"))
        if raw_state is None:
            if current_state is None:
                cfg = topology.configuration_values[0]
                state = DeviceState.from_value(topology, cfg)
            else:
                state = DeviceState.from_value(topology, current_state.configuration,
                                               current_state.altsettings)
        elif isinstance(raw_state, DeviceState):
            state = DeviceState.from_value(topology, raw_state.configuration,
                                           raw_state.altsettings)
        elif isinstance(raw_state, Mapping):
            state = DeviceState.from_value(topology,
                                           raw_state.get("configuration",
                                                         raw_state.get("bConfigurationValue")),
                                           raw_state.get("altsettings", raw_state.get("alts")))
        else:
            state = DeviceState.from_value(topology, raw_state)
        simultaneous = tuple(
            ReaderKey.from_value(k)
            for k in value.get("simultaneous", value.get("simultaneous_channels", ()))
        )
        read_order = tuple(str(x) for x in value.get("read_order", ()))
        costs = SwitchCosts.from_value(value.get("costs", value.get("switch_costs")))
        return cls(
            current_state=state,
            simultaneous=simultaneous,
            read_order=read_order,
            costs=costs,
            note=str(value.get("note", "")),
        )

    def as_dict(self):
        return {
            "current_state": self.current_state.as_dict(),
            "simultaneous": [r.as_dict() for r in self.simultaneous],
            "read_order": list(self.read_order),
            "costs": self.costs.as_dict(),
            "note": self.note,
        }


@dataclass(frozen=True)
class Evidence:
    """A recorded reason why a group or pair of groups cannot be combined."""

    kind: str
    subjects: tuple[str, ...]
    message: str
    details: tuple[str, ...] = ()

    def as_dict(self):
        return {
            "kind": self.kind,
            "subjects": list(self.subjects),
            "message": self.message,
            "details": list(self.details),
        }

    def __str__(self):
        return self.message


@dataclass(frozen=True)
class PlanStep:
    step_index: int
    kind: str
    group_id: str
    work_order_id: str
    order_index: int
    roles: tuple[str, ...]
    readers: tuple[ReaderKey, ...]
    state_before: DeviceState
    state_after: DeviceState
    cost: float
    note: str = ""

    def as_dict(self):
        return {
            "step": self.step_index,
            "kind": self.kind,
            "group": self.group_id,
            "work_order": self.work_order_id,
            "order_index": self.order_index,
            "roles": list(self.roles),
            "readers": [r.as_dict() for r in self.readers],
            "state_before": self.state_before.as_dict(),
            "state_after": self.state_after.as_dict(),
            "cost": self.cost,
            "note": self.note,
        }

    def __str__(self):
        if self.kind == "read":
            action = "read %s" % "+".join(self.roles)
        else:
            action = self.kind
        return "%02d %-8s %s %s -> %s cost=%g" % (
            self.step_index, action, self.group_id, self.state_before,
            self.state_after, self.cost)


@dataclass(frozen=True)
class Plan:
    steps: tuple[PlanStep, ...]
    initial_state: DeviceState
    final_state: DeviceState
    costs: SwitchCosts
    total_cost: float
    evidence: tuple[Evidence, ...] = ()
    preserved: tuple[str, ...] = ()
    unresolved: tuple[str, ...] = ()

    def as_dict(self):
        return {
            "initial_state": self.initial_state.as_dict(),
            "final_state": self.final_state.as_dict(),
            "costs": self.costs.as_dict(),
            "total_cost": self.total_cost,
            "steps": [s.as_dict() for s in self.steps],
            "evidence": [e.as_dict() for e in self.evidence],
            "preserved": list(self.preserved),
            "unresolved": list(self.unresolved),
        }






# ---------------------------------------------------------------------------
# Scheduling
# ---------------------------------------------------------------------------
#
# The search state is
#
#     (open baselines, completed roles, device state)
#
# Each open baseline is a (group id, exact reader key).  While any baseline is
# open, a transition is legal only if every open baseline stays readable in the
# resulting state.  A configuration change re-initialises every interface, so
# in practice it closes every baseline: an old baseline can never silently
# serve as the baseline of a new round.  A ``together`` group reads both roles
# in one configuration round.

def _group_bit(group_index, role):
    return (1 << (group_index * 2)) if role == "baseline" else \
           (1 << (group_index * 2 + 1))


def _group_mask(group_index):
    return _group_bit(group_index, "baseline") | _group_bit(group_index, "sample")


def _role_rank(group, role):
    return group.read_order.index(role)


def _state_for_readers(topology, readers, base=None):
    """Best state enabling every reader, or None if they cannot share one."""
    readers = tuple(ReaderKey.from_value(r) for r in readers)
    configs = {r.configuration for r in readers}
    if len(configs) != 1:
        return None
    config = configs.pop()
    required = {}
    for r in readers:
        topology.resolve(r)
        old = required.get(r.interface)
        if old is not None and old != r.alt:
            return None
        required[r.interface] = r.alt
    if base is not None and base.configuration == config:
        alts = dict(base.altsettings)
    else:
        alts = {i: topology.default_alt(config, i)
                for i in topology.interface_numbers(config)}
    alts.update(required)
    try:
        return DeviceState.from_value(topology, config, alts)
    except ReaderLookupError:
        return None


def cannot_cotime(topology, group_a, group_b):
    """Return evidence when two groups cannot share one configuration round."""
    topology = DeviceTopology.from_value(topology)
    group_a = SamplingGroup.from_value(group_a)
    group_b = SamplingGroup.from_value(group_b)
    subjects = (group_a.group_id, group_b.group_id)
    if group_a.policy != "together" or group_b.policy != "together":
        return None
    keys = tuple(group_a.readers) + tuple(group_b.readers)
    for key in keys:
        topology.resolve(key)
    configs = sorted({k.configuration for k in keys})
    if len(configs) > 1:
        return Evidence(
            "different_configurations",
            tuple(sorted((group_a.group_id, group_b.group_id))),
            "groups %s and %s cannot share one active configuration"
            % (group_a.group_id, group_b.group_id),
            (
                "configurations required: %s" % ", ".join(str(c) for c in configs),
                "device has exactly one active configuration at a time",
                "readers: %s" % ", ".join(str(k) for k in keys),
            ),
        )
    by_interface = {}
    for key in keys:
        by_interface.setdefault(key.interface, set()).add(key.alt)
    conflicts = ["interface %d needs alternate settings %s at once"
                 % (i, ", ".join(str(a) for a in sorted(a)))
                 for i, a in sorted(by_interface.items()) if len(a) > 1]
    if conflicts:
        return Evidence(
            "alternate_setting_conflict",
            subjects,
            "groups %s and %s cannot share one alternate-setting state"
            % (group_a.group_id, group_b.group_id),
            tuple(conflicts),
        )
    return None


def _structural_evidence(topology, group):
    """Evidence when a single group can never be read as one round."""
    if group.policy != "together":
        if group.baseline.configuration != group.sample.configuration:
            return Evidence(
                "baseline_configuration_changed",
                (group.group_id,),
                "group %s has a baseline and sample in different configurations"
                % group.group_id,
                (
                    "baseline: %s" % group.baseline,
                    "sample: %s" % group.sample,
                    "a configuration change between them invalidates the baseline",
                ),
            )
        if (group.baseline.interface == group.sample.interface
                and group.baseline.alt != group.sample.alt):
            return Evidence(
                "baseline_alt_changed",
                (group.group_id,),
                "group %s needs an alternate-setting change on interface %d "
                "between baseline and sample"
                % (group.group_id, group.baseline.interface),
                (
                    "baseline: %s" % group.baseline,
                    "sample: %s" % group.sample,
                    "same interface: alt %d -> %d invalidates the baseline"
                    % (group.baseline.alt, group.sample.alt),
                ),
            )
        return None
    ok = _state_for_readers(topology, group.readers, base=None)
    if ok is not None:
        return None
    configs = sorted({r.configuration for r in group.readers})
    if len(configs) > 1:
        return Evidence(
            "different_configurations",
            (group.group_id,),
            "group %s cannot be read in one configuration" % group.group_id,
            (
                "configurations required: %s" % ", ".join(str(c) for c in configs),
                "readers: %s" % ", ".join(str(r) for r in group.readers),
                "device has exactly one active configuration at a time",
            ),
        )
    by_interface = {}
    for r in group.readers:
        by_interface.setdefault(r.interface, set()).add(r.alt)
    conflicts = ["interface %d needs alts %s at once" % (i, sorted(a))
                 for i, a in sorted(by_interface.items()) if len(a) > 1]
    return Evidence(
        "alternate_setting_conflict",
        (group.group_id,),
        "group %s cannot share one alternate-setting state" % group.group_id,
        tuple(conflicts),
    )


def duty_log_evidence(topology, duty):
    """Report contradictions between the shift record and the topology.

    The record lists channels that may be open at the same time.  If it
    claims a pair that the declared configurations cannot host together,
    the operator needs to see that before trusting the route.
    """
    topology = DeviceTopology.from_value(topology)
    duty = DutyLog.from_value(duty or {}, topology)
    evidence = []
    keys = tuple(duty.simultaneous)
    for key in keys:
        try:
            topology.resolve(key)
        except ReaderLookupError as exc:
            evidence.append(Evidence(
                "undeclared_duty_channel", (str(key),), str(exc),
                ("duty log simultaneous channel is not in the topology",),
            ))
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            target = _state_for_readers(topology, (a, b), base=duty.current_state)
            if target is None:
                configs = sorted({a.configuration, b.configuration})
                evidence.append(Evidence(
                    "duty_simultaneous_conflict",
                    (str(a), str(b)),
                    "shift record lists %s and %s as simultaneously openable, "
                    "but the topology cannot enable both" % (a, b),
                    (
                        "configurations required: %s"
                        % ", ".join(str(c) for c in configs),
                        "one active configuration and one alt per interface",
                    ),
                ))
    return evidence


def _validate_groups(topology, groups):
    for group in groups:
        for key in group.readers:
            topology.resolve(key)
        completed = set(group.completed_roles)
        if "sample" in completed and "baseline" not in completed:
            raise ValueError("group %s has a sample without a baseline"
                             % group.group_id)



def _initial_env(groups):
    env = 0
    for gi, group in enumerate(groups):
        for role in group.completed_roles:
            if role in _ROLES:
                env |= _group_bit(gi, role)
    return env


def _readers_for_roles(group, roles):
    return tuple(group.reader_for(role) for role in roles)


def _resume_state(topology, groups, initial_state):
    """Normalise a duty log before search.

    A baseline recorded in a different configuration, or on an interface
    whose alternate setting no longer matches, is stale.  Drop it so the
    route re-reads the baseline.  A partially completed ``together`` group
    cannot be kept as a partial round: re-read both roles as one unit.
    """
    env = _initial_env(groups)
    open_baselines = set()
    notes = []
    for gi, group in enumerate(groups):
        done = env & _group_mask(gi)
        if group.policy == "together" and done:
            # A together group is never split.  If both roles are already
            # recorded it is complete; a partial record is re-read as a unit.
            if done == _group_mask(gi):
                continue
            env &= ~_group_mask(gi)
            notes.append(Evidence(
                "partial_together_group",
                (group.group_id,),
                "group %s was started as a non-splittable round; both roles "
                "are re-read as one unit" % group.group_id,
                ("recorded roles: %s" % ", ".join(group.completed_roles),),
            ))
            continue
        if done & _group_bit(gi, "baseline"):
            baseline = group.baseline
            valid = (
                baseline.configuration == initial_state.configuration
                and initial_state.reader_available(baseline)
            )
            if not valid:
                env &= ~_group_mask(gi)
                notes.append(Evidence(
                    "stale_baseline",
                    (group.group_id,),
                    "group %s: recorded baseline %s is stale in %s; re-reading"
                    % (group.group_id, baseline, initial_state),
                    (
                        "baseline: %s" % baseline,
                        "current state: %s" % initial_state,
                    ),
                ))
                continue
            if done & _group_bit(gi, "sample"):
                continue
            open_baselines.add((group.group_id, baseline))
    return env, frozenset(open_baselines), notes


def _candidate_actions(topology, groups, env, state):
    """List legal actions as (group_index, roles, together, kind).

    kind is "read" or "prepare".  A prepare action exists only when a
    ``together`` group can be read in one round only after moving to another
    configuration; it pays the switch but advances no role, so the following
    read step is a genuine single-configuration round.
    """
    actions = []
    for gi, group in enumerate(groups):
        done = env & _group_mask(gi)
        if done == _group_mask(gi):
            continue
        pending_baseline = not bool(done & _group_bit(gi, "baseline"))
        pending_sample = not bool(done & _group_bit(gi, "sample"))
        if group.policy == "together":
            if pending_baseline and pending_sample:
                target = _state_for_readers(topology, group.readers, base=state)
                if target is None:
                    continue
                if target.configuration != state.configuration:
                    actions.append((gi, (), True, "prepare"))
                else:
                    actions.append((gi, ("baseline", "sample"), True, "read"))
            continue
        for role in group.read_order:
            if done & _group_bit(gi, role):
                continue
            if role == "sample" and pending_baseline:
                break
            actions.append((gi, (role,), False, "read"))
            break
    return actions


def _resolve_action(topology, groups, state, action, costs):
    gi, roles, together, kind = action
    group = groups[gi]
    readers = _readers_for_roles(group, roles) if roles else group.readers
    if all(state.reader_available(r) for r in readers):
        return state, 0.0
    target = _state_for_readers(topology, readers, base=state)
    if target is None:
        return None
    return target, costs.transition(topology, state, target)


def _baselines_survive(open_baselines, state):
    return all(state.reader_available(key) for _, key in open_baselines)


def schedule(topology, work_orders=None, groups=None, duty_log=None,
             preserve_started=True):
    """Build a minimal-switch plan.

    Reader lookup uses the real configuration value, interface number,
    alternate setting and endpoint address.  Started groups are advanced
    before unstarted groups.  Equal-cost routes are decided by the original
    work-order number and then by the declared read order.

    Structurally impossible groups are reported in ``Plan.evidence`` and are
    left out of the route; the remaining groups are still scheduled.
    """
    topology = DeviceTopology.from_value(topology)
    if groups is None:
        groups = []
        for oi, order in enumerate(work_orders or ()):
            order = WorkOrder.from_value(order, order_index=oi)
            groups.extend(replace(
                group,
                work_order_id=group.work_order_id or order.order_id,
                order_index=group.order_index if group.work_order_id else order.order_index,
            ) for group in order.groups)
    else:
        groups = [SamplingGroup.from_value(g) for g in groups]
    if not groups:
        raise ValueError("schedule needs at least one sampling group")
    _validate_groups(topology, groups)
    duty = DutyLog.from_value(duty_log or {}, topology)
    costs = duty.costs
    initial_state = duty.current_state

    evidence = []

    def add_evidence(ev):
        if ev is not None and ev not in evidence:
            evidence.append(ev)

    schedulable = []
    for group in groups:
        ev = _structural_evidence(topology, group)
        add_evidence(ev)
        if ev is None:
            schedulable.append(group)

    for ai, ga in enumerate(groups):
        for gb in groups[ai + 1:]:
            add_evidence(cannot_cotime(topology, ga, gb))

    for ev in duty_log_evidence(topology, duty):
        add_evidence(ev)
    env, open_baselines, notes = _resume_state(topology, schedulable, initial_state)
    for ev in notes:
        add_evidence(ev)
    started = {
        i for i, g in enumerate(schedulable)
        if preserve_started and g.started and env & _group_mask(i) != _group_mask(i)
    }
    result = _search(
        topology, schedulable, initial_state, costs,
        env=env, open_baselines=open_baselines,
        prefer=started or None,
    )

    if result is None and started:
        evidence.append(Evidence(
            "started_group_blocked",
            tuple(schedulable[i].group_id for i in sorted(started)),
            "started groups cannot be advanced from %s without invalidating "
            "their open baseline" % initial_state,
            tuple("open baseline: %s %s" % (gid, key) for gid, key in open_baselines),
        ))

    if result is None:
        # Try dropping groups one at a time until a route is found.
        # Try dropping unstarted groups before any started group.
        drop_order = sorted(
            range(len(schedulable)),
            key=lambda i: 1 if (preserve_started and schedulable[i].started) else 0,
        )
        for drop in drop_order:
            remaining = schedulable[:drop] + schedulable[drop + 1:]
            if not remaining:
                continue
            renv, ropen, _ = _resume_state(topology, remaining, initial_state)
            rres = _search(topology, remaining, initial_state, costs,
                           env=renv, open_baselines=ropen, prefer=None)
            if rres is not None:
                dropped = schedulable[drop]
                evidence.append(Evidence(
                    "no_route", (dropped.group_id,),
                    "no route leaves group %s readable from %s"
                    % (dropped.group_id, initial_state),
                    tuple(str(g.group_id) for g in schedulable),
                ))
                schedulable = remaining
                result = rres
                break

    if result is None:
        for group in schedulable:
            add_evidence(Evidence(
                "no_route", (group.group_id,),
                "no route leaves group %s readable from %s"
                % (group.group_id, initial_state),
                tuple(str(g.group_id) for g in schedulable),
            ))
        return Plan(
            steps=(), initial_state=initial_state, final_state=initial_state,
            costs=costs, total_cost=0.0, evidence=tuple(evidence),
            preserved=(), unresolved=tuple(g.group_id for g in schedulable),
        )

    cost, steps, final_state = result
    preserved = []
    if preserve_started:
        first_roles = {}
        for st in steps:
            if st.roles:
                first_roles.setdefault(st.group_id, set()).update(st.roles)
        for group in schedulable:
            covered = set(group.completed_roles) | first_roles.get(group.group_id, set())
            if group.started and covered == set(_ROLES):
                preserved.append(group.group_id)

    return Plan(
        steps=tuple(replace(st, step_index=i) for i, st in enumerate(steps)),
        initial_state=initial_state,
        final_state=final_state,
        costs=costs,
        total_cost=cost,
        evidence=tuple(evidence),
        preserved=tuple(preserved),
        unresolved=(),
    )


def _search(topology, groups, initial_state, costs, env=None,
            open_baselines=frozenset(), prefer=None):
    """Dijkstra over (open baselines, completed roles, device state).

    Reads advance roles.  A "prepare" edge is added whenever the next read
    needs a different configuration: it pays the switch cost but performs no
    read, so a ``together`` group can then be read in one configuration
    round.  Open baselines pin the state: a prepare edge that would disturb
    an open baseline is not allowed.
    """
    import heapq

    if env is None:
        env = _initial_env(groups)
    n = len(groups)
    full = (1 << (2 * n)) - 1

    start_key = (open_baselines, env, initial_state)
    best = {start_key: (0.0, ())}
    heap = [(0.0, (), 0, open_baselines, env, initial_state, ())]
    seq = 1

    def tie_key(action, position):
        gi, roles, _, kind = action
        group = groups[gi]
        rank = min(_role_rank(group, r) for r in roles) if roles else 0
        return (_work_order_number(group.work_order_id, group.order_index),
                group.order_index, rank, group.group_id, position, kind)

    while heap:
        cost, route, _, open_set, cur_env, state, steps = heapq.heappop(heap)
        recorded = best.get((open_set, cur_env, state))
        if recorded is None or recorded[0] != cost or recorded[1] != route:
            continue
        if cur_env == full:
            return cost, steps, state

        actions = _candidate_actions(topology, groups, cur_env, state)
        if prefer:
            live = [a for a in actions
                    if a[0] in prefer and cur_env & _group_mask(a[0]) != _group_mask(a[0])]
            if live:
                actions = live
            elif any(cur_env & _group_mask(i) != _group_mask(i) for i in prefer):
                actions = []
        actions.sort(key=lambda a: tie_key(a, 0))

        for position, action in enumerate(actions):
            gi, roles, together, kind = action
            group = groups[gi]
            resolved = _resolve_action(topology, groups, state, action, costs)
            if resolved is None:
                continue
            target, move_cost = resolved
            if not _baselines_survive(open_set, target):
                continue
            if any(not state.reader_available(k) for _, k in open_set):
                # Open baselines must be completed from the state they were
                # taken in; anything else would let a stale baseline survive.
                continue
            if kind == "prepare" and open_set:
                continue
            if kind == "prepare":
                next_env = cur_env
                next_open = open_set
                next_route = route + ((tie_key(action, position), 0),)
                new_cost = cost + move_cost
                key = (next_open, next_env, target)
                incumbent = best.get(key)
                if incumbent is not None and (incumbent[0], incumbent[1]) <= (
                        new_cost, next_route):
                    continue
                best[key] = (new_cost, next_route)
                step = PlanStep(
                    step_index=len(steps), kind="prepare",
                    group_id=group.group_id,
                    work_order_id=group.work_order_id,
                    order_index=group.order_index,
                    roles=(), readers=(),
                    state_before=state, state_after=target,
                    cost=move_cost,
                    note="prepare configuration %d for %s"
                    % (target.configuration, group.group_id),
                )
                heapq.heappush(
                    heap,
                    (new_cost, next_route, seq, next_open, next_env, target,
                     steps + (step,)),
                )
                seq += 1
                continue
            next_open = set(open_set)
            if together:
                pass
            elif "baseline" in roles:
                next_open.add((group.group_id, group.baseline))
            elif "sample" in roles:
                next_open.discard((group.group_id, group.baseline))
            next_open = frozenset(next_open)

            next_env = cur_env
            for role in roles:
                next_env |= _group_bit(gi, role)
            next_route = route + ((tie_key(action, position), 1),)
            new_cost = cost + move_cost
            key = (next_open, next_env, target)
            incumbent = best.get(key)
            if incumbent is not None and (incumbent[0], incumbent[1]) <= (
                    new_cost, next_route):
                continue
            best[key] = (new_cost, next_route)
            step = PlanStep(
                step_index=len(steps), kind="read",
                group_id=group.group_id,
                work_order_id=group.work_order_id,
                order_index=group.order_index,
                roles=roles, readers=_readers_for_roles(group, roles),
                state_before=state, state_after=target, cost=move_cost,
                note="single round" if together else "",
            )
            heapq.heappush(
                heap,
                (new_cost, next_route, seq, next_open, next_env, target,
                 steps + (step,)),
            )
            seq += 1
    return None

# ---------------------------------------------------------------------------
# Live / simulated review session
# ---------------------------------------------------------------------------
#
# A transport supplies device access.  BenchSession always reads the real
# configuration and every interface alternate setting back from the device
# after a command; it never trusts the last command it issued.

class ReadResult:
    def __init__(self, group_id, role, reader, endpoint, source, data, state,
                 confirmed=True, baseline_reused=False, after_error=False):
        self.group_id = group_id
        self.role = role
        self.reader = reader
        self.endpoint = endpoint
        self.source = source
        self.data = data
        self.state = state
        self.confirmed = confirmed
        self.baseline_reused = baseline_reused
        self.after_error = after_error

    def __repr__(self):
        return (
            "ReadResult(group=%r role=%r reader=%s source=%r state=%s "
            "baseline_reused=%r after_error=%r)"
            % (self.group_id, self.role, self.reader, self.source, self.state,
               self.baseline_reused, self.after_error)
        )

    def as_dict(self):
        return {
            "group": self.group_id,
            "role": self.role,
            "reader": None if self.reader is None else self.reader.as_dict(),
            "endpoint": self.endpoint,
            "source": self.source,
            "data": list(self.data),
            "state": self.state.as_dict(),
            "confirmed": self.confirmed,
            "baseline_reused": self.baseline_reused,
            "after_error": self.after_error,
        }


class BenchmarkTransport:
    """Minimal device access required by :class:`BenchSession`."""

    def set_configuration(self, value):
        raise NotImplementedError

    def set_interface_altsetting(self, interface, alt):
        raise NotImplementedError

    def get_configuration(self):
        raise NotImplementedError

    def get_interface(self, interface):
        raise NotImplementedError

    def read(self, reader):
        raise NotImplementedError

    def reconcile(self, configuration, altsettings):
        """Push device-reported state into any library-side cache."""
        pass

    def close(self):
        pass


class PyUsbTransport(BenchmarkTransport):
    """Adapter around a ``usb.core.Device``.

    Reads run through ``Device.read`` and therefore through PyUSB's own
    reader lookup (active configuration, interface, alternate setting and
    endpoint address).
    """

    def __init__(self, device, topology, read_size=8, timeout=None):
        self.device = device
        self.topology = DeviceTopology.from_value(topology)
        self.read_size = int(read_size)
        self.timeout = timeout

    def set_configuration(self, value):
        self.device.set_configuration(int(value))

    def set_interface_altsetting(self, interface, alt):
        self.device.set_interface_altsetting(int(interface), int(alt))

    def get_configuration(self):
        from usb.control import get_configuration
        # A cache read would repeat the stale value after a failed command;
        # ask the device instead.
        return int(get_configuration(self.device))

    def get_interface(self, interface):
        from usb.control import get_interface
        return int(get_interface(self.device, int(interface)))

    def reconcile(self, configuration, altsettings):
        self.device._ctx.managed_refresh_state(
            self.device, configuration, altsettings
        )

    def read(self, reader):
        key = ReaderKey.from_value(reader.key if isinstance(reader, Reader) else reader)
        data = self.device.read(key.endpoint, self.read_size, self.timeout)
        # The fake device attaches its queue source for the review; a real
        # PyUSB array carries only the payload.
        source = getattr(data, "source", "pyusb")
        return bytes(int(x) for x in data), source

    def close(self):
        pass


class BenchSession:
    """Execute or review a plan against a transport.

    After every device command the session reads the active configuration and
    each interface alternate setting back.  If a command raises, the read-back
    is still attempted; the state recorded afterwards is what the device
    reports and what subsequent reads are confirmed against.

    A baseline is valid only for the configuration in which it was taken.
    After a configuration change, or after a configuration command whose
    outcome could not be proven, recorded baselines are invalidated.
    """

    def __init__(self, topology, transport, duty_log=None):
        self.topology = DeviceTopology.from_value(topology)
        self.transport = transport
        duty = DutyLog.from_value(duty_log or {}, self.topology)
        self.costs = duty.costs
        self._baseline_records = {}
        self._stale_baselines = {}
        self._uncertain = False
        self.results = []
        self.events = []
        self.command_errors = []
        self.state = self.confirm_state(reason="startup")

    # -- state ---------------------------------------------------------
    def _read_raw_state(self):
        configuration = int(self.transport.get_configuration())
        alts = {}
        for intf in self.topology.interface_numbers(configuration):
            alts[intf] = int(self.transport.get_interface(intf))
        return configuration, alts

    def confirm_state(self, reason="confirm"):
        configuration, alts = self._read_raw_state()
        state = DeviceState.from_value(self.topology, configuration, alts)
        reconcile = getattr(self.transport, "reconcile", None)
        if reconcile is not None:
            reconcile(configuration, state.altsettings)
        self.state = state
        self.events.append({
            "kind": "confirm",
            "reason": reason,
            "state": state.as_dict(),
        })
        return state

    def _invalidate_all(self, reason):
        stale = sorted(self._baseline_records)
        for group_id, record in self._baseline_records.items():
            self._stale_baselines[group_id] = dict(record, reason=reason)
        self._baseline_records.clear()
        if stale:
            self.events.append({
                "kind": "baselines_invalidated",
                "groups": stale,
                "reason": reason,
            })
        return stale

    def _invalidate_changed(self, reason):
        """Drop only baselines the confirmed state no longer supports."""
        stale = []
        for group_id, record in list(self._baseline_records.items()):
            baseline = record["reader"]
            supported = (
                record["state"].configuration == self.state.configuration
                and self.state.reader_available(baseline)
            )
            if not supported:
                stale.append(group_id)
                self._stale_baselines[group_id] = dict(record, reason=reason)
                del self._baseline_records[group_id]
        if stale:
            self.events.append({
                "kind": "baselines_invalidated",
                "groups": stale,
                "reason": reason,
            })
        return stale

    # -- device commands ----------------------------------------------
    def _command(self, operation, value, run):
        error = None
        try:
            run()
        except Exception as exc:
            error = exc
        try:
            confirmed = self.confirm_state(reason="after " + operation)
        except Exception as exc:
            self.events.append({
                "kind": "confirm_failed",
                "operation": operation,
                "error": repr(exc),
            })
            # Uncertain state: no baseline may survive.
            self._invalidate_all("state could not be confirmed")
            raise BenchmarkError(
                "state could not be confirmed after %s: %r" % (operation, exc)
            ) from exc
        if error is not None:
            applied = None
            if operation == "set_configuration":
                applied = confirmed.configuration == int(value)
            else:
                interface, alt = value
                applied = confirmed.alt(interface) == int(alt)
            self.command_errors.append(DeviceCommandError(
                "%s(%r) raised %r; read-back=%s; applied=%s"
                % (operation, value, error, confirmed, applied),
                operation=operation,
                value=value,
                confirmed_state=confirmed,
                applied=applied,
                original=error,
            ))
            self.events.append({
                "kind": "command_error",
                "operation": operation,
                "value": value,
                "error": repr(error),
                "confirmed": confirmed.as_dict(),
                "applied": applied,
            })
            # Whether or not the command applied, the read-back decides which
            # baselines still match this round.  Keep a flag until the next
            # read confirms which side of the error boundary it belongs to.
            self._uncertain = True
            self._invalidate_changed("command error: %s" % operation)
        else:
            self._invalidate_changed("state changed by %s" % operation)
        return confirmed

    def set_configuration(self, value):
        return self._command(
            "set_configuration", value,
            lambda: self.transport.set_configuration(value),
        )

    def set_interface_altsetting(self, interface, alt):
        return self._command(
            "set_interface_altsetting", (interface, alt),
            lambda: self.transport.set_interface_altsetting(interface, alt),
        )

    # -- baselines ----------------------------------------------------
    def recorded_baseline(self, group_id):
        return self._baseline_records.get(group_id)

    def _baseline_valid(self, group_id, state):
        record = self._baseline_records.get(group_id)
        if record is None:
            return False
        baseline = record["reader"]
        if record["state"].configuration != state.configuration:
            return False
        return state.alt(baseline.interface) == baseline.alt

    def read_role(self, group_id, role, reader, after_error=False):
        reader = ReaderKey.from_value(reader)
        self.topology.resolve(reader)
        # Re-confirm from the device before every read.  This is what makes
        # an "error but maybe switched" command harmless: the read state comes
        # from the device, not from the last command the caller issued.
        self.confirm_state(reason="before %s read" % role)
        state = self.state
        if not state.reader_available(reader):
            raise StateMismatch(
                "cannot read %s while active state is %s" % (reader, state)
            )
        if role == "sample" and not self._baseline_valid(group_id, state):
            record = self._baseline_records.get(group_id)
            stale = self._stale_baselines.get(group_id)
            if record is not None:
                detail = "baseline %s was taken in %s" % (
                    record["reader"], record["state"])
            elif stale is not None:
                detail = ("stale baseline %s was taken in %s and invalidated "
                          "by %s" % (stale["reader"], stale["state"], stale["reason"]))
            else:
                detail = "no baseline recorded for group"
            raise BaselineInvalidated(
                "group %s: sample %s needs a baseline in %s; %s"
                % (group_id, reader, state, detail)
            )
        try:
            data, source = self.transport.read(reader)
        except Exception as exc:
            self.events.append({
                "kind": "read_error",
                "group": group_id,
                "role": role,
                "reader": reader.as_dict(),
                "state": state.as_dict(),
                "error": repr(exc),
            })
            raise BenchmarkError("read of %s failed: %r" % (reader, exc)) from exc
        result = ReadResult(
            group_id=group_id, role=role, reader=reader,
            endpoint=reader.endpoint, source=source, data=data,
            state=state, confirmed=True,
            after_error=after_error or self._uncertain,
            baseline_reused=(role == "sample" and
                             self._baseline_valid(group_id, state)),
        )
        self.results.append(result)
        self.events.append({
            "kind": "read",
            "group": group_id,
            "role": role,
            "reader": reader.as_dict(),
            "state": state.as_dict(),
            "source": source,
            "data": list(data),
        })
        if role == "baseline":
            self._baseline_records[group_id] = {
                "reader": reader,
                "data": data,
                "state": state,
                "source": source,
            }
        return result

    # -- plan execution ----------------------------------------------
    def _move_to(self, desired):
        """Drive the device to a planned state, re-confirming after commands."""
        if self.state == desired:
            return
        if self.state.configuration != desired.configuration:
            self.set_configuration(desired.configuration)
        # The SET_CONFIGURATION resets alts; re-confirm, then set each alt.
        for intf in self.topology.interface_numbers(desired.configuration):
            if self.state.alt(intf) != desired.alt(intf):
                self.set_interface_altsetting(intf, desired.alt(intf))
        if self.state != desired:
            raise StateMismatch(
                "planned state %s, device reports %s" % (desired, self.state)
            )

    def _step_prestate(self, step):
        desired = DeviceState.from_value(
            self.topology, step.state_before.configuration,
            step.state_before.altsettings,
        )
        self._move_to(desired)

    def run(self, plan):
        results = []
        for step in plan.steps:
            if not step.roles:
                desired = DeviceState.from_value(
                    self.topology, step.state_after.configuration,
                    step.state_after.altsettings,
                )
                self._move_to(desired)
                self.results.append(ReadResult(
                    group_id=step.group_id, role="prepare",
                    reader=None, endpoint=None, source=None, data=b"",
                    state=self.state, confirmed=True,
                ))
                if self.state != desired:
                    raise StateMismatch(
                        "prepare for %s expected %s, device reports %s"
                        % (step.group_id, desired, self.state)
                    )
                continue
            self._step_prestate(step)
            for role, reader in zip(step.roles, step.readers):
                result = self.read_role(step.group_id, role, reader)
                results.append(result)
            if self.state != step.state_after:
                raise StateMismatch(
                    "after %s expected %s, device reports %s"
                    % (step.group_id, step.state_after, self.state)
                )
        return results

    def snapshot(self):
        return {
            "state": self.state.as_dict(),
            "results": [r.as_dict() for r in self.results],
            "baselines": {
                group: {
                    "reader": rec["reader"].as_dict(),
                    "state": rec["state"].as_dict(),
                    "source": rec["source"],
                    "data": list(rec["data"]),
                }
                for group, rec in sorted(self._baseline_records.items())
            },
            "events": list(self.events),
            "command_errors": [
                {
                    "operation": err.operation,
                    "value": err.value,
                    "confirmed_state": None if err.confirmed_state is None
                    else err.confirmed_state.as_dict(),
                    "applied": err.applied,
                    "error": repr(err.original),
                }
                for err in self.command_errors
            ],
        }


# ---------------------------------------------------------------------------
# Simulated backend used by the drill
# ---------------------------------------------------------------------------

class FakeBackend:
    """A small in-memory backend for the acceptance drill.

    It models two configurations reusing endpoint addresses 0x81/0x01, the
    active configuration and per-interface alternate settings, a queue of
    readings whose *source* is chosen by (configuration, interface, alt,
    endpoint), and a one-shot injected failure for a configuration command
    where the switch *does* happen on the device.
    """

    def __init__(self, topology, initial_configuration=None, initial_alts=None,
                 payloads=None, fail_next_set_configuration=None,
                 failure_applies=True):
        self.topology = DeviceTopology.from_value(topology)
        cfg_values = self.topology.configuration_values
        if initial_configuration is None:
            initial_configuration = cfg_values[0]
        self.configuration = int(initial_configuration)
        self.alts = {}
        for intf in self.topology.interface_numbers(self.configuration):
            self.alts[intf] = self.topology.default_alt(self.configuration, intf)
        if initial_alts:
            for intf, alt in initial_alts.items():
                self.alts[int(intf)] = int(alt)
        self.payloads = dict(payloads or {})
        # endpoint -> queue of (source, bytes)
        self.queues = {}
        self.read_log = []
        self.command_log = []
        self.fail_next_set_configuration = (
            None if fail_next_set_configuration is None
            else int(fail_next_set_configuration)
        )
        self.failure_applies = bool(failure_applies)
        self._failed = set()

    # -- topology-facing helpers -------------------------------------
    def _reader_for(self, endpoint):
        for reader in self.topology.readers():
            key = reader.key
            if key.endpoint != endpoint:
                continue
            if key.configuration != self.configuration:
                continue
            if self.alts.get(key.interface) != key.alt:
                continue
            return reader
        # Endpoint exists but is not reachable in this state: this is exactly
        # the ambiguous-address case the review must catch.
        all_readers = [r for r in self.topology.readers() if r.key.endpoint == endpoint]
        raise ReaderLookupError(
            "endpoint 0x%02x is not reachable in cfg=%d alts=%s; candidates=%s"
            % (endpoint, self.configuration, self.alts,
               [str(r.key) for r in all_readers])
        )

    def _queue(self, reader):
        queue = self.queues.setdefault(reader.key, [])
        if not queue:
            source = "cfg%d/if%d/alt%d/ep0x%02x" % (
                reader.key.configuration, reader.key.interface,
                reader.key.alt, reader.key.endpoint)
            payload = self.payloads.get(reader.key)
            if payload is None:
                payload = bytes()
            queue.append((source, payload))
        return queue

    def feed(self, key, data, source=None):
        key = ReaderKey.from_value(key)
        if source is None:
            source = "cfg%d/if%d/alt%d/ep0x%02x" % (
                key.configuration, key.interface, key.alt, key.endpoint)
        self.queues.setdefault(key, []).append((source, bytes(data)))
        return source

    # -- IBackend-like surface ---------------------------------------
    def set_configuration(self, value):
        value = int(value)
        self.command_log.append(("set_configuration", value))
        must_fail = (
            self.fail_next_set_configuration is not None
            and value == self.fail_next_set_configuration
            and value not in self._failed
        )
        if must_fail:
            self._failed.add(value)
            if self.failure_applies:
                # The backend switched even though the command reported an
                # error; the caller has to read it back.
                self.configuration = value
                self.alts = {
                    intf: self.topology.default_alt(value, intf)
                    for intf in self.topology.interface_numbers(value)
                }
            raise OSError(
                "simulated SET_CONFIGURATION failure (%s)"
                % ("device switched" if self.failure_applies else "device unchanged")
            )
        self.configuration = value
        self.alts = {
            intf: self.topology.default_alt(value, intf)
            for intf in self.topology.interface_numbers(value)
        }

    def get_configuration(self):
        self.command_log.append(("get_configuration", None))
        return self.configuration

    def set_interface_altsetting(self, interface, alt):
        interface, alt = int(interface), int(alt)
        self.command_log.append(("set_interface_altsetting", (interface, alt)))
        declared = self.topology.declared_alts(self.configuration, interface)
        if alt not in declared:
            raise OSError(
                "SET_INTERFACE %d/%d not declared in cfg=%d"
                % (interface, alt, self.configuration)
            )
        self.alts[interface] = alt

    def get_interface(self, interface):
        return int(self.alts[int(interface)])

    def read(self, reader):
        reader = self.topology.resolve(
            reader.key if isinstance(reader, Reader) else reader
        )
        # The fake backend deliberately resolves by endpoint first.  If an
        # address is ambiguous it must fail rather than pick a default.
        resolved = self._reader_for(reader.key.endpoint)
        amount = self.payloads.get(("size", reader.key), 8)
        queue = self._queue(resolved)
        source, data = queue[0]
        self.read_log.append({
            "configuration": self.configuration,
            "alts": dict(self.alts),
            "source": source,
            "requested_key": reader.key.as_dict(),
            "resolved_key": resolved.key.as_dict(),
        })
        return bytes(data[:amount]), source

    def close(self):
        pass

    def actual_read_queue_sources(self):
        return [entry["source"] for entry in self.read_log]


class _SourcedArray(array.array):
    """array subclass used by the fake PyUSB device to carry queue provenance."""


class _FakeEndpoint:
    def __init__(self, address, owner):
        self.bEndpointAddress = address
        self._owner = owner


class _FakeInterface:
    def __init__(self, number, alt, endpoints):
        self.bInterfaceNumber = number
        self.bAlternateSetting = alt
        self.bNumEndpoints = len(endpoints)
        self._endpoints = endpoints

    def __iter__(self):
        return iter(self._endpoints)


class _FakeConfiguration:
    def __init__(self, value, index, interfaces):
        self.bConfigurationValue = value
        self.index = index
        self.bNumInterfaces = len(interfaces)
        self._interfaces = interfaces

    def __iter__(self):
        return iter(self._interfaces)

    def __getitem__(self, item):
        number, alt = item
        for intf in self._interfaces:
            if intf.bInterfaceNumber == number and intf.bAlternateSetting == alt:
                return intf
        raise IndexError((number, alt))


class FakePyUsbBackend:
    """Fake device surface consumed by :class:`PyUsbTransport`.

    It behaves like ``usb.core.Device`` for the methods the bench uses:
    ``set_configuration``, ``set_interface_altsetting``,
    ``get_active_configuration``, ``read`` and ``_ctx.managed_refresh_state``.
    The underlying :class:`FakeBackend` remains authoritative; this adapter
    only mirrors PyUSB's own reader resolution so the review exercises it.
    """

    def __init__(self, backend, describe_endpoint_type="bulk"):
        self.backend = backend
        self.topology = backend.topology
        self._configs = []
        self._active_index = None
        for index, cfg in enumerate(self.topology.configurations):
            interfaces = []
            for intf in cfg.interfaces:
                endpoints = [
                    _FakeEndpoint(ep.address, self) for ep in intf.endpoints
                ]
                interfaces.append(_FakeInterface(intf.number, intf.alt, endpoints))
            self._configs.append(_FakeConfiguration(cfg.value, index, interfaces))
        self._ctx = self._make_ctx()
        self._sync_index()

    def _make_ctx(self):
        backend = self

        class _Ctx:
            handle = object()

            def managed_refresh_state(self, device, configuration, altsettings):
                backend._sync_index(configuration)

        return _Ctx()

    def _sync_index(self, configuration=None):
        if configuration is None:
            configuration = self.backend.configuration
        for cfg in self._configs:
            if cfg.bConfigurationValue == configuration:
                self._active_index = cfg.index
                return
        raise ValueError("unknown configuration %d" % configuration)

    @property
    def bNumConfigurations(self):
        return len(self._configs)

    def __iter__(self):
        return iter(self._configs)

    def __getitem__(self, index):
        if isinstance(index, tuple):
            cfg = self._configs[self._active_index]
            return cfg[index]
        return self._configs[index]

    def get_active_configuration(self):
        return self._configs[self._active_index]

    def set_configuration(self, value=None):
        self.backend.set_configuration(1 if value is None else value)
        self._sync_index(int(value))

    def set_interface_altsetting(self, interface=None, alternate_setting=None):
        if interface is None:
            interface = 0
        if alternate_setting is None:
            alternate_setting = self.topology.default_alt(
                self.backend.configuration, interface
            )
        self.backend.set_interface_altsetting(interface, alternate_setting)
        self._sync_index()

    def ctrl_transfer(self, bmRequestType, bRequest, wValue=0, wIndex=0,
                      data_or_wLength=None, timeout=None):
        # Standard GET_CONFIGURATION (0x08) and GET_INTERFACE (0x0a), as
        # usb.control uses them for read-back.
        if bRequest == 0x08:
            return array.array("B", [self.backend.configuration])
        if bRequest == 0x0A:
            return array.array("B", [self.backend.alts[int(wIndex)]])
        raise NotImplementedError("fake ctrl request 0x%02x" % bRequest)

    def read(self, endpoint, size_or_buffer, timeout=None):
        # Resolve through the fake descriptor set, mirroring
        # _ResourceManager.get_interface_and_endpoint: the endpoint must be
        # present in the *active* configuration and its selected alt.
        cfg = self._configs[self._active_index]
        for intf in cfg:
            selected = self.backend.alts.get(intf.bInterfaceNumber, 0)
            if intf.bAlternateSetting != selected:
                continue
            for ep in intf:
                if ep.bEndpointAddress == endpoint:
                    reader = self.topology.resolve_parts(
                        cfg.bConfigurationValue, intf.bInterfaceNumber,
                        intf.bAlternateSetting, endpoint,
                    )
                    data, source = self.backend.read(reader)
                    buff = _SourcedArray("B", data)
                    buff.source = source
                    return buff
        raise ValueError("Invalid endpoint address 0x%02x in state %s"
                         % (endpoint, self.backend.alts))




# ---------------------------------------------------------------------------
# Drill
# ---------------------------------------------------------------------------

def run_review(topology, groups=None, work_orders=None, transport=None,
               duty_log=None, preserve_started=True, execute=False):
    """Schedule, then optionally execute, and return one report.

    The report makes the two facts the bench cares about explicit:
    the active configuration from the device's own read-back, and the queue
    source of every reading.  ``execute`` requires a transport.
    """
    plan = schedule(topology, groups=groups, work_orders=work_orders,
                    duty_log=duty_log, preserve_started=preserve_started)
    report = {"plan": plan.as_dict()}
    if not execute:
        return report
    if transport is None:
        raise ValueError("execute=True needs a transport")
    session = BenchSession(topology, transport, duty_log=duty_log)
    session.run(plan)
    snapshot = session.snapshot()
    report["session"] = snapshot
    report["command_errors"] = snapshot["command_errors"]
    report["active_configuration"] = snapshot["state"]["configuration"]
    report["queue_sources"] = [
        {"group": r["group"], "role": r["role"], "source": r["source"]}
        for r in snapshot["results"]
    ]
    return report


def _drill_topology():
    """Two configurations that deliberately reuse endpoint addresses."""
    return DeviceTopology(
        [
            ConfigurationDef(
                1,
                [
                    InterfaceAlt(0, 0, [EndpointDef(0x81, "A.cell-ref", "bulk")]),
                    InterfaceAlt(0, 1, [EndpointDef(0x02, "A.cell-fast", "bulk")]),
                    InterfaceAlt(1, 0, [EndpointDef(0x01, "A.source", "bulk")]),
                ],
                name="cfg-1 (reference bench)",
            ),
            ConfigurationDef(
                2,
                [
                    InterfaceAlt(0, 0, [EndpointDef(0x81, "B.cell-sample", "bulk")]),
                    InterfaceAlt(1, 0, [EndpointDef(0x01, "B.aux", "bulk")]),
                ],
                name="cfg-2 (sample bench)",
            ),
        ],
        name="bench-2cfg",
        id_vendor=0x1234,
        id_product=0x5678,
    )


def _drill_groups():
    return [
        SamplingGroup(
            "G-started", ReaderKey(1, 0, 1, 0x02), ReaderKey(1, 1, 0, 0x01),
            policy="sequential", read_order=("baseline", "sample"),
            order_index=0, work_order_id="WO-001", started=True,
            completed_roles=("baseline",),
            note="baseline already taken on the fast cell, in configuration 1",
        ),
        SamplingGroup(
            "G-together", ReaderKey(2, 0, 0, 0x81), ReaderKey(2, 1, 0, 0x01),
            policy="together", order_index=1, work_order_id="WO-004",
            note="both roles must be sampled in one round",
        ),
        SamplingGroup(
            "G-impossible", ReaderKey(1, 0, 0, 0x81), ReaderKey(2, 1, 0, 0x01),
            policy="together", order_index=2, work_order_id="WO-005",
            note="requested as one round, but needs both configurations",
        ),
    ]


def _drill_duty(topology):
    return DutyLog(
        current_state=DeviceState.from_value(topology, 1, {0: 1, 1: 0}),
        simultaneous=(ReaderKey(1, 0, 1, 0x02), ReaderKey(1, 1, 0, 0x01)),
        read_order=("G-started", "G-together"),
        costs=SwitchCosts(configuration=2.0, alternate_setting=1.0),
        note="baseline already taken on A.cell-fast; it is still open",
    )


def _drill_work_orders():
    """Two work orders whose covering routes have the same switch cost.

    Each work order uses a role pair that is individually readable.  In this
    topology the cheapest covering route costs the same for both, so the
    original work-order number must decide which one goes first.
    """
    return [
        WorkOrder("WO-110", 0, [
            SamplingGroup("WO-110.a", ReaderKey(1, 0, 0, 0x81),
                          ReaderKey(1, 1, 0, 0x01), policy="together"),
            SamplingGroup("WO-110.b", ReaderKey(2, 0, 0, 0x81),
                          ReaderKey(2, 1, 0, 0x01), policy="together"),
        ]),
        WorkOrder("WO-120", 1, [
            SamplingGroup("WO-120.a", ReaderKey(2, 0, 0, 0x81),
                          ReaderKey(2, 1, 0, 0x01), policy="together"),
            SamplingGroup("WO-120.b", ReaderKey(1, 0, 0, 0x81),
                          ReaderKey(1, 1, 0, 0x01), policy="together"),
        ]),
    ]


def demo(stream=None):
    """Run both acceptance drills and return a machine-checkable report."""
    stream = stream or sys.stdout
    topology = _drill_topology()
    groups = _drill_groups()
    duty = _drill_duty(topology)

    stream.write("== 1. declared topology ==\n")
    for cfg in topology.configurations:
        stream.write("configuration %d (%s)\n" % (cfg.value, cfg.name))
        for intf in cfg.interfaces:
            eps = ", ".join("0x%02x %s" % (e.address, e.name)
                            for e in intf.endpoints)
            stream.write("  interface %d alt %d: %s\n"
                         % (intf.number, intf.alt, eps))
    for endpoint in (0x81, 0x01):
        owners = [str(r.key) for r in topology.readers()
                  if r.key.endpoint == endpoint]
        stream.write("endpoint 0x%02x is declared in: %s\n"
                     % (endpoint, " | ".join(owners)))

    stream.write("\n== 2. shift record ==\n")
    stream.write("current state: %s\n" % duty.current_state)
    stream.write("open channels: %s\n"
                 % ", ".join(str(k) for k in duty.simultaneous))
    stream.write("raw read order: %s\n" % ", ".join(duty.read_order))
    stream.write("switch costs: config=%g alt=%g\n"
                 % (duty.costs.configuration, duty.costs.alternate_setting))
    for group in groups:
        stream.write("group %-13s work order %-6s policy=%-9s started=%s roles=%s\n"
                     % (group.group_id, group.work_order_id, group.policy,
                        group.started, group.completed_roles))

    plan = schedule(topology, groups=groups, duty_log=duty)
    stream.write("\n== 3. minimal-switch route ==\n")
    for step in plan.steps:
        stream.write("%s\n" % step)
    stream.write("total switch cost: %g\n" % plan.total_cost)
    if plan.preserved:
        stream.write("preserved started groups: %s\n"
                     % ", ".join(plan.preserved))
    for ev in plan.evidence:
        stream.write("EVIDENCE [%s] %s\n" % (ev.kind, ev.message))
        for detail in ev.details:
            stream.write("  - %s\n" % detail)

    # -- live replay, including an error that still switched -------------
    backend = FakeBackend(
        topology,
        initial_configuration=1,
        initial_alts={0: 1, 1: 0},
    )
    backend.feed(ReaderKey(1, 0, 1, 0x02), b"BASE-FAST", "cfg1.fast")
    backend.feed(ReaderKey(1, 1, 0, 0x01), b"SAMP-SRC", "cfg1.source")
    backend.feed(ReaderKey(2, 0, 0, 0x81), b"SAMP-CELL", "cfg2.sample")
    backend.feed(ReaderKey(2, 1, 0, 0x01), b"SAMP-AUX", "cfg2.aux")

    device = FakePyUsbBackend(backend)
    transport = PyUsbTransport(device, topology, read_size=8)
    session = BenchSession(topology, transport, duty_log=duty)
    stream.write("\n== 4. plan review on the simulated backend (PyUsbTransport) ==\n")
    stream.write("confirmed start: %s\n" % session.state)

    # The started baseline was already recorded in the duty log.  Record it
    # in the session too, then let the plan run its sample in the same round.
    session.read_role("G-started", "baseline", ReaderKey(1, 0, 1, 0x02))
    session.run(plan)
    for result in session.results:
        stream.write("read %-8s %-13s source=%-12s state=%s reused=%s\n"
                     % (result.role, result.group_id, result.source,
                        result.state, result.baseline_reused))

    # -- error drill: command reports failure but the device did switch ---
    error_backend = FakeBackend(
        topology,
        initial_configuration=1,
        initial_alts={0: 1, 1: 0},
        fail_next_set_configuration=2,
        failure_applies=True,
    )
    error_backend.feed(ReaderKey(1, 0, 1, 0x02), b"BASE-FAST", "cfg1.fast")
    error_backend.feed(ReaderKey(2, 0, 0, 0x81), b"NEW-CELL", "cfg2.cell")
    error_backend.feed(ReaderKey(2, 1, 0, 0x01), b"NEW-AUX", "cfg2.aux")
    device = FakePyUsbBackend(error_backend)
    transport = PyUsbTransport(device, topology, read_size=8)
    session = BenchSession(topology, transport, duty_log=duty)

    session.read_role("G-started", "baseline", ReaderKey(1, 0, 1, 0x02))
    stream.write("\n== 5. configuration command reports an error but applied ==\n")
    session.set_configuration(2)
    err = session.command_errors[-1]
    stream.write("command error: %s(%r) -> confirmed %s, applied=%s\n"
                 % (err.operation, err.value, err.confirmed_state, err.applied))
    stream.write("confirmed active configuration: %d, alts=%s\n"
                 % (session.state.configuration, session.state.altsettings))
    stream.write("PyUSB cached active configuration now: %d\n"
                 % device.get_active_configuration().bConfigurationValue)

    stream.write("\n== 6. an old baseline may not serve a new round ==\n")
    try:
        session.read_role("G-started", "sample", ReaderKey(2, 0, 0, 0x81))
    except BaselineInvalidated as exc:
        stream.write("refused: %s\n" % exc)
    # A fresh baseline in the new configuration is required and accepted.
    session.read_role("G-together", "baseline", ReaderKey(2, 0, 0, 0x81))
    stream.write("new baseline recorded in %s\n"
                 % session._baseline_records["G-together"]["state"])
    session.read_role("G-together", "sample", ReaderKey(2, 1, 0, 0x01))

    stream.write("\n== 7. backend's own view ==\n")
    stream.write("active configuration: %d\n" % error_backend.configuration)
    stream.write("alternate settings: %s\n" % error_backend.alts)
    sources = error_backend.actual_read_queue_sources()
    stream.write("queue sources seen by backend: %s\n" % sources)
    stream.write("sources recorded by session: %s\n"
                 % [r.source for r in session.results])
    stream.write("command log: %s\n" % error_backend.command_log)

    # -- second error mode: command reports failure and nothing switched --
    unchanged_backend = FakeBackend(
        topology,
        initial_configuration=1,
        initial_alts={0: 1, 1: 0},
        fail_next_set_configuration=2,
        failure_applies=False,
    )
    unchanged_backend.feed(ReaderKey(1, 0, 1, 0x02), b"BASE-FAST", "cfg1.fast")
    session2 = BenchSession(
        topology, PyUsbTransport(FakePyUsbBackend(unchanged_backend), topology),
        duty_log=duty,
    )
    session2.read_role("G-started", "baseline", ReaderKey(1, 0, 1, 0x02))
    session2.set_configuration(2)
    err2 = session2.command_errors[-1]
    stream.write("\n== 6b. configuration error without a switch ==\n")
    stream.write("command error: %s(%r) -> confirmed %s, applied=%s\n"
                 % (err2.operation, err2.value, err2.confirmed_state, err2.applied))
    stream.write("backend active configuration: %d\n"
                 % unchanged_backend.configuration)
    try:
        session2.read_role("G-started", "sample", ReaderKey(2, 0, 0, 0x81))
    except (StateMismatch, BaselineInvalidated) as exc:
        stream.write("refused: %s\n" % exc)

    # -- tie-break drill --------------------------------------------------
    tie_groups = []
    for order in _drill_work_orders():
        tie_groups.extend(order.groups)
    tie_plan = schedule(
        topology, groups=tie_groups,
        duty_log=DutyLog(current_state=DeviceState.from_value(topology, 2),
                         costs=SwitchCosts(configuration=2.0,
                                           alternate_setting=1.0)),
    )
    stream.write("\n== 8. equal-cost route tie-break ==\n")
    for step in tie_plan.steps:
        stream.write("%s\n" % step)
    stream.write("total switch cost: %g\n" % tie_plan.total_cost)
    stream.write("first work order in route: %s\n"
                 % (tie_plan.steps[0].work_order_id if tie_plan.steps else "-"))

    return {
        "plan": plan.as_dict(),
        "session": session.snapshot(),
        "backend": {
            "active_configuration": backend.configuration,
            "alts": dict(backend.alts),
            "sources": sources,
            "recorded_sources": [r.source for r in session.results],
            "command_log": backend.command_log,
        },
        "tie": tie_plan.as_dict(),
    }


def _load_json(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m usb.benchcal")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("demo", help="run the two-configuration acceptance drill")
    plan_parser = sub.add_parser("plan", help="schedule an offline route")
    plan_parser.add_argument("--topology", required=True)
    plan_parser.add_argument("--work-orders", required=True)
    plan_parser.add_argument("--duty-log")
    plan_parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if args.command == "demo" or args.command is None:
        demo()
        return 0
    if args.command == "plan":
        topology = DeviceTopology.from_value(_load_json(args.topology))
        orders = _load_json(args.work_orders)
        duty = None
        if args.duty_log:
            duty = _load_json(args.duty_log)
        plan = schedule(topology, work_orders=orders, duty_log=duty)
        if args.json:
            json.dump(plan.as_dict(), sys.stdout, indent=2, sort_keys=True)
            sys.stdout.write("\n")
        else:
            for step in plan.steps:
                print(step)
            print("total switch cost: %g" % plan.total_cost)
            for ev in plan.evidence:
                print("EVIDENCE [%s] %s" % (ev.kind, ev.message))
                for detail in ev.details:
                    print("  - %s" % detail)
        return 0
    parser.error("unknown command")


if __name__ == "__main__":
    raise SystemExit(main())
