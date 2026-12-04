require "json"

module Gyoku
  module Intake
    # A single physical occurrence of a source attribute, with enough detail
    # to audit exactly what Gyoku emitted and which layer supplied it.
    class Evidence
      attr_reader :id, :source_version, :node_path, :kind, :qname, :prefix,
                  :local_name, :namespace_uri, :raw_value, :layer, :emitted,
                  :resolution, :overridden_by, :position, :declaration

      def initialize(id:, source_version:, node_path:, kind:, qname:,
                     namespace_uri:, local_name: nil, prefix: nil, raw_value: nil,
                     layer: :xml, emitted: true, position: nil, declaration: false,
                     resolution: nil, overridden_by: nil)
        @id = id
        @source_version = source_version
        @node_path = node_path
        @kind = kind # :attribute | :suppressed_attribute | :namespace_declaration
        @qname = qname
        @prefix = prefix
        @local_name = local_name || (qname.include?(":") ? qname.split(":", 2).last : qname)
        @namespace_uri = namespace_uri
        @raw_value = raw_value
        @layer = layer # :at | :attributes_bang | :reader | :namespace_declaration
        @emitted = emitted
        @position = position
        @declaration = declaration
        @resolution = resolution
        @overridden_by = overridden_by
      end

      def identity
        [@namespace_uri, @local_name]
      end

      def emitted?
        @emitted
      end

      def mark_resolution!(resolution, overridden_by: nil)
        @resolution = resolution
        @overridden_by = overridden_by
      end

      def to_h
        {
          id: @id,
          source_version: @source_version,
          node_path: @node_path,
          kind: @kind,
          qname: @qname,
          prefix: @prefix,
          local_name: @local_name,
          namespace_uri: @namespace_uri,
          identity: declaration ? nil : identity,
          raw_value: @raw_value,
          layer: @layer,
          emitted: @emitted,
          position: @position,
          declaration: @declaration,
          resolution: @resolution,
          overridden_by: @overridden_by
        }
      end
    end

    # Outcome of mapping one contract column at one node.
    class ColumnResult
      attr_reader :field, :contract_version, :namespace_uri, :local_name, :type,
                  :status, :value, :raw_value, :reason, :evidence_ids, :resolution

      def initialize(field:, contract_version:, namespace_uri:, local_name:, type:,
                     status:, value: nil, raw_value: nil, reason: nil,
                     evidence_ids: [], resolution: nil)
        @field = field
        @contract_version = contract_version
        @namespace_uri = namespace_uri
        @local_name = local_name
        @type = type
        @status = status # :published | :invalid | :not_present
        @value = value
        @raw_value = raw_value
        @reason = reason
        @evidence_ids = evidence_ids
        @resolution = resolution
      end

      def published?
        @status == :published
      end

      def to_h
        {
          field: @field,
          contract_version: @contract_version,
          identity: [@namespace_uri, @local_name],
          type: @type,
          status: @status,
          value: @value,
          raw_value: @raw_value,
          reason: @reason,
          evidence_ids: @evidence_ids,
          resolution: @resolution
        }
      end
    end

    # The published-field view for one canonical new-schema column at a node.
    class FieldResult
      attr_reader :name, :status, :value, :raw_value, :type, :reason,
                  :evidence_ids, :contract_versions, :identity, :candidates, :resolution

      def initialize(name:, status:, value: nil, raw_value: nil, type: nil, reason: nil,
                     evidence_ids: [], contract_versions: [], identity: nil,
                     candidates: [], resolution: nil)
        @name = name
        @status = status # :published | :pending | :invalid | :not_present
        @value = value
        @raw_value = raw_value
        @type = type
        @reason = reason
        @evidence_ids = evidence_ids
        @contract_versions = contract_versions
        @identity = identity
        @candidates = candidates
        @resolution = resolution
      end

      def published?
        @status == :published
      end

      def pending?
        @status == :pending
      end

      def to_h
        {
          name: @name,
          status: @status,
          value: @value,
          raw_value: @raw_value,
          type: @type,
          reason: @reason,
          evidence_ids: @evidence_ids,
          contract_versions: @contract_versions,
          identity: @identity,
          candidates: @candidates,
          resolution: @resolution
        }
      end
    end

    # One warehoused node: its resolved fields, every physical evidence record
    # and the node-level acceptance decision.
    class NodeRecord
      attr_reader :node_id, :path, :parent_path, :element, :source_version,
                  :status, :reason, :issues, :evidence, :column_results,
                  :fields, :namespace_bindings, :reader_engine, :overrides

      def initialize(node_id:, path:, parent_path:, element:, source_version:,
                     status:, reason: nil, issues: [], evidence: [],
                     column_results: [], fields: {}, namespace_bindings: {},
                     reader_engine: nil, overrides: [])
        @node_id = node_id
        @path = path
        @parent_path = parent_path
        @element = element
        @source_version = source_version
        @status = status # :accepted | :rejected
        @reason = reason
        @issues = issues
        @evidence = evidence
        @column_results = column_results
        @fields = fields
        @namespace_bindings = namespace_bindings
        @reader_engine = reader_engine
        @overrides = overrides
      end

      def accepted?
        @status == :accepted
      end

      def rejected?
        @status == :rejected
      end

      def field(name)
        @fields[name.to_s]
      end

      def published_fields
        @fields.values.select(&:published?)
      end

      def published_row
        return nil unless accepted? && published_fields.any?
        row = { "node_id" => @node_id, "path" => @path, "version" => @source_version,
                "element" => @element }
        @fields.each { |name, result| row[name] = result.value if result.published? }
        row
      end

      def pending_fields
        @fields.values.select(&:pending?).map(&:name)
      end

      def to_h
        {
          node_id: @node_id,
          path: @path,
          parent_path: @parent_path,
          element: @element,
          version: @source_version,
          status: @status,
          reason: @reason,
          issues: @issues,
          namespace_bindings: @namespace_bindings,
          reader_engine: @reader_engine,
          overrides: @overrides,
          fields: @fields.values.map(&:to_h),
          column_results: @column_results.map(&:to_h),
          evidence: @evidence.map(&:to_h)
        }
      end
    end

    # The intake manifest for one Gyoku document against one or more contracts.
    class Manifest
      attr_reader :source_version, :contract_versions, :xml, :nodes, :evidence,
                  :reader_engine

      def initialize(source_version:, contract_versions:, xml:, nodes:,
                    reader_engine: nil)
        @source_version = source_version
        @contract_versions = contract_versions
        @xml = xml
        @nodes = nodes
        @reader_engine = reader_engine
        @evidence = nodes.flat_map(&:evidence)
      end

      # Look up a node by its exact XPath-style path, its node id, or a unique
      # trailing label such as "line[1]".
      def node(id_or_path)
        key = id_or_path.to_s
        @nodes.find { |node| node.path == key || node.node_id == key } ||
          @nodes.find { |node| node.path.end_with?("/#{key}") || node.element == key }
      end

      def nodes_for_version(version)
        version = version.to_s
        @nodes.select { |node| node.source_version == version ||
                               node.column_results.any? { |cr| cr.contract_version == version } }
      end

      alias by_version nodes_for_version

      def records
        @nodes.filter_map(&:published_row)
      end

      def pending
        @nodes.flat_map { |node| node.pending_fields.map { |field| [node, node.field(field)] } }
      end

      def to_h
        {
          source_version: @source_version,
          contract_versions: @contract_versions,
          reader_engine: @reader_engine,
          node_count: @nodes.size,
          evidence_count: @evidence.size,
          records: records,
          nodes: @nodes.map(&:to_h)
        }
      end

      def to_json(*args)
        JSON.pretty_generate(to_h, *args)
      end
    end

    # Combines several source documents (the two legacy supply systems) into one
    # queryable intake manifest set.
    class Batch
      attr_reader :results

      def initialize(results)
        @results = results
        @manifests = results.map(&:manifest)
      end

      def manifests
        @manifests
      end

      def nodes
        @manifests.flat_map(&:nodes)
      end

      def node(id_or_path)
        key = id_or_path.to_s
        nodes.find { |node| node.node_id == key || node.path == key } ||
          nodes.find { |node| node.path.end_with?("/#{key}") }
      end

      def by_version(version)
        version = version.to_s
        nodes.select { |node| node.source_version == version }
      end

      def manifests_for_version(version)
        @manifests.select { |manifest| manifest.source_version == version.to_s }
      end

      def records
        @manifests.flat_map(&:records)
      end
      def to_h
        {
          documents: @results.map { |result| result.manifest.to_h }
        }
      end

      def to_json(*args)
        JSON.pretty_generate(to_h, *args)
      end

      def write_json(path)
        File.write(path, to_json)
        path
      end
    end

    # The result of one optional contract-aware export: the exact XML Gyoku
    # produced and the queryable intake manifest.
    class Result
      attr_reader :xml, :manifest, :source_version

      def initialize(xml:, manifest:, source_version:)
        @xml = xml
        @manifest = manifest
        @source_version = source_version
      end

      def nodes
        @manifest.nodes
      end

      def records
        @manifest.records
      end

      def node(key)
        @manifest.node(key)
      end

      def to_h
        { source_version: @source_version, xml: @xml, manifest: @manifest.to_h }
      end

      def to_json(*args)
        JSON.pretty_generate(to_h, *args)
      end

      def write_xml(path)
        File.write(path, @xml)
        path
      end
    end
  end
end
