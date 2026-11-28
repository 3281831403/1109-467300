
import pickle
import threading

# Reentrancy guard (per thread). Checking pickleability pickles the
# object which triggers __getstate__ of the objects in the graph.
# Those may check pickleability of their state again which, on cyclic
# graphs (ie. task -> session -> returns -> task), would recurse
# endlessly (or until RecursionError).
_check_state = threading.local()

def is_pickleable(obj):
    if getattr(_check_state, "is_checking", False):
        # The pickleability is already being checked further up the
        # stack. The outermost check determines the actual result
        # (its pickling fails if the graph truly is unpicklable).
        return True
    _check_state.is_checking = True
    try:
        pickle.dumps(obj)
    except Exception:
        return False
    else:
        return True
    finally:
        _check_state.is_checking = False
