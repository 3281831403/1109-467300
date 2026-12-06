class Mustache

  # Raised when a fragment stream has no more fragments to hand out.
  class FragmentExhausted < StandardError; end

  # Raised when retrying a row replays through a different sequence of
  # lookups than the one recorded by the previous attempt. The pinned
  # journal is left untouched so every already claimed fragment stays
  # explainable and can never be reassigned to another column.
  class ReplayConflict < StandardError
    attr_reader :position, :expected_key, :expected_depth, :actual_key, :actual_depth

    def initialize(position, expected_key, expected_depth, actual_key, actual_depth)
      @position = position
      @expected_key = expected_key
      @expected_depth = expected_depth
      @actual_key = actual_key
      @actual_depth = actual_depth

      super(
        "pinned lookup conflict at fetch position #{position}: " \
        "expected :#{expected_key} at stack depth #{expected_depth}, " \
        "got :#{actual_key} at stack depth #{actual_depth}"
      )
    end
  end

  # A FragmentStream wraps an enumerable of fragment hashes and hands
  # each fragment out exactly once. Fragments consumed by a row that is
  # later returned to the caller stay consumed: the stream only moves
  # forward.
  class FragmentStream
    attr_reader :claimed

    def initialize(fragments)
      @enumerator = fragments.each
      @claimed = 0
    end

    # Returns the next fragment hash or raises FragmentExhausted.
    def next_fragment
      fragment = @enumerator.next
      @claimed += 1
      fragment
    rescue StopIteration
      raise FragmentExhausted,
            "fragment stream exhausted after #{@claimed} claimed fragment(s)"
    end
  end
end
