# frozen_string_literal: true

# The two concrete Sanitize configurations of the synthetic product, plus the
# deliberately insufficient candidate configuration used as the negative control.
#
#   * INTERNAL_CONFIG  - internal proofreading permission. It may see
#                        data-contact and restricted notes; it keeps every
#                        semantic tag and data channel, and Sanitize's standard
#                        non-allowlisted-element unwrapping flattens the lazy
#                        <fold> shells ("internal shell removal").
#   * PUBLIC_CONFIG    - the verified public-export configuration. Its custom
#                        redaction transformer applies three context rules
#                        (direct parent, ancestor type, labeled item scope) and
#                        the base allowlist + :remove_contents is the backstop.
#   * NAIVE_CONFIG     - a plausible but unsafe candidate that only redacts
#                        restricted leaves sitting under a <fold> ancestor while
#                        allowlisting the restricted tags and attributes. The
#                        internal pass flattens <fold>, so the rule's judgment
#                        changes on the internal-then-public path.

require "sanitize"
require_relative "product_model"

module PublicRedaction
  module Configs
    Model = PublicRedaction::Model

    # Context snapshot of a node at transformer visit time. Note the traversal
    # order of Sanitize: every ancestor's full transformer chain (including
    # CleanElement) runs before descendants are visited, so shells that the
    # current configuration does not allow have already been unwrapped here.
    class NodeContext
      attr_reader :node, :direct_parent, :ancestor_types, :item_id, :chain_tags

      def initialize(node)
        @node = node
        parent = node.parent
        @direct_parent = parent&.element? ? parent.name.downcase : nil

        types = []
        item_id = nil
        ancestor = parent
        while ancestor
          if ancestor.element?
            name = ancestor.name.downcase
            types << name
            item_id ||= ancestor[Model::ITEM_SCOPE_ATTR] if name == Model::ITEM && ancestor[Model::ITEM_SCOPE_ATTR]
          end
          ancestor = ancestor.parent
        end
        @ancestor_types = types
        @chain_tags = [node.name.downcase] + types
        @item_id = item_id
      end

      def has_ancestor_type?(tag)
        @ancestor_types.include?(tag)
      end

      def nearest_ancestor_type(tags)
        @ancestor_types.find { |type| tags.include?(type) }
      end
    end

    # The public configuration's ordered context rules. First matching rule wins
    # and is recorded in the trace so coverage can be audited per parent chain.
    PUBLIC_RULES = [
      {
        id: "direct-parent-field",
        kind: :direct_parent,
        description: "Restricted channel element declared directly on the labeled <item>."
      },
      {
        id: "ancestor-type-shell",
        kind: :ancestor_type,
        description: "Restricted channel nested inside a recognised layout shell type."
      },
      {
        id: "labeled-item-scope",
        kind: :item_scope,
        description: "Lift the privacy decision to the enclosing data-item scope (depth-independent)."
      },
      {
        id: "unscoped-restricted",
        kind: :unscoped,
        description: "Restricted occurrence outside any labeled item scope; strip defensively."
      }
    ].freeze

    # Public export redaction transformer. Implements the objective product
    # policy structurally (channel/tag based); it never reads the registry, so
    # the same configuration is correct for any catalog built on the language.
    class PublicRedactionTransformer
      attr_reader :events

      def initialize(tracer: nil)
        @events = []
        @tracer = tracer
      end

      def call(env)
        node = env[:node]
        return unless node.is_a?(Nokogiri::XML::Element)

        name = env[:node_name].to_s.downcase
        context = NodeContext.new(node)

        restricted_attrs = node.attribute_nodes.select do |attr|
          Model::RESTRICTED_ATTRS.include?(attr.name.downcase)
        end
        restricted_tag = Model::RESTRICTED_TAGS.include?(name)

        return unless restricted_tag || !restricted_attrs.empty?

        rule = select_rule(name, context, restricted_tag)
        channel = channel_for(name, restricted_attrs)
        literals = collect_literals(node, restricted_attrs)

        event = {
          node_name: name,
          item_id: context.item_id,
          direct_parent: context.direct_parent,
          ancestor_types: context.ancestor_types.dup,
          chain_tags: context.chain_tags.dup,
          channel: channel,
          literals: literals,
          rule_id: rule[:id],
          rule_kind: rule[:kind],
          action: rule[:action]
        }
        @events << event
        @tracer << event if @tracer.is_a?(Array)

        apply_action(rule[:action], node, restricted_attrs, restricted_tag)
      end

      private

      def select_rule(name, context, restricted_tag)
        if restricted_tag && context.direct_parent == Model::ITEM
          return { id: "direct-parent-field", kind: :direct_parent, action: :remove_node }
        end

        if restricted_tag && context.nearest_ancestor_type(Model::LAYOUT_SHELL_TAGS)
          shell = context.nearest_ancestor_type(Model::LAYOUT_SHELL_TAGS)
          return {
            id: "ancestor-type-shell", kind: :ancestor_type, action: :remove_node,
            matched_shell: shell
          }
        end

        if context.item_id
          # A restricted channel tag is removed wholesale; a restricted data
          # attribute on an otherwise public element is stripped in place.
          action = restricted_tag ? :remove_node : :strip_restricted_attributes
          return { id: "labeled-item-scope", kind: :item_scope, action: action }
        end

        {
          id: "unscoped-restricted", kind: :unscoped,
          action: restricted_tag ? :remove_node : :strip_restricted_attributes
        }
      end

      def apply_action(action, node, restricted_attrs, restricted_tag)
        case action
        when :remove_node
          node.unlink
        when :strip_restricted_attributes
          restricted_attrs.each(&:unlink)
          node.unlink if restricted_tag
        end
      end

      def channel_for(name, restricted_attrs)
        if Model::CONTACT_ATTR == restricted_attrs.map { |attr| attr.name.downcase }.first ||
           name == Model::CONTACT
          Model::CONTACT_ATTR
        elsif !restricted_attrs.empty? || Model::NOTE == name || Model::REMARK == name
          Model::NOTE_ATTR
        end
      end

      def collect_literals(node, restricted_attrs)
        values = restricted_attrs.map { |attr| attr.value }
        values << node.text if Model::RESTRICTED_TAGS.include?(node.name.downcase)
        values.compact.reject(&:empty?).uniq
      end
    end

    # Negative-control transformer: the candidate public config only knows the
    # "restricted fields live under a <fold> shell" heuristic. It records what
    # it decided so the acceptance suite can show the judgment flip.
    class NaiveFoldShellRedactor
      attr_reader :events

      def initialize(tracer: nil)
        @events = []
        @tracer = tracer
      end

      def call(env)
        node = env[:node]
        return unless node.is_a?(Nokogiri::XML::Element)

        name = env[:node_name].to_s.downcase
        restricted_tag = Model::RESTRICTED_TAGS.include?(name)
        restricted_attrs = node.attribute_nodes.select do |attr|
          Model::RESTRICTED_ATTRS.include?(attr.name.downcase)
        end
        return unless restricted_tag || !restricted_attrs.empty?

        context = NodeContext.new(node)
        under_fold = context.has_ancestor_type?(Model::FOLD)

        event = {
          node_name: name,
          item_id: context.item_id,
          direct_parent: context.direct_parent,
          ancestor_types: context.ancestor_types.dup,
          chain_tags: context.chain_tags.dup,
          under_fold: under_fold,
          rule_id: under_fold ? "fold-ancestor-shell" : "no-fold-ancestor",
          action: under_fold ? :remove_node : :kept
        }
        @events << event
        @tracer << event if @tracer.is_a?(Array)

        node.unlink if under_fold && restricted_tag
      end
    end

    # Internal proofreading configuration (permission level: internal).
    # All product tags and data channels are allowed; <fold> is intentionally
    # absent from :elements so Sanitize unwraps the lazy shells (children kept),
    # which is exactly the "internal shell removal" the second path relies on.
    def self.internal_config
      {
        elements: Model::TAGS - [Model::FOLD],
        attributes: {
          Model::ITEM => [Model::ITEM_SCOPE_ATTR],
          Model::SKU => [Model::SKU_ATTR],
          Model::SPAN => [Model::SKU_ATTR],
          Model::CONTACT => [Model::CONTACT_ATTR],
          Model::NOTE => [Model::NOTE_ATTR],
          Model::REMARK => [Model::NOTE_ATTR],
          all: [Model::ITEM_SCOPE_ATTR, Model::SKU_ATTR,
                Model::CONTACT_ATTR, Model::NOTE_ATTR]
        },
        remove_contents: [],
        transformers: []
      }
    end

    # Verified public-export configuration (permission level: public).
    def self.public_config(tracer: nil)
      {
        elements: %w[catalog item name sku body p section card span b em],
        attributes: {
          Model::ITEM => [Model::ITEM_SCOPE_ATTR],
          Model::SKU => [Model::SKU_ATTR],
          Model::SPAN => [Model::SKU_ATTR]
        },
        # Backstop: even if a context rule ever missed, filtered restricted
        # leaves are removed with their contents instead of being unwrapped
        # (Sanitize's default unwrap would otherwise leave the mirrored text).
        remove_contents: [Model::CONTACT, Model::NOTE, Model::REMARK],
        transformers: [PublicRedactionTransformer.new(tracer: tracer)]
      }
    end

    # Unsafe candidate public configuration used by the negative-control tests.
    # The restricted tags and all data attributes are allowlisted; redaction
    # depends solely on the fold-ancestor heuristic.
    def self.naive_config(tracer: nil)
      {
        elements: Model::TAGS.dup,
        attributes: {
          all: [Model::ITEM_SCOPE_ATTR, Model::SKU_ATTR,
                Model::CONTACT_ATTR, Model::NOTE_ATTR]
        },
        remove_contents: [],
        transformers: [NaiveFoldShellRedactor.new(tracer: tracer)]
      }
    end
  end
end
