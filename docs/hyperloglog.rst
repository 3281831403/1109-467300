.. _hyperloglog:

HyperLogLog
===========

HyperLogLog is capable of estimating the cardinality (the number of
distinct values) of dataset in a single pass, using a small and fixed
memory space. HyperLogLog is first introduced in this
`paper <http://algo.inria.fr/flajolet/Publications/FlFuGaMe07.pdf>`__ by
Philippe Flajolet, Éric Fusy, Olivier Gandouet and Frédéric Meunier.

.. code:: python

    from datasketch import HyperLogLog

    data1 = ['hyperloglog', 'is', 'a', 'probabilistic', 'data', 'structure', 'for',
    'estimating', 'the', 'cardinality', 'of', 'dataset', 'dataset', 'a']

    h = HyperLogLog()
    for d in data1:
      h.update(d.encode('utf8'))
    print("Estimated cardinality is", h.count())

    s1 = set(data1)
    print("Actual cardinality is", len(s1))

As in MinHash, you can also control the accuracy of HyperLogLog by
changing the parameter p.

.. code:: python

    # This will give better accuracy than the default setting (8).
    h = HyperLogLog(p=12)

Interestingly, there is no speed penalty for using higher p value.
However the memory usage is exponential to the p value.

.. figure:: /_static/hyperloglog_benchmark.png
   :alt: HyperLogLog Benchmark

As in MinHash, you can also merge two HyperLogLogs to create a union
HyperLogLog.

.. code:: python

    h1 = HyperLogLog()
    h2 = HyperLogLog()
    h1.update('test'.encode('utf8'))
    # The makes h1 the union of h2 and the original h1.
    h1.merge(h2)
    # This will return the cardinality of the union
    h1.count()

.. _hyperloglog_plusplus:

HyperLogLog++
=============

`HyperLogLog++ <http://research.google.com/pubs/pub40671.html>`__ is an
enhanced version of HyperLogLog by Google with the following changes: \*
Use 64-bit hash values instead of the 32-bit used by HyperLogLog \* A
more stable bias correction scheme based on experiments on many datasets
\* Sparse representation (not implemented here)

HyperLogLog++ object shares the same interface as HyperLogLog. So you
can use all the HyperLogLog functions in HyperLogLog++.

.. code:: python

    from datasketch import HyperLogLogPlusPlus

    # Initialize an HyperLogLog++ object.
    hpp = HyperLogLogPlusPlus()
    # Everything else is the same as HyperLogLog

Auditing archived register snapshots
=====================================

Old partitions sometimes survive as nothing but an imported register array.
Because importing a register array intentionally trusts its contents, the
:mod:`datasketch.hyperloglog_audit` module provides a separate, read-only
verification entry point that never mutates the registers and never converts
them into a different estimator.

A snapshot may carry the mode declaration recovered next to the archive
(``HLLMode.HLL32`` for the 32-bit HyperLogLog or ``HLLMode.HLL64`` for
HyperLogLog++). Every register is first checked against the ranks reachable
in that mode. A register outside the reachable range is reported as corrupt
(or as unverified when no mode is declared); the data is never silently
reinterpreted under another estimator.

For snapshots whose registers are all reachable, the raw harmonic-mean
estimate is classified against the intervals the existing estimator defines:
``normal``, ``near_boundary``, or ``saturated`` for 32-bit snapshots driven
past the hash-space boundary. A comparable value is only returned when the
raw estimate lies inside an interval the existing algorithm actually serves,
and it is computed by the unmodified estimator on a defensive copy. The
report also carries the first bad position and a linear-counting lower bound
derived solely from the observed zero registers.

.. code:: python

    import numpy as np
    from datasketch.hyperloglog_audit import HLLMode, audit_register, audit_snapshots

    audit = audit_register(np.array(reg, dtype=np.int16), mode=HLLMode.HLL32)
    print(audit.status, audit.usable_estimate, audit.observed_lower_bound)

    # Batch read: bare arrays fall back to default_mode, or stay unverified.
    report = audit_snapshots([(reg_a, HLLMode.HLL32), reg_b], default_mode=None)
    print(report.usable_estimates, report.first_bad_location, report.observed_lower_bounds)

