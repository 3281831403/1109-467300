module TablePrint
  # An Endorsement is a signature taken from one of the two receivers.
  #
  # The grid-side operator signs what the display grid showed: an item's
  # position (page and 1-based line) or a cell's value. The legacy receiver
  # signs the 1-based UTF-8 byte at which a column starts inside an item line.
  # Parent labels may be signed directly: after a re-layout the label can be
  # repeated on another page segment, so label positions match any occurrence
  # while the logical value stays the raw parent value (the back-pointer
  # annotation does not alter what was signed).
  class Endorsement
    KINDS = [:position, :label_position, :value, :label_value, :byte_start].freeze

    attr_reader :kind, :target_id, :column_name, :expected

    def self.position(item_id, page:, line:)
      new(:position, item_id, nil, [page, line])
    end

    def self.label_position(parent_id, page:, line:)
      new(:label_position, parent_id, nil, [page, line])
    end

    def self.value(item_id, column_name, expected)
      new(:value, item_id, column_name.to_s, expected)
    end

    def self.label_value(parent_id, column_name, expected)
      new(:label_value, parent_id, column_name.to_s, expected)
    end

    def self.byte_start(item_id, column_name, byte)
      new(:byte_start, item_id, column_name.to_s, byte)
    end

    def initialize(kind, target_id, column_name, expected)
      raise ArgumentError, "unknown endorsement kind #{kind}" unless KINDS.include?(kind)
      @kind = kind
      @target_id = target_id
      @column_name = column_name
      @expected = expected
    end

    # nil when the layout honours the signature, otherwise a Hash describing
    # the conflict for the receiving-desk report.
    def check(layout)
      case @kind
      when :position
        actual = layout.position_of(@target_id)
        return nil if actual == @expected
        conflict(:locked_position, :expected => @expected, :actual => actual)
      when :label_position
        actual = layout.label_positions(@target_id)
        return nil if actual.include?(@expected)
        conflict(:locked_label_position, :expected => @expected, :actual => actual)
      when :value
        line = layout.line_for(@target_id)
        actual = line && line.cells[@column_name]
        return nil if actual == @expected
        conflict(:locked_value, :column => @column_name, :expected => @expected, :actual => actual)
      when :label_value
        positions = layout.label_positions(@target_id)
        actual = positions.map do |page, line_no|
          layout.line_at(page, line_no)
        end.compact.map { |line| line.cells[@column_name] }.uniq
        return nil if actual == [@expected]
        conflict(:locked_label_value, :column => @column_name, :expected => @expected, :actual => actual)
      when :byte_start
        actual = layout.byte_start_of(@target_id, @column_name)
        return nil if actual == @expected
        conflict(:locked_byte_start,
                 :column => @column_name,
                 :expected_byte => @expected,
                 :actual_byte => actual,
                 :display_width => layout.column_width(@column_name))
      end
    end

    private

    def conflict(code, details)
      details.merge(:code => code, :target_id => @target_id, :endorsement => self)
    end
  end
end
