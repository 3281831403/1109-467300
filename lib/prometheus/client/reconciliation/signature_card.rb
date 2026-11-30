# encoding: UTF-8

require 'json'

module Prometheus
  module Client
    module Reconciliation
      # Independent signature cards live in their own file. They reference
      # observation ids from the sealed batch, so this parser deliberately does
      # not require the observations to be present in the card file.
      module SignatureCard
        module_function

        def load(path)
          text = begin
            File.read(path)
          rescue SystemCallError => error
            raise InputError, "cannot read #{path}: #{error.message}"
          end

          data = JSON.parse(text, decimal_class: Rational)
          parse(data, path: path)
        rescue JSON::ParserError => error
          raise InputError, "invalid JSON in #{path}: #{error.message}"
        end

        def parse(data, path: nil)
          cards =
            if data.is_a?(Hash) && data.key?("signature_cards")
              data["signature_cards"]
            else
              return EvidenceFile.parse(data, path: path, key: "evidence", kind: :signature_card)
            end

          unless cards.is_a?(Array) && !cards.empty?
            raise InputError, "#{path || "signature card"} contains no cards"
          end

          cards.map do |attrs|
            unless attrs.is_a?(Hash)
              raise InputError, "each signature card must be an object"
            end

            Evidence.new(
              id: required(attrs, "id", "signature card"),
              before: required(attrs, "before", "signature card"),
              after: required(attrs, "after", "signature card"),
              signature: attrs["signature"] || (path ? File.basename(path) : nil),
              source: path,
              kind: :signature_card,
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
