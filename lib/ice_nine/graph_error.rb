# encoding: utf-8

module IceNine

  # Raised when a configuration graph cannot be sealed under the
  # publishing contract, for example when a Hash generates values
  # dynamically through a default proc.
  class GraphError < StandardError

    # The object that could not be sealed
    #
    # @return [Object]
    attr_reader :object

    # The reference path leading from a published root to the object
    #
    # @return [Array<Object>]
    attr_reader :path

    # Initialize a graph error
    #
    # @param [Object] object
    # @param [Array<Object>] path
    #
    # @api private
    def initialize(object, path)
      @object = object
      @path   = path
      super(build_message)
    end

    private

    # Build a human readable error message describing the location
    #
    # @return [String]
    #
    # @api private
    def build_message
      location = @path.map { |node| describe(node) }
      "cannot seal #{describe(@object)}: a Hash with a default proc " \
        "generates dynamic values and has no sealable references; " \
        "reached via #{location.join(' -> ')}"
    end

    # Describe an object by its class and object identity
    #
    # @param [Object] object
    #
    # @return [String]
    #
    # @api private
    def describe(object)
      "#<#{object.class}:0x#{object.__id__.to_s(16)}>"
    end

  end # GraphError
end # IceNine
