# frozen_string_literal: true

module DBF
  # Claims the pair of files a ReleaseReceipt names and exposes them as one
  # stable view.
  #
  #   receipt = DBF::ReleaseReceipt.from_path('widgets.receipt.json')
  #   release = DBF::Release.claim(receipt)
  #   release.record(0)['NOTES']   # memo is read on demand
  #   release.close
  #
  # A claim opens both physical files first, then hashes the open handles and
  # checks them against the receipt. The view keeps those handles open, so a
  # later rename or replacement of the receipt's paths does not change what
  # the claim reads: its data, its memo, and its record numbers stay the
  # physical ones it claimed.
  #
  # A claim is all or nothing. If the receipt does not name both halves, a
  # file is missing, or the bytes opened do not match the receipt, the claim
  # raises DBF::ReleasePending and no half-claimed view is handed out. The
  # caller may retry the same receipt later.
  #
  # Every claim opens its own handles, so closing one view cannot close the
  # files another view is still reading.
  class Release
    # Claims a receipt and opens a view over the claimed files.
    #
    # @param receipt [ReleaseReceipt, Hash, String]
    # @param options [Hash] passed to the view (for example max_memo_size:)
    # @return [Release::View]
    def self.claim(receipt = nil, **options)
      new(ReleaseReceipt.from(receipt)).claim(**options)
    end

    # Like .claim, but a release that is not yet claimable is returned as the
    # DBF::ReleasePending value instead of raised. Callers can branch on
    # result.pending? and retry the same receipt later.
    def self.checkout(receipt = nil, **options)
      claim(receipt, **options)
    rescue DBF::ReleasePending => e
      e
    end

    # Claims only when the release is complete and both files match. Returns
    # nil, rather than raising, while the release is still pending.
    def self.try_claim(receipt = nil, **options)
      claim(receipt, **options)
    rescue DBF::ReleasePending
      nil
    end

    # Alias of .claim.
    def self.open(receipt = nil, **options)
      claim(receipt, **options)
    end

    def initialize(receipt)
      @receipt = receipt
    end

    attr_reader :receipt

    def version = receipt.version
    def data_path = receipt.data_path
    def memo_path = receipt.memo_path
    def data_sha256 = receipt.data_sha256
    def memo_sha256 = receipt.memo_sha256
    def pending? = receipt.pending?
    def complete? = receipt.complete?

    # Claims the receipt's two files and returns an open view.
    #
    # Raises DBF::ReleasePending when the receipt is incomplete, when a file
    # is missing or unreadable, or when the bytes actually opened do not
    # match the digest in the receipt, including when the files kept under
    # the receipt's paths have been replaced while the claim was in progress.
    #
    # @param options [Hash] view options: encoding, name, max_memo_size
    # @return [Release::View]
    def claim(**options)
      raise DBF::ReleasePending.new(receipt, reason: 'receipt does not name both files') if receipt.pending?

      validate!(options)
      data_file = receipt.data_path
      memo_file = receipt.memo_path
      data = memo = nil
      begin
        data = open_physical(data_file, 'data file')
        memo = open_physical(memo_file, 'memo file')
        data_identity = verify!(data, receipt.data_sha256, data_file, 'data file')
        memo_identity = verify!(memo, receipt.memo_sha256, memo_file, 'memo file')
        View.new(data, memo, receipt, data_identity, memo_identity, **options)
      rescue DBF::ReleasePending
        close_handles([data, memo])
        raise
      rescue DBF::Error
        close_handles([data, memo])
        raise
      rescue SystemCallError => e
        close_handles([data, memo])
        raise DBF::ReleasePending.new(receipt, reason: "file could not be read (#{SystemCallError.new(nil, e.errno).message})")
      end
    end
    alias open claim

    private

    VIEW_OPTIONS = %i[encoding name max_memo_size].freeze

    def validate!(options)
      unknown = options.keys - VIEW_OPTIONS
      raise ArgumentError, "unknown release option: #{unknown.first}" unless unknown.empty?

      max = options[:max_memo_size]
      return if max.nil? || (max.is_a?(Integer) && max.positive?)

      raise ArgumentError, 'max_memo_size must be a positive Integer or nil'
    end

    def open_physical(path, label)
      handle = FileHandler.open_file(path)
      handle.binmode if handle.respond_to?(:binmode)
      handle
    rescue DBF::FileError => e
      raise DBF::ReleasePending.new(receipt, reason: "#{label}: #{e.message}")
    end

    def verify!(handle, expected, path, label)
      before = identity(handle)
      actual = FileHandler.sha256(handle)
      after = identity(handle)
      name = FileHandler.display_name(path)
      unless before == after
        raise DBF::ReleasePending.new(receipt, reason: "#{label} #{name} changed while it was being verified")
      end
      unless actual == expected
        raise DBF::ReleasePending.new(receipt, reason: "#{label} #{name} does not match its release digest")
      end

      before
    end

    # The metadata that identifies the physical bytes being hashed. Renaming
    # or unlinking the path changes the link count and ctime of an already
    # open file without changing its bytes, so those are left out; rewriting
    # the file in place changes size or mtime and is caught.
    def identity(handle)
      stat = handle.stat
      {dev: stat.dev, ino: stat.ino, size: stat.size, mtime: stat.mtime.to_r}
    end

    def close_handles(handles)
      handles.compact.each(&:close)
    rescue IOError, SystemCallError
      nil
    end

    # An open, claimed release. It is a DBF::Table over the claimed physical
    # data and memo handles, and it never looks at the receipt's paths again.
    #
    # Records are read by physical record number through independent cursors,
    # so two enumerations of a view never move each other, a random lookup
    # between them does not disturb either, and a delete flag keeps its place
    # in the numbering. Memos are read only when a memo column is decoded.
    class View < DBF::Table
      def initialize(data, memo, receipt, data_identity, memo_identity, **options)
        @receipt = receipt
        @data_identity = data_identity
        @memo_identity = memo_identity
        @closed = false
        @claimed_version = receipt.version
        @data_handle = data
        @memo_handle = memo
        super(data, memo, options.delete(:encoding), **options)
      end

      attr_reader :receipt, :data_identity, :memo_identity, :claimed_version, :data_handle, :memo_handle

      def release_version = receipt.version

      def data_path = receipt.data_path
      def memo_path = receipt.memo_path
      def data_sha256 = receipt.data_sha256
      def memo_sha256 = receipt.memo_sha256

      # Whether the handles this view holds still match the receipt it was
      # claimed with. Renaming or replacing the files at the receipt's paths
      # does not change this answer. A closed view no longer holds handles.
      def verified?
        return false if closed?

        FileHandler.sha256(@data_handle) == receipt.data_sha256 &&
          FileHandler.sha256(@memo_handle) == receipt.memo_sha256
      end
      alias identity_verified? verified?
      alias matches_receipt? verified?

      def data_inode = @data_identity[:ino]
      def memo_inode = @memo_identity[:ino]

      # Whether this view still reads the physical files it claimed, even
      # after the receipt's paths were renamed or replaced.
      def identity_matches?(other)
        other.respond_to?(:data_identity) && data_identity == other.data_identity &&
          memo_identity == other.memo_identity
      end

      def close
        return false if @closed

        @closed = true
        super
      end

      def closed?
        @closed || super
      end

      # A view never adopts a new file from the current path; a refresh is
      # a new claim against the same receipt.
      def refresh(**options)
        Release.open(receipt, **options)
      end
    end
  end
end
