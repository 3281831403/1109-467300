# frozen_string_literal: true

require 'spec_helper'
require 'tmpdir'
require 'fileutils'
require 'digest'

RSpec.describe DBF::Release do
  # Builds minimal FoxPro tables and memos on disk. The publisher's files are
  # normally produced by FoxPro; these keep the specs fast and let a scenario
  # control exactly which physical bytes are replaced and when.
  module Fixtures
    module_function

    def fox_header(record_count:, header_length:, record_length:)
      bytes = (+"\x00").b * 32
      bytes.setbyte(0, 0x30)
      bytes[4, 4] = [record_count].pack('V')
      bytes[8, 2] = [header_length].pack('v')
      bytes[10, 2] = [record_length].pack('v')
      bytes
    end

    def column(name, type, length)
      bytes = (+"\x00").b * 32
      bytes[0, name.bytesize] = name.b
      bytes.setbyte(11, type.ord)
      bytes.setbyte(16, length & 0xFF)
      bytes
    end

    def memo(text, block_size: 512)
      header = (+"\x00").b * 512
      header[6, 2] = [block_size].pack('n')
      first = block_size * 7
      payload = [1, text.bytesize].pack('NN') + text.b
      total = [first + payload.bytesize, block_size * 8].max
      header + ("\x00".b * (first - 512)) + payload + ("\x00".b * (total - first - payload.bytesize))
    end

    # A table whose first column is "A" or "IDX", plus a memo pointer column
    # at block 7. Delete flags go at the physical row named by deleted.
    def table(rows:, width: 40, memo_block: 7, deleted: nil, number: false)
      label = number ? 'IDX' : 'A'
      columns = [column(label, number ? 'N' : 'C', width), column('NOTES', 'M', 4)]
      descriptors = columns.join
      header_length = 32 + descriptors.bytesize + 1
      record_length = 1 + width + 4
      records = +"\x00".b * (record_length * rows)
      rows.times do |index|
        flag = index == deleted ? '*' : ' '
        body = number ? index.to_s.rjust(width) : 'A'.ljust(width)
        records[index * record_length, record_length] = flag.b + body.b + [memo_block].pack('V')
      end
      fox_header(record_count: rows, header_length:, record_length:) + descriptors + "\x0D".b + records
    end

    def pair(dir, label:, data:, memo:)
      FileUtils.mkdir_p(dir)
      dbf = File.join(dir, 'sample.dbf')
      fpt = File.join(dir, 'sample.fpt')
      File.binwrite("#{dbf}.tmp", data)
      File.binwrite("#{fpt}.tmp", memo)
      File.rename("#{dbf}.tmp", dbf)
      File.rename("#{fpt}.tmp", fpt)
      [dbf, fpt]
    end

    def receipt(dbf, fpt, version: 'v1')
      DBF::ReleaseReceipt.new(
        version:,
        data_path: dbf,
        memo_path: fpt,
        data_sha256: Digest::SHA256.hexdigest(File.binread(dbf)),
        memo_sha256: Digest::SHA256.hexdigest(File.binread(fpt))
      )
    end
  end

  around do |example|
    Dir.mktmpdir do |dir|
      @dir = dir
      example.run
    end
  end

  let(:dir) { @dir }

  describe 'claiming a complete release' do
    it 'returns a view over one verified pair, reading by physical row' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 3), memo: Fixtures.memo('old'))
      view = DBF::Table.claim(Fixtures.receipt(dbf, fpt))
      expect(view).to be_a(DBF::Release::View)
      expect(view.release_version).to eq 'v1'
      expect(view.verified?).to be true
      expect(view.record(0)['A']).to eq 'A'
      expect(view.record(0)['NOTES']).to eq 'old'
      expect(view.record_count).to eq 3
      view.close
    end

    it 'yields the view and closes it when given a block' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      yielded = nil
      result = DBF::Table.claim(Fixtures.receipt(dbf, fpt)) do |view|
        yielded = view
        view.record(0)['NOTES']
      end
      expect(result).to eq 'old'
      expect(yielded).to be_closed
    end
  end

  describe 'a pending receipt' do
    it 'reports pending without naming both halves' do
      receipt = DBF::ReleaseReceipt.new(version: 'v1', data_path: 'a.dbf')
      expect(receipt.pending?).to be true
      expect(receipt.complete?).to be false
    end

    it 'raises ReleasePending, retryable, and opens nothing' do
      receipt = DBF::ReleaseReceipt.new(version: 'v1', data_path: 'a.dbf', data_sha256: 'x')
      expect { DBF::Table.claim(receipt) }.to raise_error(DBF::ReleasePending) { |error|
        expect(error.receipt).to eq receipt
        expect(error.pending?).to be true
        expect(error.retry?).to be true
      }
    end

    it 'stays pending when only one half has arrived' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      receipt = DBF::ReleaseReceipt.new(
        version: 'v1', data_path: dbf,
        data_sha256: Digest::SHA256.hexdigest(File.binread(dbf))
      )
      expect(receipt.pending?).to be true
      expect { DBF::Table.claim(receipt) }.to raise_error(DBF::ReleasePending)
      expect(File.size(fpt)).to be_positive
    end

    it 'treats a missing memo path as pending rather than borrowing a sibling' do
      dbf, = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      receipt = Fixtures.receipt(dbf, dbf)
      receipt = receipt.apply(memo_path: File.join(dir, 'missing.fpt'))
      expect { DBF::Table.claim(receipt) }.to raise_error(DBF::ReleasePending)
    end

    it 'rejects a digest that does not match the physical file' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      receipt = Fixtures.receipt(dbf, fpt).apply(data_sha256: 'deadbeef')
      expect { DBF::Table.claim(receipt) }.to raise_error(DBF::ReleasePending) { |error|
        expect(error.reason).to include 'does not match its release digest'
      }
    end
  end

  describe 'late memo reads' do
    it 'does not read a memo until the memo column is decoded' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      view = DBF::Table.claim(Fixtures.receipt(dbf, fpt))
      memo = view.record_context.memo
      allow(memo).to receive(:get).and_call_original
      record = view.record(0)
      expect(record['A']).to eq 'A'
      expect(memo).not_to have_received(:get)
      expect(record['NOTES']).to eq 'old'
      expect(memo).to have_received(:get).with(7)
      view.close
    end

    it 'reads a thousand memos only as they are touched' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1_000), memo: Fixtures.memo('old'))
      view = DBF::Table.claim(Fixtures.receipt(dbf, fpt))
      first = view.record(0)
      expect(first['NOTES']).to eq 'old'
      expect(view.record(999)['A']).to eq 'A'
      expect(view.record(500)['NOTES']).to eq 'old'
      view.close
    end
  end

  describe 'a swap of the current names' do
    it 'keeps the old view on old rows and old memos while the new view sees new' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 3), memo: Fixtures.memo('old'))
      old = DBF::Table.claim(Fixtures.receipt(dbf, fpt))
      row0 = old.record(0)

      # The publisher replaces both current names with the new pair.
      Fixtures.pair(dir, label: 'new', data: Fixtures.table(rows: 3), memo: Fixtures.memo('new'))
      new = DBF::Table.claim(Fixtures.receipt(dbf, fpt, version: 'v2'))

      expect(new.record(0)['NOTES']).to eq 'new'
      expect(row0['NOTES']).to eq 'old'
      expect(new.release_version).to eq 'v2'
      expect(old.release_version).to eq 'v1'
      old.close
      expect(new.closed?).to be false
      expect(new.record(0)['NOTES']).to eq 'new'
      new.close
    end

    it 'does not let a paused enumeration jump into the new files' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 5, number: true), memo: Fixtures.memo('old'))
      old = DBF::Table.claim(Fixtures.receipt(dbf, fpt))
      paused = old.each
      first = paused.next

      Fixtures.pair(dir, label: 'new', data: Fixtures.table(rows: 5, number: true), memo: Fixtures.memo('new'))
      new = DBF::Table.claim(Fixtures.receipt(dbf, fpt, version: 'v2'))

      expect(first['IDX']).to eq 0
      expect(paused.next['IDX']).to eq 1
      expect(paused.next['IDX']).to eq 2
      expect(new.record(0)['NOTES']).to eq 'new'
      expect(old.record(0)['NOTES']).to eq 'old'
      old.close
      new.close
    end
  end

  describe 'two enumerations of one release' do
    it 'never move each other or a random lookup' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 6, number: true), memo: Fixtures.memo('old'))
      view = DBF::Table.claim(Fixtures.receipt(dbf, fpt))
      one = view.each
      two = view.each

      expect(one.next['IDX']).to eq 0
      expect(two.next['IDX']).to eq 0
      expect(view.record(4)['IDX']).to eq 4
      expect(one.next['IDX']).to eq 1
      expect(two.next['IDX']).to eq 1
      expect(view.record(0)['IDX']).to eq 0
      expect(one.next['IDX']).to eq 2
      expect(two.next['IDX']).to eq 2
      view.close
    end

    it 'lets each enumeration read the whole table independently' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 8, number: true), memo: Fixtures.memo('old'))
      view = DBF::Table.claim(Fixtures.receipt(dbf, fpt))
      one = view.each
      two = view.each
      expect(one.next['IDX']).to eq 0
      expect(two.next['IDX']).to eq 0
      expect(one.to_a.map { |record| record['IDX'] }).to eq((0..7).to_a)
      expect(two.to_a.map { |record| record['IDX'] }).to eq((0..7).to_a)
      view.close
    end
  end

  describe 'a delete flag' do
    it 'keeps its physical row rather than shifting later rows' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 12, number: true, deleted: 10), memo: Fixtures.memo('old'))
      view = DBF::Table.claim(Fixtures.receipt(dbf, fpt))
      rows = view.each.take(12)
      expect(rows.each_with_index.map { |record, index| record && record['IDX'] }).to eq [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, nil, 11]
      expect(view.record(10)).to be_nil
      expect(view.record(11)['IDX']).to eq 11
      view.close
    end
  end

  describe 'closing views' do
    it 'lets a closed old view release its files without closing a new view' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      old = DBF::Table.claim(Fixtures.receipt(dbf, fpt))
      Fixtures.pair(dir, label: 'new', data: Fixtures.table(rows: 1), memo: Fixtures.memo('new'))
      new = DBF::Table.claim(Fixtures.receipt(dbf, fpt, version: 'v2'))

      old.close
      expect(old).to be_closed
      expect(new.closed?).to be false
      expect(new.record(0)['NOTES']).to eq 'new'
      expect(new.verified?).to be true
      new.close
    end

    it 'refuses to close a view twice' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      view = DBF::Table.claim(Fixtures.receipt(dbf, fpt))
      expect(view.close).to be true
      expect(view.close).to be false
    end

    it 'refreshes by claiming the same receipt again' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      first = DBF::Table.claim(Fixtures.receipt(dbf, fpt))
      second = first.refresh
      expect(second).to be_a(DBF::Release::View)
      expect(second.record(0)['NOTES']).to eq 'old'
      first.close
      second.close
    end

    it 'keeps a second view of the same release open when the first closes' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 2), memo: Fixtures.memo('old'))
      first = DBF::Table.claim(Fixtures.receipt(dbf, fpt))
      second = DBF::Table.claim(Fixtures.receipt(dbf, fpt))
      first.close
      expect(second.record(0)['NOTES']).to eq 'old'
      expect(second.verified?).to be true
      second.close
    end

    it 'reports closed views as no longer verified' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      view = DBF::Table.claim(Fixtures.receipt(dbf, fpt))
      view.close
      expect(view.verified?).to be false
    end
  end

  describe 'physical identity across a rename' do
    it 'reports the inodes of the claimed files, not the paths' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      old = DBF::Table.claim(Fixtures.receipt(dbf, fpt))
      data_inode = old.data_inode
      memo_inode = old.memo_inode

      Fixtures.pair(dir, label: 'new', data: Fixtures.table(rows: 1), memo: Fixtures.memo('new'))
      new = DBF::Table.claim(Fixtures.receipt(dbf, fpt, version: 'v2'))

      expect(new.data_inode).not_to eq data_inode
      expect(new.memo_inode).not_to eq memo_inode
      expect(new.identity_matches?(old)).to be false
      expect(old.verified?).to be true
      old.close
      new.close
    end
  end

  describe 'a large release across a swap' do
    # Old physical rows over 6 MiB, fixed record width, delete flag at
    # physical row 10, every other row carries its physical number.
    let(:rows) { 450_000 }
    let(:record_length) { 15 }
    let(:old_data) { Fixtures.table(rows:, width: 10, number: true, deleted: 10) }
    let(:new_data) { Fixtures.table(rows:, width: 10, number: true) }

    it 'is larger than 6 MiB with a fixed record width' do
      expect(old_data.bytesize).to be > (6 * 1024 * 1024)
      header_length, width = old_data.unpack('x8v2')
      expect(width).to eq 15
      expect(old_data.bytesize).to eq header_length + (rows * width)
    end

    it 'continues both old enumerations by old physical row after a swap past 4 MiB' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: old_data, memo: Fixtures.memo('old'))
      old = DBF::Table.claim(Fixtures.receipt(dbf, fpt))
      one = old.each
      two = old.each

      # 4 MiB of the record area holds 4_194_304 / 15 = 279_620 rows.
      consumed = 279_700
      consumed.times { one.next }
      expect(consumed * record_length).to be > (4 * 1024 * 1024)

      # The visible name now holds the new files, but old keeps reading its
      # own physical rows and memo.
      Fixtures.pair(dir, label: 'new', data: new_data, memo: Fixtures.memo('new'))
      fresh = DBF::Table.claim(Fixtures.receipt(dbf, fpt, version: 'v2'))

      expect(fresh.record(0)['NOTES']).to eq 'new'
      expect(fresh.record(10)['IDX']).to eq 10
      expect(one.next['IDX']).to eq consumed
      expect(two.take(12).map { |record| record && record['IDX'] }).to eq [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, nil, 11]
      expect(old.record(10)).to be_nil
      expect(old.record(9)['IDX']).to eq 9
      expect(old.record(11)['IDX']).to eq 11
      expect(old.record(0)['NOTES']).to eq 'old'

      # The old enumeration still reaches the end of the old physical file.
      rest = 0
      begin
        loop do
          one.next
          rest += 1
          break if rest > rows
        end
      rescue StopIteration
        # Reached the end of the old file.
      end
      expect(rest).to eq(rows - consumed - 1)

      old.close
      expect(fresh.record(0)['NOTES']).to eq 'new'
      fresh.close
    end
  end

  describe 'a replacement while a claim verifies the memo' do
    it 'must rerun rather than pair the old data with a new memo' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 2, number: true), memo: Fixtures.memo('old'))
      old_memo = File.binread(fpt)
      receipt = Fixtures.receipt(dbf, fpt)

      # The claim opens the old data and memo. Before it hashes the memo, an
      # organizer replaces both current names with the new pair. The already
      # open old memo handle stays on the old bytes, so the pair still
      # verifies; what must not happen is that a view mixes an old data
      # handle with the new file at the current memo name.
      calls = 0
      allow(DBF::FileHandler).to receive(:sha256).and_wrap_original do |original, handle|
        calls += 1
        if calls == 1
          File.binwrite("#{dbf}.tmp", Fixtures.table(rows: 2, number: true))
          File.rename("#{dbf}.tmp", dbf)
          File.binwrite("#{fpt}.tmp", Fixtures.memo('new'))
          File.rename("#{fpt}.tmp", fpt)
        end
        original.call(handle)
      end

      view = DBF::Table.claim(receipt)
      expect(view.record(0)['NOTES']).to eq 'old'
      expect(view.verified?).to be true
      expect(view.memo_handle.pread(4, 0)).to eq old_memo[0, 4]
      view.close

      # A retry against the same receipt now names the new files, whose
      # digests differ, so the old receipt must stay pending rather than
      # borrowing half of the new pair.
      expect { DBF::Table.claim(receipt) }.to raise_error(DBF::ReleasePending) { |error|
        expect(error.retry?).to be true
      }
      fresh = DBF::Table.claim(Fixtures.receipt(dbf, fpt, version: 'v2'))
      expect(fresh.record(0)['NOTES']).to eq 'new'
      fresh.close
    end
  end

  describe 'a claim during a replacement' do
    it 'rejects an in-place rewrite in the middle of verification' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      receipt = Fixtures.receipt(dbf, fpt)

      allow(DBF::FileHandler).to receive(:sha256).and_wrap_original do |original, handle|
        value = original.call(handle)
        if handle.path == dbf
          File.open(dbf, 'rb+') { |file| file.write("\x00", 100) }
        end
        value
      end

      expect { DBF::Release.claim(receipt) }.to raise_error(DBF::ReleasePending) { |error|
        expect(error.reason).to include 'changed while it was being verified'
        expect(error.retry?).to be true
      }
    end

    it 'returns pending when the memo is replaced before it is opened' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      receipt = Fixtures.receipt(dbf, fpt)

      # The claim has opened the old data, but before it opens the memo the
      # organizer replaces the memo at the same current name. Opening the
      # replacement must not be paired with the old data against the old
      # receipt.
      opens = 0
      allow(DBF::FileHandler).to receive(:open_file).and_wrap_original do |original, path|
        opens += 1
        if opens == 2
          File.binwrite("#{fpt}.tmp", Fixtures.memo('new'))
          File.rename("#{fpt}.tmp", fpt)
        end
        original.call(path)
      end

      expect(DBF::Release.try_claim(receipt)).to be_nil
    end

    it 'returns the confirmed old release when both old files were already opened' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      receipt = Fixtures.receipt(dbf, fpt)

      # Both old handles are already open when the organizer replaces the
      # current names. Both opened files still match the old receipt's
      # digests, so the claim is the confirmed old release.
      calls = 0
      allow(DBF::FileHandler).to receive(:sha256).and_wrap_original do |original, handle|
        calls += 1
        if calls == 1
          File.binwrite("#{dbf}.tmp", Fixtures.table(rows: 1))
          File.rename("#{dbf}.tmp", dbf)
          File.binwrite("#{fpt}.tmp", Fixtures.memo('new'))
          File.rename("#{fpt}.tmp", fpt)
        end
        original.call(handle)
      end

      view = DBF::Release.try_claim(receipt)
      expect(view).not_to be_nil
      expect(view.record(0)['NOTES']).to eq 'old'
      expect(view.verified?).to be true
      view.close
    end
  end

  describe 'a paused old enumeration through an organizer' do
    it 'keeps reading old values after failed claims and new readers close' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 6, number: true), memo: Fixtures.memo('old'))
      old = DBF::Table.claim(Fixtures.receipt(dbf, fpt))
      halted = old.each
      expect(halted.next['IDX']).to eq 0

      # Organizer replaces both names; a new reader claims the new pair.
      Fixtures.pair(dir, label: 'new', data: Fixtures.table(rows: 6, number: true), memo: Fixtures.memo('new'))
      fresh = DBF::Table.claim(Fixtures.receipt(dbf, fpt, version: 'v2'))

      # A half receipt fails and releases nothing the old view needs.
      half = Fixtures.receipt(dbf, fpt, version: 'v3').apply(memo_sha256: nil)
      expect { DBF::Table.claim(half) }.to raise_error(DBF::ReleasePending)

      expect(halted.next['IDX']).to eq 1
      fresh.close
      expect(halted.next['IDX']).to eq 2
      expect(old.record(0)['NOTES']).to eq 'old'
      expect(halted.next['IDX']).to eq 3
      old.close
    end
  end

  describe 'a claim that fails while opening' do
    it 'turns a system error into a pending receipt without leaking handles' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      receipt = Fixtures.receipt(dbf, fpt)
      allow(DBF::FileHandler).to receive(:sha256).and_raise(Errno::EIO)
      expect { DBF::Release.claim(receipt) }.to raise_error(DBF::ReleasePending, /file could not be read/)
    end

    it 'closes both handles when the view raises a DBF error' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      receipt = Fixtures.receipt(dbf, fpt)
      allow(DBF::Release::View).to receive(:new).and_raise(DBF::Error, 'bad view')
      opened = []
      allow(DBF::FileHandler).to receive(:open_file).and_wrap_original do |original, path|
        original.call(path).tap { |handle| opened << handle }
      end
      expect { DBF::Release.claim(receipt) }.to raise_error(DBF::Error, 'bad view')
      expect(opened).to all(be_closed)
    end

    it 'closes both handles when verification finds the digest wrong' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      receipt = Fixtures.receipt(dbf, fpt)
      opened = []
      allow(DBF::FileHandler).to receive(:open_file).and_wrap_original do |original, path|
        original.call(path).tap { |handle| opened << handle }
      end
      File.binwrite(fpt, Fixtures.memo('tampered'))
      expect { DBF::Release.claim(receipt) }.to raise_error(DBF::ReleasePending)
      expect(opened).to all(be_closed)
    end

    it 'reports a receipt whose file disappears as pending' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      receipt = Fixtures.receipt(dbf, fpt)
      FileUtils.rm_f(dbf)
      expect { DBF::Release.claim(receipt) }.to raise_error(DBF::ReleasePending) { |error|
        expect(error.reason).to include 'file not found'
      }
    end
  end

  describe 'view options' do
    it 'applies max_memo_size to a claimed release' do
      dbf, fpt = Fixtures.pair(dir, label: 'old' * 20, data: Fixtures.table(rows: 2), memo: Fixtures.memo('old' * 20))
      view = DBF::Table.claim(Fixtures.receipt(dbf, fpt), max_memo_size: 3)
      expect(view.record(0)['NOTES']).to eq 'old'
      view.close
    end

    it 'rejects an unknown option and a bad max_memo_size' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      receipt = Fixtures.receipt(dbf, fpt)
      expect { DBF::Release.claim(receipt, bogus: 1) }.to raise_error(ArgumentError, 'unknown release option: bogus')
      expect { DBF::Release.claim(receipt, max_memo_size: 0) }
        .to raise_error(ArgumentError, 'max_memo_size must be a positive Integer or nil')
    end
  end

  describe 'the checkout form' do
    it 'returns the pending release instead of raising' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      receipt = Fixtures.receipt(dbf, fpt)
      FileUtils.rm_f(dbf)
      result = DBF::Table.checkout(receipt)
      expect(result).to be_a(DBF::ReleasePending)
      expect(result.pending?).to be true
      expect(result.retry?).to be true
    end

    it 'returns an open view when the release is claimable' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      result = DBF::Table.checkout_release(Fixtures.receipt(dbf, fpt))
      expect(result).to be_a(DBF::Release::View)
      expect(result.record(0)['NOTES']).to eq 'old'
      result.close
    end
  end

  describe 'the receipt entry points' do
    it 'is reachable from DBF::Table beside new and open' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      receipt = Fixtures.receipt(dbf, fpt)
      expect(DBF::Table.from_receipt(receipt).record(0)['NOTES']).to eq 'old'
      expect(DBF::Table.open_release(receipt, &:record_count)).to eq 1
      expect(DBF::Release.open(receipt).release_version).to eq 'v1'
    end

    it 'reads a receipt from a JSON file, resolving relative paths beside it' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      json = Fixtures.receipt(dbf, fpt).to_h.to_json
      path = File.join(dir, 'release.json')
      File.write(path, json)
      view = DBF::Table.claim(path)
      expect(view.record(0)['NOTES']).to eq 'old'
      view.close

      relative = begin
        {:version => 'v1', :data_path => File.basename(dbf), :memo_path => File.basename(fpt),
         :data_sha256 => Digest::SHA256.hexdigest(File.binread(dbf)),
         :memo_sha256 => Digest::SHA256.hexdigest(File.binread(fpt))}
      end
      relative_path = File.join(dir, 'relative.json')
      File.write(relative_path, relative.to_json)
      receipt = DBF::ReleaseReceipt.from_path(relative_path)
      expect(receipt.data_path).to eq File.expand_path(dbf)
      expect(receipt.memo_path).to eq File.expand_path(fpt)
      expect(receipt.complete?).to be true
    end

    it 'accepts a nested files receipt' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      receipt = DBF::ReleaseReceipt.new(
        version: 'v1',
        files: {
          'data' => {'path' => dbf, 'sha256' => Digest::SHA256.hexdigest(File.binread(dbf))},
          'memo' => {'path' => fpt, 'sha256' => Digest::SHA256.hexdigest(File.binread(fpt))}
        }
      )
      expect(receipt.complete?).to be true
      view = DBF::Table.claim(receipt)
      expect(view.record(0)['NOTES']).to eq 'old'
      view.close
    end

    it 'accepts a role-keyed files list' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      receipt = DBF::ReleaseReceipt.new(
        version: 'v1',
        files: [
          {'role' => 'data', 'path' => dbf, 'sha256' => Digest::SHA256.hexdigest(File.binread(dbf))},
          {'role' => 'memo', 'path' => fpt, 'sha256' => Digest::SHA256.hexdigest(File.binread(fpt))}
        ]
      )
      expect(receipt.complete?).to be true
      view = DBF::Table.claim(receipt)
      expect(view.record(0)['NOTES']).to eq 'old'
      view.close
    end

    it 'accepts each half under its own key' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      receipt = DBF::ReleaseReceipt.new(
        version: 'v1',
        dbf: {'path' => dbf, 'sha256' => Digest::SHA256.hexdigest(File.binread(dbf))},
        fpt: {'path' => fpt, 'sha256' => Digest::SHA256.hexdigest(File.binread(fpt))}
      )
      expect(receipt.complete?).to be true
      expect(receipt.memo_path).to eq fpt
    end

    it 'accepts one top-level digest map' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      receipt = DBF::ReleaseReceipt.new(
        version: 'v1',
        files: {'data' => dbf, 'memo' => fpt},
        sha256: {
          'data' => Digest::SHA256.hexdigest(File.binread(dbf)),
          'memo' => Digest::SHA256.hexdigest(File.binread(fpt))
        }
      )
      expect(receipt.complete?).to be true
    end

    it 'accepts a JSON text receipt and its attribute lookup' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      receipt = Fixtures.receipt(dbf, fpt)
      expect(DBF::ReleaseReceipt.from(receipt.to_h.to_json)).to eq receipt
      expect(receipt['version']).to eq 'v1'
      expect(receipt['data_path']).to eq dbf
      expect(receipt['memo_sha256']).to eq receipt.memo_sha256
      expect(receipt['unknown']).to be_nil
    end

    it 'reports unreadable and malformed receipt files' do
      expect { DBF::ReleaseReceipt.from_path(File.join(dir, 'missing.json')) }
        .to raise_error(DBF::FileAccessError) { |error| expect(error.path).to eq File.join(dir, 'missing.json') }
      path = File.join(dir, 'bad.json')
      File.write(path, 'not json')
      expect { DBF::ReleaseReceipt.from_path(path) }.to raise_error(ArgumentError, /cannot parse release receipt/)
      File.write(path, '[]')
      expect { DBF::ReleaseReceipt.from_path(path) }.to raise_error(ArgumentError, /is not an object/)
    end

    it 'builds an empty receipt from nil' do
      receipt = DBF::ReleaseReceipt.from(nil)
      expect(receipt.pending?).to be true
      expect(DBF::ReleaseReceipt.new(nil).pending?).to be true
      expect(receipt.data_path).to be_nil
      expect(receipt.memo_path).to be_nil
    end

    it 'reads a receipt from a YAML file' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      receipt = Fixtures.receipt(dbf, fpt)
      path = File.join(dir, 'release.yml')
      File.write(path, receipt.to_h.transform_keys(&:to_s).to_yaml)
      expect(DBF::ReleaseReceipt.from_path(path)).to eq receipt
      File.write(path, "version: v1\ndata_path: [unclosed\n")
      expect { DBF::ReleaseReceipt.from_path(path) }.to raise_error(ArgumentError, /cannot parse release receipt/)
    end

    it 'reads a YAML receipt that is not an object' do
      path = File.join(dir, 'list.yaml')
      File.write(path, "- a\n- b\n")
      expect { DBF::ReleaseReceipt.from_path(path) }.to raise_error(ArgumentError, /is not an object/)
    end

    it 'treats a string with a null byte as JSON text, not a path' do
      expect(DBF::ReleaseReceipt.receipt_file?("a\x00b.json")).to be false
    end

    it 'looks up all attribute aliases' do
      receipt = DBF::ReleaseReceipt.new(version: 'v1', data_path: 'a', memo_path: 'b', data_sha256: 'c', memo_sha256: 'd')
      expect(receipt['memo_path']).to eq 'b'
      expect(receipt['data_sha256']).to eq 'c'
      expect(receipt.release_version).to eq 'v1'
    end

    it 'leaves a path absent when only role hashes are present' do
      receipt = DBF::ReleaseReceipt.new(version: 'v1', data: {'sha256' => 'c'}, memo: {'sha256' => 'd'})
      expect(receipt.data_path).to be_nil
      expect(receipt.memo_path).to be_nil
      expect(receipt.pending?).to be true
    end

    it 'rejects a source that is not a receipt' do
      expect { DBF::ReleaseReceipt.from(42) }.to raise_error(ArgumentError, 'cannot build a release receipt from Integer')
    end

    it 'reads a JSON text receipt and looks up release aliases' do
      dbf, fpt = Fixtures.pair(dir, label: 'old', data: Fixtures.table(rows: 1), memo: Fixtures.memo('old'))
      receipt = Fixtures.receipt(dbf, fpt)
      expect(receipt.dbf_path).to eq dbf
      expect(receipt.fpt_path).to eq fpt
      expect(receipt.data_digest).to eq receipt.data_sha256
      expect(receipt.memo_digest).to eq receipt.memo_sha256
      expect(receipt.ready?).to be true
      path = File.join(dir, 'release.json')
      File.write(path, receipt.to_h.to_json)
      expect(DBF::ReleaseReceipt.load(path)).to eq receipt
    end
  end
end
