"""Fault injection and concurrency coordination for the local backend double.

The :class:`FaultController` gives the reproduction harness deterministic
failure control without real processes:

* named :class:`Gate` objects let two executors interleave at exact points;
* armed crash points raise :class:`SimulatedCrashError` to imitate a
  worker dying between two durable publications;
* per-point delays widen race windows.

Everything here is in-memory and asyncio-native.
"""

import asyncio
from dataclasses import dataclass, field


class SimulatedCrashError(RuntimeError):
    """Raised at an armed fault point to imitate a process/worker crash."""

    def __init__(self, point: str, message: str | None = None) -> None:
        self.point = point
        super().__init__(message or f"Simulated crash at fault point '{point}'")


class Gate:
    """A one-shot-ish rendezvous that blocks callers until released.

    ``entered`` is set as soon as a caller reaches :meth:`wait`, which
    lets the harness observe that the interleaving point was reached.
    """

    def __init__(self, name: str) -> None:
        self.name = name
        self.entered: asyncio.Event = asyncio.Event()
        self._released: asyncio.Event = asyncio.Event()

    async def wait(self, timeout: float | None = None) -> None:
        """Block until :meth:`release` is called.

        :param timeout: optional max wait seconds; raises
            :class:`asyncio.TimeoutError` if the gate is not released.
        """
        self.entered.set()
        if timeout is None:
            await self._released.wait()
            return
        await asyncio.wait_for(self._released.wait(), timeout=timeout)

    def release(self) -> None:
        """Open the gate and unblock every waiting caller."""
        self._released.set()

    @property
    def is_released(self) -> bool:
        """Whether the gate has been opened."""
        return self._released.is_set()


@dataclass(slots=True)
class _CrashSpec:
    exc: BaseException
    once: bool


@dataclass(slots=True)
class FaultController:
    """Scriptable faults and gates shared by a backend and its executors."""

    _crashes: dict[str, _CrashSpec] = field(default_factory=dict)
    _gates: dict[str, Gate] = field(default_factory=dict)
    _delays: dict[str, float] = field(default_factory=dict)

    def arm_crash(
        self,
        point: str,
        *,
        once: bool = False,
        exc: BaseException | None = None,
    ) -> None:
        """Arm a crash at ``point``.

        :param point: stable fault-point name.
        :param once: when True the crash is consumed by the first check.
        :param exc: optional custom exception instance.
        """
        self._crashes[point] = _CrashSpec(
            exc=exc or SimulatedCrashError(point),
            once=once,
        )

    def disarm_crash(self, point: str) -> None:
        """Remove an armed crash point."""
        self._crashes.pop(point, None)

    def arm_delay(self, point: str, seconds: float) -> None:
        """Add a delay before the next check at ``point``."""
        self._delays[point] = seconds

    def gate(self, name: str) -> Gate:
        """Get or create a named coordination gate."""
        gate = self._gates.get(name)
        if gate is None:
            gate = Gate(name)
            self._gates[name] = gate
        return gate

    def release_gate(self, name: str) -> None:
        """Release a named gate if it exists."""
        gate = self._gates.get(name)
        if gate is not None:
            gate.release()

    async def check(self, point: str) -> None:
        """Run delay/gate/crash checks for a named operation point."""
        delay = self._delays.pop(point, 0.0)
        if delay:
            await asyncio.sleep(delay)

        gate = self._gates.get(point)
        if gate is not None and not gate.is_released:
            await gate.wait()

        spec = self._crashes.get(point)
        if spec is None:
            return
        if spec.once:
            self._crashes.pop(point, None)
        raise spec.exc
