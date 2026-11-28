"""
Same-process plugin reload replay (runnable on the repo's own attrs).

Models the receiving (收料) plugin world:
  * Base is an attrs class with a `cases` column and a classmethod that knows
    12 pieces per box.
  * The Shenzhen plugin adds a `zone` column and reaches the base count via
    no-arg super().
  * The loader registers classes by `module.__qualname__`.
  * The old loading path hands classes to queued tasks straight from
    __init_subclass__; after loading, classes are also taken from module
    bindings / a registry.
  * Load 1 uses slots=False, load 2 uses the default slotted attrs.define,
    both under the SAME plugin name.

Run:  .venv/bin/python reload_repro/scenario.py
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys

import attrs

ROOT = pathlib.Path(__file__).parent
sys.path.insert(0, str(ROOT))

PLUGIN_MODULE = "sz_plugin"
PLUGIN_QNAME = "SZHandler"
FULL_NAME = f"{PLUGIN_MODULE}.{PLUGIN_QNAME}"
BOXES = 7
ZONE = "SZ-A3"

# ---------------------------------------------------------------- base module
(ROOT / "wms_scenario_base.py").write_text(
    '''
import sys

import attrs

# Every class object observed through Python's __init_subclass__ hook lands
# here, in creation order, together with the module binding visible at that
# instant.  This is the "old loading path".
HOOK_EVENTS = []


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
        binding = sys.modules[cls.__module__].__dict__.get(cls.__qualname__)
        HOOK_EVENTS.append((cls, binding))
'''
)

V1 = """
import attrs
from wms_scenario_base import Base


@attrs.define(slots=False)
class SZHandler(Base):
    zone: str = ""

    @classmethod
    def per_box(cls):
        return super().per_box()
"""

V2 = """
import attrs
from wms_scenario_base import Base


@attrs.define
class SZHandler(Base):
    zone: str = ""

    @classmethod
    def per_box(cls):
        return super().per_box()
"""


def load_plugin(source: str):
    """Execute the plugin under a stable module name and return the module."""
    path = ROOT / f"{PLUGIN_MODULE}.py"
    path.write_text(source)
    spec = importlib.util.spec_from_file_location(PLUGIN_MODULE, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[PLUGIN_MODULE] = module
    spec.loader.exec_module(module)
    return module


def tag(cls):
    if hasattr(cls, "__attrs_base_of_slotted__"):
        return "DUMMY"
    if "__slots__" in cls.__dict__:
        return "CLONE"
    return "DICT"


def column_names(cls):
    return tuple(a.name for a in attrs.fields(cls))


# ------------------------------------------------------------- registries
class LastWinsRegistry:
    """Post-load binding scan / hook feed, overwrites on every event."""

    def __init__(self):
        self._reg = {}
        self.events = []

    def register(self, cls, when):
        self._reg[f"{cls.__module__}.{cls.__qualname__}"] = cls
        self.events.append((when, tag(cls)))

    def get(self, full_name):
        return self._reg[full_name]


class FirstWinsRegistry:
    """Qualname registry that only accepts the first sighting of a name."""

    def __init__(self):
        self._reg = {}
        self.events = []

    def register(self, cls, when):
        key = f"{cls.__module__}.{cls.__qualname__}"
        self.events.append((when, tag(cls)))
        if key not in self._reg:
            self._reg[key] = cls

    def get(self, full_name):
        return self._reg[full_name]


# ------------------------------------------------------------- task world
class SourceOrder:
    def __init__(self, order_no):
        self.order_no = order_no
        self.boxes = BOXES
        self.zone = ZONE


class Task:
    """
    mode="save": handler class is captured when the task is queued.
    mode="late": handler is resolved from the registry at execution time.
    convert=False: put-away only, the unit conversion is never invoked.
    """

    def __init__(self, order, mode, convert=True):
        self.order = order
        self.mode = mode
        self.convert = convert
        self.saved_cls = None

    def queue_with(self, cls):
        self.saved_cls = cls

    def run(self, registry):
        cls = self.saved_cls if self.mode == "save" else registry.get(FULL_NAME)
        fields = column_names(cls)
        result, error = None, None
        if self.convert:
            try:
                result = cls.pieces(self.order.boxes)
            except TypeError as exc:
                error = f"TypeError: {exc}"
        kwargs = {}
        if "cases" in fields:
            kwargs["cases"] = result if result is not None else 0
        if "zone" in fields:
            kwargs["zone"] = self.order.zone
        try:
            cls(**kwargs)
            construct = "ok"
        except TypeError as exc:
            construct = f"TypeError: {exc}"
        return {
            "order": self.order.order_no,
            "plugin": FULL_NAME,
            "attrs_has": attrs.has(cls),
            "result": error if error else result,
            "conversion_ran": self.convert,
            "columns": tuple(n for n in ("cases", "zone") if n in fields),
            "construct": construct,
            "_cls_tag": tag(cls),
        }


def banner(title):
    print("\n" + "=" * 78 + f"\n{title}\n" + "=" * 78)


def public_row(row):
    return {k: v for k, v in row.items() if not k.startswith("_")}


def is_bad(row):
    # A row is bad when the conversion raised, or the zone column is missing.
    return isinstance(row["result"], str) or "zone" not in row["columns"]


def run_history(name, registry, tasks):
    banner(name)
    print("registry write timeline (when, class kind):")
    for when, kind in registry.events:
        print(f"  {when:34s} {kind}")
    print(f"registry now resolves {FULL_NAME} -> {tag(registry.get(FULL_NAME))}")
    print("\norder log rows (the only thing retained by history):")
    rows = []
    for task in tasks:
        row = task.run(registry)
        rows.append(row)
        print(
            f"  {row['order']}: plugin={row['plugin']} attrs.has={row['attrs_has']} "
            f"result={row['result']} columns={row['columns']}"
        )
    print("\ninternal truth (NOT available in historical logs):")
    for row in rows:
        print(f"  {row['order']}: actually executed on {row['_cls_tag']}")
    return rows


# =====================================================================
banner("LOAD 1: slots=False plugin, same plugin name as load 2")
import wms_scenario_base as base_mod

base_mod.HOOK_EVENTS.clear()
module_v1 = load_plugin(V1)
old_cls = module_v1.SZHandler
print("hook events in load 1 (class, module binding at that instant):")
for cls, binding in base_mod.HOOK_EVENTS:
    print(f"  class={tag(cls)} binding={tag(binding) if binding else None}")
print("module binding after load 1:", tag(old_cls), "columns:", column_names(old_cls))
print("7 boxes * per_box =", old_cls.pieces(7))

# Batch 1 is queued while load 1 is the active generation.
batch1_save = Task(SourceOrder("SZ-1001"), "save")
batch1_save.queue_with(old_cls)
batch1_late = Task(SourceOrder("SZ-1002"), "late")
putaway_only = Task(SourceOrder("SZ-1003"), "save", convert=False)
putaway_only.queue_with(old_cls)

banner("LOAD 2: default slotted attrs.define, SAME plugin name")
base_mod.HOOK_EVENTS.clear()
module_v2 = load_plugin(V2)
clone_cls = module_v2.SZHandler
print("hook events in load 2 (class, module binding at that instant):")
for cls, binding in base_mod.HOOK_EVENTS:
    print(f"  class={tag(cls):5s} binding={tag(binding) if binding else None}")
dummy_cls = next(c for c, _ in base_mod.HOOK_EVENTS if hasattr(c, "__attrs_base_of_slotted__"))
print("module binding after load 2:", tag(clone_cls), "columns:", column_names(clone_cls))
print("dummy columns:", column_names(dummy_cls), "attrs.has(dummy) =", attrs.has(dummy_cls))

# Batch 2: one task is handed the class at the FIRST __init_subclass__ event
# (the dummy), one at the SECOND event (the clone), one resolves late, one is
# put-away-only on the dummy.
batch2_dummy = Task(SourceOrder("SZ-2001"), "save")
batch2_dummy.queue_with(dummy_cls)
batch2_clone = Task(SourceOrder("SZ-2002"), "save")
batch2_clone.queue_with(clone_cls)
batch2_late = Task(SourceOrder("SZ-2003"), "late")
putaway_dummy = Task(SourceOrder("SZ-2004"), "save", convert=False)
putaway_dummy.queue_with(dummy_cls)

all_tasks = [
    batch1_save, batch1_late, putaway_only,
    batch2_dummy, batch2_clone, batch2_late, putaway_dummy,
]

# ---------------- History A: healthy registry (last-wins) --------------------
reg_good = LastWinsRegistry()
for cls, _ in base_mod.HOOK_EVENTS:
    reg_good.register(cls, "hook event")
reg_good.register(module_v2.SZHandler, "post-load binding scan")
rows_a = run_history(
    "HISTORY A  healthy registry (last-wins); only dummy-window captures are bad",
    reg_good, all_tasks,
)

# ---------------- History B: first-wins registry keeps the dummy -------------
reg_bad = FirstWinsRegistry()
for cls, _ in base_mod.HOOK_EVENTS:
    reg_bad.register(cls, "hook event")
reg_bad.register(module_v2.SZHandler, "post-load binding scan (rejected)")
rows_b = run_history(
    "HISTORY B  first-wins registry stuck on the dummy; late lookups poisoned",
    reg_bad, all_tasks,
)

# ---------------- log equivalence / scope divergence -------------------------
banner("ROW-BY-ROW: WHAT THE LOG CAN AND CANNOT TELL")
for row_a, row_b in zip(rows_a, rows_b):
    same = public_row(row_a) == public_row(row_b)
    print(
        f"  {row_a['order']}: {'identical row' if same else 'rows differ  '} "
        f"| A ran on {row_a['_cls_tag']:5s} | B ran on {row_b['_cls_tag']}"
    )

bad_a = {r["order"] for r in rows_a if is_bad(r)}
bad_b = {r["order"] for r in rows_b if is_bad(r)}
print("\nrerun scope in A:", sorted(bad_a))
print("rerun scope in B:", sorted(bad_b))
assert bad_a < bad_b

# ---------------- History C: all-capture workload, identical logs ------------
banner("HISTORY C  two loader strategies, BYTE-IDENTICAL logs, different rerun safety")
capture_tasks = [
    Task(SourceOrder("SZ-3001"), "save"), Task(SourceOrder("SZ-3002"), "save"),
    Task(SourceOrder("SZ-3003"), "save", convert=False),
]
for task, cls in zip(capture_tasks, (old_cls, dummy_cls, dummy_cls)):
    task.queue_with(cls)

reg_c_good = LastWinsRegistry()
reg_c_bad = FirstWinsRegistry()
for reg in (reg_c_good, reg_c_bad):
    for cls, _ in base_mod.HOOK_EVENTS:
        reg.register(cls, "hook event")
rows_c_good = [t.run(reg_c_good) for t in capture_tasks]
rows_c_bad = [t.run(reg_c_bad) for t in capture_tasks]
print("rows under healthy registry:")
for r in rows_c_good:
    print("  ", public_row(r))
print("rows under poisoned registry:")
for r in rows_c_bad:
    print("  ", public_row(r))
assert [public_row(r) for r in rows_c_good] == [public_row(r) for r in rows_c_bad]

# A rerun of the failed order resolves through the registry this time.
rerun_order = SourceOrder("SZ-3002")
rerun = Task(rerun_order, "late")
rerun_good = rerun.run(reg_c_good)
rerun_bad = rerun.run(reg_c_bad)
print("\nrerunning SZ-3002 now (late registry resolution):")
print("  healthy registry ->", rerun_good["result"], rerun_good["columns"])
print("  poisoned registry ->", rerun_bad["result"], rerun_bad["columns"])
assert rerun_good["result"] == 84 and isinstance(rerun_bad["result"], str)

# ---------------- certification rules ----------------------------------------
banner("CERTIFICATION RULES DERIVED FROM THE ROWS ALONE")
for row in rows_a:
    if not is_bad(row) and row["conversion_ran"]:
        verdict = "CERTIFIABLE: 84 + zone means a real DICT/CLONE class, no source recheck"
    elif not is_bad(row):
        verdict = "CERTIFIABLE: zone column present (no conversion was needed)"
    else:
        verdict = "MUST RECHECK SOURCE ORDER: dummy class, zone SZ-A3 was dropped"
    print(f"  {row['order']}: {verdict}")

# ---------------- assertions locking the conclusions -------------------------
banner("ASSERTIONS")
checks = [
    ("held v1 dict class still converts to 84 after the binding moved",
     rows_a[0]["result"] == 84 and rows_a[0]["columns"] == ("cases", "zone")),
    ("late lookup against the healthy registry hits the clone -> 84 + zone",
     rows_a[1]["result"] == 84 and rows_a[1]["columns"] == ("cases", "zone")),
    ("dummy capture raises the no-arg super() TypeError",
     isinstance(rows_a[3]["result"], str)
     and "super(type, obj)" in rows_a[3]["result"]),
    ("dummy record lacks zone even though attrs.has is True",
     rows_a[3]["attrs_has"] is True and rows_a[3]["columns"] == ("cases",)),
    ("put-away-only on the dummy silently loses zone with no error raised",
     rows_a[6]["result"] is None and rows_a[6]["columns"] == ("cases",)
     and rows_a[6]["construct"] == "ok"),
    ("the same late task SZ-1002 is healthy in A but poisoned in B",
     rows_a[1]["result"] == 84 and isinstance(rows_b[1]["result"], str)),
    ("the dummy's own log row is byte-identical across A and B",
     public_row(rows_a[3]) == public_row(rows_b[3])),
    ("all-capture workload yields identical logs under both registry strategies",
     [public_row(r) for r in rows_c_good] == [public_row(r) for r in rows_c_bad]),
    ("rerun now succeeds in the healthy history and re-fails in the poisoned one",
     rerun_good["result"] == 84 and isinstance(rerun_bad["result"], str)),
]
for desc, ok in checks:
    print(f"  [{'OK' if ok else 'FAIL'}] {desc}")
assert all(ok for _, ok in checks)
print("\nall checks passed.")
