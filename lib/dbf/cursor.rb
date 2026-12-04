# frozen_string_literal: true

module DBF
  # An independently positioned view of an IO.
  #
  # A Table wraps its data IO in a Cursor and gives every enumeration and
  # every physical record lookup its own child cursor (Cursor#spawn). Child
  # cursors have their own position and never own the shared IO, so two
  # enumerations and an interleaved lookup read the same physical bytes
  # without moving one another or closing the file.
  #
  # On platforms with IO#pread the cursor reads at its own position, which is
  # also safe from several threads. Otherwise the seek/read pair is serialized
  # on the mutex shared by every cursor born from the same IO.
  #
  # A memo file keeps one shared cursor and spawns one per lookup, so memos
  # stay read on demand without disturbing anything else.
  class Cursor
    def initialize(io, mutex: nil, owned: false, size: nil)
      @io = io
      @mutex = mutex || Mutex.new
      @owned = owned
      @pos = 0
      @size = size
      @size = io.size if @size.nil? && io.respond_to?(:size)
      @size = nil unless @size.is_a?(Integer)
    rescue IOError, SystemCallError
      @size = nil
    end

    attr_reader :io, :size, :mutex

    # A new cursor over the same physical IO, with a position of its own.
    # The child never owns the IO and never closes it.
    def spawn
      Cursor.new(@io, mutex: @mutex, size: @size)
    end

    def read(length)
      raise IOError, 'closed stream' if closed?
      return nil if length.nil? || length.negative? || length.zero?

      data = @io.respond_to?(:pread) ? read_at(length) : read_with_seek(length)
      return nil if data.nil? || data.empty?

      @pos += data.bytesize
      data
    end

    def seek(position)
      @pos = position
      self
    end

    def rewind
      seek(0)
      self
    end

    def pos = @pos

    def eof?
      @size ? @pos >= @size : false
    end

    def close
      return nil unless @owned

      @io.close
      true
    rescue IOError, SystemCallError
      nil
    end

    def closed?
      @io.respond_to?(:closed?) ? @io.closed? : false
    end

    def binmode = self

    def path
      @io.path if @io.respond_to?(:path)
    end

    private

    def read_at(length)
      @io.pread(length, @pos)
    rescue EOFError
      nil
    rescue IOError
      raise
    rescue SystemCallError
      nil
    end

    def read_with_seek(length)
      @mutex.synchronize do
        @io.seek(@pos)
        @io.read(length)
      end
    rescue IOError
      raise
    rescue SystemCallError
      nil
    end
  end
end
