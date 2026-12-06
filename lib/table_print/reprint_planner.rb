require 'set'

module TablePrint
  # A ReprintPlan is one candidate arrangement: one shared column-width map,
  # one start page / remaining-room option and one subset of the approved
  # break points. Its preview is snapshotted at construction time from the
  # actual TablePrint paper, so a plan selected later can be proven identical
  # to what was first previewed.
  class ReprintPlan
    attr_reader :name, :width_map, :breaks, :page_option, :layout, :conflicts, :overflow,
                :reprinted_pages, :added_pages, :preview

    def initialize(name, width_map, breaks, page_option, layout, baseline_layout,
                   conflicts, overflow, preexisting_renderings)
      @name = name
      @width_map = width_map
      @breaks = breaks
      @page_option = page_option
      @layout = layout
      @conflicts = conflicts
      @overflow = overflow
      @preview = snapshot(layout)
      measure_against(baseline_layout, preexisting_renderings)
    end

    def feasible?
      @overflow.nil? && @conflicts.empty?
    end

    def page_count
      @layout.page_count
    end

    def cost
      [@reprinted_pages.length, @added_pages.length, page_count]
    end

    def signature
      @preview
    end

    # Re-render the paper and confirm it still matches the frozen preview.
    def matches_preview?
      @preview == snapshot(@layout)
    end

    def blockers
      (@conflicts + Array(@overflow))
    end

    private

    def snapshot(layout)
      layout.pages.each_with_object({}) { |page, out| out[page.number] = page.rendered.dup }
    end

    def measure_against(baseline_layout, preexisting_renderings)
      @reprinted_pages = []
      @added_pages = []

      known_renderings = preexisting_renderings.dup
      if baseline_layout
        baseline_layout.pages.each { |page| known_renderings[page.number] ||= page.rendered }
      end

      @layout.pages.each do |page|
        unless known_renderings.key?(page.number)
          @added_pages << page.number
          next
        end

        previous = known_renderings[page.number]
        # +true+ means the physical page already existed but its old rendering
        # is not tracked: placing lines there is a reprint by definition.
        @reprinted_pages << page.number unless previous.is_a?(String) && previous == page.rendered
      end
    end
  end

  # Searches the space of approved break points crossed with the shared column
  # width options and start-page options, keeping every existing endorsement
  # honoured. Feasible plans are ordered by fewest reprinted pages and then
  # fewest added pages; when no plan is feasible the concrete blockers are
  # collected for the receiving desk.
  class ReprintPlanner
    attr_reader :plans

    def initialize(ledger, options = {})
      @ledger = ledger
      @endorsements = Array(options[:endorsements])
      @approved_breaks = Array(options[:approved_breaks]).sort.uniq
      @width_options = Array(options[:width_options])
      @capacity = options.fetch(:capacity)

      @default_initial_fill = options[:initial_fill] || 0
      @start_page = options[:start_page] || 1
      raw_page_options = options[:start_page_options] || [{:start_page => @start_page,
                                                           :initial_fill => @default_initial_fill}]
      @page_options = Array(raw_page_options).collect do |entry|
        entry.is_a?(Hash) ? entry : {:start_page => entry, :initial_fill => @default_initial_fill}
      end.uniq

      @master_pages = options[:master_pages]
      @baseline_layout = options[:baseline_layout]
      @preexisting_renderings = options[:preexisting_renderings] || {}

      raise ArgumentError, "at least one width option is required" if @width_options.empty?
      @plans = enumerate
    end

    def feasible_plans
      unique(@plans.select(&:feasible?)).sort_by(&:cost)
    end

    def selected_plan
      feasible_plans.first
    end

    def feasible?
      !feasible_plans.empty?
    end

    # Every distinct blocker seen while trying the arrangements, enriched with
    # the original line and the display width / byte facts the desk needs.
    def blockers
      return [] if feasible?

      seen = {}
      @plans.each do |plan|
        plan.blockers.each do |blocker|
          key = blocker_key(blocker)
          seen[key] ||= enrich(blocker, plan.layout)
        end
      end
      seen.values
    end

    private

    def unique(plans)
      seen_signatures = {}
      plans.select do |plan|
        seen_signatures[plan.signature].nil? && seen_signatures[plan.signature] = true
      end
    end

    def enumerate
      plans = []
      @page_options.each_with_index do |page_option, page_index|
        break_subsets.each_with_index do |breaks, break_index|
          @width_options.each_with_index do |width_map, width_index|
            name = "W#{width_index + 1}P#{page_index + 1}B#{break_index + 1}"
            plans << build_plan(name, width_map, breaks, page_option)
          end
        end
      end
      plans
    end

    def break_subsets
      subsets = [[]]
      @approved_breaks.each do |cut|
        subsets.concat(subsets.collect { |subset| subset + [cut] })
      end
      subsets.collect(&:sort).uniq
    end

    def build_plan(name, width_map, breaks, page_option)
      initial_fill = page_option[:initial_fill] || 0
      start_page = page_option[:start_page]
      ledger = @ledger.with_widths(width_map)
      overflow = check_overflow(ledger, breaks, initial_fill)
      layout = ledger.paginate(breaks,
                               :capacity => @capacity,
                               :initial_fill => initial_fill,
                               :start_page => start_page,
                               :master_pages => @master_pages)
      conflicts = @endorsements.collect { |e| e.check(layout) }.compact
      ReprintPlan.new(name, width_map, breaks, page_option, layout, @baseline_layout,
                      conflicts, overflow, @preexisting_renderings)
    end

    def check_overflow(ledger, breaks, initial_fill)
      cuts = [0] + breaks + [ledger.lines.length]
      cuts.each_cons(2).with_index do |(start, cut), index|
        segment_length = cut - start
        room = index.zero? ? @capacity - initial_fill : @capacity
        next if segment_length <= room
        return {
          :code => :segment_overflow,
          :segment => index + 1,
          :lines => segment_length,
          :room => room,
          :first_item => ledger.lines[start] && ledger.lines[start].item_id,
          :last_item => ledger.lines[cut - 1] && ledger.lines[cut - 1].item_id
        }
      end
      nil
    end

    def blocker_key(blocker)
      [blocker[:code], blocker[:target_id], blocker[:column], blocker[:segment],
       blocker[:expected_byte], blocker[:actual_byte]]
    end

    def enrich(blocker, layout)
      target = blocker[:target_id]
      enriched = blocker.dup
      if target
        line = layout.line_for(target)
        if line
          enriched[:original_line] = @ledger.lines.index { |l| l.item_id == target } + 1
          enriched[:page] = line.page_number
          enriched[:line] = line.line_number
        end
      end
      if blocker[:code] == :locked_byte_start
        enriched[:column_widths] = layout.widths
      end
      enriched
    end
  end
end
