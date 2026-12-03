# Copyright 2021-2023 The NATS Authors
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#

import asyncio
import base64
import io
import json
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from typing import TYPE_CHECKING, List, Optional, Tuple, Union

import nats.errors
from nats.js import api
from nats.js.errors import (
    BadObjectMetaError,
    DigestMismatchError,
    LinkIsABucketError,
    NotFoundError,
    ObjectAlreadyExists,
    ObjectChunkError,
    ObjectDeletedError,
    ObjectDeliveryError,
    ObjectIncompleteError,
    ObjectNotFoundError,
    ObjectVersionMismatchError,
)
from nats.js.kv import MSG_ROLLUP_SUBJECT, StopIterSentinel

VALID_BUCKET_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
VALID_KEY_RE = re.compile(r"^[-/_=\.a-zA-Z0-9]+$")

if TYPE_CHECKING:
    from nats.js import JetStreamContext

OBJ_STREAM_TEMPLATE = "OBJ_{bucket}"
OBJ_ALL_CHUNKS_PRE_TEMPLATE = "$O.{bucket}.C.>"
OBJ_ALL_META_PRE_TEMPLATE = "$O.{bucket}.M.>"
OBJ_CHUNKS_PRE_TEMPLATE = "$O.{bucket}.C.{obj}"
OBJ_META_PRE_TEMPLATE = "$O.{bucket}.M.{obj}"
OBJ_DEFAULT_CHUNK_SIZE = 128 * 1024  # 128k
OBJ_DIGEST_TYPE = "SHA-256="
OBJ_DIGEST_TEMPLATE = OBJ_DIGEST_TYPE + "{digest}"
# Bounded retries when a chunk subscription ends before every registered chunk
# was delivered, for example after a dropped connection.
OBJ_DEFAULT_MAX_RESUME_ATTEMPTS = 3
# Size of the blocks streamed from the local spool into the destination writer.
OBJ_DELIVERY_BLOCK_SIZE = 128 * 1024
# Prefix of the temporary spool files.
OBJ_SPOOL_PREFIX = "nats-object-"


def _decode_expected_digest(digest: Optional[str]) -> Optional[bytes]:
    if not digest:
        return None
    digest_str = digest.replace(OBJ_DIGEST_TYPE, "").replace(OBJ_DIGEST_TYPE.upper(), "")
    return base64.urlsafe_b64decode(digest_str)


def _encode_digest(sha: bytes) -> str:
    return OBJ_DIGEST_TEMPLATE.format(digest=base64.urlsafe_b64encode(sha).decode())


class ObjectStore:
    """
    ObjectStore uses the JetStream ObjectStore functionality.

    ::
    """

    @dataclass
    class ObjectResult:
        """
        ObjectResult is the result returned from the ObjectStore in JetStream.

        ``data`` keeps the historical body semantics: it only holds the object
        body when the caller did not provide a destination writer, otherwise it
        stays empty because the body was streamed elsewhere.

        ``delivered_size`` and ``delivered_digest`` describe what was actually
        handed to the caller once the full object passed verification: the
        number of bytes delivered and the SHA-256 of the delivered body.
        """

        info: api.ObjectInfo
        data: Optional[bytes] = bytes()
        delivered_size: int = 0
        delivered_digest: Optional[str] = None

    @dataclass(frozen=True)
    class ObjectStoreStatus:
        """
        ObjectStoreStatus is the status of a ObjectStore bucket.
        """

        stream_info: api.StreamInfo
        bucket: str

        @property
        def description(self) -> Optional[str]:
            """
            description is the description supplied when creating the bucket.
            """
            return self.stream_info.config.description

        @property
        def ttl(self) -> Optional[float]:
            """
            ttl returns the max age in seconds.
            """
            if self.stream_info.config.max_age is None:
                return None
            return self.stream_info.config.max_age

        @property
        def storage_type(self) -> Optional[api.StorageType]:
            """
            storage indicates the underlying JetStream storage technology used to store data.
            """
            return self.stream_info.config.storage

        @property
        def replicas(self) -> Optional[int]:
            """
            replicas indicates how many storage replicas are kept for the data in the bucket.
            """
            return self.stream_info.config.num_replicas

        @property
        def sealed(self) -> bool:
            """
            sealed indicates the stream is sealed and cannot be modified in any way.
            """
            return self.stream_info.config.sealed

        @property
        def size(self) -> int:
            """
            size is the combined size of all data in the bucket including metadata, in bytes.
            """
            return self.stream_info.state.bytes

    def __init__(
        self,
        name: str,
        stream: str,
        js: "JetStreamContext",
    ) -> None:
        self._name = name
        self._stream = stream
        self._js = js

    async def get_info(
        self,
        name: str,
        show_deleted: Optional[bool] = False,
    ) -> api.ObjectInfo:
        """
        get_info will retrieve the current information for the object.
        """
        obj = name

        meta = OBJ_META_PRE_TEMPLATE.format(
            bucket=self._name,
            obj=base64.urlsafe_b64encode(bytes(obj, "utf-8")).decode(),
        )
        stream = OBJ_STREAM_TEMPLATE.format(bucket=self._name)

        msg = None
        try:
            msg = await self._js.get_last_msg(stream, meta)
        except NotFoundError:
            raise ObjectNotFoundError

        data = None
        if msg.data:
            data = msg.data

        try:
            info = api.ObjectInfo.from_response(json.loads(data))
        except Exception as e:
            raise BadObjectMetaError from e

        if (not show_deleted) and info.deleted:
            raise ObjectNotFoundError

        # TODO: Uncomment below when time is added to RawStreamMsg.
        # info.mtime = m.time

        return info

    async def get(
        self,
        name: str,
        writeinto: Optional[io.BufferedIOBase] = None,
        show_deleted: Optional[bool] = False,
    ) -> ObjectResult:
        """
        get will pull the object from the underlying stream.

        It delegates to :meth:`download`, so the object is fully spooled and
        verified before the destination writer (if any) receives a byte.
        """
        return await self.download(name, writeinto=writeinto, show_deleted=show_deleted)

    async def download(
        self,
        name: str,
        writeinto: Optional[io.BufferedIOBase] = None,
        show_deleted: Optional[bool] = False,
        max_resume_attempts: int = OBJ_DEFAULT_MAX_RESUME_ATTEMPTS,
    ) -> ObjectResult:
        """
        download pulls the object into a local temporary spool first and only
        hands it to ``writeinto`` once the whole object has been certified.

        Certification, all of which happens before the writer receives a
        single byte, requires that every chunk registered in the object
        metadata is downloaded, that the streamed size matches the metadata
        size and that the SHA-256 digest matches the metadata digest. Chunks
        are streamed to a temporary file instead of being accumulated in
        memory, and the spool is removed when the download finishes or fails.

        The certified version is bound to the metadata seen at the start of
        the download: re-fetched chunks after a lost connection must still
        belong to the same data stream identity (the object's nuid), otherwise
        an :class:`ObjectVersionMismatchError` is raised and the writer stays
        untouched.

        :param name: Name of the object to download.
        :param writeinto: Optional destination writer. When omitted the body is
          returned through ``ObjectResult.data``; when provided the body is
          streamed to it in order, tolerating short writes, and ``data`` stays
          empty.
        :param show_deleted: Include objects marked as deleted.
        :param max_resume_attempts: How many times to re-subscribe from the
          last confirmed stream sequence when the chunk subscription ends
          before every registered chunk was delivered.
        """
        info = await self.get_info(name, show_deleted)

        if info.nuid is None or info.nuid == "":
            raise BadObjectMetaError

        # Check for object links. If single objects we do a pass through.
        if info.is_link():
            if info.options.link.name is None or info.options.link.name == "":
                raise LinkIsABucketError
            lobs = await self._js.object_store(info.options.link.bucket)
            return await lobs.download(
                info.options.link.name,
                writeinto=writeinto,
                show_deleted=show_deleted,
                max_resume_attempts=max_resume_attempts,
            )

        result = self.ObjectResult(info=info)
        expected_chunks = info.chunks or 0
        expected_size = info.size or 0
        expected_digest = _decode_expected_digest(info.digest)

        if expected_size > 0 and (expected_chunks <= 0 or expected_digest is None):
            raise BadObjectMetaError

        empty_digest = sha256(b"").digest()
        if expected_size == 0:
            if expected_digest is not None and empty_digest != expected_digest:
                raise DigestMismatchError
            result.delivered_size = 0
            result.delivered_digest = _encode_digest(empty_digest)
            return result

        spool_path = None
        try:
            fd, spool_path = tempfile.mkstemp(prefix=OBJ_SPOOL_PREFIX)
            try:
                os.close(fd)
            except OSError:
                pass

            with open(spool_path, "r+b", buffering=0) as spool:
                received, spooled_size, spooled_digest = await self._spool_object_chunks(
                    info=info,
                    spool=spool,
                    show_deleted=show_deleted,
                    max_resume_attempts=max_resume_attempts,
                )

            # Nothing below this point may touch the destination writer: the
            # object must first prove complete and consistent with its meta.
            if received != expected_chunks:
                raise ObjectIncompleteError(
                    f"object '{name}' metadata registers {expected_chunks} chunk(s) but only {received} were downloaded"
                )
            if spooled_size != expected_size:
                raise ObjectChunkError(
                    f"object '{name}' metadata size is {expected_size} byte(s) but {spooled_size} were downloaded"
                )
            if spooled_digest != expected_digest:
                raise DigestMismatchError

            if writeinto is None:
                with open(spool_path, "rb") as spool:
                    result.data = spool.read()
                result.delivered_size = len(result.data)
                result.delivered_digest = _encode_digest(sha256(result.data).digest())
            else:
                delivered_size, delivered_digest = await self._deliver_spool(spool_path, writeinto)
                result.delivered_size = delivered_size
                result.delivered_digest = delivered_digest

            return result
        finally:
            if spool_path is not None:
                try:
                    os.unlink(spool_path)
                except OSError:
                    pass

    async def _spool_object_chunks(
        self,
        info: api.ObjectInfo,
        spool: io.RawIOBase,
        show_deleted: bool,
        max_resume_attempts: int,
    ) -> Tuple[int, int, bytes]:
        """
        Stream every chunk of ``info`` into ``spool`` and return the chunk
        count, byte count and running SHA-256 digest.

        Re-subscriptions resume after the last confirmed stream sequence and
        are only accepted while the object metadata still certifies the same
        version. A chunk that cannot be bound to the certified data stream
        identity aborts the download before it reaches the spool tail.
        """
        chunk_subj = OBJ_CHUNKS_PRE_TEMPLATE.format(bucket=self._name, obj=info.nuid)
        locked_version = (info.nuid, info.size, info.chunks, info.digest)
        expected_chunks = info.chunks or 0
        expected_size = info.size or 0

        loop = asyncio.get_running_loop()
        hasher = sha256()
        received = 0
        total_size = 0
        last_stream_seq: Optional[int] = None

        for attempt in range(max_resume_attempts + 1):
            if attempt > 0:
                await self._certify_version(info.name, locked_version, show_deleted)

            start_seq = None if last_stream_seq is None else last_stream_seq + 1
            sub = await self._subscribe_object_chunks(chunk_subj, start_seq)
            sub_closed = False
            try:
                async for msg in sub._message_iterator:
                    if msg.subject != chunk_subj:
                        raise ObjectVersionMismatchError(
                            f"chunk subject '{msg.subject}' does not belong to certified object version '{chunk_subj}'"
                        )

                    stream_seq = msg.metadata.sequence.stream
                    if last_stream_seq is not None:
                        if stream_seq <= last_stream_seq:
                            # Redelivery of a chunk already written to the spool.
                            continue
                        if stream_seq != last_stream_seq + 1:
                            raise ObjectChunkError(
                                f"gap in object chunks: expected stream sequence {last_stream_seq + 1}, "
                                f"got {stream_seq}"
                            )

                    if received + 1 > expected_chunks:
                        raise ObjectChunkError(
                            f"received more than the {expected_chunks} chunk(s) registered for object '{info.name}'"
                        )
                    if total_size + len(msg.data) > expected_size:
                        raise ObjectChunkError(
                            f"object '{info.name}' exceeds its metadata size of {expected_size} byte(s)"
                        )

                    view = memoryview(msg.data)
                    while view:
                        written = await loop.run_in_executor(None, spool.write, bytes(view))
                        if not isinstance(written, int) or written <= 0:
                            raise ObjectChunkError(
                                f"local spool made no progress while downloading object '{info.name}'"
                            )
                        view = view[written:]
                    hasher.update(msg.data)
                    received += 1
                    total_size += len(msg.data)
                    last_stream_seq = stream_seq

                    if msg.metadata.num_pending == 0 or received == expected_chunks:
                        await sub.unsubscribe()
                        sub_closed = True
                        break
            finally:
                if not sub_closed:
                    try:
                        await sub.unsubscribe()
                    except Exception:
                        pass

            if received == expected_chunks:
                return received, total_size, hasher.digest()

            if attempt == max_resume_attempts:
                break

        raise ObjectIncompleteError(
            f"stream ended after {received} of {expected_chunks} chunk(s) for object '{info.name}'"
        )

    async def _certify_version(
        self,
        name: str,
        locked_version: Tuple[str, Optional[int], Optional[int], Optional[str]],
        show_deleted: bool,
    ) -> None:
        """
        Re-fetch the metadata before resuming a download and require the object
        to still be the version certified when the download started.
        """
        try:
            current = await self.get_info(name, show_deleted)
        except Exception as err:
            raise ObjectVersionMismatchError(f"cannot re-certify object '{name}' before resuming: {err}") from err

        current_version = (current.nuid, current.size, current.chunks, current.digest)
        if current_version != locked_version:
            raise ObjectVersionMismatchError(
                f"object '{name}' was replaced upstream: certified version {locked_version[0]!r} "
                f"but current version is {current.nuid!r}"
            )

    async def _subscribe_object_chunks(self, chunk_subj: str, start_seq: Optional[int]):
        """
        Open an ordered chunk subscription, optionally resuming after the
        last confirmed stream sequence.
        """
        if start_seq is None:
            return await self._js.subscribe(
                subject=chunk_subj,
                stream=self._stream,
                ordered_consumer=True,
            )

        config = api.ConsumerConfig(
            deliver_policy=api.DeliverPolicy.BY_START_SEQUENCE,
            opt_start_seq=start_seq,
        )
        return await self._js.subscribe(
            subject=chunk_subj,
            stream=self._stream,
            ordered_consumer=True,
            config=config,
        )

    async def _deliver_spool(
        self,
        spool_path: str,
        writeinto: io.BufferedIOBase,
    ) -> Tuple[int, str]:
        """
        Stream a verified spool file into the destination writer, preserving
        order and retrying short writes until every byte is delivered.
        """
        loop = asyncio.get_running_loop()
        executor = loop.run_in_executor
        raw_buffer = getattr(writeinto, "buffer", None)
        if raw_buffer is not None and hasattr(raw_buffer, "write"):
            writer = raw_buffer.write
        else:
            writer = writeinto.write

        hasher = sha256()
        delivered_size = 0
        with open(spool_path, "rb") as spool:
            while True:
                block = await executor(None, spool.read, OBJ_DELIVERY_BLOCK_SIZE)
                if not block:
                    break

                view = memoryview(block)
                while view:
                    try:
                        written = await executor(None, writer, bytes(view))
                    except Exception as err:
                        raise ObjectDeliveryError(
                            f"destination writer rejected data after {delivered_size} byte(s): {err}",
                            delivered_size=delivered_size,
                            delivered_digest=_encode_digest(hasher.digest()),
                        ) from err

                    if not isinstance(written, int) or written <= 0:
                        raise ObjectDeliveryError(
                            f"destination writer made no progress after {delivered_size} byte(s)",
                            delivered_size=delivered_size,
                            delivered_digest=_encode_digest(hasher.digest()),
                        )
                    if written > len(view):
                        raise ObjectDeliveryError(
                            "destination writer reported more bytes written than it was offered",
                            delivered_size=delivered_size,
                            delivered_digest=_encode_digest(hasher.digest()),
                        )

                    hasher.update(view[:written])
                    delivered_size += written
                    view = view[written:]

        return delivered_size, _encode_digest(hasher.digest())

    async def put(
        self,
        name: str,
        data: Union[str, bytes, io.BufferedIOBase],
        meta: Optional[api.ObjectMeta] = None,
    ) -> api.ObjectInfo:
        """
        put will place the contents from the reader into this object-store.
        """
        if meta is None:
            meta = api.ObjectMeta(name=name)
        elif len(name) > 0:
            meta.name = name

        if meta.options is None:
            meta.options = api.ObjectMetaOptions(
                max_chunk_size=OBJ_DEFAULT_CHUNK_SIZE,
            )

        obj = meta.name
        einfo = None

        # Create the new nuid so chunks go on a new subject if the name is reused.
        newnuid = self._js._nc._nuid.next()

        # Create a random subject prefixed with the object stream name.
        chunk_subj = OBJ_CHUNKS_PRE_TEMPLATE.format(bucket=self._name, obj=newnuid.decode())

        # Grab existing meta info (einfo). Ok to be found or not found, any other error is a problem.
        # Chunks on the old nuid can be cleaned up at the end.
        try:
            einfo = await self.get_info(meta.name)
        except NotFoundError:
            pass

        # Normalize based on type but treat all as readers.
        executor = None
        if isinstance(data, str):
            data = io.BytesIO(data.encode())
        elif isinstance(data, bytes):
            data = io.BytesIO(data)
        elif hasattr(data, "readinto") or isinstance(data, io.BufferedIOBase):
            # Need to delegate to a threaded executor to avoid blocking.
            executor = asyncio.get_running_loop().run_in_executor
        elif hasattr(data, "buffer") or isinstance(data, io.TextIOWrapper):
            data = data.buffer
        else:
            raise TypeError("nats: invalid type for object store")

        info = api.ObjectInfo(
            name=meta.name,
            description=meta.description,
            headers=meta.headers,
            options=meta.options,
            bucket=self._name,
            nuid=newnuid.decode(),
            size=0,
            chunks=0,
            mtime=datetime.now(timezone.utc).isoformat(),
        )
        h = sha256()
        chunk = bytearray(meta.options.max_chunk_size)
        sent = 0
        total = 0

        while True:
            try:
                n = None
                if executor:
                    n = await executor(None, data.readinto, chunk)
                else:
                    n = data.readinto(chunk)

                if n == 0:
                    break
                payload = chunk[:n]
                h.update(payload)
                await self._js.publish(chunk_subj, payload)
                sent += 1
                total += n
            except Exception as err:
                await self._js.purge_stream(self._stream, subject=chunk_subj)
                raise err

        sha = h.digest()
        info.size = total
        info.chunks = sent
        info.digest = OBJ_DIGEST_TEMPLATE.format(digest=base64.urlsafe_b64encode(sha).decode())

        # Prepare the meta message.
        meta_subj = OBJ_META_PRE_TEMPLATE.format(
            bucket=self._name,
            obj=base64.urlsafe_b64encode(bytes(obj, "utf-8")).decode(),
        )
        # Publish the meta message.
        try:
            await self._js.publish(
                meta_subj,
                json.dumps(info.as_dict()).encode(),
                headers={api.Header.ROLLUP: MSG_ROLLUP_SUBJECT},
            )
        except Exception as err:
            await self._js.purge_stream(self._stream, subject=chunk_subj)
            raise err

        # NOTE: This time is not actually the correct time.
        info.mtime = datetime.now(timezone.utc).isoformat()

        # Delete any original chunks.
        if einfo is not None and not einfo.deleted:
            chunk_subj = OBJ_CHUNKS_PRE_TEMPLATE.format(bucket=self._name, obj=einfo.nuid)
            await self._js.purge_stream(self._stream, subject=chunk_subj)

        return info

    async def status(self) -> ObjectStoreStatus:
        """
        status retrieves runtime status about a bucket.
        """
        info = await self._js.stream_info(self._stream)
        status = self.ObjectStoreStatus(stream_info=info, bucket=self._name)
        return status

    async def seal(self):
        """
        seal will seal the object store, no further modifications will be allowed.
        """
        info = await self._js.stream_info(self._stream)
        config = info.config
        config.sealed = True
        await self._js.update_stream(config)

    async def update_meta(
        self,
        name: str,
        meta: api.ObjectMeta,
    ):
        """
        update_meta will place the contents from the reader into this object-store.
        """
        info = None
        try:
            info = await self.get_info(name)
        except ObjectNotFoundError:
            raise ObjectDeletedError

        # Can change it only if it has been deleted.
        if name != meta.name:
            einfo = await self.get_info(name, show_deleted=True)
            if not einfo.deleted:
                raise ObjectAlreadyExists

        info.name = meta.name
        info.description = meta.description
        info.headers = meta.headers

        # Prepare the meta message.
        meta_subj = OBJ_META_PRE_TEMPLATE.format(
            bucket=self._name,
            obj=base64.urlsafe_b64encode(bytes(name, "utf-8")).decode(),
        )
        # Publish the meta message.
        try:
            await self._js.publish(
                meta_subj,
                json.dumps(info.as_dict()).encode(),
                headers={api.Header.ROLLUP: MSG_ROLLUP_SUBJECT},
            )
        except Exception as err:
            raise err

        # If the name changed, then need to store the meta under the new name.
        if name != meta.name:
            # TODO: purge the stream
            await self._js.purge_stream(self._stream, subject=meta_subj)

    class ObjectWatcher:
        STOP_ITER = StopIterSentinel()

        def __init__(self, js):
            self._js = js
            self._updates: asyncio.Queue[Union[api.ObjectInfo, None, StopIterSentinel]] = asyncio.Queue(maxsize=256)
            self._sub = None
            self._pending: Optional[int] = None

            # init done means that the nil marker has been sent,
            # once this is sent it won't be sent anymore.
            self._init_done = False

        async def stop(self):
            """
            stop will stop this watcher.
            """
            await self._sub.unsubscribe()

        async def updates(self, timeout=5.0):
            """
            updates fetches the next update from a watcher.
            """
            try:
                return await asyncio.wait_for(self._updates.get(), timeout)
            except asyncio.TimeoutError:
                raise nats.errors.TimeoutError

        def __aiter__(self):
            return self

        async def __anext__(self):
            while True:
                entry = await self._updates.get()

                if isinstance(entry, StopIterSentinel):
                    raise StopAsyncIteration
                return entry

    async def watch(
        self,
        ignore_deletes=False,
        include_history=False,
        meta_only=False,
        updates_only=False,
    ) -> ObjectWatcher:
        """
        watch for changes in the underlying store and receive meta information updates.

        :param ignore_deletes: Whether to ignore deleted objects in the updates
        :param include_history: Whether to include historical values
        :param meta_only: Whether to only receive metadata
        :param updates_only: Whether to only receive updates after the current state
        :return: An ObjectWatcher instance
        """
        all_meta = OBJ_ALL_META_PRE_TEMPLATE.format(
            bucket=self._name,
        )
        watcher = ObjectStore.ObjectWatcher(self)

        async def watch_updates(msg):
            meta = msg.metadata
            info = api.ObjectInfo.from_response(json.loads(msg.data))

            if (not ignore_deletes) or (not info.deleted):
                await watcher._updates.put(info)

            # When there are no more updates send an empty marker
            # to signal that it is done, this will unblock iterators
            # Only send None marker when not in updates_only mode
            if (not watcher._init_done) and meta.num_pending == 0 and not updates_only:
                watcher._init_done = True
                await watcher._updates.put(None)

        try:
            await self._js.get_last_msg(self._stream, all_meta)
        except NotFoundError:
            watcher._init_done = True
            if not updates_only:
                await watcher._updates.put(None)

        deliver_policy = None
        if updates_only:
            deliver_policy = api.DeliverPolicy.NEW
        elif not include_history:
            deliver_policy = api.DeliverPolicy.LAST_PER_SUBJECT

        watcher._sub = await self._js.subscribe(
            all_meta,
            stream=self._stream,
            cb=watch_updates,
            ordered_consumer=True,
            deliver_policy=deliver_policy,
        )
        await asyncio.sleep(0)

        return watcher

    async def delete(self, name: str) -> ObjectResult:
        """
        delete will delete the object.
        """
        obj = name

        # Grab meta info.
        info = await self.get_info(obj)

        if info.nuid is None or info.nuid == "":
            raise BadObjectMetaError

        # Purge chunks for the object.
        chunk_subj = OBJ_CHUNKS_PRE_TEMPLATE.format(bucket=self._name, obj=info.nuid)

        # Reset meta values.
        info.deleted = True
        info.size = 0
        info.chunks = 0
        info.digest = ""
        info.mtime = ""

        # Prepare the meta message.
        meta_subj = OBJ_META_PRE_TEMPLATE.format(
            bucket=self._name,
            obj=base64.urlsafe_b64encode(bytes(obj, "utf-8")).decode(),
        )
        # Publish the meta message.
        try:
            await self._js.publish(
                meta_subj,
                json.dumps(info.as_dict()).encode(),
                headers={api.Header.ROLLUP: MSG_ROLLUP_SUBJECT},
            )
        finally:
            await self._js.purge_stream(self._stream, subject=chunk_subj)

    async def list(
        self,
        ignore_deletes=False,
    ) -> List[api.ObjectInfo]:
        """
        list will list all the objects in this store.
        """
        watcher = await self.watch(ignore_deletes=ignore_deletes)
        entries = []

        async for entry in watcher:
            # None entry is used to signal that there is no more info.
            if not entry:
                break
            entries.append(entry)

        await watcher.stop()

        if not entries:
            raise NotFoundError

        return entries
