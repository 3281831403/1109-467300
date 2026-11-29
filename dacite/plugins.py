import sys
from contextvars import ContextVar
from dataclasses import dataclass
from types import ModuleType
from typing import Any, Dict, List, Mapping, Optional, Set

from dacite.cache import cache
from dacite.exceptions import PluginBindingError
from dacite.frozen_dict import FrozenDict


@dataclass(frozen=True)
class PluginVersion:
    plugin: "Plugin"
    version: Any
    bindings: FrozenDict


class Plugin:
    """A registry of name bindings (e.g. ``{"Node": Node, "Child": Child}``).

    Every ``publish`` call releases one complete, immutable set of bindings as
    a new version. Each public ``from_dict`` call selects the version that is
    current when it starts and keeps using it for its whole (possibly
    recursive) conversion, so publishing a new version midway (for example
    from a type hook) does not affect a conversion that is already running.
    """

    def __init__(self, plugin_id: str) -> None:
        self.plugin_id = plugin_id
        self.current: Optional[PluginVersion] = None
        self._registered_names: Set[str] = set()

    def publish(self, version: Any, bindings: Mapping[str, type]) -> PluginVersion:
        published = PluginVersion(plugin=self, version=version, bindings=FrozenDict(bindings))
        self._registered_names.update(bindings.keys())
        self.current = published
        return published

    @property
    def registered_names(self) -> Set[str]:
        return self._registered_names

    def activate(self) -> Any:
        stacks = _version_stacks.get()
        new_stacks: Dict["Plugin", List[Optional[PluginVersion]]] = {
            plugin: list(versions) for plugin, versions in stacks.items()
        }
        new_stacks.setdefault(self, []).append(self.current)
        return _version_stacks.set(new_stacks)


def deactivate(token: Any) -> None:
    _version_stacks.reset(token)


_version_stacks: ContextVar[Dict[Plugin, List[Optional[PluginVersion]]]] = ContextVar(
    "dacite_plugin_version_stacks", default={}
)


def active_version(plugin: Plugin) -> Optional[PluginVersion]:
    stack = _version_stacks.get().get(plugin)
    if not stack:
        return None
    return stack[-1]


class BindingNamespace:
    """Mapping used to resolve forward references while a plugin version is active.

    Names that the plugin has ever registered are resolved strictly against the
    selected version's bindings: a missing binding raises
    ``PluginBindingError`` instead of silently falling back to a same-named
    class from the defining module. All other names (typing helpers, builtins,
    module globals) keep the regular resolution behavior.
    """

    def __init__(
        self,
        plugin: Plugin,
        version: Optional[PluginVersion],
        fallback: Optional[ModuleType],
        module_name: Optional[str],
    ) -> None:
        self._plugin = plugin
        self._version = version
        self._bindings: Dict[str, type] = dict(version.bindings) if version is not None else {}
        self._fallback = vars(fallback) if fallback is not None else {}
        self._module_name = module_name

    def __getitem__(self, name: str) -> Any:
        if name in self._bindings:
            return self._bindings[name]
        if name in self._plugin.registered_names:
            raise PluginBindingError(plugin=self._plugin, version=self._version, name=name)
        if name in self._fallback:
            return self._fallback[name]
        raise KeyError(name)

    def __contains__(self, name: object) -> bool:
        if name in self._bindings or name in self._plugin.registered_names:
            return True
        return name in self._fallback

    def __iter__(self):
        return iter(set(self._bindings) | set(self._fallback))

    def __len__(self) -> int:
        return len(set(self._bindings) | set(self._fallback))

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, BindingNamespace):
            return NotImplemented
        return (
            self._plugin is other._plugin
            and self._version == other._version
            and self._module_name == other._module_name
        )

    def __hash__(self) -> int:
        return hash((self._plugin.plugin_id, self._version, self._module_name))


@cache
def binding_namespace(plugin: Plugin, version: Optional[PluginVersion], module_name: Optional[str]) -> BindingNamespace:
    fallback = sys.modules.get(module_name) if module_name else None
    return BindingNamespace(plugin=plugin, version=version, fallback=fallback, module_name=module_name)
