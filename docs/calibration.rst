Calibration and playback receipts
=================================

``srt_calibration`` helps reconcile a single subtitle reel with several
playback receipts.  A receipt records the signed written index that was seen
and the half-open window in which it played.  One integer microsecond offset
is shared by every *supplement* (补件); the base transcript (底稿) does not
move.

Resolve the package with :func:`~srt_calibration.analyse`, or use the
``srt calibrate`` tool.  Each surviving offset range is reported once with a
real, written SRT; the per-microsecond file is never enumerated.

The written SRT truncates timestamps to whole milliseconds, keeps the numbers
it was given, never displays a zero-length line, and at any instant plays the
greatest written index that covers that instant.  Authorisation evidence for
every original line reads those numbers and windows back from that same file.

If two offset classes write different files but look identical when played,
they are not reported as a substantive difference: the current screening
material cannot tell them apart.
