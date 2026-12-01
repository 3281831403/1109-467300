module Kiba
  module Acceptance
    # Result of an acceptance run. It is an Array of rejection records, so it
    # can be compared directly with the expected returned orders, while also
    # exposing the accepted groups.
    class Result < Array
      attr_reader :accepted_groups, :rejected_groups, :accepted_rows, :tail_rows

      def initialize
        super()
        @accepted_groups = []
        @rejected_groups = []
        @accepted_rows = []
        @tail_rows = []
      end

      def add_accepted_group(original_row, rows)
        group = {original_row: original_row, rows: rows}
        @accepted_groups << group
        @accepted_rows.concat(rows)
        group
      end

      def add_rejection(record)
        push(record)
        @rejected_groups << record
        record
      end

      def rejections
        self
      end

      def rejected
        self
      end

      def returned_orders
        self
      end

      def returned_rows
        self
      end

      def accepted
        @accepted_groups
      end

      def rejections_to
        self
      end

      def to_a
        Array.new(self)
      end
    end
  end
end
