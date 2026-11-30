# encoding: UTF-8

require 'json'

module Prometheus
  module Client
    module Reconciliation
      # Standalone files containing only orderings, such as field-confirmed
      # evidence or independent signature cards. Observation references are
      # resolved against the batch by the Engine, so these files never need to
      # repeat the archived observations.
      module EvidenceFile
        module_function

        def load(path, key: "evidence", kind: :evidence)
          text = begin
            File.read(path)
          rescue SystemCallError => error
            raise InputError, "cannot read #{path}: #{error.message}"
          end

          data = JSON.parse(text, decimal_class: Rational)
          parse(data, path: path, key: key, kind: kind)
        rescue JSON::ParserError => error
          raise InputError, "invalid JSON in #{path}: #{error.message}"
        end

        def parse(data, path: nil, key: "evidence", kind: :evidence)
          items =
            if data.is_a?(Hash) && data.key?(key)
              data[key]
            elsif data.is_a?(Hash) && data.key?("before") && data.key?("after")
              [data]
            else
              raise InputError, "#{path || key} must contain an #{key.inspect} array"
            end

          unless items.is_a?(Array) && !items.empty?
            raise InputError, "#{path || key} contains no orderings"
          end

          items.map do |attrs|
            unless attrs.is_a?(Hash)
              raise InputError, "each ordering must be an object"
            end

            Evidence.new(
              id: required(attrs, "id", "ordering"),
              before: required(attrs, "before", "ordering"),
              after: required(attrs, "after", "ordering"),
              signature: attrs["signature"] || (path ? File.basename(path) : nil),
              source: path,
              kind: kind,
            )
          end
        end

        def required(attrs, key, what)
          value = attrs[key]
          raise InputError, "#{what} needs #{key.inspect}" if value.nil? || value.to_s.strip.empty?

          value
        end
      end
    end
  end
end
