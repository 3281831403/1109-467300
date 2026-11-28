
import logging
import os
import sys
import threading
import warnings
from typing import Any, Callable, Optional, Union
from rocketry.core.log.adapter import TaskAdapter
try:
    from typing import Literal
except ImportError: # pragma: no cover
    from typing_extensions import Literal

from rocketry.core.task import Task as BaseTask
from rocketry.core.parameters import BaseArgument, Parameters

class NotSet:
    def __repr__(self):
        return 'NOTSET'

NOTSET = NotSet()

class SimpleArg(BaseArgument):
    """A simple argument.

    Parameters
    ----------
    value : Any
        Value of the argument.

    """
    def __init__(self, value:Any):
        self._value = value

    def get_value(self, task=None, **kwargs) -> Any:
        return self._value

class Arg(BaseArgument):
    """A simple argument got from the session

    Parameters
    ----------
    value : Any
        Value of the argument.

    """
    def __init__(self, key:Any, default:Union[NotSet, str]=NOTSET):
        self.key = key
        self.default = default

    def get_value(self, task=None, session=None, **kwargs) -> Any:
        if session is None:
            session = task.session
        try:
            return session.parameters._get(self.key, task=task, session=session, **kwargs)
        except KeyError:
            if self.default is NOTSET:
                raise
            return self.default

    def __str__(self):
        return self.key

    def __repr__(self):
        return f'session.parameters[{repr(self.key)}]'

    def __eq__(self, other):
        if isinstance(other, type(self)):
            return self.key == other.key
        return False

class Session(BaseArgument):
    "An argument that represents the session"

    def __init__(self, default:Union[NotSet, str]=NOTSET):
        self.default = default

    def get_value(self, task=None, session=None, scheduler=None, **kwargs) -> Any:
        if session is not None:
            return session
        if scheduler is not None:
            return scheduler.session
        if task is not None:
            return task.session
        if self.default is not NOTSET:
            return self.default
        raise TypeError("Missing session")

    def __repr__(self):
        return 'session'

class Task(BaseArgument):
    "An argument that represents a task"

    def __init__(self, name=None, default:Union[NotSet, str]=NOTSET):
        self.name = name
        self.default = default

    def get_value(self, task=None, session=Session(default=None), **kwargs) -> Any:
        if self.name is None:
            # Assuming "task" is actual task
            is_task_cls = isinstance(task, BaseTask)
            if is_task_cls:
                return task
            elif self.default is not NOTSET:
                return self.default
            raise TypeError(f"Expected {BaseTask}, got {type(task)}")
        if session is None:
            session = task.session
        return session[self.name]

    def __repr__(self):
        return f'Task({repr(self.name) if self.name is not None else ""})'

class Config(BaseArgument):
    "Argument that represents the session config"

    def get_value(self, session=Session(), **kwargs):
        return session.config

class TaskLogger(BaseArgument):
    "Argument that represents the task logger (adapter)"

    def get_value(self, session=Session(default=None), task=Task(default=None), **kwargs) -> Any:
        logger_name = session.config.task_logger_basename if session is not None else 'rocketry.task'
        task_logger = logging.getLogger(logger_name)
        return TaskAdapter(task_logger, task=task)

class SchedulerLogger(BaseArgument):
    "Argument that represents the scheduler logger"

    def get_value(self, session=Session(default=None), **kwargs) -> Any:
        logger_name = session.config.scheduler_logger_basename if session is not None else 'rocketry.scheduler'
        return logging.getLogger(logger_name)

class Return(BaseArgument):
    """A return argument

    Return is an argument which value represents
    the return of a task.

    If the task's start condition accepted specific upstream
    run(s) (ie. a dependency condition such as ``DependSuccess``),
    the accepted runs are handed off to the task's launch as
    explicit handoff sheets. In that case the return is resolved
    from the accepted run instead of the latest successful run of
    the same named task. If the accepted run is no longer
    successful according to the (in-memory) task logs (ie. its
    success was withdrawn), an error is raised instead of silently
    falling back to another run of the task.

    Parameters
    ----------
    name : str
        Name of the task which return value the argument
        represents.

    Examples
    --------

    .. code-block:: python

        from rocketry.arguments import Return
        from rocketry.tasks import FuncTask

        # Create a task with a return
        @FuncTask()
        def my_task_1():
            ...
            return data

        @FuncTask(parameters={"myarg": Return('my_task_1')})
        def my_task_2(myarg):
            ...
    """

    def __init__(self, task_name, default:Union[NotSet, str]=NOTSET):
        self.task_name = task_name
        self.default = default

    def get_value(self, task=None, session=None, task_run=None, **kwargs) -> Any:
        if session is None:
            session = task.session
        try:
            input_task = session[self.task_name]
        except KeyError:
            raise ValueError(f"Task {repr(self.task_name)} does not exists. Cannot get return value")

        handoff = self._get_accepted_handoff(task_run, input_task)
        if handoff is not None:
            return self._get_handoff_value(handoff, input_task, session=session, task=task)

        try:
            return session.returns[input_task]
        except KeyError:
            if self.default is NOTSET:
                raise KeyError(f"Return value not found for {repr(task)}")
            return self.default

    def stage(self, task=None, session=None, execution=None, **kwargs):
        if session is None:
            session = task.session
        if execution == "process" or session.config.param_materialize == "pre":
            # Processes cannot resolve the return in the child thus
            # the value is formed before passing to the child
            return self.get_value(task=task, session=session, execution=execution, **kwargs)
        # Threads and main execution resolve the return at the
        # actual entry of the run so the explicit handoff sheet
        # of the launch is used
        return self

    def _get_accepted_handoff(self, task_run, input_task):
        "Get the handoff sheet the launch accepted for the input task, if any"
        if task_run is None:
            return None
        for handoff in getattr(task_run, "handoffs", ()):
            if handoff.task_name == input_task.name:
                return handoff
        return None

    def _get_handoff_value(self, handoff, input_task, session=None, task=None):
        "Resolve the return of the accepted run pinned by a handoff sheet"
        if not self._is_handoff_run_valid(handoff, input_task):
            raise ValueError(
                f"The run accepted for task {input_task.name!r} (run_id={handoff.run_id!r}) "
                f"is no longer a successful run. Its return was withdrawn and cannot be "
                f"handed off to {getattr(task, 'name', task)!r}."
            )
        if handoff.run_id is not None:
            run_returns = getattr(input_task, "_run_returns", None) or {}
            if handoff.run_id in run_returns:
                return run_returns[handoff.run_id]
        try:
            return session.returns[input_task]
        except KeyError:
            if self.default is NOTSET:
                raise KeyError(f"Return value not found for {repr(task)}")
            return self.default

    @staticmethod
    def _record_field(record, field):
        if isinstance(record, dict):
            return record.get(field)
        return getattr(record, field, None)

    def _is_handoff_run_valid(self, handoff, input_task) -> bool:
        "Verify the accepted run is still a genuinely successful run in the logs"
        try:
            records = input_task.logger.get_records()
        except AttributeError:
            # The logs are not readable (ie. in a child process).
            # The handoff cannot be verified, thus it is trusted.
            return True

        if handoff.run_id is not None:
            run_records = [
                record
                for record in records
                if self._record_field(record, "run_id") == handoff.run_id
            ]
            if run_records:
                latest = max(run_records, key=lambda record: self._record_field(record, "created"))
                return self._record_field(latest, "action") == handoff.action
            if any(self._record_field(record, "run_id") is not None for record in records):
                # The logs do track run ids but the accepted run is
                # gone: the run was withdrawn
                return False

        # Identify the accepted run by the accepted log record itself
        return any(
            self._record_field(record, "action") == handoff.action
            and self._record_field(record, "created") == handoff.created
            for record in records
        )

    def __repr__(self):
        return f'Return({repr(self.task_name)}{"" if self.default is None else ", default=" + repr(self.default)})'

    def __str__(self):
        return f'Return of {self.task_name!r}'

class FuncArg(BaseArgument):
    """An argument which value is defined by the
    return value of given function.

    Parameters
    ----------
    func : Callable
        Function that is executed and passed as value.
    *args : tuple
        Positional arguments passed to func.
    **kwargs : dict
        Keyword arguments passed to func.

    Examples
    --------

    Simple example:

    .. code-block:: python

        from rocketry.tasks import FuncTask
        from rocketry.arguments import FuncArg

        def my_func():
            ...
            return obj

        @FuncTask(parameters={"my_param": FuncArg(my_func)})
        def my_task(my_param):
            ...

    Example to set to session:

    .. doctest:: funcarg

        >>> from rocketry.arguments import FuncArg

    The ``session.parameters`` were updated.

    .. doctest:: funcarg

        >>> from rocketry import session
        >>> session.parameters
        Parameters(myarg1=FuncArg(myarg1), myarg2=FuncArg(myfunc))
    """
    def __init__(self, __func:Callable, *args, materialize:Optional[Literal['pre', 'post']]=None, **kwargs):
        self.func = __func
        self.materialize = materialize
        self.args = args
        self.kwargs = kwargs

    def get_value(self, **kwargs):
        return self(**kwargs)

    def __call__(self, **kwargs):
        param_kwargs = Parameters._from_signature(self.func)
        params = param_kwargs.materialize(**kwargs)
        return self.func(*self.args, **params, **self.kwargs)

    def stage(self, **kwargs):
        session = kwargs['session']
        materialize = self.materialize if self.materialize is not None else session.config.param_materialize

        if materialize == "pre":
            return self.get_value(**kwargs)
        return self

    def __repr__(self):
        cls_name = type(self).__name__
        return f'{cls_name}({self.func.__name__})'

class TerminationFlag(BaseArgument):

    def get_value(self, task=None, session=None, terminate_event=None, **kwargs) -> Any:
        execution = task.execution
        if execution in ("process", "main"):
            warnings.warn(f"Termination flag passed to non-threaded task. Task with 'execution_type={execution}' cannot use termination flag.")
            return threading.Event()
        return terminate_event

    def __repr__(self):
        return 'TerminationFlag()'

    def __str__(self):
        return 'termination flag'

class EnvArg(BaseArgument):
    """Argument that has the value of an environment variable"""

    def __init__(self, var, default:Union[NotSet, str]=NOTSET):
        self.var = var
        self.default = default

    def get_value(self, **kwargs) -> Any:
        try:
            return os.environ[self.var]
        except KeyError:
            if self.default is NOTSET:
                raise
            return self.default

class CliArg(BaseArgument):
    """Argument that has the value of a command line argument"""

    cli_args = sys.argv

    def __init__(self, param, default:Union[NotSet, str]=NOTSET):
        self.param = param
        self.default = default

    def get_value(self, **kwargs) -> Any:
        return self._get_arg(self.cli_args)

    def _get_arg(self, args:list):
        arg_name = self.param
        for i, arg in enumerate(args):
            if arg == arg_name:
                break
        else:
            if self.default is NOTSET:
                raise KeyError("CLI argument not found")
            return self.default
        return args[i+1]

def argument(**kwargs):
    def wrapper(func):
        return FuncArg(func, **kwargs)
    return wrapper
