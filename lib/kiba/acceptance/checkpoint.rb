module Kiba
  module Acceptance
    module Checkpoint
      CAPTURE_METHODS = %i[
        checkpoint snapshot save_state capture_state state acceptance_state
        get_state savepoint begin_acceptance begin_transaction start_acceptance
        before_accept acceptance_begin
      ].freeze

      RESTORE_METHODS = %i[
        restore rollback restore_state apply_state set_state load_state rewind
        rollback_to abort abort_acceptance rollback_acceptance revert undo
        discard reset_acceptance_state acceptance_rollback
      ].freeze

      ACCEPT_METHODS = %i[
        accept_acceptance commit_acceptance on_accept accepted acceptance_commit
        commit_state confirm_acceptance finish_acceptance
      ].freeze

      module_function

      def supported?(component)
        !pair_for(component).nil?
      end

      def capture(components)
        components.each_with_object([]) do |component, captured|
          if (pair = pair_for(component))
            captured << [component, component.public_send(pair[0]), :hook]
          else
            state = automatic_state(component)
            captured << [component, state, :automatic] unless state.nil?
          end
        end
      end

      def restore(components, captured)
        captured.reverse_each do |component, state, kind|
          if kind == :hook
            pair = pair_for(component)
            component.public_send(pair[1], state) if pair
          else
            restore_automatic_state(component, state)
          end
        end
      end

      def accept(components, original_row = nil)
        components.each do |component|
          method = ACCEPT_METHODS.find { |name| component.respond_to?(name) }
          next unless method

          if accepts_original_row?(component.method(method))
            component.public_send(method, original_row)
          else
            component.public_send(method)
          end
        end
      end

      def accepts_original_row?(method)
        parameters = method.parameters
        parameters.any? { |kind, _| kind == :req || kind == :opt } ||
          parameters.any? { |kind, _| kind == :rest }
      end

      def capture_component(component)
        pair = pair_for(component)
        return unless pair

        [pair[0], component.public_send(pair[0])]
      end

      def restore_component(component, capture)
        kind, state = capture
        component.public_send(kind, state)
      end

      def pair_for(component)
        capture = CAPTURE_METHODS.find { |name| component.respond_to?(name) }
        return unless capture

        restore = RESTORE_METHODS.find { |name| component.respond_to?(name) }
        return unless restore

        [capture, restore]
      end

      def automatic_state(component)
        return unless component.instance_variables.any?

        component.instance_variables.each_with_object({}) do |name, state|
          state[name] = safe_copy(component.instance_variable_get(name))
        end
      end

      def restore_automatic_state(component, state)
        state.each do |name, value|
          current = component.instance_variable_get(name)

          if current.is_a?(Array) && value.is_a?(Array)
            current.replace(value)
          elsif current.is_a?(Hash) && value.is_a?(Hash)
            current.clear
            current.update(value)
          elsif current.is_a?(String) && value.is_a?(String)
            current.replace(value)
          else
            component.instance_variable_set(name, value)
          end
        end
      end

      def safe_copy(value)
        case value
        when NilClass, TrueClass, FalseClass, Numeric, Symbol
          value
        when String
          value.dup
        when Array
          value.map { |item| safe_copy(item) }
        when Hash
          value.each_with_object({}) do |(key, item), copy|
            copy[safe_copy(key)] = safe_copy(item)
          end
        else
          begin
            Marshal.load(Marshal.dump(value))
          rescue TypeError
            value
          end
        end
      end

      def deep_copy(value)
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
