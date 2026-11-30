# encoding: UTF-8

require 'json'
require 'optparse'

module Prometheus
  module Client
    module Reconciliation
      # Offline command line front end.
      #
      #   reconciliation possible BATCH.json [LABEL ...]
      #   reconciliation verify   BATCH.json [--evidence FILE] LABEL=OBSERVATION [...]
      #   reconciliation audit    BATCH.json [--evidence FILE] [--card CARD.json ...]
      #   reconciliation explain  BATCH.json
      #
      # BATCH.json is read only; audit never rewrites it.
      class CLI
        EXIT_OK = 0
        EXIT_INCONSISTENT = 1
        EXIT_USAGE = 2
        EXIT_UNKNOWN = 3

        def self.start(argv, stdout: $stdout, stderr: $stderr)
          new(stdout: stdout, stderr: stderr).run(argv)
        end

        def initialize(stdout: $stdout, stderr: $stderr)
          @stdout = stdout
          @stderr = stderr
        end

        def run(argv)
          args = argv.dup
          command = args.shift
          case command
          when "possible"
            run_possible(args)
          when "verify"
            run_verify(args)
          when "audit"
            run_audit(args)
          when "explain"
            run_explain(args)
          when "-h", "--help", "help", nil
            @stdout.puts usage
            command.nil? ? EXIT_USAGE : EXIT_OK
          when "--version"
            @stdout.puts "prometheus-client reconciliation"
            EXIT_OK
          else
            fail_usage("unknown command #{command.inspect}")
          end
        rescue UnknownReferenceError => error
          @stderr.puts "error: #{error.message}"
          EXIT_UNKNOWN
        rescue InputError => error
          @stderr.puts "error: #{error.message}"
          EXIT_USAGE
        rescue InconsistentEvidenceError => error
          @stderr.puts "error: #{error.message}"
          EXIT_INCONSISTENT
        end

        private

        def run_possible(args)
          path = args.shift or fail_usage("possible needs a batch file")
          evidence_paths = []
          parser = OptionParser.new do |opts|
            opts.on("--evidence PATH", "additional field-confirmed ordering file") do |value|
              evidence_paths << value
            end
          end
          labels = parser.parse(args)
          document = Document.load(path)
          engine = build_engine(document, evidence_paths)
          labels = engine.labels if labels.empty?

          output = labels.each_with_object({}) do |label, acc|
            candidates = engine.possible(label)
            acc[label.to_s] = candidates.map do |candidate|
              {
                observation: candidate.observation.id,
                worker: candidate.observation.worker,
                written_at: Number.json_value(candidate.observation.written_at),
                value: Number.json_value(candidate.value),
                possible: candidate.possible,
              }
            end
          end

          emit(output)
          EXIT_OK
        end

        def run_verify(args)
          path = args.shift or fail_usage("verify needs a batch file")
          evidence_paths, pairs = parse_verify_args(args)
          fail_usage("verify needs at least one LABEL=OBSERVATION") if pairs.empty?

          selection = pairs.each_with_object({}) do |pair, acc|
            label, observation = pair.split("=", 2)
            unless observation && !label.to_s.empty? && !observation.empty?
              fail_usage("expected LABEL=OBSERVATION, got #{pair.inspect}")
            end
            fail_usage("duplicate label #{label}") if acc.key?(label)
            acc[label] = observation
          end

          document = Document.load(path)
          engine = build_engine(document, evidence_paths)
          result = engine.verify(selection)
          emit_verification(result)
          result.feasible ? EXIT_OK : EXIT_INCONSISTENT
        end

        def run_audit(args)
          path = args.shift or fail_usage("audit needs a batch file")
          evidence_paths = []
          card_paths = []
          parser = OptionParser.new do |opts|
            opts.on("--evidence PATH", "additional field-confirmed ordering file") do |value|
              evidence_paths << value
            end
            opts.on("--card PATH", "independent signature card file (repeatable)") do |value|
              card_paths << value
            end
          end
          remaining = parser.parse(args)
          fail_usage("unexpected arguments: #{remaining.join(" ")}") unless remaining.empty?

          document = Document.load(path)
          cards = document.signature_cards + card_paths.map { |card_path| load_card(card_path) }
          engine = build_engine(document, evidence_paths)
          result = engine.audit(cards, include_cards: !cards.empty?)

          output = {
            batch: path,
            base_feasible: result.base_feasible,
            base_conflict: conflict_payload(result.base_conflict),
          }
          unless cards.empty?
            output[:cards_feasible] = result.cards_feasible
            output[:card_conflict] = conflict_payload(result.card_conflict)
            output[:cards] = result.cards.map do |audit|
              {
                id: audit.card.id,
                before: audit.card.before,
                after: audit.card.after,
                signature: audit.card.signature,
                feasible: audit.feasible,
                conflict: conflict_payload(audit.conflict),
              }
            end
          end

          emit(output)
          consistent = result.base_feasible && (cards.empty? || result.cards_feasible)
          consistent ? EXIT_OK : EXIT_INCONSISTENT
        end

        def run_explain(args)
          path = args.shift or fail_usage("explain needs a batch file")
          evidence_paths = []
          parser = OptionParser.new do |opts|
            opts.on("--evidence PATH", "additional field-confirmed ordering file") do |value|
              evidence_paths << value
            end
          end
          remaining = parser.parse(args)
          fail_usage("unexpected arguments: #{remaining.join(" ")}") unless remaining.empty?

          document = Document.load(path)
          engine = build_engine(document, evidence_paths)
          conflict = engine.conflict

          emit(
            batch: path,
            feasible: conflict.empty?,
            conflict: conflict_payload(conflict),
          )
          conflict.empty? ? EXIT_OK : EXIT_INCONSISTENT
        end

        def parse_verify_args(args)
          evidence_paths = []
          pairs = []
          parser = OptionParser.new do |opts|
            opts.on("--evidence PATH", "additional field-confirmed ordering file") do |value|
              evidence_paths << value
            end
          end
          remaining = parser.parse(args)
          pairs.concat(remaining)
          [evidence_paths, pairs]
        end

        def build_engine(document, evidence_paths)
          extra = evidence_paths.flat_map do |evidence_path|
            EvidenceFile.load(evidence_path, key: "evidence", kind: :evidence)
          end
          Engine.new(
            workers: document.workers.values,
            observations: document.observations,
            evidence: document.evidence + extra,
          )
        end

        def load_card(path)
          card = SignatureCard.load(path).first
          Evidence.new(
            id: card.id,
            before: card.before,
            after: card.after,
            signature: card.signature || File.basename(path),
            source: path,
            kind: :signature_card,
          )
        end

        def emit_verification(result)
          output = {
            feasible: result.feasible,
            selection: result.selection.transform_values(&:id),
            conflict: conflict_payload(result.conflict),
          }
          if result.feasible
            output[:values] = result.selection.transform_values { |observation| Number.json_value(observation.value) }
            output[:witness] = witness_payload(result.witness)
          end
          emit(output)
        end

        def conflict_payload(constraints)
          constraints.map do |constraint|
            {
              source: constraint.source,
              kind: constraint.kind,
              constraint: constraint.to_s,
            }
          end
        end

        def witness_payload(witness)
          witness.reject { |node, _value| node == "__zero__" }
                 .transform_values { |value| Number.json_value(value) }
        end

        def emit(payload)
          @stdout.puts(JSON.pretty_generate(payload))
        end

        def usage
          <<~USAGE
            Usage:
              reconciliation possible BATCH.json [LABEL ...]
              reconciliation verify   BATCH.json [--evidence FILE] LABEL=OBSERVATION [...]
              reconciliation audit    BATCH.json [--evidence FILE] [--card CARD.json ...]
              reconciliation explain  BATCH.json

            BATCH.json holds workers (one offset range each), archived observations
            (worker clock reading and stored value), and field-confirmed ordering
            evidence. It is never modified. `--evidence` adds an ordering file,
            `--card` reads an independent signature card, and `audit` reports the
            minimal conflicting constraints only.
          USAGE
        end

        def fail_usage(message)
          @stderr.puts "error: #{message}"
          @stderr.puts usage
          raise SystemExit, EXIT_USAGE
        end
      end
    end
  end
end
