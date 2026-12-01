require "kiba/acceptance"
require "kiba/acceptance/configuration"
require "kiba/acceptance/checkpoint"
require "kiba/acceptance/group_buffer"
require "kiba/acceptance/result"
require "kiba/acceptance/runner"

module Kiba
  module Acceptance
    # Helpers which components can include to get checkpoint/restore support
    # for an instance variable named @acceptance_state.
    module Component
      def checkpoint
        @acceptance_state
      end

      def restore(state)
        @acceptance_state = deep_copy_acceptance_state(state)
      end

      def save_state
        @acceptance_state
      end

      def restore_state(state)
        @acceptance_state = deep_copy_acceptance_state(state)
      end

      def reset_acceptance_state
        # subclasses may override
      end

      private

      def deep_copy_acceptance_state(value)
        Marshal.load(Marshal.dump(value))
      rescue TypeError
        begin
          value.dup
        rescue TypeError
          value
        end
      end
    end
  end
end
