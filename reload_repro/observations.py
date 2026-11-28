"""
On-call observation checklist for the next reload.

Each probe is something an operator can evaluate against a live handler class
without keeping class objects in the historical logs.  Run:

    .venv/bin/python reload_repro/observations.py
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys

import attrs

ROOT = pathlib.Path(__file__).parent
sys.path.insert(0, str(ROOT))

(ROOT / "wms_obs_base.py").write_text(
    """
import attrs

EVENTS = []


@attrs.define
class Base:
    cases: int = 0

    @classmethod
    def per_box(cls):
        return 12

    @classmethod
    def pieces(cls, boxes):
        return boxes * cls.per_box()

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)
        EVENTS.append(cls)
"""
)

PLUGIN = """
import attrs
from wms_obs_base import Base


@attrs.define{decorator}
class SZHandler(Base):
    zone: str = ""

    @classmethod
    def per_box(cls):
        return super().per_box()
"""


def load(name, decorator):
    path = ROOT / f"{name}.py"
    path.write_text(PLUGIN.format(decorator=decorator))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


import wms_obs_base as base

load("obs_plugin", "(slots=False)")
v1 = sys.modules["obs_plugin"].SZHandler
base.EVENTS.clear()
load("obs_plugin", "")
v2_module = sys.modules["obs_plugin"]
clone = v2_module.SZHandler
dummy = next(c for c in base.EVENTS if hasattr(c, "__attrs_base_of_slotted__"))

PROBES = (
    ("attrs.has(cls)", lambda c: attrs.has(c)),
    ('"__slots__" in cls.__dict__', lambda c: "__slots__" in c.__dict__),
    ('hasattr(cls, "__attrs_base_of_slotted__")',
     lambda c: hasattr(c, "__attrs_base_of_slotted__")),
    ("[a.name for a in cls.__attrs_attrs__]",
     lambda c: [a.name for a in c.__attrs_attrs__]),
    ('"__init__" in cls.__dict__ (generated ctor attached)',
     lambda c: "__init__" in c.__dict__),
    ("sys.modules[cls.__module__].SZHandler is cls (== live binding)",
     lambda c: getattr(sys.modules[c.__module__], c.__qualname__, None) is c),
    ("cls(cases=7, zone='SZ-A3') works",
     lambda c: _safe(lambda: c(cases=7, zone="SZ-A3"))),
    ("cls.pieces(7)",
     lambda c: _safe(lambda: c.pieces(7))),
)


def _safe(fn):
    try:
        return f"OK -> {fn()!r}"
    except TypeError as exc:
        return f"TypeError -> {exc}"


print(f"{'probe':58s} | {'v1 dict (held)':28s} | {'dummy (hook 1)':28s} | clone (binding)")
print("-" * 135)
for label, probe in PROBES:
    print(f"{label:58s} | {str(probe(v1)):28s} | {str(probe(dummy)):28s} | {probe(clone)}")

print("""
Decision rules for an order row:
  1. result == 84 AND 'zone' in saved columns
       -> ran on a real dict/slotted class; old task used the correct version,
          no source-order recheck.
  2. result is the no-arg super() TypeError OR saved columns omit 'zone'
       -> ran on the dummy; the SZ-A3 zone was dropped, recheck the source
          order regardless of attrs.has (it is True for the dummy too).
  3. Registration success != task pickup.  Record, per qualname, BOTH the
     __init_subclass__ events AND the post-load binding identity:
       - dict-class load  : 1 hook event, binding == that class;
       - slotted load     : 2 hook events (dummy then clone); only the clone
                            equals the module binding.  A first-event capture
                            or a first-wins registry keeps the dummy.
  4. Control group registration opportunities:
       - plain (undecorated) intermediate subclass: Python __init_subclass__
         only, once per load, never slotted;
       - class declaring __attrs_init_subclass__ itself: Python hook on the
         dummy (slotted load) PLUS the attrs hook on the finished class;
       - decorated subclass merely inheriting the hook: attrs hook fires
         (inherited, not in its own __dict__), Python hook still fires twice
         on a slotted load.
""")
