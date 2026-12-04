# frozen_string_literal: true

require "json"

module RDF
  module Reconciliation
    ##
    # Loads the realistic monitoring batch pack: N-Quads/N-Triples named-graph
    # files into an {RDF::Repository} and JSONL occurrence audit records into a
    # {Ledger}.
    class BatchLoader
      ##
      # Reads a JSONL file into an array of string-keyed hashes.
      #
      # @param path [String]
      # @return [Array<Hash>]
      def self.load_jsonl(path)
        File.readlines(path, chomp: true).filter_map do |line|
          line = line.strip
          next if line.empty? || line.start_with?("#")

          JSON.parse(line)
        end
      end

      def self.load_json(path)
        JSON.parse(File.read(path))
      end

      ##
      # Loads RDF graph files (`.nq`/`.nt`/`.ttl` when the reader is available)
      # into the repository.
      #
      # @param repository [RDF::Repository]
      # @param paths [Array<String>]
      # @return [Integer] number of statements loaded
      def self.load_graph_files!(repository, paths)
        count_before = repository.count
        Array(paths).each do |path|
          format =
            case File.extname(path).downcase
            when ".nq" then :nquads
            when ".nt" then :ntriples
            when ".ttl" then :turtle
            end
          if format == :turtle
            require "rdf/turtle" unless defined?(RDF::Turtle)
          end
          repository.load(path, format: format) if format
        end
        repository.count - count_before
      end

      ##
      # Loads every supported graph file in a directory.
      #
      # @param repository [RDF::Repository]
      # @param directory [String]
      # @return [Integer]
      def self.load_graph_directory!(repository, directory)
        files = Dir.children(directory).sort
                  .map { |name| File.join(directory, name) }
                  .select { |path| File.file?(path) && %w[.nq .nt .ttl].include?(File.extname(path).downcase) }
        load_graph_files!(repository, files)
      end
    end

    ##
    # A loaded realistic batch pack with repository, ledger, graph registry
    # and the optional tiny delta batch.
    class FixturePack
      attr_reader :root, :repository, :ledger, :registry,
                  :initial_records, :delta, :group_config

      def initialize(root)
        @root = File.expand_path(root)
        @repository = RDF::Repository.new
        graph_dir = File.join(@root, "graphs")
        BatchLoader.load_graph_directory!(@repository, graph_dir) if Dir.exist?(graph_dir)

        @ledger = Ledger.new
        occurrences_path = File.join(@root, "occurrences.jsonl")
        @initial_records = File.exist?(occurrences_path) ? BatchLoader.load_jsonl(occurrences_path) : []
        @ledger.import_records(@initial_records)

        delta_path = File.join(@root, "delta-v2.json")
        @delta = File.exist?(delta_path) ? BatchLoader.load_json(delta_path) : nil

        @group_config = File.exist?(File.join(@root, "graph_groups.json")) ?
          BatchLoader.load_json(File.join(@root, "graph_groups.json")) : { "groups" => [] }
        @registry = GraphRegistry.new
        @group_config["groups"].each do |config|
          @registry.register(
            config["name"],
            graphs: config["graphs"],
            classification: (config["classification"] || "included").to_sym,
            description: config["description"]
          )
        end
      end

      ##
      # Applies the tiny-change delta batch to the ledger (and optionally
      # loads delta graph files).
      #
      # @param load_delta_graphs [Boolean]
      # @return [Array<String>] affected occurrence ids
      def apply_delta!(load_delta_graphs: true)
        return [] unless @delta

        if load_delta_graphs && @delta["graph_files"]
          paths = @delta["graph_files"].map do |name|
            name.include?("/") ? File.join(@root, name) : File.join(@root, "graphs", name)
          end
          BatchLoader.load_graph_files!(@repository, paths)
        end
        @ledger.apply_delta(@delta)
      end

      ##
      # Builds a report service bound to this pack.
      #
      # @return [ReportService]
      def service
        ReportService.new(ledger: @ledger, registry: @registry, repository: @repository)
      end
    end
  end
end
