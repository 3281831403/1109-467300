# frozen_string_literal: true

require 'aasm'

module CompatibilityCheck
  # Shared inbox behavior. Every guard and receipt callback is exercised by the
  # real AASM invokers, so the quota bookkeeping below is the actual production
  # behavior being compared between two rule versions.
  module IntakeFields
    attr_accessor :slots_left, :receipts

    def bootstrap(slots_left:)
      @slots_left = slots_left
      @receipts = []
    end

    def slot_available?
      @slots_left.positive?
    end

    def priority_with_room?(priority:)
      priority == true && @slots_left >= 1
    end

    def priority_on_last_slot?(priority:)
      priority == true && @slots_left <= 1
    end

    def issue_register_receipt
      @slots_left -= 1
      @receipts << :registered
    end

    def issue_accept_receipt
      @slots_left -= 1
      @receipts << :acceptance
    end

    def issue_hold_receipt
      @receipts << :hold_notice
    end

    def issue_release_receipt
      @receipts << :released
    end

    def mark_quarantined
      @receipts << :quarantined
    end
  end

  # Two rule versions share identical states, transitions, guards and quota
  # callbacks. They differ only in the definition order of the two +approve+
  # transitions. AASM evaluates transitions in definition order and takes the
  # first one whose guards pass, so the order is observable when both guards
  # hold at the same time.
  class IntakeRules
    STATES = %i[received pending accepted held].freeze
    QUOTA_CAP = 2

    def self.build(version)
      order = APPROVE_ORDER.fetch(version)
      fields = IntakeFields

      Class.new do
        include AASM
        include fields

        aasm whiny_transitions: false do
          state :received, initial: true
          state :pending
          state :accepted
          state :held

          if version == :v3_unreachable_state
            state :quarantined, after_enter: :mark_quarantined
            event :dismiss do
              transitions from: :quarantined, to: :held,
                          guard: :slot_available?,
                          after: :issue_release_receipt
            end
          end

          event :register do
            transitions from: :received, to: :pending,
                        guard: :slot_available?,
                        after: :issue_register_receipt
          end

          event :approve do
            order.each do |target|
              case target
              when :accepted
                transitions from: :pending, to: :accepted,
                            guard: :priority_with_room?,
                            after: :issue_accept_receipt
              when :held
                transitions from: :pending, to: :held,
                            guard: :priority_on_last_slot?,
                            after: :issue_hold_receipt
              end
            end
          end
        end
      end
    end

    APPROVE_ORDER = {
      :v1_accepted_first => %i[accepted held],
      :v2_held_first => %i[held accepted],
      :v3_unreachable_state => %i[accepted held]
    }.freeze

    # The finite, explicitly allowed event/input combinations for the given
    # event names (for example the events shared by two rule versions). Any
    # event missing from this list fails loudly instead of being silently
    # skipped or turned into a nil action.
    def self.alphabet_for(events)
      events.sort.flat_map do |event|
        case event
        when :register, :dismiss then [Action.new(event, {})]
        when :approve
          [Action.new(event, priority: false), Action.new(event, priority: true)]
        else
          raise ArgumentError, "no allowed input combination declared for event #{event.inspect}"
        end
      end
    end

    # Old archive starting points: every persisted state crossed with every
    # quota level that can exist under the cap.
    def self.start_points
      STATES.flat_map do |state|
        (0..QUOTA_CAP).map { |slots| Start.new(state, slots) }
      end
    end
  end

  Action = Struct.new(:event, :kwargs) do
    def inspect
      args = kwargs.map { |key, value| "#{key}: #{value.inspect}" }.join(', ')
      "#{event}(#{args})"
    end
    alias to_s inspect
  end

  Start = Struct.new(:state, :slots_left) do
    def inspect
      "start(state: #{state.inspect}, slots_left: #{slots_left})"
    end
    alias to_s inspect
  end
end
