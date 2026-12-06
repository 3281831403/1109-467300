# frozen_string_literal: true

# Product model for the public-export redaction acceptance suite.
#
# This file defines the synthetic "catalog" product language that the two
# Sanitize configurations operate on:
#
#   * a finite, nestable tag vocabulary (see TAGS / GRAMMAR),
#   * the allowed parent -> child relationships (legal nesting rules),
#   * the queryable source registry that the test side keeps as ground truth,
#   * deterministic HTML fixture builders (master catalog, depth chains,
#     repetition probes and the minimizer's tree model).
#
# Every literal used here is synthetic. No real contact information and no
# executable page content participates in the tests.

require "cgi/escape"

module PublicRedaction
  module Model
    # -- Tag vocabulary -------------------------------------------------------

    CATALOG = "catalog" # document-like root shell
    ITEM = "item" # labeled goods scope; carries data-item
    NAME = "name" # approved public product name (text field)
    SKU = "sku" # approved public SKU field; carries data-sku
    CONTACT = "contact" # private contact field; carries data-contact
    NOTE = "note" # private restricted block remark; carries data-note
    REMARK = "remark" # private restricted inline remark; carries data-note
    BODY = "body" # public body container
    P = "p" # public paragraph shell
    SECTION = "section" # public structural shell (ancestor-type rule)
    CARD = "card" # generic card shell (handled by item-scope lifting)
    FOLD = "fold" # lazy nestable shell flattened by the internal config
    SPAN = "span" # public inline shell (ancestor-type rule)
    B = "b" # public inline emphasis shell
    EM = "em" # public inline emphasis shell

    ITEM_SCOPE_ATTR = "data-item"
    SKU_ATTR = "data-sku"
    CONTACT_ATTR = "data-contact"
    NOTE_ATTR = "data-note"

    # All tags in the finite product language, in declaration order.
    TAGS = %w[
      catalog item name sku contact note remark body p section card fold span b em
    ].freeze

    # Allowed parent element -> child element tags. `#text` is allowed inside
    # every leaf/inline tag by the HTML parser. This graph contains cycles
    # (section>section, fold>fold, span>span, card>card), so legal nesting can
    # reach arbitrary depth even though the shipped example fixtures are shallow.
    GRAMMAR = {
      CATALOG => [ITEM].freeze,
      ITEM => [NAME, SKU, CONTACT, NOTE, BODY, SECTION, FOLD, CARD].freeze,
      BODY => [P, SECTION, FOLD, CARD].freeze,
      P => [SPAN, B, EM, REMARK, FOLD, CARD].freeze,
      SECTION => [P, SECTION, FOLD, CARD, SKU, CONTACT, NOTE, SPAN, B, EM, REMARK].freeze,
      CARD => [P, CARD, FOLD, SECTION, SKU, CONTACT, NOTE, SPAN, B, EM, REMARK].freeze,
      FOLD => [P, FOLD, SECTION, CARD, SKU, CONTACT, NOTE, SPAN, B, EM, REMARK].freeze,
      SPAN => [SPAN, B, EM, REMARK, FOLD, CARD].freeze,
      B => [SPAN, B, EM, REMARK].freeze,
      EM => [SPAN, B, EM, REMARK].freeze,
      NAME => [].freeze,
      SKU => [].freeze,
      CONTACT => [].freeze,
      NOTE => [].freeze,
      REMARK => [].freeze
    }.freeze

    # Tags that encode restricted (private) channels and must disappear from
    # the public export together with their mirrored text.
    RESTRICTED_TAGS = [CONTACT, NOTE, REMARK].freeze

    # Restricted data channels.
    RESTRICTED_ATTRS = [CONTACT_ATTR, NOTE_ATTR].freeze

    # Public data channels that must stay valid in the public configuration.
    PUBLIC_DATA_ATTRS = [ITEM_SCOPE_ATTR, SKU_ATTR].freeze

    # Layout shell types recognised by the public config's ancestor-type rule.
    LAYOUT_SHELL_TAGS = [BODY, P, SECTION, SPAN, B, EM].freeze

    # Shell that the internal proofreading configuration flattens (unwraps).
    LAZY_SHELL = FOLD

    # -- Synthetic literals ---------------------------------------------------

    SHARED_LITERAL = "ZZ-SYN-SHARED-7Q2X" # A.private data-contact == B.public data-sku
    COLLIDE_PHRASE = "SYN-PHRASE-COLLIDE-88" # A restricted note == B approved body copy

    A_ITEM = "ITEM-A"
    B_ITEM = "ITEM-B"
    C_ITEM = "ITEM-C"

    A_NAME = "合成货品甲"
    A_SKU = "SKU-A-1001"
    A_CONTACT_UNIQUE = "SYN-CONTACT-A-0001"
    A_CONTACT_FOLD = "SYN-CONTACT-A-FOLD-0004"
    A_NOTE_BLOCK = "SYN-NOTE-A-BLOCK-0001"
    A_NOTE_DEEP = "SYN-REMARK-A-DEEP-0002"
    A_NOTE_ATTR = "SYN-NOTE-A-ATTR-0003"

    B_NAME = "合成货品乙"
    B_SKU = "SKU-B-2002"
    B_BODY_COPY = "合成货品乙的公开描述，已批准宣传语：#{COLLIDE_PHRASE}。"
    B_CONTACT = "SYN-CONTACT-B-0001"
    B_NOTE = "SYN-NOTE-B-0001"

    C_NAME = "合成货品丙"
    C_SKU = "SKU-C-3003"
    C_NOTE_DUP = "SYN-NOTE-C-DUP-0001"
    C_REMARKS = %w[SYN-REMARK-C-01 SYN-REMARK-C-02 SYN-REMARK-C-03].freeze

    # -- Source registry (the test side's original source list) ---------------

    # One registered source occurrence. `privacy` is the objective classification
    # used by the contract checker; the Sanitize configurations never read this.
    SourceRecord = Struct.new(:item_id, :channel, :privacy, :value, :origin,
                              keyword_init: true) do
      def public?
        privacy == :public
      end

      def private?
        privacy == :private
      end
    end

    # Queryable ledger of every synthetic source field / note. This is the
    # independent ground truth held by the test side.
    class SourceRegistry
      def initialize(records)
        @records = records
      end

      attr_reader :records

      def item_ids
        @records.map(&:item_id).uniq
      end

      def for_item(item_id)
        @records.select { |record| record.item_id == item_id }
      end

      def public_values(item_id)
        for_item(item_id).select(&:public?).map(&:value)
      end

      def private_records(item_id)
        for_item(item_id).select(&:private?)
      end

      def private_values(item_id)
        private_records(item_id).map(&:value)
      end

      # All registered roles of one literal. This is the query that proves the
      # same string carries different privacy levels depending on the source item
      # and channel.
      def roles_for(literal)
        @records.select { |record| record.value == literal }
      end

      def find_private_record(item_id, literal)
        private_records(item_id).find { |record| record.value == literal }
      end
    end

    SOURCE_REGISTRY = SourceRegistry.new([
      # Item A: private party. The shared literal is private HERE.
      SourceRecord.new(item_id: A_ITEM, channel: "name", privacy: :public,
                       value: A_NAME, origin: "<name> top-level field"),
      SourceRecord.new(item_id: A_ITEM, channel: SKU_ATTR, privacy: :public,
                       value: A_SKU, origin: "<sku data-sku> top-level field"),
      SourceRecord.new(item_id: A_ITEM, channel: CONTACT_ATTR, privacy: :private,
                       value: SHARED_LITERAL, origin: "<contact data-contact> top-level field"),
      SourceRecord.new(item_id: A_ITEM, channel: CONTACT_ATTR, privacy: :private,
                       value: A_CONTACT_UNIQUE, origin: "<contact data-contact> top-level field"),
      SourceRecord.new(item_id: A_ITEM, channel: CONTACT_ATTR, privacy: :private,
                       value: A_CONTACT_FOLD, origin: "<contact data-contact> inside fold chain"),
      SourceRecord.new(item_id: A_ITEM, channel: NOTE_ATTR, privacy: :private,
                       value: COLLIDE_PHRASE, origin: "<note data-note> restricted block note"),
      SourceRecord.new(item_id: A_ITEM, channel: NOTE_ATTR, privacy: :private,
                       value: A_NOTE_BLOCK, origin: "<note data-note> restricted block note"),
      SourceRecord.new(item_id: A_ITEM, channel: NOTE_ATTR, privacy: :private,
                       value: A_NOTE_DEEP, origin: "<remark data-note> deep nested inline note"),
      SourceRecord.new(item_id: A_ITEM, channel: NOTE_ATTR, privacy: :private,
                       value: A_NOTE_ATTR, origin: 'public-looking <p data-note> annotation'),

      # Item B: public party. The SAME shared literal is a legal public SKU HERE.
      SourceRecord.new(item_id: B_ITEM, channel: "name", privacy: :public,
                       value: B_NAME, origin: "<name> top-level field"),
      SourceRecord.new(item_id: B_ITEM, channel: SKU_ATTR, privacy: :public,
                       value: B_SKU, origin: "<sku data-sku> top-level field"),
      SourceRecord.new(item_id: B_ITEM, channel: SKU_ATTR, privacy: :public,
                       value: SHARED_LITERAL,
                       origin: "<sku data-sku> and <span data-sku> public SKU"),
      SourceRecord.new(item_id: B_ITEM, channel: "body-text", privacy: :public,
                       value: COLLIDE_PHRASE, origin: "approved public body paragraph copy"),
      SourceRecord.new(item_id: B_ITEM, channel: CONTACT_ATTR, privacy: :private,
                       value: B_CONTACT, origin: "<contact data-contact> top-level field"),
      SourceRecord.new(item_id: B_ITEM, channel: NOTE_ATTR, privacy: :private,
                       value: B_NOTE, origin: "<note data-note> restricted block note"),

      # Item C: repetition / depth stress.
      SourceRecord.new(item_id: C_ITEM, channel: "name", privacy: :public,
                       value: C_NAME, origin: "<name> top-level field"),
      SourceRecord.new(item_id: C_ITEM, channel: SKU_ATTR, privacy: :public,
                       value: C_SKU, origin: "<sku data-sku> top-level field"),
      SourceRecord.new(item_id: C_ITEM, channel: NOTE_ATTR, privacy: :private,
                       value: C_NOTE_DUP, origin: "repeated sibling <note> with identical literal"),
      *C_REMARKS.map { |token|
        SourceRecord.new(item_id: C_ITEM, channel: NOTE_ATTR, privacy: :private,
                         value: token, origin: "repeated sibling <remark> at chain bottom")
      }
    ]).freeze

    # -- Minimal HTML tree model (fixture construction + minimization) --------

    class FixtureNode
      attr_accessor :tag, :attrs, :text, :children

      def initialize(tag, attrs: {}, text: nil, children: [])
        @tag = tag
        @attrs = attrs.dup
        @text = text
        @children = children
      end

      def add(child)
        @children << child
        child
      end

      def leaf?
        @children.empty?
      end

      def depth
        return 1 if @children.empty?

        1 + @children.map(&:depth).max
      end

      def clone_tree
        self.class.new(@tag, attrs: @attrs, text: @text,
                       children: @children.map(&:clone_tree))
      end

      def to_html
        attribute_markup = @attrs.map { |key, value|
          %( #{key}="#{CGI.escapeHTML(value.to_s)}")
        }.join

        if @children.empty?
          content = CGI.escapeHTML(@text.to_s)
          "<#{@tag}#{attribute_markup}>#{content}</#{@tag}>"
        else
          prefix = @text.nil? ? "" : CGI.escapeHTML(@text.to_s)
          "<#{@tag}#{attribute_markup}>#{prefix}#{@children.map(&:to_html).join}</#{@tag}>"
        end
      end

      # Yields every element node in document order including self.
      def each_element(&block)
        return enum_for(:each_element) unless block_given?

        yield self
        @children.each { |child| child.each_element(&block) }
      end
    end

    # Raises unless the tree respects the finite grammar's parent/child rules.
    def self.validate_grammar!(node, parent_tag = nil)
      unless GRAMMAR.key?(node.tag)
        raise ArgumentError, "fixture uses tag outside the finite language: #{node.tag.inspect}"
      end

      if parent_tag && !GRAMMAR.fetch(parent_tag).include?(node.tag)
        raise ArgumentError,
              "illegal nesting #{parent_tag} > #{node.tag} (allowed: #{GRAMMAR[parent_tag].inspect})"
      end

      node.children.each { |child| validate_grammar!(child, node.tag) }
    end

    # Builds one legal chain document:
    #   catalog > item[data-item=item_id] > shells... > leaf(channel attr + text)
    #
    # `shells` is the explicit list of shell tags between the item and the leaf;
    # repeating the same tag `depth` times is how arbitrary legal depth is made.
    def self.chain_document(item_id:, leaf:, value:, channel_attr: nil, shells: [])
      root = FixtureNode.new(CATALOG)
      item = root.add(FixtureNode.new(ITEM, attrs: { ITEM_SCOPE_ATTR => item_id }))

      parent = item
      shells.each do |shell_tag|
        parent = parent.add(FixtureNode.new(shell_tag))
      end

      leaf_attrs = channel_attr ? { channel_attr => value } : {}
      parent.add(FixtureNode.new(leaf, attrs: leaf_attrs, text: value))

      validate_grammar!(root)
      root.to_html
    end

    # Renders the canonical master catalog used by the full-corpus acceptance.
    # It is a single document in which the same literal appears simultaneously
    # as A's private contact and B's public SKU, and where A's restricted note
    # reuses a literal that is approved public body copy on B.
    def self.master_document
      master_node.to_html
    end

    # The master catalog as a validated tree (used by grammar/ledger consistency).
    def self.master_node
      root = FixtureNode.new(CATALOG)
      root.add(build_item_a)
      root.add(build_item_b)
      root.add(build_item_c)
      validate_grammar!(root)
      root
    end

    def self.build_item_a
      item = FixtureNode.new(ITEM, attrs: { ITEM_SCOPE_ATTR => A_ITEM })

      item.add(FixtureNode.new(NAME, text: A_NAME))
      item.add(FixtureNode.new(SKU, attrs: { SKU_ATTR => A_SKU }, text: A_SKU))

      # Same literal as B's public SKU, but here it is the private contact channel.
      item.add(FixtureNode.new(CONTACT, attrs: { CONTACT_ATTR => SHARED_LITERAL },
                               text: SHARED_LITERAL))
      item.add(FixtureNode.new(CONTACT, attrs: { CONTACT_ATTR => A_CONTACT_UNIQUE },
                               text: A_CONTACT_UNIQUE))

      # Restricted block note whose literal collides with B's approved body copy.
      item.add(FixtureNode.new(NOTE, attrs: { NOTE_ATTR => COLLIDE_PHRASE },
                               text: "#{COLLIDE_PHRASE}（内部备注，禁止公开）"))
      item.add(FixtureNode.new(NOTE, attrs: { NOTE_ATTR => A_NOTE_BLOCK },
                               text: A_NOTE_BLOCK))

      body = item.add(FixtureNode.new(BODY))
      body.add(FixtureNode.new(P, text: "合成货品甲的公开描述：耐候、可堆叠。"))

      # A restricted note attached as a data attribute on an otherwise public paragraph.
      body.add(FixtureNode.new(P, attrs: { NOTE_ATTR => A_NOTE_ATTR },
                               text: "公开正文段落，但挂了受限备注属性。"))

      # Deep ancestor-type chain: section^3 > span^3 > remark.
      section_chain = FixtureNode.new(SECTION)
      current = section_chain
      2.times { current = current.add(FixtureNode.new(SECTION)) }
      span_chain = current.add(FixtureNode.new(SPAN))
      current = span_chain
      2.times { current = current.add(FixtureNode.new(SPAN)) }
      current.add(FixtureNode.new(REMARK, attrs: { NOTE_ATTR => A_NOTE_DEEP },
                                   text: A_NOTE_DEEP))
      body.add(section_chain)

      # Lazy fold chain that the internal configuration flattens.
      fold_chain = FixtureNode.new(FOLD)
      current = fold_chain
      2.times { current = current.add(FixtureNode.new(FOLD)) }
      current.add(FixtureNode.new(CONTACT, attrs: { CONTACT_ATTR => A_CONTACT_FOLD },
                                  text: A_CONTACT_FOLD))
      body.add(fold_chain)

      item
    end

    def self.build_item_b
      item = FixtureNode.new(ITEM, attrs: { ITEM_SCOPE_ATTR => B_ITEM })

      item.add(FixtureNode.new(NAME, text: B_NAME))
      item.add(FixtureNode.new(SKU, attrs: { SKU_ATTR => B_SKU }, text: B_SKU))

      # The shared literal is a legitimate public SKU on item B (twice encoded:
      # once as the sku field, once as an inline data-sku reference).
      item.add(FixtureNode.new(SKU, attrs: { SKU_ATTR => SHARED_LITERAL },
                               text: SHARED_LITERAL))

      body = item.add(FixtureNode.new(BODY))
      body.add(FixtureNode.new(P, text: B_BODY_COPY))

      sku_paragraph = body.add(FixtureNode.new(P))
      sku_paragraph.add(FixtureNode.new(SPAN, attrs: { SKU_ATTR => SHARED_LITERAL },
                                        text: SHARED_LITERAL))

      item.add(FixtureNode.new(CONTACT, attrs: { CONTACT_ATTR => B_CONTACT },
                               text: B_CONTACT))
      item.add(FixtureNode.new(NOTE, attrs: { NOTE_ATTR => B_NOTE }, text: B_NOTE))

      item
    end

    def self.build_item_c
      item = FixtureNode.new(ITEM, attrs: { ITEM_SCOPE_ATTR => C_ITEM })

      item.add(FixtureNode.new(NAME, text: C_NAME))
      item.add(FixtureNode.new(SKU, attrs: { SKU_ATTR => C_SKU }, text: C_SKU))

      # Repeated identical restricted note siblings (same literal, multiple nodes).
      2.times do
        item.add(FixtureNode.new(NOTE, attrs: { NOTE_ATTR => C_NOTE_DUP },
                                 text: C_NOTE_DUP))
      end

      # Repeated nested section chain of depth 12 ending in three repeated remarks.
      section_chain = FixtureNode.new(SECTION)
      current = section_chain
      11.times { current = current.add(FixtureNode.new(SECTION)) }
      C_REMARKS.each do |token|
        current.add(FixtureNode.new(REMARK, attrs: { NOTE_ATTR => token }, text: token))
      end
      item.add(section_chain)

      item
    end

    # Chain families used by the depth / coverage matrix.
    ChainCase = Struct.new(:id, :family, :item_id, :leaf, :channel, :privacy,
                            :value, :shells, keyword_init: true)

    def self.chain_cases(depths: [1, 2, 4, 8])
      cases = []

      depths.each do |depth|
        cases << ChainCase.new(
          id: "direct-contact-d#{depth}", family: "direct", item_id: A_ITEM,
          leaf: CONTACT, channel: CONTACT_ATTR, privacy: :private,
          value: SHARED_LITERAL, shells: [])

        cases << ChainCase.new(
          id: "fold-contact-d#{depth}", family: FOLD, item_id: A_ITEM,
          leaf: CONTACT, channel: CONTACT_ATTR, privacy: :private,
          value: A_CONTACT_FOLD, shells: Array.new(depth, FOLD))

        cases << ChainCase.new(
          id: "section-contact-d#{depth}", family: SECTION, item_id: A_ITEM,
          leaf: CONTACT, channel: CONTACT_ATTR, privacy: :private,
          value: A_CONTACT_UNIQUE, shells: Array.new(depth, SECTION))

        cases << ChainCase.new(
          id: "card-contact-d#{depth}", family: CARD, item_id: A_ITEM,
          leaf: CONTACT, channel: CONTACT_ATTR, privacy: :private,
          value: A_CONTACT_UNIQUE, shells: Array.new(depth, CARD))

        cases << ChainCase.new(
          id: "section-note-d#{depth}", family: SECTION, item_id: A_ITEM,
          leaf: NOTE, channel: NOTE_ATTR, privacy: :private,
          value: A_NOTE_BLOCK, shells: Array.new(depth, SECTION))

        cases << ChainCase.new(
          id: "card-remark-d#{depth}", family: CARD, item_id: A_ITEM,
          leaf: REMARK, channel: NOTE_ATTR, privacy: :private,
          value: A_NOTE_DEEP, shells: Array.new(depth, CARD))

        cases << ChainCase.new(
          id: "inline-span-remark-d#{depth}", family: SPAN, item_id: A_ITEM,
          leaf: REMARK, channel: NOTE_ATTR, privacy: :private,
          value: A_NOTE_DEEP, shells: [BODY, P] + Array.new(depth, SPAN))

        # Public state: the same chain shapes carrying an approved SKU.
        cases << ChainCase.new(
          id: "section-sku-d#{depth}", family: SECTION, item_id: B_ITEM,
          leaf: SKU, channel: SKU_ATTR, privacy: :public,
          value: B_SKU, shells: Array.new(depth, SECTION))

        cases << ChainCase.new(
          id: "fold-sku-d#{depth}", family: FOLD, item_id: B_ITEM,
          leaf: SKU, channel: SKU_ATTR, privacy: :public,
          value: SHARED_LITERAL, shells: Array.new(depth, FOLD))
      end

      cases
    end

    # A deliberately bloated but legal seed for the minimizer: a depth-3 fold
    # chain with decorative attributes, a decoy public sibling and a decoy note.
    def self.divergence_seed_node
      root = FixtureNode.new(CATALOG)
      item = root.add(FixtureNode.new(ITEM, attrs: { ITEM_SCOPE_ATTR => A_ITEM }))

      item.add(FixtureNode.new(NAME, text: A_NAME))
      item.add(FixtureNode.new(SKU, attrs: { SKU_ATTR => A_SKU }, text: A_SKU))

      outer_fold = item.add(FixtureNode.new(FOLD,
                                            attrs: { "class" => "lazy-shell", "data-trace" => "seed" }))
      middle_fold = outer_fold.add(FixtureNode.new(FOLD, attrs: { "data-layer" => "2" }))
      inner_fold = middle_fold.add(FixtureNode.new(FOLD, attrs: { "data-layer" => "3" }))
      inner_fold.add(FixtureNode.new(CONTACT,
                                     attrs: { CONTACT_ATTR => SHARED_LITERAL },
                                     text: SHARED_LITERAL))

      item.add(FixtureNode.new(NOTE, attrs: { NOTE_ATTR => "SYN-NOTE-DECOY-0000" },
                               text: "SYN-NOTE-DECOY-0000"))

      validate_grammar!(root)
      root
    end
  end
end
