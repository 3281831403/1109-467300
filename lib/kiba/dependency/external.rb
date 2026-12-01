module Kiba
  module Dependency
    # A token produced outside the Kiba line, for example a factory's revised
    # range table. Delivering it satisfies dependents. Closing it declares the
    # batch will not send it anymore.
    class External
      attr_reader :name, :value

      def initialize(name)
        @name = name
        @state = :unknown
        @value = nil
      end

      def deliver(value = true)
        @state = :available
        @value = value
        self
      end
      alias_method :provide, :deliver
      alias_method :fulfill, :deliver

      def close
        @state = :unavailable if unknown?
        self
      end
      alias_method :finish, :close
      alias_method :declare_finished, :close

      def available?
        state == :available
      end

      def unavailable?
        state == :unavailable
      end

      def unknown?
        state == :unknown
      end

      def state
        @state
      end

      def to_h
        {name: name, state: state, value: value}
      end
    end
  end
end
