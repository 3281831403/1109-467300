bson
====


.. image:: https://img.shields.io/pypi/v/bson.svg
   :target: https://pypi.python.org/pypi/bson
.. image:: https://img.shields.io/travis/py-bson/bson.svg
   :target: https://travis-ci.org/py-bson/bson
.. image:: https://img.shields.io/pypi/pyversions/bson.svg
   :target: https://github.com/py-bson/bson
   

Independent BSON codec for Python that doesn't depend on MongoDB. The bson
ObjectId implementation is forked from the PyMongo project, licensed under
the Version 2.0 Apache License.

Installation
------------

.. sourcecode:: bash

   ~ $ python setup.py install

or can use pip

.. sourcecode:: bash

   ~ $ pip install bson


Quick start
-----------

.. sourcecode:: python

   >>> import bson
   >>> a = bson.dumps({"A":[1,2,3,4,5,"6", u"7", {"C":u"DS"}]})
   >>> b = bson.loads(a)
   >>> b
   {'A': [1, 2, 3, 4, 5, '6', u'7', {'C': u'DS'}]}


Sending and receiving BSON objects to and from network sockets.


.. sourcecode:: python

   >>> from gevent import monkey, socket
   >>> monkey.patch_all()
   >>>
   >>> import bson
   >>> bson.patch_socket()
   >>> s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
   >>> s.connect(("127.0.0.1", 12345))
   >>> s.sendobj({u"message" : "hello!"})


Archive migration (``bson.archive``)
------------------------------------

Two legacy in-house systems both wrote material objects with the wire class
name ``Reading`` (the ``$$__CLASS_NAME__$$`` marker), but interpreted a
missing ``quantity`` differently: source ``A`` means *not weighed* while
source ``B`` carries the previous row forward (only when ``system``,
``device`` and the outer source permission all match).

The engine streams concatenated BSON volumes without rewriting the original
bytes, resolves the source of every object from the receipt's allowed paths
and marker positions (including late source-registration records and
nested objects), books field defaults according to the archive-time
interpretation, and quarantines objects that lack enough evidence after
end-of-stream with their exact raw bytes and conflict position.  Literal
``$$__CLASS_NAME__$$`` text inside ordinary dictionaries is preserved per
the receipt's path boundaries.

.. sourcecode:: python

   from bson import BSONCoding
   from bson.archive import Receipt, SourcePolicy, ArchiveImporter

   class ReadingA(BSONCoding):
       def __init__(self, payload=None): self._payload = dict(payload or {})
       def bson_encode(self): return dict(self._payload)
       def bson_init(self, raw): self.__dict__.update(raw)

   class ReadingB(BSONCoding):
       def __init__(self, payload=None): self._payload = dict(payload or {})
       def bson_encode(self): return dict(self._payload)
       def bson_init(self, raw): self.__dict__.update(raw)

   receipt = Receipt(
       sources={
           "A": SourcePolicy("A", quantity_default="unweighed",
                             trusted_class=ReadingA),
           "B": SourcePolicy("B", quantity_default="carry_forward",
                             trusted_class=ReadingB),
       },
       source_paths=["source", "registry.source", "registration.source"],
       source_marker_positions=["$$__SOURCE__$$"],
       class_marker_paths=["", "reports[]"],
   )
   importer = ArchiveImporter(receipt)
   batch_a = importer.ingest(volume_a_bytes, volume_id="volume-a",
                             batch_id="batch-A")
   batch_b = importer.ingest(volume_b_bytes, volume_id="volume-b",
                             batch_id="batch-B")
   table = importer.table
   table.save_jsonl("new_table.jsonl")
   table.save_sqlite("new_table.sqlite", "readings")
   # batch_a.rows / batch_a.conflicts hold booked rows and quarantines;
   # table.read_batch("batch-A") returns the stored interpretation and
   # arrival order unchanged after reloading.

The same flow is available from the command line:

.. sourcecode:: bash

   $ python -m bson.archive --receipt receipt.json \
         --output new_table.jsonl --conflicts conflicts.json \
         --sqlite new_table.sqlite volume_a.bson volume_b.bson

The ordinary ``bson.loads`` / ``bson.dumps`` single-class entry point is
unchanged and remains usable for original volumes that register one trusted
class.
