:mod:`cobs.planning`—Outbound Frame and Round Planning
======================================================

.. module:: cobs.planning
   :synopsis: Outbound frame size planning for COBS and COBS/R

This module measures frames before they are built. It follows the block
structure of the frozen ``cobs.cobs`` and ``cobs.cobsr`` encoders, including
the COBS/R saving of the final data byte. Every reported frame length includes
one trailing zero delimiter.

A frame body is a sequence of literal bytes and repeated byte patterns. The
repeat count is part of the body description, so long sections are priced
without expanding them.

:func:`measure_body`
-------------------

..  function:: measure_body(body, variant='cobs')

    :param body:    Frame body.
    :type body:     bytes-like, :class:`RepeatedBytes`, or a sequence of both
    :param variant: ``'cobs'`` or ``'cobsr'``
    :return:        :class:`BodyMeasurement`

    The result separates the source body bytes, the initial length code, the
    length codes replacing body zeros, extension codes for each additional
    254-byte non-zero block, the byte COBS/R omits at the end, and the trailing
    delimiter. For a body with zero bytes, the zero bytes and their length
    codes cancel, so::

        encoded_bytes = non_zero_data_bytes + code_bytes - saved_bytes

    where ``code_bytes`` is ``1 + body_zeros + extension_code_bytes``.

:class:`RepeatedBytes`
----------------------

..  class:: RepeatedBytes(data, count=1)

    A byte pattern repeated ``count`` times. ``data`` is bytes-like and
    ``count`` is a non-negative integer. Also available as :func:`repeat`.

:class:`Frame`
--------------

..  class:: Frame(name, bodies)

    ``name`` identifies the frame. ``bodies`` maps each allowed device state
    to that frame's body template for the state.

:func:`plan_round`
------------------

..  function:: plan_round(frames, states, variant='cobs', budget=None)

    :param frames:  Frame definitions.
    :type frames:   sequence of :class:`Frame` or ``(name, bodies)`` pairs
    :param states:  Rulebook's allowed device states
    :param variant: ``'cobs'`` or ``'cobsr'``
    :param budget:  Optional wire-byte limit
    :return:        :class:`RoundPlan`

    Each frame's ``bodies`` must define every allowed state. Every state is
    measured with all frames in the round; the minimum and maximum are taken
    directly over the states. This avoids adding each frame's individual
    worst case when several frames share one state.

    If ``budget`` is given, every state whose total exceeds it appears in
    ``overruns``. Each :class:`BudgetOverrun` names the state, its total,
    the overage, and the frames in that state ordered by length.

:func:`compare_variants`
------------------------

..  function:: compare_variants(frames, states, budget=None)

    Return a dict mapping ``'cobs'`` and ``'cobsr'`` to their
    :class:`RoundPlan` objects.

Result objects
--------------

:class:`BodyMeasurement` exposes ``body_bytes``, ``body_zeros``,
``non_zero_data_bytes``, ``base_code_bytes``, ``zero_code_bytes``,
``extension_code_bytes``, ``code_bytes``, ``saved_bytes``,
``delimiter_bytes``, ``encoded_bytes`` and ``frame_bytes``.

:class:`FrameLength` exposes ``name``, ``measurement``, ``encoded_bytes``,
``frame_bytes``, ``minimum_frame_bytes`` and ``growth``. ``growth`` is how far
that frame's current-state length exceeds its smallest length across the
states.

:class:`StatePlan` exposes ``total_bytes``, per-frame ``frames``, and summed
``body_bytes``, ``body_zeros``, ``zero_code_bytes``, ``base_code_bytes``,
``extension_code_bytes``, ``delimiter_bytes`` and ``saved_bytes``.

:class:`RoundPlan` exposes ``min_total_bytes``, ``max_total_bytes``,
``min_state``, ``max_state``, the tie lists ``min_states`` and ``max_states``,
``per_state``, and optional ``budget_bytes``, ``within_budget`` and
``overruns``.

Examples
--------

Two frames, two allowed states:

..  code-block:: python

    from cobs import planning

    frames = [
        planning.Frame('A', {
            'jia': b'\x01\x02',
            'yi':  b'\x01\x04',
        }),
        planning.Frame('B', {
            'jia': b'\x01\x01\x04',
            'yi':  b'\x01\x01\x02',
        }),
    ]
    plan = planning.plan_round(frames, ['jia', 'yi'], variant=planning.COBSR)

State ``jia`` sends 4 + 4 bytes, state ``yi`` sends 3 + 5 bytes. The round
minimum and maximum are both 8. Plain COBS sends 4 + 5 bytes in either state,
i.e. 9.

The 254-byte non-zero body:

..  code-block:: python

    body = bytes(range(1, 255))
    plain = planning.measure_body(body, planning.COBS)
    plain.encoded_bytes     # 255
    plain.frame_bytes       # 256
    plain.extension_code_bytes  # 0: the one initial code covers all 254 bytes

    with_zero = planning.measure_body(body + b'\x00', planning.COBS)
    with_zero.body_zeros            # 1
    with_zero.zero_code_bytes       # 1: the body zero is replaced by a code
    with_zero.extension_code_bytes  # 1: the zero closes a full 254-byte block
    with_zero.encoded_bytes         # 257
    with_zero.frame_bytes           # 258

For the same 254 bytes of FF, COBS/R omits its final data byte:
``saved_bytes == 1``, ``encoded_bytes == 254`` and ``frame_bytes == 255``.
Appending a zero to that body removes the saving: both variants then report
257 encoded bytes and 258 wire bytes.

Budget reporting:

..  code-block:: python

    plan = planning.plan_round(
        frames, ['jia', 'yi'], variant=planning.COBS, budget=8
    )
    plan.within_budget
    for overrun in plan.overruns:
        print(overrun.state, overrun.total_bytes, overrun.overage_bytes)
