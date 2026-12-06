# encoding: utf-8

require 'ice_nine/graph_error'
require 'ice_nine/graph/references'
require 'ice_nine/graph/publisher'

module IceNine

  # Build read-only publications of mutable configuration graphs
  module Graph

    # Publish several roots together as one sealed handoff
    #
    # The roots and every instance reachable from them stay writable;
    # each published result is a deeply frozen graph that preserves the
    # aliasing and cycles of the originals. Already frozen islands are
    # reused by identity. If any root cannot be sealed nothing is
    # frozen and a {GraphError} is raised.
    #
    # @example
    #   published_a, published_b = IceNine::Graph.publish(config_a, config_b)
    #
    # @param [Array<Object>] roots
    #
    # @return [Array<Object>] frozen publications aligned with roots
    #
    # @raise [GraphError] if a graph cannot be sealed
    #
    # @api public
    def self.publish(*roots)
      Publisher.new(roots).call
    end

  end # Graph
end # IceNine
