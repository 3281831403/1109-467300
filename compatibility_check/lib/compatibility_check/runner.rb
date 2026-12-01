# frozen_string_literal: true

module CompatibilityCheck
  # Immutable picture of an inbox object used as a BFS node.
  Snapshot = Struct.new(:state, :slots_left, :receipts) do
    def key
      [state, slots_left, receipts]
    end
  end

  # What one real event call produced, observed through AASM itself:
  # the boolean acceptance, the landed state, the remaining quota and the
  # receipt log written by the transition callbacks.
  Observation = Struct.new(:action, :accepted, :state, :slots_left, :receipts, :error) do
    def snapshot
      Snapshot.new(state, slots_left, receipts.dup)
    end

    def compatible?(other)
      accepted == other.accepted &&
        state == other.state &&
        slots_left == other.slots_left &&
        receipts == other.receipts &&
        error == other.error
    end
  end

  # Drives one rule version through the genuine AASM event methods. Every
  # comparison therefore uses AASM's own guard evaluation, transition
  # selection (definition order) and transition callbacks as evidence.
  class Runner
    attr_reader :version

    def initialize(version)
      @version = version
      @klass = IntakeRules.build(version)
    end

    def defined_events
      @klass.aasm.state_machine.events.keys.sort
    end

    def states
      @klass.aasm.states.map(&:name)
    end

    def start_snapshot(start_point)
      Snapshot.new(start_point.state, start_point.slots_left, [])
    end

    # Restore an old-archive object without firing enter callbacks, exactly
    # like loading a persisted row: state column plus remaining quota.
    def restore(snapshot)
      object = @klass.new
      object.bootstrap(slots_left: snapshot.slots_left)
      object.aasm.current_state = snapshot.state
      object.receipts.replace(snapshot.receipts)
      object
    end

    def step(snapshot, action)
      object = restore(snapshot)
      accepted = object.public_send(action.event, **action.kwargs)
      build_observation(action, accepted, object)
    rescue StandardError => e
      failed_observation(snapshot, action, e)
    end

    # Isolated transition test: ask AASM directly whether one named target
    # state is permitted, without consuming a slot or changing state.
    def may_transition_to?(snapshot, action, target_state)
      object = restore(snapshot)
      object.public_send(:"may_#{action.event}?", target_state, **action.kwargs)
    end

    def replay(start_point, actions)
      snapshot = start_snapshot(start_point)
      actions.map do |action|
        observation = step(snapshot, action)
        snapshot = observation.snapshot
        observation
      end
    end

    private

    def build_observation(action, accepted, object)
      Observation.new(
        action,
        accepted == true,
        object.aasm.current_state,
        object.slots_left,
        object.receipts.dup,
        nil
      )
    end

    def failed_observation(snapshot, action, error)
      Observation.new(
        action,
        :error,
        snapshot.state,
        snapshot.slots_left,
        snapshot.receipts.dup,
        "#{error.class}: #{error.message}"
      )
    end
  end
end
