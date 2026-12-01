module Kiba
  module Dependency
    # A normal Kiba source that yields only the rows the scheduler legally
    # released. Configure the scheduler first, then use:
    #
    #   source Kiba::Dependency::KibaSource, scheduler
    #
    # The source runs the scheduler once and yields newly released payloads in
    # delivery order. Optional filtering by factory is available through
    # `only:`.
    class KibaSource
      def initialize(scheduler, only: nil)
        @scheduler = scheduler
        @only = only
        @yielded = 0
      end

      def each
        receipt = @scheduler.run
        entries = receipt.delivered
        entries = entries.drop(@yielded)
        @yielded += entries.size

        entries.each do |entry|
          next if @only && !Array(@only).include?(entry[:track])
          yield entry[:payload] unless entry[:payload].nil?
        end
      end
    end
  end
end
