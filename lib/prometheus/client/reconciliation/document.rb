# encoding: UTF-8

require 'json'

module Prometheus
  module Client
    module Reconciliation
      # The offline evidence file:
      #
      #   {
      #     "workers": { "A": {"offset_min": "0", "offset_max": "4"}, ... },
      #     "observations": [
      #       {"id": "jia-A", "label": "jia", "worker": "A",
      #        "written_at": "10", "value": "5"},
      #       ...
      #     ],
      #     "evidence": [
      #       {"id": "e1", "before": "jia-B", "after": "jia-A"},
      #       ...
      #     ]
      #   }
      #
      # A "signature_cards" array may also appear for independent signed cards
      # inspected with the batch. They are only combined in memory; the file is
      # never rewritten.
      class Document
        attr_reader :workers, :observations, :evidence, :signature_cards, :path

        def self.parse(text, path: nil)
          data = JSON.parse(text, decimal_class: Rational)
          new(data, path: path)
        rescue JSON::ParserError => error
          raise InputError, "invalid JSON#{path ? " in #{path}" : ""}: #{error.message}"
        end

        def self.load(path)
          text = begin
            File.read(path)
          rescue SystemCallError => error
            raise InputError, "cannot read #{path}: #{error.message}"
          end
          parse(text, path: path)
        end

        def initialize(data, path: nil)
          unless data.is_a?(Hash)
            raise InputError, "top-level JSON value must be an object"
          end

          @path = path
          @workers = parse_workers(fetch(data, "workers", {}))
          @observations = parse_observations(fetch(data, "observations", []))
          @evidence = parse_evidence(fetch(data, "evidence", []))
          @signature_cards = parse_evidence(fetch(data, "signature_cards", []), default_kind: :signature_card)

          validate!
        end

        def observation(id)
          @observation_index.fetch(id.to_s) do
            raise UnknownReferenceError, "unknown observation #{id.inspect}"
          end
        end

        def worker(name)
          @workers.fetch(name.to_s) do
            raise UnknownReferenceError, "unknown worker #{name.inspect}"
          end
        end

        def labels
          @observations.map(&:label).uniq
        end

        def to_h
          {
            workers: workers.transform_values(&:to_h),
            observations: observations.map(&:to_h),
            evidence: evidence.map(&:to_h),
          }
        end

        private

        def fetch(data, key, default)
          return default unless data.key?(key)

          data[key]
        end

        def parse_workers(raw)
          unless raw.is_a?(Hash)
            raise InputError, "workers must be an object keyed by worker name"
          end

          raw.each_with_object({}) do |(name, attrs), acc|
            unless attrs.is_a?(Hash)
              raise InputError, "worker #{name.inspect} must be an object"
            end

            min = attrs["offset_min"]
            max = attrs["offset_max"]
            raise InputError, "worker #{name.inspect} needs offset_min" if min.nil?
            raise InputError, "worker #{name.inspect} needs offset_max" if max.nil?

            worker = Worker.new(name: name, offset_min: min, offset_max: max)
            if worker.offset_min > worker.offset_max
              raise InputError, "worker #{worker.name} offset_min exceeds offset_max"
            end
            if acc.key?(worker.name)
              raise InputError, "duplicate worker #{worker.name.inspect}"
            end

            acc[worker.name] = worker
          end
        end

        def parse_observations(raw)
          unless raw.is_a?(Array)
            raise InputError, "observations must be an array"
          end

          raw.map do |attrs|
            unless attrs.is_a?(Hash)
              raise InputError, "each observation must be an object"
            end

            Observation.new(
              id: required(attrs, "id", "observation"),
              label: required(attrs, "label", "observation"),
              worker: required(attrs, "worker", "observation"),
              written_at: required(attrs, "written_at", "observation"),
              value: attrs.key?("value") ? attrs["value"] : nil,
              source: attrs["source"],
            )
          end
        end

        def parse_evidence(raw, default_kind: :evidence)
          unless raw.is_a?(Array)
            raise InputError, "evidence must be an array"
          end

          raw.map do |attrs|
            unless attrs.is_a?(Hash)
              raise InputError, "each evidence item must be an object"
            end

            Evidence.new(
              id: required(attrs, "id", "evidence"),
              before: required(attrs, "before", "evidence"),
              after: required(attrs, "after", "evidence"),
              signature: attrs["signature"],
              source: attrs["source"],
              kind: (attrs["kind"] || default_kind).to_sym,
            )
          end
        end

        def required(attrs, key, what)
          value = attrs[key]
          raise InputError, "#{what} needs #{key.inspect}" if value.nil? || value.to_s.strip.empty?

          value
        end

        def validate!
          ids = @observations.map(&:id)
          duplicate_ids = ids.tally.select { |_id, count| count > 1 }.keys
          unless duplicate_ids.empty?
            raise InputError, "duplicate observation id(s): #{duplicate_ids.join(", ")}"
          end

          @observation_index = @observations.each_with_object({}) do |observation, acc|
            acc[observation.id] = observation
          end

          labels_by_observation = {}
          @observations.each do |observation|
            worker(observation.worker)
            if labels_by_observation.key?(observation.id)
              raise InputError, "duplicate observation id #{observation.id}"
            end
            labels_by_observation[observation.id] = observation.label
          end

          evidence_ids = (@evidence + @signature_cards).map(&:id)
          duplicate_evidence_ids = evidence_ids.tally.select { |_id, count| count > 1 }.keys
          unless duplicate_evidence_ids.empty?
            raise InputError, "duplicate evidence id(s): #{duplicate_evidence_ids.join(", ")}"
          end

          (@evidence + @signature_cards).each do |item|
            observation(item.before)
            observation(item.after)
          end

          @evidence.group_by(&:id).each_value do |items|
            next if items.size == 1
            raise InputError, "duplicate evidence id #{items.first.id}"
          end
        end
      end
    end
  end
end
