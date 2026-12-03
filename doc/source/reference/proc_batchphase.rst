.. _proc_batchphase:

nmrglue.proc_batchphase
=======================

.. automodule:: nmrglue.process.proc_batchphase

Signed-off batch phase certification for groups of complex absorption
spectra.  A certificate selects one linear phase, written in degrees as
``p0 + p1 * (frequency - f0) / scale``, subject to the approved ``p1``
schemes and their continuous ``p0`` intervals.  Ordinary single-spectrum
``autops`` is unchanged.

User Functions
--------------

.. autosummary::
    :toctree: generated/

    certify_batch
    reissue_batch

Input Specifications
--------------------

.. autosummary::
    :toctree: generated/

    Spectrum
    ExperimentSheet
    PeakSpec
    PhaseScheme
    SignOffSheet

Certificates
------------

.. autosummary::
    :toctree: generated/

    PhaseCertificate
    PeakCertificate
