module Kiba
  module Acceptance
    # Buffers rows for a single source group. Destinations used in acceptance
    # mode receive one call per accepted group, after every transform has
    # succeeded for that group. A destination which declares grouped writes gets
    # the whole array at once.
    class GroupBuffer
      def initialize(destination)
        @destination = destination
      end

      def write(row)
        rows << row
      end

      def rows
        @rows ||= []
      end

      def commit(original_row = nil)
        return if rows.empty?

        Runner.write_group(@destination, original_row, rows)
      end

      def clear
        @rows = []
      end

      def method_missing(name, *args, &block)
        if @destination.respond_to?(name)
          @destination.public_send(name, *args, &block)
        else
          super
        end
      end

      def respond_to_missing?(name, include_private = false)
        @destination.respond_to?(name, include_private) || super
      end
    end
  end
end
