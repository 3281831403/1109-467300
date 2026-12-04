# frozen_string_literal: true

module DBF
  # Base class for all errors raised by the DBF library, so callers can
  # rescue DBF::Error to catch anything the library raises.
  class Error < StandardError
  end

  # A file cannot be opened. The message names only the file, not its
  # directory, so an app that shows error messages to users does not reveal
  # server paths; #path has the full path for logging.
  class FileError < Error
    # @return [String, nil] the full path of the file
    attr_reader :path

    def initialize(message = nil, path: nil)
      super(message)
      @path = path
    end
  end

  class FileNotFoundError < FileError
  end

  # A file exists but cannot be opened, e.g. it is a directory or is not
  # readable.
  class FileAccessError < FileError
  end

  # The encoding passed to Table.new is unknown, or Ruby cannot transcode
  # it to Unicode.
  class UnsupportedEncodingError < Error
  end

  class NoColumnsDefined < Error
  end

  # A release receipt has been seen, but the pair of files it names cannot
  # yet be claimed as one release: a file is missing, a digest does not
  # match, or the receipt itself does not name both halves yet. The caller
  # should retry later; no half-claimed release is returned.
  class ReleasePending < Error
    # @return [DBF::ReleaseReceipt, nil] the receipt that could not be claimed
    attr_reader :receipt

    # @return [String, nil] why the release is not ready
    attr_reader :reason

    def initialize(receipt = nil, reason: nil)
      @receipt = receipt
      @reason = reason
      message = 'release is pending'
      message = "release is pending: #{reason}" if reason
      super(message)
    end

    def pending? = true

    def retry? = true
  end
end
