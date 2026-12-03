# frozen_string_literal: false
require_relative "../itunes-duration"

module RSS
  module Maker
    # Batch publishing of iTunes durations to receivers with different
    # duration writings.
    #
    # A program keeps the raw duration text imported from the archive.
    # The publisher negotiates one legal writing per program that every
    # configured receiver reads back as the same second count, verifies
    # each candidate by reopening an actual RSS::Maker product, and
    # keeps duration literals unique inside a publishing group so old
    # receipt endpoints can still locate entries by literal and chapter.
    module ITunesDurationPublishing
      # One program in a program sheet.
      class Program
        attr_reader :id, :group_id, :chapter, :original, :seconds,
                    :reference_literals

        def initialize(id:, group_id: "default", chapter: nil, seconds: nil,
                       original: nil, reference_literals: [])
          @id = id
          @group_id = group_id
          @chapter = chapter
          @seconds = seconds
          @original = original
          @reference_literals = []
          Array(reference_literals).each do |literal|
            add_reference(literal)
          end
        end

        # Builds a program from the raw duration text kept with the
        # archive. A nil or empty text means the duration was never
        # filled in.
        def self.from_literal(id, literal, group_id: "default", chapter: nil,
                              reference_literals: [])
          if literal.nil? || literal.to_s.empty?
            new(id: id, group_id: group_id, chapter: chapter,
                seconds: nil, original: literal,
                reference_literals: reference_literals)
          else
            seconds = ITunesDurationSupport.to_seconds(literal)
            new(id: id, group_id: group_id, chapter: chapter,
                seconds: seconds, original: literal,
                reference_literals: reference_literals)
          end
        end

        def filled?
          !@seconds.nil?
        end

        # Old references pointing at the same program must use the same
        # duration literal.
        def add_reference(literal)
          if @reference_literals.any? {|existing| existing != literal}
            raise ArgumentError,
                  "inconsistent old references for program #{@id.inspect}: " +
                    "#{@reference_literals.inspect} vs #{literal.inspect}"
          end
          @reference_literals << literal unless @reference_literals.include?(literal)
          literal
        end

        def reference_literal
          @reference_literals.first
        end
      end

      # A program that no receiver can read: it stays on the verification
      # list while the other programs are published.
      class Hold
        attr_reader :program, :blockers

        def initialize(program, blockers)
          @program = program
          @blockers = blockers
        end

        def status
          :held
        end
      end

      # A group whose literals can't satisfy the old receipt contract.
      # The whole group keeps its previous version.
      class GroupConflict
        attr_reader :group_id, :programs, :receivers, :reason

        def initialize(group_id, programs, receivers, reason)
          @group_id = group_id
          @programs = programs
          @receivers = receivers
          @reason = reason
        end
      end

      # The receipt entry for one program.
      class ProgramResult
        attr_reader :program, :status, :literal, :seconds

        def initialize(program, status, literal=nil)
          @program = program
          @status = status
          @literal = literal
          @seconds = program.seconds
        end

        def verified?
          @status == :published
        end
      end

      # The outcome of one batch publication.
      class BatchResult
        attr_reader :published, :held, :conflicts, :unfilled, :feeds

        def initialize
          @published = []
          @held = []
          @conflicts = []
          @unfilled = []
          @feeds = {}
        end

        def status(program_id)
          if (entry = @published.find {|result| result.program.id == program_id})
            entry.status
          elsif (hold = @held.find {|result| result.program.id == program_id})
            hold.status
          elsif (entry = @unfilled.find {|result| result.program.id == program_id})
            entry.status
          elsif @conflicts.any? {|conflict|
                  conflict.programs.any? {|program| program.id == program_id}}
            :retained
          end
        end

        def literal_for(program_id)
          entry = @published.find {|result| result.program.id == program_id}
          entry&.literal
        end

        def retained_group_ids
          @conflicts.collect(&:group_id)
        end
      end

      class Publisher
        # +receivers+ are the receiving endpoints of this publication.
        # +order+ is the program sheet's writing preference, an array of
        # duration literals. +channel_metadata+ feeds the RSS::Maker
        # channel used for the verification feeds.
        def initialize(receivers:, order: nil, channel_metadata: nil)
          receivers = Array(receivers)
          if receivers.empty?
            raise ArgumentError, "at least one receiver is required"
          end
          @receivers = receivers
          @order = order
          @channel_metadata = channel_metadata || default_channel_metadata
          @reopen_cache = {}
        end

        def publish(programs)
          result = BatchResult.new
          programs.group_by(&:group_id).each do |group_id, group_programs|
            publish_group(group_id, group_programs, result)
          end
          result
        end

        private
        def default_channel_metadata
          {
            :title => "Duration publication",
            :link => "http://example.com/feed.rss",
            :description => "Published iTunes durations",
          }
        end

        def publish_group(group_id, programs, result)
          unfilled, filled = programs.partition {|program| !program.filled?}
          unfilled.each do |program|
            result.unfilled << ProgramResult.new(program, :unfilled)
          end

          holds, negotiable = filled.partition do |program|
            acceptable_candidates(program).empty?
          end
          holds.each do |program|
            result.held << Hold.new(program, blockers_for(program))
          end

          assignments = assign_literals(group_id, negotiable)
          if assignments.is_a?(GroupConflict)
            result.conflicts << assignments
            return
          end
          return if assignments.empty? && unfilled.empty?

          feed = build_feed(assignments, unfilled)
          result.feeds[group_id] = feed
          assignments.each do |program, literal|
            result.published << ProgramResult.new(program, :published, literal)
          end
        end

        def assign_literals(group_id, programs)
          assignments = {}
          used = {}

          programs.select(&:reference_literal).each do |program|
            literal = program.reference_literal
            unless references_same_duration?(program, literal) &&
                   acceptable?(program, literal)
              return GroupConflict.new(
                group_id, programs, @receivers,
                "old reference #{literal.inspect} of program " +
                  "#{program.id.inspect} is not legal or not reopenable " +
                  "under the current receivers")
            end
            if used.key?(literal)
              return uniqueness_conflict(group_id, programs)
            end
            assignments[program] = literal
            used[literal] = program
          end

          programs.reject(&:reference_literal).each do |program|
            candidate = acceptable_candidates(program).find do |candidate|
              !used.key?(candidate.literal)
            end
            unless candidate
              return uniqueness_conflict(group_id, programs)
            end
            assignments[program] = candidate.literal
            used[candidate.literal] = program
          end
          assignments
        end

        def uniqueness_conflict(group_id, programs)
          GroupConflict.new(
            group_id, programs, @receivers,
            "distinct programs in the group cannot share a duration " +
              "literal under the current receiver licenses")
        end

        def references_same_duration?(program, literal)
          ITunesDurationSupport.to_seconds(literal) == program.seconds
        rescue ArgumentError
          false
        end

        def acceptable_candidates(program)
          ordered_candidates(program).select do |candidate|
            acceptable?(program, candidate.literal)
          end
        end

        def ordered_candidates(program)
          table = ITunesDurationSupport.candidates(program.seconds)
                             .each_with_object({}) do |candidate, memo|
            memo[candidate.literal] = candidate
          end
          ordered = []
          Array(@order).each do |literal|
            candidate = table.delete(literal)
            ordered << candidate if candidate
          end
          ordered.concat(table.values)
          ordered
        end

        def acceptable?(program, literal)
          @receivers.all? do |receiver|
            ITunesDurationSupport.legal?(literal, receiver)
          end && reopenable?(literal, program.seconds)
        end

        # Builds a real RSS::Maker product with the candidate and parses
        # it back. A literal the generator emits but the parser cannot
        # read (for example a clock writing past 99:59:59) is rejected.
        def reopenable?(literal, expected_seconds)
          key = [literal, expected_seconds]
          return @reopen_cache[key] if @reopen_cache.key?(key)
          @reopen_cache[key] = verify_by_reopen(literal, expected_seconds)
        end

        def verify_by_reopen(literal, expected_seconds)
          feed = RSS::Maker.make("rss2.0") do |maker|
            apply_channel(maker)
            maker.items.new_item do |item|
              item.title = "verification"
              item.link = "http://example.com/verification"
              item.itunes_duration = literal
            end
          end
          reparsed = RSS::Parser.parse(feed.to_s)
          duration = reparsed.items.last.itunes_duration
          return false if duration.nil?
          duration.content == literal &&
            ITunesDurationSupport.to_seconds(duration.content) == expected_seconds
        rescue RSS::Error, ArgumentError
          false
        end

        def blockers_for(program)
          ordered_candidates(program).each_with_object({}) do |candidate, memo|
            reasons = []
            @receivers.each do |receiver|
              unless ITunesDurationSupport.legal?(candidate.literal, receiver)
                reasons << receiver_block(candidate.literal, receiver)
              end
            end
            unless reopenable?(candidate.literal, program.seconds)
              reasons << "not reopenable from an RSS::Maker product"
            end
            memo[candidate.literal] = reasons
          end
        end

        def receiver_block(literal, receiver)
          label = receiver.name || receiver.inspect
          if literal.include?(":")
            "receiver #{label} does not license clock writing " +
              "#{literal.inspect} (types=#{receiver.types.inspect}, " +
              "max_hours=#{receiver.max_hours.inspect}, " +
              "omit_hour_zero=#{receiver.omit_hour_zero}, " +
              "omit_minute_zero=#{receiver.omit_minute_zero})"
          else
            "receiver #{label} does not license seconds writing " +
              "#{literal.inspect} (types=#{receiver.types.inspect}, " +
              "max_seconds_digits=#{receiver.max_seconds_digits.inspect})"
          end
        end

        def build_feed(assignments, unfilled)
          RSS::Maker.make("rss2.0") do |maker|
            apply_channel(maker)
            assignments.each do |program, literal|
              maker.items.new_item do |item|
                item.title = program.id.to_s
                item.link = "http://example.com/#{program.id}"
                item.itunes_duration = literal
              end
            end
            unfilled.each do |program|
              maker.items.new_item do |item|
                item.title = program.id.to_s
                item.link = "http://example.com/#{program.id}"
              end
            end
          end
        end

        def apply_channel(maker)
          metadata = @channel_metadata
          maker.channel.title = metadata[:title]
          maker.channel.link = metadata[:link]
          maker.channel.description = metadata[:description]
          maker.channel.language = metadata[:language] if metadata[:language]
        end
      end
    end
  end
end
