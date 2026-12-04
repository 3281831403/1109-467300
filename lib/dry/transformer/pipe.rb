# frozen_string_literal: true

module Dry
  module Transformer
    # Pipe class for defining transprocs with a class DSL.
    #
    # @example
    #   require 'anima'
    #   require 'dry/transformer/all'
    #
    #   class User
    #     include Anima.new(:name, :address)
    #   end
    #
    #   class Address
    #     include Anima.new(:city, :street, :zipcode)
    #   end
    #
    #   class UsersMapper < Dry::Transformer::Pipe
    #     map_array do
    #       symbolize_keys
    #       rename_keys user_name: :name
    #       nest :address, %i(city street zipcode)
    #       map_value :address do
    #         constructor_inject Address
    #       end
    #       constructor_inject User
    #     end
    #   end
    #
    #   UsersMapper.new.call(
    #     [
    #       { 'user_name' => 'Jane',
    #         'city' => 'NYC',
    #         'street' => 'Street 1',
    #         'zipcode' => '123'
    #       }
    #     ]
    #   )
    #   # => [
    #     #<User
    #       name="Jane"
    #       address=#<Address city="NYC" street="Street 1" zipcode="123">>
    #   ]
    #
    # @api public
    class Pipe
      extend ClassInterface

      attr_reader :transproc

      # The pure-conversion run (cache and event log) of the most recent
      # {#call}.
      #
      # @return [Dry::Transformer::Pure::Run, nil]
      #
      # @api public
      attr_reader :last_pure_run

      # Execute the transformation pipeline with the given input.
      #
      # @example
      #
      #   class SymbolizeKeys < Dry::Transformer
      #     symbolize_keys
      #   end
      #
      #   SymbolizeKeys.new.call('name' => 'Jane')
      #   # => {:name=>"Jane"}
      #
      # @param [mixed] input The input to pass to the pipeline. A symbol-keyed
      #   hash passed as a bare `key: value` argument is accepted as the input,
      #   matching the classic `call(input)` convention.
      # @param [Pure::Recorder, #record, nil] recorder Optional recorder
      #   receiving every pure-conversion and recorded function event
      #
      # @return [mixed] output The output returned from the pipeline
      #
      # @api public
      def call(input = nil, recorder: nil, **options)
        input = options if input.nil? && !options.empty?

        run = Pure::Run.new(recorder: recorder)
        @last_pure_run = run
        Pure.with_run(run) { transproc.call(input) }
      end
      alias_method :[], :call
    end
  end
end
