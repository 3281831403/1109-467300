========================================
Consistent Overhead Byte Stuffing (COBS)
========================================

:Author: Craig McQueen
:Contact: http://craig.mcqueen.id.au/
:Copyright: 2010 Craig McQueen


Python functions for encoding and decoding COBS.

-----
Intro
-----

The ``cobs`` package is provided, which contains modules containing functions
for encoding and decoding according to COBS methods.


What Is COBS?
`````````````

COBS is a method of encoding a packet of bytes into a form that contains no
bytes with value zero (0x00). The input packet of bytes can contain bytes
in the full range of 0x00 to 0xFF. The COBS encoded packet is guaranteed to
generate packets with bytes only in the range 0x01 to 0xFF. Thus, in a
communication protocol, packet boundaries can be reliably delimited with 0x00
bytes.

The COBS encoding does have to increase the packet size to achieve this
encoding. However, compared to other byte-stuffing methods, the packet size
increase is reasonable and predictable. COBS always adds 1 byte to the
message length. Additionally, for longer packets of length *n*, it *may* add
n/254 (rounded down) additional bytes to the encoded packet size.

For example, compare to the PPP protocol, which uses 0x7E bytes to delimit
PPP packets. The PPP protocol uses an "escape" style of byte stuffing,
replacing all occurences of 0x7E bytes in the packet with 0x7D 0x5E. But that
byte-stuffing method can potentially double the size of the packet in the
worst case. COBS uses a different method for byte-stuffing, which has a much
more reasonable worst-case overhead.

For more details about COBS, see the references [#ieeeton]_ [#ppp]_.

I have included a variant on COBS, `COBS/R`_, which slightly modifies COBS to
often avoid the +1 byte overhead of COBS. So in many cases, especially for
smaller packets, the size of a COBS/R encoded packet is the same size as the
original packet. See below for more details about `COBS/R`_.


References
``````````

.. [#ieeeton]   | `Consistent Overhead Byte Stuffing`__
                | Stuart Cheshire and Mary Baker
                | IEEE/ACM Transations on Networking, Vol. 7, No. 2, April 1999

.. __:
.. _Consistent Overhead Byte Stuffing (for IEEE):
    http://www.stuartcheshire.org/papers/COBSforToN.pdf

.. [#ppp]       | `PPP Consistent Overhead Byte Stuffing (COBS)`_
                | PPP Working Group Internet Draft
                | James Carlson, IronBridge Networks
                | Stuart Cheshire and Mary Baker, Stanford University
                | November 1997

.. _PPP Consistent Overhead Byte Stuffing (COBS):
    http://tools.ietf.org/html/draft-ietf-pppext-cobs-00


----------------
Modules Provided
----------------

==================  ==================  ===============================================================
Module              Short Name          Long Name
==================  ==================  ===============================================================
``cobs.cobs``       COBS                Consistent Overhead Byte Stuffing (basic method) [#ieeeton]_
``cobs.cobsr``      `COBS/R`_           `Consistent Overhead Byte Stuffing--Reduced`_
==================  ==================  ===============================================================

"`Consistent Overhead Byte Stuffing--Reduced`_" (`COBS/R`_) is my own invention,
a modification of basic COBS encoding, and is described in more detail below.

The following are not implemented:

==================  ======================================================================
Short Name          Long Name
==================  ======================================================================
COBS/ZPE            Consistent Overhead Byte Stuffing--Zero Pair Elimination [#ieeeton]_
COBS/ZRE            Consistent Overhead Byte Stuffing--Zero Run Elimination [#ppp]_
==================  ======================================================================

A pure Python implementation and a C extension implementation are provided. If
the C extension is not available for some reason, the pure Python version will
be used.


-----
Usage
-----

The modules provide an ``encode`` and a ``decode`` function.

The input should be a byte string, not a Unicode string. Basic usage::

    >>> from cobs import cobs
    >>> encoded = cobs.encode(b'Hello world\x00This is a test')
    >>> encoded
    b'\x0cHello world\x0fThis is a test'
    >>> cobs.decode(encoded)
    b'Hello world\x00This is a test'

`COBS/R`_ usage is almost identical::

    >>> from cobs import cobsr
    >>> encoded = cobsr.encode(b'Hello world\x00This is a test')
    >>> encoded
    b'\x0cHello worldtThis is a tes'
    >>> cobsr.decode(encoded)
    b'Hello world\x00This is a test'

Any type that implements the buffer protocol, providing a single block of
bytes, is also acceptable as input::

    >>> from cobs import cobs
    >>> encoded = cobs.encode(bytearray(b'Hello world\x00This is a test'))
    >>> encoded
    b'\x0cHello world\x0fThis is a test'
    >>> cobs.decode(encoded)
    b'Hello world\x00This is a test'

Note that the ``encode`` function does not add any framing ``0x00`` byte at
the end (or beginning) of the encoded data. Similarly, the ``decode`` function
does not strip or split on any framing ``0x00`` bytes, but treats any ``0x00``
bytes as a data input error. The details of data framing is
application-specific, so it is the user's application's responsibility to
implement the framing and deframing that is suitable for the needs of the
application.


-------------------------
Supported Python Versions
-------------------------

Python >= 3.10 are supported, and have both a C extension and a pure Python
implementation.

Python versions < 3.10 might work, but have not been tested.


------------
Installation
------------

The cobs package is installed using ``distutils``.  If you have the tools
installed to build a Python extension module, run the following command::

    python setup.py install

If you cannot build the C extension, you may install just the pure Python
implementation, using the following command::

    python setup.py build_py install --skip-build


------------
Unit Testing
------------

Basic unit testing is in the ``test`` sub-module, e.g. ``cobs.cobs.test``. To run it::

    python -m cobs.cobs.test
    python -m cobs.cobsr.test


-------------
Documentation
-------------

Documentation is written with Sphinx. Source files are provided in the ``doc``
directory. It can be built using Sphinx 0.6.5. It uses the ``pngmath`` Sphinx
extension, which requires Latex and ``dvipng`` to be installed.

The documentation is available online at: http://packages.python.org/cobs/


-------
License
-------

The code is released under the MIT license. See LICENSE.txt for details.


..  _COBS/R:
..  _Consistent Overhead Byte Stuffing--Reduced:

---------------------------------------------------
Consistent Overhead Byte Stuffing--Reduced (COBS/R)
---------------------------------------------------

A modification of COBS, which I'm calling "Consistent Overhead Byte
Stuffing--Reduced" (COBS/R), is provided in the ``cobs.cobsr`` module. Its
purpose is to save one byte from the encoded form in some cases. Plain COBS
encoding always has a +1 byte encoding overhead. See the references for
details [#ieeeton]_. COBS/R can often avoid the +1 byte, which can be a useful
savings if it is mostly small messages that are being encoded.

In plain COBS, the last length code byte in the message has some inherent
redundancy: if it is greater than the number of remaining bytes, this is
detected as an error.

In COBS/R, instead we opportunistically replace the final length code byte with
the final data byte, whenever the value of the final data byte is greater than
or equal to what the final length value would normally be. This variation can be
unambiguously decoded: the decoder notices that the length code is greater than
the number of remaining bytes.

Examples
````````

The byte values in the examples are in hex.

First example:

Input:

======  ======  ======  ======  ======  ======
2F      A2      00      92      73      02
======  ======  ======  ======  ======  ======

This example is encoded the same in COBS and COBS/R. Encoded (length code bytes
are bold):

======  ======  ======  ======  ======  ======  ======
**03**  2F      A2      **04**  92      73      02
======  ======  ======  ======  ======  ======  ======

Second example:

The second example is almost the same, except the final data byte value is
greater than what the length byte would be.

Input:

======  ======  ======  ======  ======  ======
2F      A2      00      92      73      26
======  ======  ======  ======  ======  ======

Encoded in plain COBS (length code bytes are bold):

======  ======  ======  ======  ======  ======  ======
**03**  2F      A2      **04**  92      73      26
======  ======  ======  ======  ======  ======  ======

Encoded in COBS/R:

======  ======  ======  ======  ======  ======
**03**  2F      A2      **26**  92      73    
======  ======  ======  ======  ======  ======

Because the last data byte (**26**) is greater than the usual length code
(**04**), the last data byte can be inserted in place of the length code, and
removed from the end of the sequence. This avoids the usual +1 byte overhead of
the COBS encoding.

The decoder detects this variation on the encoding simply by detecting that the
length code is greater than the number of remaining bytes. That situation would
be a decoding error in regular COBS, but in COBS/R it is used to save one byte
in the encoded message.


---------------------------------
Outbound frame and round planning
---------------------------------

The ``cobs.planning`` module measures the wire size of frames before they are
built. It uses the same block structure as the frozen ``cobs.cobs`` and
``cobs.cobsr`` encoders, including the COBS/R end-of-message saving. Each frame
length includes one trailing zero delimiter.

A frame body may be literal bytes, a repeated byte pattern, or a sequence of
both. The repeated pattern is priced from its byte structure with its repeat
count supplied separately, so long runs are not expanded.

..  code-block:: python

    from cobs import cobs, cobsr, planning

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

    plan.min_total_bytes        # 8 on the minimum allowed state
    plan.max_total_bytes        # 8 on the maximum allowed state
    plan.per_state['jia'].total_bytes   # 8
    plan.per_state['yi'].total_bytes    # 8

For this example, plain COBS gives 9 bytes for both states. COBS/R saves one
byte from a different frame in each state, so the totals are 8 and 8. The
per-frame lengths are 4 and 4 in state ``jia``, and 3 and 5 in state ``yi``.
The round bounds are taken over the states, not by adding each frame's
individual maximum: if both frames are controlled by the same state, their
worst cases occur together.

Measuring one body gives an itemised decomposition:

..  code-block:: python

    measurement = planning.measure_body(b'\xff' * 254, planning.COBSR)
    measurement.body_bytes              # 254 source bytes
    measurement.body_zeros              # 0 zero bytes inside the body
    measurement.zero_code_bytes         # 0 length codes replacing those zeros
    measurement.base_code_bytes         # 1 initial length code
    measurement.extension_code_bytes    # 0 codes for additional 254-byte blocks
    measurement.saved_bytes             # 1 byte omitted by COBS/R at the end
    measurement.delimiter_bytes         # 1 trailing zero delimiter
    measurement.encoded_bytes           # 254 (encode() output)
    measurement.frame_bytes             # 255 on the wire

For a 254-byte body whose bytes are 01 through FE, neither encoder can save the
last byte: both emit 255 encoded bytes plus one delimiter, i.e. 256 wire bytes.
Adding a zero byte to the body makes it 255 source bytes: the zero becomes a
length code (+1) and closes the 254-byte block (+1), while COBS/R has no saving
because the body ends in zero. Both encoders then emit 257 bytes plus the
delimiter, i.e. 258 wire bytes.

In the total, the body zero bytes disappear from the data stream and the length
codes that replace them appear, so those two terms cancel. The frame overhead
over the raw body is ``base_code_bytes + extension_code_bytes +
delimiter_bytes - saved_bytes``. ``measure_body`` reports every term separately
so a plan can show where each byte went.

The length arithmetic is exact across 254-byte block boundaries, including for
repeated patterns whose counts run into thousands or millions of bytes. The
tests compare ``measure_body`` and ``plan_round`` against ``cobs.encode`` and
``cobsr.encode`` on literal examples, repeated patterns, and complete rounds.

The frame delimiter is an application convention: ``encode()`` itself returns
no framing byte (see the package introduction). ``frame_bytes`` adds exactly
one trailing zero for that delimiter. A body may contain zeros; each one
becomes a length code in the encoded output, and the delimiter is never part
of the encoded body.

An optional budget reports every actual state that would exceed it, together
with the frames in that state:

..  code-block:: python

    plan = planning.plan_round(
        frames, ['jia', 'yi'], variant=planning.COBS, budget=8
    )
    plan.within_budget          # False
    for overrun in plan.overruns:
        overrun.state           # 'jia', then 'yi'
        overrun.total_bytes     # 9
        overrun.overage_bytes   # 1
        overrun.frames          # frame lengths for that state, largest first

