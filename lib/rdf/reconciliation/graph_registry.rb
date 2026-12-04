# frozen_string_literal: true

module RDF
  module Reconciliation
    ##
    # A named set of named graphs that a report queries together as one 图组.
    #
    # `classification` is `:included` for graph groups in the billing scope
    # (production/site readings) and `:excluded` for groups that must be
    # reconciled but never billed (calibration, quarantine, test graphs).
    class GraphGroup
      INCLUDED = :included
      EXCLUDED = :excluded

      attr_reader :name, :graphs, :classification, :description

      def initialize(name:, graphs:, classification: INCLUDED, description: nil)
        unless [INCLUDED, EXCLUDED].include?(classification.to_sym)
          raise ArgumentError, "classification must be :included or :excluded"
        end

        @name = name.to_s
        @graphs = Array(graphs).map { |graph| RDF::URI(graph) }.freeze
        @graph_keys = @graphs.map(&:to_s).to_set.freeze
        @classification = classification.to_sym
        @description = description
        freeze
      end

      def included?
        @classification == INCLUDED
      end

      def excluded?
        @classification == EXCLUDED
      end

      def include_graph?(graph)
        @graph_keys.include?(RDF::URI(graph).to_s)
      end

      def to_h
        {
          name: @name,
          classification: @classification.to_s,
          description: @description,
          graphs: @graphs.map(&:to_s)
        }
      end
    end

    ##
    # Registry of graph groups and their classifications.
    class GraphRegistry
      def initialize
        @groups = {}
        @graph_index = {}
      end

      ##
      # @param name [String]
      # @param graphs [Array<String, RDF::URI>]
      # @param classification [Symbol] `:included` (default) or `:excluded`
      # @return [GraphGroup]
      def register(name, graphs:, classification: GraphGroup::INCLUDED, description: nil)
        group = GraphGroup.new(name: name, graphs: graphs, classification: classification,
                              description: description)
        @groups[group.name] = group
        group.graphs.each do |graph|
          @graph_index[graph.to_s] = group
        end
        group
      end

      def group(name)
        @groups[name.to_s] || raise(UnknownGraphGroupError, "unknown graph group #{name.inspect}")
      end

      def groups(names = nil)
        return @groups.values unless names

        Array(names).map { |name| group(name) }
      end

      def included_groups(names = nil)
        groups(names).select(&:included?)
      end

      def excluded_groups(names = nil)
        groups(names).select(&:excluded?)
      end

      def classification_for(graph)
        @graph_index[RDF::URI(graph).to_s]&.classification
      end

      ##
      # All graph URIs covered by the named groups.
      #
      # @param names [Array<String>, nil]
      # @return [Set<String>]
      def graph_scope(names = nil)
        groups(names).flat_map { |g| g.graphs.map(&:to_s) }.to_set
      end

      def to_h
        @groups.values.map(&:to_h)
      end
    end

    class UnknownGraphGroupError < StandardError; end

    ##
    # Decides whether an occurrence belongs to the included billing view and
    # records why it otherwise lands in the excluded reconciliation view.
    #
    # Default policy accepts every finite numeric quantity family supported by
    # {ValueKey}. A report may restrict the type channel, for example to the
    # exact fixed-point families (`xsd:integer`, `xsd:decimal`); a same-number
    # type revision to `xsd:double` then moves the occurrence from the
    # included range to the excluded range with `:datatype_out_of_scope`.
    class SelectionPolicy
      REASONS = %i[
        revoked graph_group_excluded datatype_out_of_scope
        non_numeric_term invalid_quantity
      ].freeze

      attr_reader :allowed_local_names, :numeric_only

      ##
      # @param allowed_datatypes [Array<String, RDF::URI, nil>] datatype URIs or
      #   XML Schema local names that are in scope; `nil` means all supported
      #   quantity families.
      # @param numeric_only [Boolean] reject non-numeric terms
      def initialize(allowed_datatypes: nil, numeric_only: true)
        @allowed_local_names =
          if allowed_datatypes.nil?
            nil
          else
            Array(allowed_datatypes).map do |datatype|
              datatype.is_a?(RDF::URI) ? datatype.to_s.split(%r{[#/]}).last : datatype.to_s
            end.to_set
          end
        @numeric_only = numeric_only
        freeze
      end

      ##
      # Returns `nil` when the occurrence is included, otherwise a reason
      # symbol from {REASONS}.
      #
      # @param occurrence [Occurrence]
      # @param graph_classification [Symbol, nil]
      # @return [Symbol, nil]
      def exclusion_reason(occurrence, graph_classification)
        return :revoked if occurrence.revoked?
        return :graph_group_excluded if graph_classification == GraphGroup::EXCLUDED

        local_name = occurrence.term.datatype ? occurrence.term.datatype.to_s.split(%r{[#/]}).last : nil
        supported = ValueKey::EXACT_FAMILY_LOCAL_NAMES.include?(local_name) ||
                    ValueKey::BINARY_FAMILY_LOCAL_NAMES.include?(local_name)

        if !supported
          return :non_numeric_term if @numeric_only
        elsif @allowed_local_names && !@allowed_local_names.include?(local_name)
          return :datatype_out_of_scope
        end

        ValueKey.for_term(occurrence.term)
        nil
      rescue UnsupportedQuantityType
        :non_numeric_term
      rescue InvalidQuantityLexical
        :invalid_quantity
      end

      ##
      # Default policy covering integer/decimal exact values and double/float
      # exact binary values on the common basis.
      #
      # @return [SelectionPolicy]
      def self.default
        new
      end

      ##
      # Fixed-point-only channel: `xsd:integer` and `xsd:decimal` by exact
      # mathematical value.
      #
      # @return [SelectionPolicy]
      def self.fixed_point
        new(allowed_datatypes: %w[integer decimal])
      end
    end
  end
end
