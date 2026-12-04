module Diffy
  class Compose
    # A piece of a purchase list with physical line ranges assigned to
    # already-registered material numbers.
    #
    #   Document.new(text, :items => { "A" => 1..2, "B" => 3..4 })
    #
    # A revision document may also contain material numbers that do not exist
    # in the base document.  Those entries describe insertions.  An insertion
    # can state where it belongs and which other insertion it must precede:
    #
    #   Document.new(text,
    #     :items => {
    #       "A"  => 1..2,
    #       "N1" => { :range => 4..4, :before => "A", :must_precede => "N2" }
    #     },
    #     :precedes => { "N1" => "N2" })
    #
    # Ranges are 1-based and inclusive, matching the physical lines a human
    # would quote from the document.
    class Document
      Item = Struct.new(
        :id, :range, :before, :after, :must_precede, :shelf, :deleted,
        keyword_init: true
      ) do
        def first_line
          range&.begin
        end

        def last_line
          range&.end
        end

        def deleted?
          !!deleted
        end

        def to_h
          {
            :id => id,
            :range => range,
            :before => before,
            :after => after,
            :must_precede => must_precede,
            :shelf => shelf,
            :deleted => deleted?,
          }
        end
      end

      attr_reader :text, :items, :precedes, :lines, :trailing_newline

      def initialize(text, items: {}, precedes: {})
        @text = text.to_s
        @trailing_newline = @text.end_with?("\n")
        @lines = @text.split("\n", -1)
        @lines.pop if @trailing_newline && @lines.last == ""
        @items = normalize_items(items)
        @precedes = normalize_precedes(precedes)
        validate!
      end

      def item(id)
        items[id.to_s]
      end

      def item_ids
        items.keys
      end

      def line_count
        lines.length
      end

      def slice(range)
        lines[(range.begin - 1)..(range.end - 1)] || []
      end

      def lines_for(id)
        spec = item(id)
        spec ? slice(spec.range) : nil
      end

      # [ [id, first_physical_line], ... ] in physical document order.
      def order
        items.values.sort_by(&:first_line).map(&:id)
      end

      def physical_line(id, offset = 0)
        spec = item(id)
        raise ArgumentError, "Unknown material #{id.inspect}" unless spec

        spec.first_line + offset
      end

      private

      def normalize_items(items)
        result = {}
        items.each do |raw_id, raw_spec|
          id = raw_id.to_s
          spec =
            case raw_spec
            when Range
              Item.new(:id => id, :range => raw_spec)
            when Integer
              Item.new(:id => id, :range => raw_spec..raw_spec)
            when Array
              from, to = raw_spec
              Item.new(:id => id, :range => Integer(from)..Integer(to))
            when Hash
              options = symbolize(raw_spec)
              range = options[:range]
              if range.nil?
                range = nil
              elsif range.is_a?(Integer)
                range = range..range
              elsif range.is_a?(Array)
                range = Integer(range[0])..Integer(range[1])
              end
              Item.new(
                :id => id,
                :range => range,
                :before => options[:before]&.to_s,
                :after => options[:after]&.to_s,
                :must_precede => options[:must_precede]&.to_s,
                :shelf => options[:shelf]&.to_s,
                :deleted => options[:deleted] || options[:delete],
              )
            else
              raise ArgumentError,
                    "Item #{id.inspect} must be a Range, Integer, Array or Hash, got #{raw_spec.inspect}"
            end
          raise ArgumentError, "Duplicate material number #{id.inspect}" if result.key?(id)

          result[id] = spec
        end
        result
      end

      def normalize_precedes(precedes)
        result = {}
        add = lambda do |from, to|
          result[from.to_s] ||= []
          result[from.to_s] << to.to_s
        end

        case precedes
        when nil
          {}
        when Hash
          precedes.each do |from, to|
            Array(to).each { |target| add.call(from, target) }
          end
        when Array
          precedes.each do |pair|
            from, to = pair
            add.call(from, to)
          end
        else
          raise ArgumentError, ":precedes must be a Hash or an Array of pairs"
        end
        result
      end

      def symbolize(hash)
        hash.each_with_object({}) { |(key, value), memo| memo[key.to_sym] = value }
      end

      def validate!
        ranges = []
        items.each do |id, spec|
          if spec.deleted?
            next
          end
          if spec.range.nil?
            raise ArgumentError,
                  "Material #{id.inspect} needs a physical :range or :deleted => true"
          end
          first_line = spec.range.begin
          last_line = spec.range.end
          if first_line < 1 || last_line < first_line || last_line > line_count
            raise ArgumentError,
                  "Material #{id.inspect} has an invalid physical range #{spec.range.inspect} " \
                  "for a document with #{line_count} lines"
          end

          ranges << [first_line, last_line, id]
        end

        ranges.sort.each_cons(2) do |left, right|
          if left[1] >= right[0]
            raise ArgumentError,
                  "Physical ranges for #{left[2].inspect} and #{right[2].inspect} overlap"
          end
        end
      end
    end
  end
end
