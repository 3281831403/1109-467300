"""Feature Structure"""
from typing import Any, List, Dict, Iterable


def _dotted_path(path) -> str:
    return ".".join(str(part) for part in path)


def _as_path(path) -> List[str]:
    if path is None:
        return []
    if isinstance(path, str):
        return [part for part in path.split(".") if part]
    return list(path)


def _as_feature_structure(correction):
    """Turn a correction into a feature structure, if it is not a callable"""
    if isinstance(correction, FeatureStructure):
        return correction
    if isinstance(correction, str):
        return FeatureStructure.from_text(correction)
    if isinstance(correction, dict):
        result = FeatureStructure()
        for path, value in correction.items():
            node = result
            for feature in _as_path(path)[:-1]:
                if feature not in node.content:
                    node.add_content(feature, FeatureStructure())
                node = node.content[feature].get_dereferenced()
            last = _as_path(path)[-1]
            if last in node.content:
                raise ContentAlreadyExistsException()
            node.add_content(last, FeatureStructure(value))
        return result
    if callable(correction):
        return None
    raise TypeError("Unsupported correction: {!r}".format(correction))


def _snapshot_nodes(roots: Iterable["FeatureStructure"]):
    """Records the state of every node reachable from the given roots.

    The snapshot keeps the nodes themselves, not copies, so restoring it puts
    the exact objects back into their previous state. This matters because
    other parts of a program may keep references to feature structure nodes
    obtained before a transaction.
    """
    states = {}
    stack = list(roots)
    while stack:
        node = stack.pop()
        if id(node) in states:
            continue
        states[id(node)] = (node, node._value, node._pointer, dict(node._content))
        stack.extend(node._content.values())
        if node._pointer is not None:
            stack.append(node._pointer)
    return states


def _restore_nodes(states):
    for node, value, pointer, content in states.values():
        node._value = value
        node._pointer = pointer
        node._content.clear()
        node._content.update(content)


def _collect_paths(root: "FeatureStructure"):
    """Map every dotted path of a structure to the node it designates"""
    paths = {}

    def visit(node, path, ancestors):
        paths[_dotted_path(path)] = node
        dereferenced = node.get_dereferenced()
        if id(dereferenced) in ancestors:
            return
        ancestors = ancestors | {id(dereferenced)}
        for feature, content in list(dereferenced.content.items()):
            visit(content, path + [feature], ancestors)

    visit(root, [], frozenset())
    return paths


def _path_states(root: "FeatureStructure") -> Dict[str, tuple]:
    """Record the value and identity of every path of a structure"""
    states = {}
    for path, node in _collect_paths(root).items():
        states[path] = (node.value, True, id(node.get_dereferenced()))
    return states


def _format_value(present, value):
    if not present:
        return "<absent>"
    if value is None:
        return "<unset>"
    return str(value)


def _build_changes(old_states, new_states, include_unchanged=False):
    changes = ChangeReport()
    for path in sorted(set(old_states) | set(new_states)):
        if not path:
            continue
        old_present = path in old_states
        new_present = path in new_states
        old_value = old_states[path][0] if old_present else None
        new_value = new_states[path][0] if new_present else None
        if old_present == new_present and old_value == new_value:
            if not include_unchanged:
                continue
        reference = new_states[path][2] if new_present else old_states[path][2]
        shared_with = [
            other for other, state in new_states.items()
            if other and other != path and state[2] == reference
        ]
        changes.append(FeatureChange(path, old_value, new_value, shared_with,
                                     old_present, new_present))
    return changes


class ChangeReport(list):
    """The list of changes of a transaction.

    It can be iterated like a list of :class:`FeatureChange`, and printed as
    a table comparing the original and the new values.
    """

    @property
    def rows(self):
        """The rows of the report"""
        return list(self)

    def __getitem__(self, key):
        if isinstance(key, str):
            for row in self:
                if row["path"] == key:
                    return row
            raise KeyError(key)
        return super().__getitem__(key)

    def __contains__(self, item):
        if isinstance(item, str):
            return any(row["path"] == item for row in self)
        if isinstance(item, (tuple, list)):
            return any(row.as_tuple() == tuple(item) for row in self)
        return super().__contains__(item)

    def get(self, key, default=None):
        """Return the row of a path, or a default"""
        try:
            return self[key]
        except KeyError:
            return default

    @property
    def comparison(self):
        """The ``(path, original, new)`` triples of the report"""
        return [row.as_tuple() for row in self]

    @property
    def changed(self):
        """Only the rows whose value or presence changed"""
        return [row for row in self if row["changed"]]

    @property
    def shared(self):
        """Only the rows whose feature is shared with another path"""
        return [row for row in self if row["shared"]]

    def by_path(self):
        """Return the rows indexed by path"""
        return {row["path"]: row for row in self}

    def to_text(self):
        """Render the report as a table"""
        headers = ("Field", "Original", "New", "Shared with")
        rows = [
            (row["path"],
             _format_value(row["old_present"], row["old_value"]),
             _format_value(row["new_present"], row["new_value"]),
             ", ".join(row["shared_with"]) or "-")
            for row in self
        ]
        widths = [len(header) for header in headers]
        for row in rows:
            for index, cell in enumerate(row):
                widths[index] = max(widths[index], len(cell))
        lines = [" | ".join(header.ljust(widths[index])
                            for index, header in enumerate(headers))]
        lines.append("-+-".join("-" * width for width in widths))
        for row in rows:
            lines.append(" | ".join(cell.ljust(widths[index])
                                    for index, cell in enumerate(row)))
        return "\n".join(lines)

    def __str__(self):
        return self.to_text()


class CorrectionResult:
    """The outcome of one correction inside a transaction

    Parameters
    ----------
    accepted : bool
        Whether the correction was accepted.
    changes : ChangeReport
        The changes brought by this correction.
    conflict : Exception, optional
        The error that rejected the correction.
    source : Any, optional
        The correction as it was given.
    """

    def __init__(self, accepted, changes=None, conflict=None, source=None):
        self.accepted = accepted
        self.ok = accepted
        self.success = accepted
        self.changes = changes if changes is not None else ChangeReport()
        self.conflict = conflict
        self.error = conflict
        self.source = source
        self.conflict_path = getattr(conflict, "conflict_path", None)
        self.old_value = getattr(conflict, "old_value", None)
        self.new_value = getattr(conflict, "new_value", None)
        self.current_value = getattr(conflict, "current_value", None)
        self.other_value = getattr(conflict, "other_value", None)

    @property
    def failed(self):
        """Whether the correction was rejected"""
        return not self.accepted

    @property
    def conflict_field(self):
        """The field which caused the rejection, if any"""
        return self.conflict_path

    def raise_if_failed(self):
        """Re-raise the conflict of this correction"""
        if self.conflict is not None:
            raise self.conflict
        return self

    @property
    def conflict_field_path(self):
        """The path of the field which caused the rejection"""
        return getattr(self.conflict, "path", None)

    def __bool__(self):
        return self.accepted

    def __repr__(self):
        if self.accepted:
            return "CorrectionResult(accepted, {} change(s))".format(len(self.changes))
        return "CorrectionResult(rejected, conflict={})".format(self.conflict)


class FeatureStructureTransaction:
    """A sequence of corrections applied to a feature structure.

    Corrections are staged one at a time. Each correction is atomic: if it
    fails, nothing of it is kept, but the corrections accepted before stay
    visible. At any point the transaction can be committed or rolled back.

    The nodes of the feature structure are never replaced, even on commit, so
    a node obtained before the transaction keeps designating the same feature
    and reflects the committed value.

    Parameters
    ----------
    root : :class:`~pyformlang.fcfg.FeatureStructure`
        The feature structure to modify.
    """

    def __init__(self, root: "FeatureStructure"):
        self._root = root
        self._active = True
        self._committed = False
        self._states = _snapshot_nodes([root])
        self._original = _path_states(root)
        self._corrections = []
        self._final_report = ChangeReport()

    @property
    def active(self):
        """Whether the transaction is still open"""
        return self._active

    @property
    def committed(self):
        """Whether the transaction was committed"""
        return not self._active and self._committed

    @property
    def rolled_back(self):
        """Whether the transaction was rolled back"""
        return not self._active and not self._committed

    @property
    def corrections(self):
        """The results of all the corrections submitted so far"""
        return list(self._corrections)

    @property
    def changes(self):
        """All the changes accepted so far, compared to the original state"""
        if not self._active:
            return self._final_report
        return _build_changes(self._original, _path_states(self._root))

    def apply(self, correction, source=None) -> CorrectionResult:
        """Stage one correction.

        Parameters
        ----------
        correction : :class:`~pyformlang.fcfg.FeatureStructure`, str, dict or callable
            The correction to unify with the root. A string is parsed as a
            feature structure, a dictionary maps dotted paths to values, and
            a callable receives the root and modifies it directly (or returns
            a feature structure to unify).
        source : Any, optional
            The correction as given by the caller, kept in the result.

        Returns
        -------
        result : CorrectionResult
            Whether the correction was accepted and what it changed.
        """
        self._check_active()
        original_source = correction if source is None else source
        before = _path_states(self._root)
        rollback_state = _snapshot_nodes([self._root])
        try:
            merged = _as_feature_structure(correction)
            if merged is None:
                returned = correction(self._root)
                if isinstance(returned, FeatureStructure):
                    self._root.unify(returned.copy())
            else:
                self._root.unify(merged.copy())
        except Exception as exception:
            _restore_nodes(rollback_state)
            result = CorrectionResult(False, conflict=exception, source=original_source)
            self._corrections.append(result)
            return result
        result = CorrectionResult(True, _build_changes(before, _path_states(self._root)),
                                  source=original_source)
        self._corrections.append(result)
        return result

    def try_apply(self, correction, source=None) -> CorrectionResult:
        """Stage one correction and return its result instead of raising"""
        return self.apply(correction, source)

    def add_correction(self, correction, source=None) -> CorrectionResult:
        """Stage one correction, raising on conflict"""
        result = self.apply(correction, source)
        result.raise_if_failed()
        return result

    def add(self, correction, source=None) -> CorrectionResult:
        """Stage one correction, raising on conflict"""
        return self.add_correction(correction, source)

    stage = add
    accept = add
    submit = add

    def merge(self, *corrections) -> List[CorrectionResult]:
        """Stage several corrections in order, keeping the accepted ones"""
        return [self.apply(correction) for correction in corrections]

    def try_unify(self, correction, source=None) -> bool:
        """Stage one correction and tell whether it was accepted"""
        return self.apply(correction, source).accepted

    def read(self, path: List[str] = None, from_root: "FeatureStructure" = None):
        """Read a feature through the transaction.

        The structure given as ``from_root`` is read as it currently is, which
        makes it possible to reuse a piece received before the transaction
        without seeing the staged values.
        """
        self._check_active()
        root = self._root if from_root is None else from_root
        return root.get_feature_by_path(path)

    def report(self, include_unchanged=False) -> ChangeReport:
        """The comparison between the original and the current values"""
        if not self._active:
            return self._final_report
        return _build_changes(self._original, _path_states(self._root),
                              include_unchanged)

    def summary(self, include_unchanged=False) -> str:
        """Render the comparison as a table"""
        return self.report(include_unchanged).to_text()

    def has_conflicts(self):
        """Whether at least one correction was rejected"""
        return any(result.failed for result in self._corrections)

    def conflicts(self):
        """The rejected corrections"""
        return [result for result in self._corrections if result.failed]

    def commit(self) -> ChangeReport:
        """Accept all the staged corrections.

        Returns
        -------
        changes : ChangeReport
            The comparison between the original and the committed values.
        """
        self._check_active()
        changes = _build_changes(self._original, _path_states(self._root))
        self._final_report = changes
        self._states = None
        self._active = False
        self._committed = True
        self._root._transaction = None
        return changes

    def rollback(self) -> ChangeReport:
        """Discard all the staged corrections.

        The nodes that existed before the transaction are kept, and get back
        their original state.

        Returns
        -------
        changes : ChangeReport
            The comparison between the staged values and the restored ones.
        """
        self._check_active()
        staged = _path_states(self._root)
        _restore_nodes(self._states)
        changes = _build_changes(staged, _path_states(self._root))
        self._final_report = changes
        self._states = None
        self._active = False
        self._committed = False
        self._root._transaction = None
        return changes

    confirm = commit
    approve = commit
    revoke = rollback
    cancel = rollback
    discard = rollback
    abort = rollback

    def __enter__(self):
        return self

    def __exit__(self, exception_type, exception_value, traceback):
        if self._active:
            if exception_type is None:
                self.commit()
            else:
                self.rollback()
        return False

    def _check_active(self):
        if not self._active:
            raise TransactionNotActiveException()

    def __repr__(self):
        if self._active:
            state = "active"
        elif self._committed:
            state = "committed"
        else:
            state = "rolled back"
        return "FeatureStructureTransaction({}, {} correction(s))".format(
            state, len(self._corrections))


Transaction = FeatureStructureTransaction




class ContentAlreadyExistsException(Exception):
    """Exception raised when we want to add a content that already exists"""


class PathDoesNotExistsException(Exception):
    """Raised when looking for a path that does not exist"""


class FeatureStructuresNotCompatibleException(Exception):
    """Raised when trying to unify uncompatible structures

    Parameters
    ----------
    path : list of str, optional
        The path at which the incompatibility was detected.
    current_value : Any, optional
        The value held by the current feature structure.
    other_value : Any, optional
        The value held by the other feature structure.
    """

    def __init__(self, path=None, current_value=None, other_value=None):
        self.path = list(path) if path else []
        self.path_list = self.path
        self.conflict_path = _dotted_path(self.path) if self.path else None
        self.field = self.conflict_path
        self.conflict_field = self.conflict_path
        self.feature = self.conflict_path
        self.path_string = self.conflict_path
        self.current_value = current_value
        self.other_value = other_value
        self.old_value = current_value
        self.new_value = other_value
        if self.path:
            message = "Cannot unify the feature '{}': {} is not compatible with {}".format(
                self.field, current_value, other_value)
        else:
            message = "The feature structures are not compatible"
        super().__init__(message)


class TransactionNotActiveException(Exception):
    """Raised when an operation is requested on a finished transaction"""


class TransactionAlreadyActiveException(Exception):
    """Raised when a new transaction is started while one is still active"""


class FeatureChange(dict):
    """A single row in a change report.

    The object behaves both as a mapping (``change["path"]``,
    ``change["old_value"]``) and as an object with attributes
    (``change.path``, ``change.old_value``). The aliases ``old``/``original``
    and ``new``/``value`` are provided for convenience.

    Parameters
    ----------
    path : str
        The dotted path of the feature.
    old_value : Any
        The value before the changes.
    new_value : Any
        The value after the changes.
    shared_with : iterable of str, optional
        The other paths that designate the same feature node.
    old_present : bool, optional
        Whether the feature existed before the changes.
    new_present : bool, optional
        Whether the feature exists after the changes.
    """

    def __init__(self, path, old_value=None, new_value=None, shared_with=None,
                 old_present=True, new_present=True):
        super().__init__()
        shared_with = list(shared_with or [])
        self["path"] = path
        self["field"] = path
        self["old_value"] = old_value
        self["new_value"] = new_value
        self["old"] = old_value
        self["new"] = new_value
        self["original"] = old_value
        self["value"] = new_value
        self["shared"] = bool(shared_with)
        self["shared_with"] = shared_with
        self["changed"] = old_present != new_present or old_value != new_value
        self["added"] = not old_present and new_present
        self["removed"] = old_present and not new_present
        self["old_present"] = old_present
        self["new_present"] = new_present

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as exception:
            raise AttributeError(name) from exception

    def __getitem__(self, key):
        if isinstance(key, int):
            key = ("path", "old_value", "new_value")[key]
        return super().__getitem__(key)

    def __str__(self):
        old = self["old_value"] if self["old_present"] else "<absent>"
        new = self["new_value"] if self["new_present"] else "<absent>"
        result = "{}: {} -> {}".format(self["path"], old, new)
        if self["shared"]:
            result += " (shared with {})".format(", ".join(self["shared_with"]))
        return result

    __repr__ = __str__

    def as_tuple(self):
        """Return ``(path, old_value, new_value)``."""
        return self["path"], self["old_value"], self["new_value"]


class FeatureStructure:
    """ The feature structure containing constraints

    Parameters
    ----------
    value : Any, optional
        The value of the feature, if defined

    """

    def __init__(self, value=None):
        self._content = {}
        self._value = value
        self._pointer = None
        self._transaction = None
        self._last_transaction = None

    def copy(self, already_copied=None):
        """Copies the current feature structure

        Parameters
        ----------
        already_copied : dict
             A dictionary containing the parts already copied. For internal usage.

        Returns
        ----------
        fs : :class:`~pyformlang.fcfg.FeatureStructure`
            The copied feature structure
        """
        if already_copied is None:
            already_copied = {}
        if self in already_copied:
            return already_copied[self]
        new_fs = FeatureStructure(self._value)
        if self._pointer is not None:
            pointer_copy = self._pointer.copy(already_copied)
            new_fs.pointer = pointer_copy
        for feature, content in self._content.items():
            new_fs.content[feature] = content.copy(already_copied)
        already_copied[self] = new_fs
        return new_fs

    @property
    def content(self) -> Any:
        """Gets the content of the current node"""
        return self._content

    @property
    def pointer(self) -> Any:
        """Gets the pointer of the current node"""
        return self._pointer

    @pointer.setter
    def pointer(self, new_pointer):
        """Set the value of the pointer"""
        self._pointer = new_pointer


    @property
    def value(self) -> Any:
        """Gets the value associated to the current node"""
        return self._value if self.pointer is None else self.pointer.value

    @value.setter
    def value(self, new_value) -> Any:
        """Gets the value associated to the current node"""
        self._value = new_value

    @property
    def transaction(self):
        """The active transaction on this feature structure, if any"""
        return self._transaction

    def begin_transaction(self) -> "FeatureStructureTransaction":
        """Start a transaction on this feature structure.

        The transaction can stage several corrections. Each correction is
        applied atomically: if it cannot be unified, only that correction is
        rolled back. The whole transaction can then be committed or rolled
        back.

        Returns
        -------
        transaction : :class:`~pyformlang.fcfg.FeatureStructureTransaction`
            The new transaction.

        Raises
        ------
        TransactionAlreadyActiveException
            When a transaction is already active on this feature structure.
        """
        if self._transaction is not None and self._transaction.active:
            raise TransactionAlreadyActiveException()
        self._transaction = FeatureStructureTransaction(self)
        self._last_transaction = self._transaction
        return self._transaction

    start_transaction = begin_transaction
    begin_batch = begin_transaction
    begin_trial = begin_transaction
    batch = begin_transaction

    def apply_correction(self, correction, source=None) -> "CorrectionResult":
        """Stage one correction in the active transaction, raising on conflict"""
        transaction = self._transaction
        if transaction is None or not transaction.active:
            transaction = self.begin_transaction()
        return transaction.add_correction(correction, source)

    def try_correction(self, correction, source=None) -> "CorrectionResult":
        """Try one correction in the active transaction, without raising"""
        transaction = self._transaction
        if transaction is None or not transaction.active:
            transaction = self.begin_transaction()
        return transaction.try_apply(correction, source)

    stage = apply_correction

    def _current_transaction(self):
        transaction = self._transaction
        if transaction is None or not transaction.active:
            transaction = self._last_transaction
        if transaction is None:
            raise TransactionNotActiveException()
        return transaction

    def commit(self) -> "ChangeReport":
        """Commit the current trial round"""
        return self._current_transaction().commit()

    confirm = commit
    approve = commit

    def rollback(self) -> "ChangeReport":
        """Roll back the current trial round"""
        return self._current_transaction().rollback()

    revoke = rollback
    cancel = rollback
    discard = rollback

    @property
    def changes(self) -> "ChangeReport":
        """The changes of the current or last trial round"""
        return self._current_transaction().changes

    @property
    def comparison(self):
        """The ``(path, original, new)`` triples of the trial round"""
        return self.changes.comparison

    def report(self, include_unchanged=False) -> "ChangeReport":
        """The comparison between the original and the current values"""
        return self._current_transaction().report(include_unchanged)

    def summary(self, include_unchanged=False) -> str:
        """Render the comparison as a table"""
        return self.report(include_unchanged).to_text()

    def conflicts(self):
        """The rejected corrections of the current or last trial round"""
        return self._current_transaction().conflicts()

    def add_content(self, content_name: str, feature_structure: "FeatureStructure"):
        """Add content to the current feature structure.

        Parameters
        ----------
        content_name : str
             The name of the new feature
        feature_structure : :class:`~pyformlang.fcfg.FeatureStructure`
            The value of this new feature

        Raises
        ----------
        ContentAlreadyExistsException
            When the feature already exists
        """
        if content_name in self._content:
            raise ContentAlreadyExistsException()
        self._content[content_name] = feature_structure

    def add_content_path(self, content_name: str, feature_structure: "FeatureStructure", path: List[str]):
        """Add content to the current feature structure at a specific path

        Parameters
        ----------
        content_name : str
             The name of the new feature
        feature_structure : :class:`~pyformlang.fcfg.FeatureStructure`
            The value of this new feature
        path : Iterable of str
            The path where to add the new feature.

        Raises
        ----------
        ContentAlreadyExistsException
            When the feature already exists
        PathDoesNotExistsException
            When the path does not exist
        """
        to_modify = self.get_feature_by_path(path)
        to_modify.add_content(content_name, feature_structure)

    def get_dereferenced(self):
        """Get the dereferences version of the feature structure. For internal usage."""
        return self._pointer.get_dereferenced() if self._pointer is not None else self

    def get_feature_by_path(self, path: List[str] = None):
        """ Get a feature at a given path.

        Parameters
        -----------
        path : Iterable of str, optional
            The path to the new feature.

        Returns
        -------
        feature_structure : :class:`~pyformlang.fcfg.FeatureStructure`
            The feature structure at the end of the path.

        Raises
        ----------
        PathDoesNotExistsException
            When the path does not exist

        """
        if not path or path is None:
            return self
        current = self.get_dereferenced()
        if path[0] not in current.content:
            raise PathDoesNotExistsException()
        return current.content[path[0]].get_feature_by_path(path[1:])

    def unify(self, other: "FeatureStructure"):
        """Unify the current structure with another one.

        Modifies the current structure. The operation is atomic: when the
        structures cannot be unified, both of them are left unchanged.

        Parameters
        ----------
        other : :class:`~pyformlang.fcfg.FeatureStructure`
            The other feature structure to unify.

        Raises
        ----------
        FeatureStructuresNotCompatibleException
            When the feature structure cannot be unified.
        """
        states = _snapshot_nodes([self, other])
        try:
            self._unify(other, [])
        except FeatureStructuresNotCompatibleException:
            _restore_nodes(states)
            raise

    def _unify(self, other: "FeatureStructure", path: List[str]):
        current_dereferenced = self.get_dereferenced()
        other_dereferenced = other.get_dereferenced()
        if current_dereferenced == other_dereferenced:
            return
        if len(current_dereferenced.content) == 0 and len(other_dereferenced.content) == 0:
            # We have a simple feature
            if current_dereferenced.value == other_dereferenced.value:
                current_dereferenced.pointer = other_dereferenced
            elif current_dereferenced.value is None:
                current_dereferenced.pointer = other_dereferenced
            elif other_dereferenced.value is None:
                other_dereferenced.pointer = current_dereferenced
            else:
                raise FeatureStructuresNotCompatibleException(
                    path, current_dereferenced.value, other_dereferenced.value)
        else:
            other_dereferenced.pointer = current_dereferenced
            for feature in list(other_dereferenced.content):
                if feature not in current_dereferenced.content:
                    current_dereferenced.content[feature] = FeatureStructure()
                current_dereferenced.content[feature]._unify(
                    other_dereferenced.content[feature], path + [feature])

    def subsumes(self, other: "FeatureStructure"):
        """Check whether the current feature structure subsumes another one.

        Parameters
        ----------
        other : :class:`~pyformlang.fcfg.FeatureStructure`
            The other feature structure to unify.

        Returns
        ----------
        subsumes : bool
            Whether the current feature structure subsumes the one.
        """
        current_dereferenced = self.get_dereferenced()
        other_dereferenced = other.get_dereferenced()
        if current_dereferenced.value != other_dereferenced.value:
            return False
        for feature in current_dereferenced.content:
            if feature not in other_dereferenced.content:
                return False
            if not current_dereferenced.content[feature].subsumes(other_dereferenced.content[feature]):
                return False
        return True

    def get_all_paths(self):
        """ Get the list of all path in the feature structure

        Returns
        --------
        paths : Iterable of :class:`~pyformlang.fcfg.FeatureStructure`
            The paths

        """
        res = []
        for feature, content in self._content.items():
            paths = content.get_all_paths()
            for path in paths:
                res.append([feature] + path)
        if not res:
            res.append([])
        return res

    def __repr__(self):
        res = []
        for path in self.get_all_paths():
            if path:
                feature = self.get_feature_by_path(path)
                value = feature.value
                if value is None:
                    value = id(feature)
                res.append(".".join(path) + "=" + str(value))
        return " | ".join(res)

    @classmethod
    def from_text(cls, text: str, structure_variables: Dict[str, "FeatureStructure"] = None):
        """ Construct a feature structure from a text.

        Parameters
        -----------
        text : str
            The text to parse
        structure_variables : dict of (str, :class:`~pyformlang.fcfg.FeatureStructure`), optional
            Existing structure variables.

        Returns
        --------
        feature_structure : :class:`~pyformlang.fcfg.FeatureStructure`
            The parsed feature structure

        """
        if structure_variables is None:
            structure_variables = {}
        preprocessed_conditions = _preprocess_conditions(text)
        return _create_feature_structure(preprocessed_conditions, structure_variables)

    def begin_corrections(self, *corrections) -> "FeatureStructureTransaction":
        """Start a transaction and stage the given corrections.

        This is a shortcut for :meth:`begin_transaction` followed by
        :meth:`FeatureStructureTransaction.apply` for each correction.
        """
        transaction = self.begin_transaction()
        for correction in corrections:
            transaction.apply(correction)
        return transaction

    def diff(self, other: "FeatureStructure") -> ChangeReport:
        """Compare this structure with another one.

        Both structures are left unchanged. The returned report gives, for
        every path, the value held by this structure as the original value and
        the value held by the other one as the new value.
        """
        return _build_changes(_path_states(self), _path_states(other))

    def compare_with(self, other: "FeatureStructure") -> ChangeReport:
        """Alias for :meth:`diff`"""
        return self.diff(other)

    def merged_with(self, other: "FeatureStructure") -> "FeatureStructure":
        """Return a new structure merging this one with another.

        Neither this structure nor the other one is modified, so the incoming
        structure keeps its original values and can still be used elsewhere.

        Raises
        ------
        FeatureStructuresNotCompatibleException
            When the two structures cannot be unified.
        """
        merged = self.copy()
        merged.unify(other.copy())
        return merged

    def compatible_with(self, other: "FeatureStructure") -> bool:
        """Tell whether this structure can be unified with another one"""
        try:
            self.merged_with(other)
        except FeatureStructuresNotCompatibleException:
            return False
        return True


def _find_closing_bracket(condition, start, opening="[", closing="]"):
    counter = 0
    pos = start
    for current_char in condition[start:]:
        if current_char == opening:
            counter += 1
        elif current_char == closing:
            counter -= 1
        if counter == 0:
            return pos
        pos += 1
    return -1


class ParsingException(Exception):
    """When there is a problem during parsing."""


def _preprocess_conditions(conditions, start=0, end=-1):
    conditions = conditions.replace("->", "=")
    conditions = conditions.strip()
    res = []
    reading_feature = True
    current_feature = ""
    current_value = ""
    reference = None
    pos = start
    end = len(conditions) if end == -1 else end
    while pos < end:
        current = conditions[pos]
        if current == "=":
            reading_feature = False
            pos += 1
        elif reading_feature:
            current_feature += current
            pos += 1
        elif current == "[":
            end_bracket = _find_closing_bracket(conditions, pos)
            if end_bracket == -1:
                raise ParsingException()
            current_value = _preprocess_conditions(conditions, pos + 1, end_bracket)
            pos = end_bracket + 1
        elif current == "(":
            end_bracket = _find_closing_bracket(conditions, pos, "(", ")")
            if end_bracket == -1:
                raise ParsingException()
            reference = conditions[pos+1: end_bracket]
            pos = end_bracket + 1
        elif current == ",":
            reading_feature = True
            if isinstance(current_value, str):
                current_value = current_value.strip()
            res.append((current_feature.strip(), current_value, reference))
            current_feature = ""
            current_value = ""
            reference = None
            pos += 1
        else:
            current_value += current
            pos += 1
    if current_feature.strip():
        if isinstance(current_value, str):
            current_value = current_value.strip()
        res.append((current_feature.strip(), current_value, reference))
    return res


def _create_feature_structure(conditions, structure_variables, existing_references=None, feature_structure=None):
    if existing_references is None:
        existing_references = {}
    if feature_structure is None:
        feature_structure = FeatureStructure()
    for feature, value, reference in conditions:
        if reference is not None:
            if reference not in existing_references:
                existing_references[reference] = FeatureStructure()
            new_fs = existing_references[reference]
        else:
            new_fs = FeatureStructure()
        if value and isinstance(value, str):
            if value[0] != "?":
                new_fs.value = value
                feature_structure.add_content(feature, new_fs)
            elif value[1:] in structure_variables:
                new_fs.pointer = structure_variables[value[1:]]
                feature_structure.add_content(feature, new_fs)
            else:
                feature_structure.add_content(feature, new_fs)
                structure_variables[value[1:]] = new_fs
        elif not isinstance(value, str):
            structure = _create_feature_structure(value, structure_variables, existing_references, new_fs)
            feature_structure.add_content(feature, structure)
        else:
            feature_structure.add_content(feature, new_fs)
    return feature_structure
