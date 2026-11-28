# SPDX-License-Identifier: MIT

"""
Commonly used hooks for on_setattr.
"""

import contextlib
import threading

from . import _config
from ._compat import _lazy_is_generator
from .exceptions import FrozenAttributeError


_OBJ_SETATTR = object.__setattr__
_OBJ_DELATTR = object.__delattr__

# Marks a pipe that contains at least one generator hook.  Assignments using
# such a pipe are run as transactions so that a rejection can undo all writes
# made by the correction.
_TRANSACTIONAL = "_attrs_transactional"

_tls = threading.local()


class _Transaction:
    """
    Collect the original values of all attributes written during one
    correction.
    """

    __slots__ = ("instance", "originals")

    def __init__(self, instance):
        self.instance = instance
        self.originals = {}

    def snapshot(self, name):
        if name in self.originals:
            return

        try:
            self.originals[name] = (True, getattr(self.instance, name))
        except AttributeError:
            self.originals[name] = (False, None)

    def rollback(self):
        for name, (had_value, value) in self.originals.items():
            if had_value:
                _OBJ_SETATTR(self.instance, name, value)
            else:
                with contextlib.suppress(AttributeError):
                    _OBJ_DELATTR(self.instance, name)

    def commit(self):
        self.originals.clear()


class _Frame:
    """
    Record the values written by a single (possibly nested) assignment so a
    failed assignment can be undone without undoing the enclosing correction.
    """

    __slots__ = ("before", "transaction")

    def __init__(self, transaction):
        self.transaction = transaction
        self.before = {}

    def prepare(self, name):
        if name in self.before:
            return

        try:
            self.before[name] = (
                True,
                getattr(self.transaction.instance, name),
            )
        except AttributeError:
            self.before[name] = (False, None)

        self.transaction.snapshot(name)

    def write(self, name, value):
        self.prepare(name)
        _OBJ_SETATTR(self.transaction.instance, name, value)

    def rollback(self):
        for name, (had_value, value) in self.before.items():
            if had_value:
                _OBJ_SETATTR(self.transaction.instance, name, value)
            else:
                with contextlib.suppress(AttributeError):
                    _OBJ_DELATTR(self.transaction.instance, name)


def _stack():
    try:
        return _tls.stack
    except AttributeError:
        _tls.stack = stack = []

        return stack


def _find_transaction(instance):
    for transaction in reversed(_stack()):
        if transaction.instance is instance:
            return transaction

    return None


def _generator_setter(setter):
    return _lazy_is_generator(setter)()


def pipe(*setters):
    """
    Run all *setters* and return the return value of the last one.

    Generator setters are allowed: their code before the ``yield`` runs while
    the value is computed and their code after it runs once the value has been
    assigned.  If any setter is a generator, the whole assignment is
    transactional and is rolled back if the chain raises.

    .. versionadded:: 20.1.0

    .. versionchanged:: 26.2.0
       Generator setters are allowed.
    """
    if not any(_generator_setter(setter) for setter in setters):

        def wrapped_pipe(instance, attrib, new_value):
            rv = new_value

            for setter in setters:
                rv = setter(instance, attrib, rv)

            return rv

        return wrapped_pipe

    def wrapped_pipe(instance, attrib, new_value):
        opened = []
        try:
            rv = new_value

            for setter in setters:
                if _generator_setter(setter):
                    gen = setter(instance, attrib, rv)
                    opened.append(gen)
                    rv = next(gen)
                else:
                    rv = setter(instance, attrib, rv)

            yield rv

            while opened:
                gen = opened.pop()

                try:
                    next(gen)
                except StopIteration:
                    continue

                gen.close()
                msg = "Generator on_setattr hook yielded more than once."
                raise RuntimeError(msg)
        finally:
            # close() on an exhausted or already-failed generator is a no-op,
            # so every opened hook is released exactly once.
            for gen in opened:
                _close(gen)

    wrapped_pipe.__dict__[_TRANSACTIONAL] = True

    return wrapped_pipe


def _setattr_plain(instance, name, value):
    """
    Set an attribute that has no ``on_setattr`` hook of its own.

    If a transaction for *instance* is active, the write is recorded in it.
    """
    transaction = _find_transaction(instance)
    if transaction is None:
        _OBJ_SETATTR(instance, name, value)

        return

    frame = _Frame(transaction)
    try:
        frame.write(name, value)
    except BaseException:
        frame.rollback()
        raise


def _run_setattr(instance, name, attrib, hook, is_gen, transactional, value):
    transaction = _find_transaction(instance)
    own_transaction = transaction is None and transactional

    if own_transaction:
        transaction = _Transaction(instance)
        _stack().append(transaction)

    if transaction is None:
        if is_gen:
            _run_generator(
                instance,
                name,
                attrib,
                hook,
                value,
                lambda attr_name, attr_value: _OBJ_SETATTR(
                    instance, attr_name, attr_value
                ),
            )
        else:
            nval = hook(instance, attrib, value)
            _OBJ_SETATTR(instance, name, nval)

        return

    frame = _Frame(transaction)
    try:
        # Snapshot before the hook so mutations it makes to its own attribute
        # before yielding are still undone if the assignment fails.
        frame.prepare(name)

        if is_gen:
            _run_generator(instance, name, attrib, hook, value, frame.write)
        else:
            nval = hook(instance, attrib, value)
            frame.write(name, nval)
    except BaseException:
        frame.rollback()
        if own_transaction:
            transaction.rollback()
        raise
    else:
        if own_transaction:
            transaction.commit()
    finally:
        if own_transaction:
            _stack().pop()


def _close(gen):
    with contextlib.suppress(BaseException):
        gen.close()


def _run_generator(instance, name, attrib, hook, value, write):
    gen = hook(instance, attrib, value)

    try:
        nval = next(gen)
    except BaseException:
        _close(gen)
        raise

    try:
        write(name, nval)
    except BaseException:
        _close(gen)
        raise

    try:
        next(gen)
    except StopIteration:
        return
    except BaseException:
        _close(gen)
        raise

    _close(gen)
    msg = "Generator on_setattr hook yielded more than once."
    raise RuntimeError(msg)


def frozen(_, __, ___):
    """
    Prevent an attribute to be modified.

    .. versionadded:: 20.1.0
    """
    raise FrozenAttributeError


def validate(instance, attrib, new_value):
    """
    Run *attrib*'s validator on *new_value* if it has one.

    .. versionadded:: 20.1.0
    """
    if _config._run_validators is False:
        return new_value

    v = attrib.validator
    if not v:
        return new_value

    v(instance, attrib, new_value)

    return new_value


def convert(instance, attrib, new_value):
    """
    Run *attrib*'s converter -- if it has one -- on *new_value* and return the
    result.

    .. versionadded:: 20.1.0
    """
    c = attrib.converter
    if c:
        # This can be removed once we drop 3.8 and use attrs.Converter instead.
        from ._make import Converter

        if not isinstance(c, Converter):
            return c(new_value)

        return c(new_value, instance, attrib)

    return new_value


# Sentinel for disabling class-wide *on_setattr* hooks for certain attributes.
# Sphinx's autodata stopped working, so the docstring is inlined in the API
# docs.
NO_OP = object()
