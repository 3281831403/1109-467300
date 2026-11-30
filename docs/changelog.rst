.. _changelog:

==========
Change log
==========


Unreleased
==========

* Added an offline cross-check for ``find``/``rfind`` lookups when only part of
  the source bytes can be re-inspected. :class:`OfflineFragment` carries the
  released surrounding bytes (undisclosed offsets are omitted),
  :class:`OfflineReceipt` re-asserts legacy lookup results, and
  :class:`OfflineCrossCheck` reports the determined first/last positions and
  the ranges still possible. The same undisclosed source byte is constrained to
  one actual value across all receipts; irreconcilable receipts raise
  :class:`CompoundFileOfflineError` naming the receipts and original offsets
  involved. Compound document reading itself is unchanged.


Release 0.3 (2014-09-01)
========================

* Added a comprehensive test suite and fixed several small bugs as a result
  (all to do with invalid file handling) (`#2`_)
* Added an mmap emulation to enable reading of massive files on 32-bit systems;
  the emulation is necessarily slower than "proper" mmap but that's the cost
  of staying on 32-bit! (`#6`_)
* Extended the warning and error hierarchy so that users of the library can
  fine tune exactly what warnings they want to consider errors (`#3`_)

.. _#2: https://github.com/waveform-computing/compoundfiles/issues/2
.. _#3: https://github.com/waveform-computing/compoundfiles/issues/3
.. _#6: https://github.com/waveform-computing/compoundfiles/issues/6


Release 0.2 (2014-04-23)
========================

* Fixed a nasty bug where opening multiple streams in a compound document would
  result in shared file pointer state (`#4`_)
* Fixed Python 3 compatibility - many thanks to Martin Panter for the bug
  report! (`#5`_)

.. _#4: https://github.com/waveform-computing/compoundfiles/issues/4
.. _#5: https://github.com/waveform-computing/compoundfiles/issues/5


Release 0.1 (2014-02-22)
========================

Initial release.
