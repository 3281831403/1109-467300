module Kiba
  module Acceptance
    module Runner
      extend self

      REJECTION_THROW = :__kiba_acceptance_rejection__
      NOTHING = Object.new.freeze

      def run(control)
        configuration = Configuration.for(control)

        run_pre_processes(control)

        sources = to_instances(control.sources)
        transforms = to_instances(control.transforms, true)
        normal_definitions, rejection_definitions = split_destination_definitions(control, configuration)
        destinations = to_instances(normal_definitions)
        rejection_destinations = to_instances(rejection_definitions)

        result = Result.new
        previous_transaction = Acceptance.current
        previous_row = Acceptance.current_row
        previous_rejections = Acceptance.rejections

        begin
          Acceptance.rejections = result.rejections

          sources.each do |source|
            source.each do |original_row|
              process_group(original_row, transforms, destinations, result, configuration)
            end
          end

          process_close(transforms, destinations, result)
          result.rejections.each { |record| deliver_rejection(record, rejection_destinations) }
        ensure
          Acceptance.current = previous_transaction
          Acceptance.current_row = previous_row
          Acceptance.rejections = previous_rejections
        end

        close_destinations(destinations)
        close_destinations(rejection_destinations)
        run_post_processes(control)
        result
      end

      def process_group(original_row, transforms, destinations, result, configuration)
        transaction = Transaction.new(original_row)
        Acceptance.current = transaction
        Acceptance.current_row = original_row

        checkpoint = Checkpoint.capture(transforms)
        buffers = destinations.map { |destination| GroupBuffer.new(destination) }

        begin
          rows = []
          caught = catch(REJECTION_THROW) do
            each_output(transforms, 0, original_row) do |row|
              buffers.each { |buffer| buffer.write(row) }
              rows << row
            end
            NOTHING
          end
          if caught.is_a?(BusinessRejection) || caught.is_a?(Exception)
            raise caught
          end
        rescue Exception => error # standard:disable Lint/RescueException
          raise unless rejection?(error)

          Checkpoint.restore(transforms, checkpoint)
          notify_rollback(transforms)
          discard_buffers(buffers)

          record = RejectionRecord.new(
            original_row: original_row,
            row: triggering_row(error, Acceptance.current_row, original_row),
            error: error,
            partial_rows: rows
          )
          result.add_rejection(record)
          invoke_sync_handler(configuration, record)
          notify_global_handler(record)
          transaction
        else
          Checkpoint.accept(transforms, original_row)
          buffers.each { |buffer| buffer.commit(original_row) }
          result.add_accepted_group(original_row, rows)
          transaction
        ensure
          Acceptance.current = nil
          Acceptance.current_row = nil
        end
      end

      def each_output(transforms, index, row, &block)
        if index == transforms.length
          block.call(row)
          return
        end

        transform = transforms[index]
        previous_row = Acceptance.current_row
        Acceptance.current_row = row
        transaction = Acceptance.current
        transaction.last_row = row if transaction
        begin
          returned_row = transform.process(row) do |yielded_row|
            each_output(transforms, index + 1, yielded_row, &block)
          end
          if Acceptance.return_value_rejection?(returned_row)
            raise BusinessRejection.new(row, original_row: Acceptance.current&.original_row)
          end
          each_output(transforms, index + 1, returned_row, &block) if returned_row
        ensure
          Acceptance.current_row = previous_row
        end
      end

      # Mirrors the close ordering of the streaming runner: each transform's
      # close output flows through the downstream transforms, then the next
      # transform is closed. Accepted close output is delivered as a final
      # accepted group.
      def process_close(transforms, destinations, result)
        return if transforms.empty?

        buffers = destinations.map { |destination| GroupBuffer.new(destination) }

        close_transform_at(transforms, 0) do |row|
          buffers.each { |buffer| buffer.write(row) }
        end

        rows = buffers.flat_map(&:rows)
        buffers.each { |buffer| buffer.commit(nil) }
        buffers.each(&:clear)
        result.tail_rows.concat(rows)
        result.accepted_rows.concat(rows)
      end

      def close_transform_at(transforms, index, &block)
        transform = transforms[index]
        if transform.respond_to?(:close)
          transform.close do |row|
            each_output(transforms, index + 1, row, &block)
          end
        end

        if index + 1 < transforms.length
          close_transform_at(transforms, index + 1, &block)
        end
      end

      def close_destinations(destinations)
        destinations
          .find_all { |destination| destination.respond_to?(:close) }
          .each(&:close)
      end

      def discard_buffers(buffers)
        buffers.each(&:clear)
      end
      def notify_rollback(transforms)
        transforms.each do |transform|
          if transform.respond_to?(:rollback_acceptance)
            transform.rollback_acceptance
          elsif transform.respond_to?(:on_rollback)
            transform.on_rollback
          elsif transform.respond_to?(:rejected)
            transform.rejected
          elsif transform.respond_to?(:rollback) && !Checkpoint.supported?(transform)
            transform.rollback
          end
        end
      end

      def rejection?(error)
        Acceptance.rejection?(error)
      end

      def triggering_row(error, current_row, original_row)
        if error.respond_to?(:row) && error.row
          error.row
        elsif error.respond_to?(:rejected_row) && error.rejected_row
          error.rejected_row
        elsif error.respond_to?(:returned_row) && error.returned_row
          error.returned_row
        else
          current_row || Acceptance.current&.last_row || original_row
        end
      end

      def invoke_sync_handler(configuration, record)
        configuration.rejection_handlers.each { |handler| handler.call(record) }
      end

      def notify_global_handler(record)
        handler = Acceptance.rejection_handler
        handler.call(record) if handler
      end

      def deliver_rejection(record, destinations)
        destinations.each do |destination|
          if destination.respond_to?(:write_rejection)
            destination.write_rejection(record)
          elsif destination.respond_to?(:accept_rejection)
            destination.accept_rejection(record)
          elsif destination.respond_to?(:write_group)
            write_group(destination, record.original_row, [record])
          elsif destination.respond_to?(:write_all)
            write_all(destination, record.original_row, [record])
          elsif destination.respond_to?(:write_rows)
            write_rows(destination, record.original_row, [record])
          elsif destination.respond_to?(:accept)
            accept(destination, record.original_row, [record])
          else
            destination.write(record)
          end
        end
      end

      def write_group(destination, original_row, rows)
        if destination.respond_to?(:write_group)
          call_with_group(destination, :write_group, original_row, rows)
        elsif destination.respond_to?(:write_all)
          call_with_group(destination, :write_all, original_row, rows)
        elsif destination.respond_to?(:write_rows)
          call_with_group(destination, :write_rows, original_row, rows)
        elsif destination.respond_to?(:accept_group)
          call_with_group(destination, :accept_group, original_row, rows)
        elsif destination.respond_to?(:accept)
          call_with_group(destination, :accept, original_row, rows)
        else
          rows.each { |row| destination.write(row) }
        end
      end

      def write_all(destination, original_row, rows)
        call_with_group(destination, :write_all, original_row, rows)
      end

      def write_rows(destination, original_row, rows)
        call_with_group(destination, :write_rows, original_row, rows)
      end

      def accept(destination, original_row, rows)
        call_with_group(destination, :accept, original_row, rows)
      end

      def call_with_group(destination, method, original_row, rows)
        if accepts_two_arguments?(destination.method(method))
          destination.public_send(method, original_row, rows)
        else
          destination.public_send(method, rows)
        end
      end

      def accepts_two_arguments?(method)
        method.arity == 2 || method.arity < 0 || method.parameters.any? { |kind, _| kind == :rest }
      end

      def split_destination_definitions(control, configuration)
        rejection_definitions = []
        normal_definitions = []

        control.destinations.each do |definition|
          if rejection_definition?(definition)
            rejection_definitions << definition
          else
            normal_definitions << definition
          end
        end

        if control.respond_to?(:rejection_destinations)
          rejection_definitions.concat(control.rejection_destinations)
        end

        Array(configuration.rejection_destinations).each do |destination|
          case destination
          when Hash
            rejection_definitions << destination if definition_hash?(destination)
          when Class
            rejection_definitions << {klass: destination, args: []}
          else
            rejection_definitions << {instance: destination}
          end
        end

        [normal_definitions, rejection_definitions]
      end

      def definition_hash?(value)
        value.is_a?(Hash) && value.key?(:klass)
      end

      def rejection_definition?(definition)
        return false unless definition.respond_to?(:[])
        role = definition[:role] || definition[:acceptance] || definition[:kind]
        role == :rejection || role == :rejections || role == :returned ||
          definition[:rejection] || definition[:rejections] ||
          definition[:returned]
      end

      def to_instances(definitions, allow_block = false, allow_class = true)
        definitions.map do |definition|
          if definition.respond_to?(:[]) && definition[:instance]
            definition[:instance]
          else
            to_instance(
              *definition.values_at(:klass, :args, :block),
              allow_block, allow_class
            )
          end
        end
      end

      def to_instance(klass, args, block, allow_block, allow_class)
        if klass && block
          fail "Class and block form cannot be used together at the moment"
        elsif klass
          fail "Class form is not allowed here" unless allow_class
          if klass.respond_to?(:new)
            klass.new(*args)
          elsif args.nil? || (args.respond_to?(:empty?) && args.empty?)
            klass
          else
            fail "Component instance cannot take initialization parameters"
          end
        elsif block
          fail "Block form is not allowed here" unless allow_block
          StreamingRunner::AliasingProc.new(&block)
        else
          fail "Nil parameters not allowed here"
        end
      end

      def run_pre_processes(control)
        to_instances(control.pre_processes, true, false).each(&:call)
      end

      def run_post_processes(control)
        to_instances(control.post_processes, true, false).each(&:call)
      end
    end
  end

  AcceptanceRunner = Acceptance::Runner
  TransactionalRunner = Acceptance::Runner
  WholeOrderRunner = Acceptance::Runner
  AtomicRunner = Acceptance::Runner
  OrderAcceptanceRunner = Acceptance::Runner
  Result = Acceptance::Result
  AcceptanceResult = Acceptance::Result
end
