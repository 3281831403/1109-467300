# minitar

[![RubyGems Version][shield-gems]][rubygems] ![Coveralls][shield-coveralls]
[![Build Status][shield-ci]][ci-workflow]

- code :: <https://github.com/halostatue/minitar>
- issues :: <https://github.com/halostatue/minitar/issues>
- docs :: <https://halostatue.github.io/minitar/>
- changelog :: <https://github.com/halostatue/minitar/blob/main/CHANGELOG.md>

## Description

The minitar library is a pure-Ruby library that operates on POSIX tar(1)
archive files.

minitar (previously called Archive::Tar::Minitar) is based heavily on code
originally written by Mauricio Julio Fernández Pradier for the rpa-base
project.

## Synopsis

Using minitar is easy. The simplest case is:

```ruby
require 'minitar'

# Packs everything that matches Find.find('tests').
# test.tar will automatically be closed by Minitar.pack.
Minitar.pack('tests', File.open('test.tar', 'wb'))

# Unpacks 'test.tar' to 'x', creating 'x' if necessary.
Minitar.unpack('test.tar', 'x')
```

A gzipped tar can be written with:

```ruby
  require 'zlib'
  # test.tgz will be closed automatically.
  Minitar.pack('tests', Zlib::GzipWriter.new(File.open('test.tgz', 'wb'))

  # test.tgz will be closed automatically.
  Minitar.unpack(Zlib::GzipReader.new(File.open('test.tgz', 'rb')), 'x')
```

As the case above shows, one need not write to a file. However, it will
sometimes require that one dive a little deeper into the API, as in the case
of StringIO objects. Note that I'm not providing a block with Minitar::Output,
as Minitar::Output#close automatically closes both the Output object and the
wrapped data stream object.

```ruby
begin
  sgz = Zlib::GzipWriter.new(StringIO.new(String.new))
  tar = Output.new(sgz)
  Find.find('tests') do |entry|
    Minitar.pack_file(entry, tar)
  end
ensure
  # Closes both tar and sgz.
  tar.close
end
```

## Strict Resumable Writing

`Minitar::StrictArchive` provides a strict mode for equipment-style record
pipelines where each item has an **original length** (real bytes read
sequentially from the source) and an explicitly **approved zero-fill tail
length**. The two lengths are accounted separately in durable receipts; the
512-byte tar alignment zeros count only as TAR bytes. The tar header size is
`original_length + approved_tail`.

The archive is first written to a reopenable local staging volume. Writes go
through a full-write loop that retries short writes, and every completed member
is committed to a JSON receipt ledger (`.receipt.json` next to the staging
volume) recording the original occurrence number and exact half-open archive
intervals. If the output adapter interrupts after a partial write,
`Minitar::StrictArchive.recover` scans the volume, verifies headers and
checksums, truncates bytes past the last fully verifiable member boundary, and
positions a new session at that boundary. A continuation ticket makes replay
idempotent: recovering the same ticket and re-submitting a committed occurrence
returns its receipt without appending a duplicate or re-reading the source.

```ruby
require "minitar"

staging = "batch.staging.tar"
final   = "batch.tar"

archive = Minitar::StrictArchive.create(staging)
ticket  = archive.issue_ticket

archive.add_member(
  occurrence: "event-0001",        # 原发生号
  name: "events/0001.dat",
  original_length: 510,            # real source bytes required
  approved_tail: 3,                # explicitly approved zero tail
  input: sequential_source_io,     # IO-like object responding to #read
  ticket: ticket
)
# A later member write may be interrupted by a short-writing output adapter.
archive.close

# Next run (even a new process): recover the verified boundary and continue.
resumed = Minitar::StrictArchive.recover(staging, ticket: ticket.id)
resumed.add_member(
  occurrence: "event-0002",
  name: "events/0002.dat",
  original_length: 200,
  approved_tail: 0,
  input: next_sequential_source,
  ticket: ticket
)
resumed.finalize!          # writes and verifies the 1024-byte end marker
resumed.publish(final)     # atomic rename of the verified staging volume
resumed.close
```

Strict mode never substitutes approved tail zeros or alignment zeros for
missing original bytes: a sequential source that supplies fewer than
`original_length` bytes raises `Minitar::StrictShortRead` before any padding is
written, and the member is left unconfirmed for recovery. A truncated
end-of-archive marker fails `#finalize!` verification, so `#publish` never
releases a half-volume that lenient tar readers may still appear to open. The
classic `Minitar::Writer#add_file_simple` API and filename-order packing are
unchanged. The scenario suite in `test/test_strict_resumable.rb` exercises the
510/3 cross-boundary case, half-header interruption, ticket replay
idempotency, short-input rejection, and the truncated-marker publish gate.

## Minitar and Security

See [SECURITY](./SECURITY.md)

## minitar Semantic Versioning

The minitar library uses a [Semantic Versioning][semver] scheme with one
change:

- When PATCH is zero (`0`), it will be omitted from version references.

[ci-workflow]: https://github.com/halostatue/minitar/actions/workflows/ci.yml
[coveralls]: https://coveralls.io/github/halostatue/minitar?branch=main
[rubygems]: https://rubygems.org/gems/minitar
[semver]: https://semver.org/
[shield-ci]: https://img.shields.io/github/actions/workflow/status/halostatue/minitar/ci.yml?style=for-the-badge "Build Status"
[shield-coveralls]: https://img.shields.io/coverallsCoverage/github/halostatue/minitar?style=for-the-badge
[shield-gems]: https://img.shields.io/gem/v/minitar?style=for-the-badge "Version"
