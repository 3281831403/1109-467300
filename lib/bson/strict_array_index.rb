# frozen_string_literal: true
# rubocop:todo all

module BSON

  # Shared strict array-index rule for the BSON decoders.
  #
  # Normal BSON decoding treats type 0x04 arrays as ordered sequences and
  # reads their values in content order, ignoring the literal key strings.
  # The strict ingestion gate instead requires every array's literal keys to
  # be exactly the decimal representations of the element ordinals:
  # "0", "1", "2", ... . This rejects skipped indexes ("0", "2"),
  # duplicates ("0", "0") and zero-padded literals ("0", "02").
  #
  # Ordinary documents (type 0x03) are never checked by this rule: a document
  # field whose key happens to be "01" is a regular field name.
  #
  # The pure-Ruby decoder loops in {BSON::Array} and {BSON::Hash} and the
  # native C reader both call {validate_literal!}, so both paths enforce the
  # same rule and report the same in-frame position. Path strings are built
  # here as well so the two readers render array identities identically.
  module StrictArrayIndex

    # Path of the frame root.
    ROOT_PATH = "$".freeze

    # Decoder options that turn strict index validation on. The primary name
    # is +:strict_array_indexes+; the aliases keep the gate reachable through
    # shorter option spellings.
    OPTION_KEYS = %i[strict_array_indexes strict_indexes strict].freeze

    PATH_STACK_KEY = :_bson_strict_array_path_stack

    module_function

    # Whether strict array-index validation is requested by the given options.
    #
    # @param options [ Hash, nil ] decoder keyword options.
    #
    # @return [ true, false ]
    def enabled?(options)
      return false if options.nil? || options.empty?

      OPTION_KEYS.any? { |key| options[key] }
    end

    # The canonical literal key for an element ordinal: its decimal natural
    # number representation.
    #
    # @param ordinal [ Integer ] zero-based element ordinal.
    #
    # @return [ String ] e.g. "0", "1", "10".
    def canonical_key(ordinal)
      ordinal.to_s
    end

    # Render the path of a document field value.
    #
    # @param parent_path [ String ] path of the containing document.
    # @param field [ String ] literal document key.
    #
    # @return [ String ] e.g. "$.values" or "$[0].values".
    def field_path(parent_path, field)
      if parent_path == ROOT_PATH
        "#{ROOT_PATH}.#{field}"
      else
        "#{parent_path}.#{field}"
      end
    end

    # Render the path of an array element value.
    #
    # @param parent_path [ String ] path of the containing array.
    # @param ordinal [ Integer ] element ordinal.
    #
    # @return [ String ] e.g. "$[0]" or "$.outer[0]".
    def index_path(parent_path, ordinal)
      "#{parent_path}[#{ordinal}]"
    end

    # Per-thread stack of path strings used by the pure-Ruby recursive
    # decoders. Each decode iteration pushes the path of the value it is
    # about to read and pops it afterwards.
    #
    # @return [ Array<String> ]
    def path_stack
      Thread.current[PATH_STACK_KEY] ||= []
    end

    # Path of the array currently being parsed by the Ruby decoder loop.
    #
    # @return [ String ]
    def current_path
      stack = path_stack
      stack.empty? ? ROOT_PATH : stack.last
    end

    # Run a block with +path+ as the current decoder path, restoring the
    # previous path afterwards (including when the block raises).
    #
    # @param path [ String ] path to activate.
    #
    # @yield Decodes the value at that path.
    #
    # @return [ Object ] the block's return value.
    def with_path(path)
      stack = path_stack
      stack.push(path)
      begin
        yield
      ensure
        stack.pop
      end
    end

    # Validate one literal array key against its expected ordinal. Raises a
    # structured {BSON::Error::ArrayIndexError} on the first mismatch.
    #
    # @param literal_key [ String ] the key bytes read from the frame.
    # @param ordinal [ Integer ] zero-based content ordinal of the element.
    # @param array_path [ String ] path of the containing array in the frame.
    # @param position [ Integer ] byte offset of the key's first byte within
    #   the original frame.
    # @param element_position [ Integer, nil ] byte offset of the element
    #   type byte within the original frame.
    #
    # @raise [ BSON::Error::ArrayIndexError ] when the literal is not the
    #   canonical decimal key.
    def validate_literal!(literal_key, ordinal, array_path, position, element_position = nil)
      expected = canonical_key(ordinal)
      return if literal_key == expected

      raise Error::ArrayIndexError.new(
        nil,
        array_path: array_path,
        seen_index: literal_key,
        expected_index: expected,
        position: position,
        element_position: element_position
      )
    end
  end
end
