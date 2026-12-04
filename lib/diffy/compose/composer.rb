require File.join(File.dirname(__FILE__), 'document')
require File.join(File.dirname(__FILE__), 'line_merge')
require File.join(File.dirname(__FILE__), 'placement')

module Diffy
  # Compose a new receiving list from two corrected copies of a base list.
  #
  #   base  = Diffy::Compose::Document.new(base_text,
  #             :items => { "A" => 1..2, "B" => 3..4 })
  #   stock = Diffy::Compose::Document.new(stock_text,
  #             :items => { "A" => { :range => 5..6, :shelf => "north" },
  #                         "B" => { :range => 1..2, :shelf => "east" } })
  #   price = Diffy::Compose::Document.new(price_text,
  #             :items => { "A" => 1..2, "B" => 3..4 })
  #
  #   compose = Diffy::Compose.new(base, :inventory => stock, :pricing => price)
  #   compose.composed_text   # => new receiving list
  #   compose.report          # => original-number alignment and review notes
  #   compose.diff            # => Diffy::Diff, ordinary line-by-line view
  #
  # Revision documents are aligned by physical line range, then by original
  # material number.  A whole item moved to another shelf is not mistaken for
  # a textual edit of one of its lines.  Two identical-looking lines attached
  # to different materials stay with their own original numbers.
  #
  # A material is an "item" for this composer when its number is registered
  # as a key in one of the item maps.  An item may be a Range, an Integer,
  # an Array, or a Hash carrying :range, :shelf, :before, :after,
  # :must_precede, and :deleted.
  class Compose
    class Result
      attr_reader :text, :items, :pending, :order, :moves, :insertions, :deletions

      def initialize(text:, items:, pending:, order:, moves: [], insertions: [], deletions: [])
        @text = text
        @items = items
        @pending = pending
        @order = order
        @moves = moves
        @insertions = insertions
        @deletions = deletions
      end

      def to_s
        text
      end

      def item(id)
        items.find { |entry| entry[:id] == id.to_s }
      end

      def pending?
        !pending.empty?
      end

      def cycles
        pending.select { |conflict| conflict[:kind] == :cycle }
      end

      def to_h
        {
          :text => text,
          :order => order,
          :items => items,
          :moves => moves,
          :insertions => insertions,
          :deletions => deletions,
          :pending => pending,
        }
      end
    end

    def self.document(text, items: {}, precedes: {})
      Document.new(text, :items => items, :precedes => precedes)
    end

    attr_reader :base, :revisions, :result

    def initialize(base, revisions = {})
      unless base.is_a?(Document)
        raise ArgumentError, "base must be a Diffy::Compose::Document"
      end
      @base = base
      @revisions = normalize_revisions(revisions)
      raise ArgumentError, "at least one revision is required" if @revisions.empty?
      @result = compose
    end

    def composed_text
      result.text
    end

    alias to_s composed_text

    def report
      serialize(result.to_h)
    end

    def items
      result.items
    end

    def pending
      result.pending
    end

    def diff(options = {})
      Diffy::Diff.new(base.text, composed_text, { :allow_empty_diff => true }.merge(options))
    end

    private

    def normalize_revisions(revisions)
      unless revisions.is_a?(Hash)
        raise ArgumentError, "revisions must be a Hash of label => Document"
      end

      normalized = {}
      revisions.each do |label, document|
        unless document.is_a?(Document)
          raise ArgumentError, "revision #{label.inspect} must be a Diffy::Compose::Document"
        end
        normalized[label.to_sym] = document
      end
      normalized
    end

    def compose
      placement = Placement.new(base, revisions).call
      items = []
      pending = placement.conflicts.map(&:to_h)
      previous_shelf = nil

      placement.order.each do |id|
        composed_item =
          if base.item(id)
            compose_base_item(id, placement, pending)
          else
            compose_inserted_item(id, placement, pending)
          end
        next if composed_item.nil?

        if composed_item[:shelf] && previous_shelf &&
           composed_item[:shelf] != previous_shelf
          composed_item[:shelf_changed_after] = previous_shelf
        end
        previous_shelf = composed_item[:shelf]
        items << composed_item
      end

      text = join_items(items)
      Result.new(
        :text => text,
        :items => items,
        :pending => pending,
        :order => items.map { |entry| entry[:id] },
        :moves => placement.moves.map(&:to_h),
        :insertions => placement.insertions.map(&:to_h),
        :deletions => placement.deletions.map(&:to_h),
      )
    end

    def compose_base_item(id, placement, pending)
      position = placement.positions[id]
      return nil if position.nil?

      base_spec = base.item(id)
      base_lines = base.lines_for(id)
      revision_lines = {}
      revisions.each do |label, document|
        revision_item = document.item(id)
        if revision_item.nil?
          revision_lines[label] = { :lines => base_lines, :changed => false }
        elsif revision_item.deleted?
          next
        else
          lines = document.lines_for(id)
          revision_lines[label] = {
            :lines => lines,
            :changed => revision_item.range != base_spec.range || lines != base_lines,
          }
        end
      end

      labels = revision_lines.keys
      line_merge = LineMerge.new(
        base_lines,
        labels.map { |label| [label, revision_lines[label][:lines] ] },
        base_spec.first_line,
      ).call

      pending.concat(line_merge.conflicts.map do |conflict|
        {
          :kind => conflict.kind,
          :materials => [id],
          :base_lines => conflict.base_lines,
          :candidates => conflict.candidates,
          :message => "Material #{id.inspect} has competing line edits at " \
                      "#{conflict.base_lines.map { |line| "line #{line}" }.join(', ')}",
        }
      end)

      changed_lines = []
      line_merge.line_details.each_with_index do |detail, index|
        sources = detail.sources.map(&:to_s)
        next if sources == ["both"]

        changed_lines << {
          :output_offset => index,
          :base_lines => detail.base_lines,
          :sources => sources,
          :text => detail.text,
        }
      end

      {
        :id => id,
        :kind => :base,
        :shelf => position.shelf || base_spec.shelf,
        :base_lines => base_spec.range.to_a,
        :base_shelf => base_spec.shelf,
        :moved => position.shelf && position.shelf != base_spec.shelf,
        :lines => line_merge.lines,
        :changed_lines => changed_lines,
        :sources => labels.map do |label|
          { :revision => label.to_s, :changed => revision_lines[label][:changed] }
        end,
      }
    end

    def compose_inserted_item(id, placement, pending)
      position = placement.positions[id]
      return nil if position.nil?

      documents = revisions.select { |_label, document| document.item(id) }
      return nil if documents.empty?

      texts = documents.map do |label, document|
        [label, document.lines_for(id)]
      end
      unique = texts.map(&:last).uniq
      if unique.length > 1
        pending << {
          :kind => :insertion_text,
          :materials => [id],
          :base_lines => [],
          :candidates => texts.map do |label, lines|
            { :revision => label.to_s, :lines => lines }
          end,
          :message => "Inserted material #{id.inspect} has different text in each list",
        }
      end

      lines = texts.first.last
      {
        :id => id,
        :kind => :insertion,
        :shelf => position.shelf,
        :base_lines => [],
        :base_shelf => nil,
        :lines => lines,
        :changed_lines => [{
          :output_offset => 0,
          :base_lines => [],
          :sources => texts.map { |label, _lines| label.to_s },
          :text => lines.first,
        }],
        :sources => texts.map do |label, _lines|
          { :revision => label.to_s, :changed => true }
        end,
      }
    end

    def join_items(items)
      lines = []
      items.each do |item|
        start_line = lines.length + 1
        item[:output_lines] =
          if item[:lines].empty?
            nil
          else
            start_line..(lines.length + item[:lines].length)
          end

        item[:changed_lines].each do |detail|
          detail[:item_offset] = detail[:output_offset]
          detail[:output_offset] =
            if item[:lines].empty?
              nil
            else
              start_line + detail[:output_offset]
            end
        end

        lines.concat(item[:lines])
      end
      lines.empty? ? "" : lines.join("\n") + "\n"
    end

    def serialize(value)
      case value
      when Hash
        value.each_with_object({}) do |(key, child), memo|
          memo[key] = serialize(child)
        end
      when Array
        value.map { |child| serialize(child) }
      when Range
        [value.begin, value.end]
      else
        value
      end
    end
  end
end
