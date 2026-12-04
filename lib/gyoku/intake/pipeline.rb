require_relative "contract"
require_relative "reader"
require_relative "provenance"
require_relative "manifest"

module Gyoku
  module Intake
    module_function

    # Runs the optional contract-aware export for one legacy Ruby document.
    #
    # Returns a Result carrying the exact XML Gyoku produced (+result.xml+) and
    # the queryable intake Manifest (+result.manifest+). The legacy
    # +Gyoku.xml+ path is never modified and keeps working without a contract.
    #
    # Options:
    #   version:       original upstream version/source label for this document
    #   xml_options:   options forwarded to Gyoku.xml (key converters, ...)
    #   selections:    explicit approved choices for duplicate/conflict cases,
    #                  keyed by node path and then identity ([uri, local]) or
    #                  published field name, values are evidence id / qname / raw value
    def run(document, contracts, version: nil, xml_options: {}, selections: nil)
      contract_set = ContractSet.wrap(contracts)
      source_version = version || contract_set.contracts.first&.version || "default"
      gyoku_options = xml_options || {}

      xml = Gyoku::Hash.to_xml(document.dup, gyoku_options)
      read_doc = XmlReader.read(xml)
      trace = ProvenanceTracer.trace(document, gyoku_options)

      builder = ManifestBuilder.new(
        source_version: source_version,
        contract_versions: contract_set.contracts.map(&:version),
        contracts: contract_set.contracts,
        selections: selections || {},
        read_doc: read_doc,
        trace: trace
      )
      manifest = builder.build(xml)
      Result.new(xml: xml, manifest: manifest, source_version: source_version)
    end

    # Runs several source deliveries (each a Hash with :hash/:contract/:version/
    # :selections/:xml_options) and combines their manifests into a Batch that
    # can be queried by node and by original version.
    def batch(deliveries)
      results = Array(deliveries).map do |delivery|
        delivery = delivery.transform_keys(&:to_sym) if delivery.is_a?(::Hash)
        run(
          delivery[:hash] || delivery[:document],
          delivery[:contract] || delivery[:contracts],
          version: delivery[:version] || delivery[:source],
          xml_options: delivery[:xml_options] || delivery[:options] || {},
          selections: delivery[:selections]
        )
      end
      Batch.new(results)
    end

    # Aliases for the optional contract-aware entry point.
    def ingest(document, contracts, **options)
      run(document, contracts, **options)
    end

    def export(document, contracts, **options)
      run(document, contracts, **options)
    end

    # Builds the manifest from the read XML and the Ruby provenance trace.
    class ManifestBuilder
      LAYER_RANK = { at: 2, attributes_bang: 1, reader: 0, namespace_declaration: 0 }.freeze

      def initialize(source_version:, contract_versions:, contracts:, selections:,
                     read_doc:, trace:)
        @source_version = source_version
        @contract_versions = contract_versions
        @contracts = contracts
        @selections = selections
        @read_doc = read_doc
        @trace = trace
        @evidence_counter = 0
        @evidence_by_id = {}
      end

      def build(xml)
        nodes = @read_doc.nodes.map { |read_node| build_node(read_node) }
        Manifest.new(
          source_version: @source_version,
          contract_versions: @contract_versions,
          xml: xml,
          nodes: nodes,
          reader_engine: @read_doc.engine
        )
      end

      private

      def build_node(read_node)
        trace_node = @trace.node(read_node.path)
        layer_by_qname = trace_node ? trace_node.emitted_attrs.to_h { |attr| [attr.qname, attr.layer] } : {}

        evidence = build_evidence(read_node, layer_by_qname)
        evidence.concat(build_suppressed_evidence(read_node, trace_node))
        evidence.each { |ev| @evidence_by_id[ev.id] = ev }
        link_suppressed_overrides(evidence)

        node_selections = selections_for_node(read_node)
        resolution = resolve_identities(read_node, evidence, node_selections)

        node_id = "#{@source_version}#{read_node.path}"
        base = {
          node_id: node_id,
          path: read_node.path,
          parent_path: read_node.parent_path,
          element: read_node.qname,
          source_version: @source_version,
          evidence: evidence,
          namespace_bindings: stringify_bindings(read_node.bindings),
          reader_engine: @read_doc.engine
        }

        if resolution[:rejected]
          return NodeRecord.new(
            **base,
            status: :rejected,
            reason: resolution[:reason],
            issues: [rejection_issue(resolution)]
          )
        end

        effective = resolution[:effective]
        overrides = resolution[:overrides]
        column_results = map_columns(read_node, effective)
        fields = aggregate_fields(column_results, node_selections)

        NodeRecord.new(
          **base,
          status: :accepted,
          column_results: column_results,
          fields: fields,
          overrides: overrides
        )
      end

      def build_evidence(read_node, layer_by_qname)
        read_node.attributes.map do |attr|
          id = next_evidence_id
          if attr.declaration?
            Evidence.new(
              id: id, source_version: @source_version, node_path: read_node.path,
              kind: :namespace_declaration, qname: attr.qname, prefix: attr.prefix,
              namespace_uri: attr.namespace_uri, raw_value: attr.value,
              layer: :namespace_declaration, emitted: true, position: attr.position,
              declaration: true
            )
          else
            layer = layer_by_qname[attr.qname] || :reader
            Evidence.new(
              id: id, source_version: @source_version, node_path: read_node.path,
              kind: :attribute, qname: attr.qname, prefix: attr.prefix,
              namespace_uri: attr.namespace_uri, raw_value: attr.value,
              layer: layer, emitted: true, position: attr.position
            )
          end
        end
      end

      # Ruby specs that Gyoku's qname merge dropped before serialization (same
      # qualified name as an @ attribute). They are kept as overridden original
      # evidence even though an ordinary XML reader can never see them.
      def build_suppressed_evidence(read_node, trace_node)
        return [] unless trace_node
        trace_node.attrs.reject(&:emitted?).map do |trace_attr|
          id = next_evidence_id
          uri = resolve_qname_uri(trace_attr.qname, trace_node.bindings)
          Evidence.new(
            id: id, source_version: @source_version, node_path: read_node.path,
            kind: :suppressed_attribute, qname: trace_attr.qname,
            namespace_uri: uri, raw_value: trace_attr.value.to_s,
            layer: trace_attr.layer, emitted: false,
            resolution: :at_overrides_attributes_bang,
            overridden_by: trace_attr.suppressed_by
          )
        end
      end

      # Ruby-merge suppressed records reference the winning qname; resolve it to
      # the winning physical evidence id when that attribute was serialized.
      def link_suppressed_overrides(evidence)
        evidence.each do |record|
          next unless record.kind == :suppressed_attribute
          reference = record.overridden_by
          next unless reference.is_a?(::String) && !reference.start_with?("E")
          winner = evidence.find { |candidate| candidate.emitted? && candidate.qname == reference }
          record.mark_resolution!(record.resolution, overridden_by: winner&.id || reference)
        end
      end

      def resolve_identities(read_node, evidence, node_selections)        data = evidence.select { |ev| ev.kind == :attribute }
        groups = data.group_by(&:identity)
        effective = {}
        overrides = []

        groups.each do |identity, group|
          if group.size == 1
            effective[identity] = group.first
            next
          end

          ranked = group.max_by { |ev| LAYER_RANK[ev.layer] || 0 }
          top_rank = LAYER_RANK[ranked.layer] || 0
          top = group.select { |ev| (LAYER_RANK[ev.layer] || 0) == top_rank }

          if top.size == 1
            winner = top.first
            group.each do |loser|
              next if loser == winner
              loser.mark_resolution!(:overridden_by_layer, overridden_by: winner.id)
              overrides << override_entry(identity, winner, loser, :layer_precedence)
            end
            winner.mark_resolution!(:layer_precedence)
            effective[identity] = winner
            next
          end

          choice = node_selections[identity] || node_selections[identity.join("\0")]
          approved = choice ? pick_candidate(group, choice) : nil
          if approved
            group.each do |candidate|
              if candidate == approved
                candidate.mark_resolution!(:approved_selection)
              else
                candidate.mark_resolution!(:not_selected, overridden_by: approved.id)
                overrides << override_entry(identity, approved, candidate, :approved_selection)
              end
            end
            effective[identity] = approved
          else
            return {
              rejected: true,
              reason: :duplicate_identity_without_approval,
              identity: identity,
              candidates: group.map(&:to_h)
            }
          end
        end

        { rejected: false, effective: effective, overrides: overrides }
      end

      def map_columns(_read_node, effective)
        @contracts.flat_map do |contract|
          contract.columns.map do |column|
            winner = effective[column.identity]
            if winner.nil?
              ColumnResult.new(
                field: column.field, contract_version: contract.version,
                namespace_uri: column.namespace_uri, local_name: column.local_name,
                type: column.type, status: :not_present
              )
            else
              coerced, error = column.admit(winner.raw_value)
              if error
                ColumnResult.new(
                  field: column.field, contract_version: contract.version,
                  namespace_uri: column.namespace_uri, local_name: column.local_name,
                  type: column.type, status: :invalid, raw_value: winner.raw_value,
                  reason: error, evidence_ids: [winner.id],
                  resolution: winner.resolution
                )
              else
                ColumnResult.new(
                  field: column.field, contract_version: contract.version,
                  namespace_uri: column.namespace_uri, local_name: column.local_name,
                  type: column.type, status: :published, value: coerced,
                  raw_value: winner.raw_value, evidence_ids: [winner.id],
                  resolution: winner.resolution
                )
              end
            end
          end
        end
      end

      # Several contract columns may publish to the same new-schema field.
      # Distinct source identities with conflicting values and no explicit
      # choice park the field as pending; traversal order never decides.
      def aggregate_fields(column_results, node_selections)
        column_results.group_by(&:field).each_with_object({}) do |(field_name, results), fields|
          matched = results.reject { |result| result.status == :not_present }
          if matched.empty?
            fields[field_name] = FieldResult.new(
              name: field_name, status: :not_present,
              contract_versions: results.map(&:contract_version).uniq
            )
          elsif matched.size == 1
            fields[field_name] = field_from_column(matched.first)
          elsif matched.map(&:raw_value).uniq.size == 1
            fields[field_name] = field_from_column(matched.first, resolution: :identical_values)
          else
            choice = node_selections[field_name]
            chosen = choice ? pick_column_candidate(matched, choice) : nil
            chosen ||= pick_contract_selection(matched)
            if chosen
              fields[field_name] = field_from_column(
                chosen, resolution: :approved_selection, candidates: candidate_hashes(matched)
              )
            else
              fields[field_name] = FieldResult.new(
                name: field_name,
                status: :pending,
                reason: :conflicting_mapped_attributes,
                type: matched.map(&:type).uniq.size == 1 ? matched.first.type : nil,
                evidence_ids: matched.flat_map(&:evidence_ids).uniq,
                contract_versions: matched.map(&:contract_version).uniq,
                identity: nil,
                candidates: candidate_hashes(matched),
                resolution: nil
              )
            end
          end
        end
      end

      def field_from_column(result, resolution: nil, candidates: [])
        FieldResult.new(
          name: result.field,
          status: result.status == :published ? :published : result.status,
          value: result.value,
          raw_value: result.raw_value,
          type: result.type,
          reason: result.reason,
          evidence_ids: result.evidence_ids,
          contract_versions: [result.contract_version],
          identity: [result.namespace_uri, result.local_name],
          candidates: candidates,
          resolution: resolution || result.resolution
        )
      end

      def candidate_hashes(matched)
        matched.map do |result|
          evidence = result.evidence_ids.map { |id| @evidence_by_id[id] }.compact.first
          {
            contract_version: result.contract_version,
            identity: [result.namespace_uri, result.local_name],
            qname: evidence&.qname,
            prefix: evidence&.prefix,
            namespace_uri: result.namespace_uri,
            local_name: result.local_name,
            raw_value: result.raw_value,
            value: result.value,
            type: result.type,
            evidence_id: result.evidence_ids.first
          }
        end
      end

      def pick_column_candidate(matched, choice)
        matched.find do |result|
          evidence = result.evidence_ids.map { |id| @evidence_by_id[id] }.compact.first
          choice == result.evidence_ids.first || choice == evidence&.qname ||
            choice.to_s == result.raw_value.to_s
        end
      end

      def pick_contract_selection(matched)
        matched.each do |result|
          contract = @contracts.find { |c| c.version == result.contract_version }
          column = contract&.columns&.find { |c| c.field == result.field &&
                                                 c.namespace_uri == result.namespace_uri &&
                                                 c.local_name == result.local_name }
          selection = column&.selection
          next if selection.nil?
          choice = selection.is_a?(::Hash) ? (selection["qname"] || selection[:qname] ||
                                           selection["evidence_id"] || selection[:evidence_id] ||
                                           selection["value"] || selection[:value]) : selection
          return result if choice && candidate_matches?(result, choice)
        end
        nil
      end

      def candidate_matches?(result, choice)
        evidence = result.evidence_ids.map { |id| @evidence_by_id[id] }.compact.first
        choice == result.evidence_ids.first || choice == evidence&.qname ||
          choice.to_s == result.raw_value.to_s
      end

      def pick_candidate(candidates, choice)
        candidates.find do |evidence|
          choice == evidence.id || choice == evidence.qname || choice.to_s == evidence.raw_value.to_s
        end
      end

      def selections_for_node(read_node)
        @selections.each do |key, value|
          next unless key.is_a?(String) || key.is_a?(Symbol)
          key_s = key.to_s
          if key_s == read_node.path || key_s == "#{@source_version}#{read_node.path}" ||
             read_node.path.end_with?("/#{key_s}") || key_s == read_node.qname
            return value
          end
        end
        {}
      end

      def resolve_qname_uri(qname, bindings)
        if qname == "xmlns"
          bindings[nil]
        elsif qname.start_with?("xmlns:")
          bindings[qname[6..]]
        elsif qname.include?(":")
          bindings[qname.split(":", 2).first]
        else
          nil
        end
      end

      def stringify_bindings(bindings)
        bindings.each_with_object({}) do |(prefix, uri), out|
          out[prefix.nil? ? "" : prefix.to_s] = uri
        end
      end

      def override_entry(identity, winner, loser, resolution)
        {
          identity: identity,
          resolution: resolution,
          winner_evidence_id: winner.id,
          winner_qname: winner.qname,
          winner_value: winner.raw_value,
          loser_evidence_id: loser.id,
          loser_qname: loser.qname,
          loser_value: loser.raw_value
        }
      end

      def rejection_issue(resolution)
        {
          code: resolution[:reason],
          identity: resolution[:identity],
          message: "Same source identity appears #{resolution[:candidates].size} times at the node " \
                   "without an approved selection; node returned."
        }
      end

      def next_evidence_id
        @evidence_counter += 1
        format("E%04d", @evidence_counter)
      end
    end
  end
end
