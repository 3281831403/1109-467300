
__all__ = ['StreamingDumper', 'DeliveryFailure', 'stream_dump_all',
        'safe_stream_dump_all', 'stream_emit']

from .events import *
from .error import YAMLError


class DeliveryFailure(YAMLError):
    """
    Raised when the output sink fails before the whole batch was delivered.
    The attached ``receipt`` describes only the bytes and documents actually
    confirmed; the batch must not be considered complete.
    """

    def __init__(self, message, receipt):
        super().__init__(message)
        self.receipt = receipt


class _NullStream:
    # All output is routed through the sink; the backing stream is never used.
    def write(self, data):
        raise RuntimeError("StreamingDumper routes output through its sink")

    def flush(self):
        pass


class _Source:
    # Adapter over the forward-only event generator so the controller always
    # pulls lazily and never restarts or reads ahead of the output window.
    def __init__(self, generator):
        self._generator = iter(generator)

    def __next__(self):
        return next(self._generator)


class StreamingDumper:
    """
    Drives a :class:`Dumper` (or :class:`SafeDumper`) against a binary *sink*
    whose ``write(data)`` returns the number of bytes actually accepted.

    The input documents are pulled from a forward-only iterable. Nothing is
    read ahead beyond the configured unconfirmed ``window`` (in bytes), and a
    single document is emitted incrementally rather than buffered whole. Each
    :meth:`drive` call returns a receipt naming the documents that are fully
    confirmed together with their physical byte boundaries; a document is only
    acknowledged once the bytes of its end marker have been accepted.
    """

    def __init__(self, sink, documents=None, Dumper=None, window=None,
            dumper_kwargs=None):
        if Dumper is None:
            from .dumper import SafeDumper
            Dumper = SafeDumper
        dumper_kwargs = dict(dumper_kwargs or {})
        encoding = dumper_kwargs.get('encoding', None)
        if encoding is None:
            raise ValueError(
                    "StreamingDumper produces binary output and requires an "
                    "explicit 'encoding' (for example 'utf-16-le')")
        if window is not None and window <= 0:
            raise ValueError("'window' must be a positive byte count or None")
        self._sink = sink
        self._window = window
        self._dumper = Dumper(_NullStream(), **dumper_kwargs)
        self._dumper.attach_sink(sink)
        self._source = None
        self._failed = False
        if documents is not None:
            self.load(documents)

    def load(self, documents):
        # Bind the forward-only input. The generator lazily represents one
        # document at a time as the emitter pulls events, so the iterable is
        # never consumed ahead of the confirmed output window.
        if self._source is not None:
            raise RuntimeError("a document stream is already loaded")
        self._documents = iter(documents)
        self._source = _Source(self._events())

    @property
    def dumper(self):
        return self._dumper

    @property
    def failed(self):
        return self._failed

    @property
    def finished(self):
        return self._dumper.finished and not self._dumper.pending_bytes

    def delivered_documents(self):
        return self._dumper.confirmed_documents()

    def drive(self):
        """
        Perform one round of delivery and return a receipt.

        Buffered bytes are retried first, then new events are generated only
        while the unconfirmed window allows it. A sink returning zero leaves
        emission paused without consuming further input. A sink raising an
        exception marks the delivery failed and reports the confirmed prefix.
        """
        if self._failed:
            raise DeliveryFailure(
                    "the output sink has already failed", self.last_receipt())
        if self._source is None:
            raise RuntimeError("no document stream has been loaded")
        try:
            return self._dumper.drive(self._source, limit=self._window)
        except Exception as exc:
            self._failed = True
            self._dumper.mark_failed()
            if isinstance(exc, YAMLError):
                raise
            raise DeliveryFailure(str(exc), self.last_receipt()) from exc

    def last_receipt(self):
        return self._dumper._receipt()

    def close(self):
        # Release the emitter's internal state; the sink itself is owned by
        # the caller and is not closed here.
        self._dumper.dispose()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()
        return False

    def _events(self):
        dumper = self._dumper
        # Mirror Serializer.open(): emit the stream start (and BOM) exactly once.
        dumper.closed = False
        yield StreamStartEvent(encoding=dumper.use_encoding)

        for data in self._documents:
            node = dumper.represent_data(data)
            dumper.anchor_node(node)
            yield DocumentStartEvent(explicit=dumper.use_explicit_start,
                    version=dumper.use_version, tags=dumper.use_tags)
            yield from dumper.node_events(node, None, None)
            yield DocumentEndEvent(explicit=dumper.use_explicit_end)
            # Reset per-document state, mirroring represent()/serialize().
            dumper.represented_objects = {}
            dumper.object_keeper = []
            dumper.alias_key = None
            dumper.serialized_nodes = {}
            dumper.anchors = {}
            dumper.last_anchor_id = 0

        # Mirror Serializer.close().
        yield StreamEndEvent()
        dumper.closed = True


def _dumper_kwargs(Dumper, encoding, explicit_start, explicit_end, options):
    kwds = dict(options or {})
    kwds.setdefault('encoding', encoding)
    kwds.setdefault('explicit_start', explicit_start)
    kwds.setdefault('explicit_end', explicit_end)
    return kwds


def stream_dump_all(documents, sink, Dumper=None, encoding='utf-8',
        explicit_start=None, explicit_end=None, window=None, **options):
    if Dumper is None:
        from .dumper import Dumper
    return StreamingDumper(sink, documents, Dumper=Dumper, window=window,
            dumper_kwargs=_dumper_kwargs(Dumper, encoding,
                explicit_start, explicit_end, options))


def safe_stream_dump_all(documents, sink, encoding='utf-8',
        explicit_start=None, explicit_end=None, window=None, **options):
    from .dumper import SafeDumper
    return StreamingDumper(sink, documents, Dumper=SafeDumper, window=window,
            dumper_kwargs=_dumper_kwargs(SafeDumper, encoding,
                explicit_start, explicit_end, options))


def stream_emit(events, sink, Dumper=None, encoding='utf-8', window=None,
        **options):
    """
    Drive raw YAML parsing ``events`` (a forward-only iterable) into a binary
    sink, with the same backpressure and receipt semantics as
    :class:`StreamingDumper`. The events must include STREAM-START/STREAM-END.
    """
    if Dumper is None:
        from .dumper import Dumper
    options = dict(options)
    options.setdefault('encoding', encoding)
    controller = StreamingDumper(sink, None, Dumper=Dumper, window=window,
            dumper_kwargs=options)
    controller._source = _Source(iter(events))
    return controller
