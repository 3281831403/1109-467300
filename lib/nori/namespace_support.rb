class Nori

  # Resolves XML namespace prefixes to the URIs in scope at an element.
  #
  # Nori's hash output keeps qualified names (`prefix:local`) and therefore
  # cannot tell two elements apart when they share a local name but live in
  # different namespaces. The position merge layer keys groups and fields by
  # the actual namespace URI plus local name, so the parsers use this helper
  # to carry namespace identity alongside the qualified names.
  module NamespaceSupport

    # The XML Schema Instance namespace whose `nil` attribute is the
    # standard empty-value vocabulary. Only `xsi:nil="true"` bound to this
    # URI declares an element nil; a `nil` spelling in any other namespace
    # is ordinary data.
    XSI_NAMESPACE_URI = "http://www.w3.org/2001/XMLSchema-instance".freeze

    # Builds the prefix => URI scope visible on an element from its own
    # namespace declarations merged over the inherited scope. The default
    # namespace is stored under the empty-string key.
    #
    # @param attributes [Hash{String => String}] the element's raw attributes
    # @param parent_scope [Hash{String => String}, nil] the ancestor scope
    # @return [Hash{String => String}] the scope for this element
    def self.scope_for(attributes, parent_scope = nil)
      scope = (parent_scope || {}).dup
      (attributes || {}).each do |key, value|
        key = key.to_s
        if key == "xmlns"
          scope[""] = value
        elsif key.start_with?("xmlns:")
          scope[key.sub("xmlns:", "")] = value
        end
      end
      scope
    end

    # Resolves the namespace URI of a qualified element/attribute name in
    # the given scope. A name without a prefix uses the default namespace.
    #
    # @param qualified_name [String] the `prefix:local` or bare local name
    # @param scope [Hash{String => String}] the in-scope prefix map
    # @return [String, nil] the namespace URI, or nil when none is bound
    def self.uri_for(qualified_name, scope)
      name = qualified_name.to_s
      if name.include?(":")
        prefix = name.split(":", 2).first
        scope[prefix]
      else
        scope[""]
      end
    end

    # The local (unprefixed) part of a qualified name.
    def self.local_name_of(qualified_name)
      qualified_name.to_s.split(":", 2).last
    end

    # Whether a `nil` attribute uses the standard XML Schema Instance
    # vocabulary. Under the +:standards+ profile the prefixed nil marker is
    # only honored when its prefix is bound to {XSI_NAMESPACE_URI}. Outside
    # that profile Nori keeps its historical Rails-compatible behavior and
    # accepts every nil spelling.
    #
    # @param attribute_key [String] the raw attribute name
    # @param scope [Hash{String => String}] the attribute's element scope
    # @param standards_profile [Boolean] whether +:standards+ is active
    # @return [Boolean] true when the attribute is a recognized nil marker
    def self.standard_nil_attribute?(attribute_key, scope, standards_profile)
      match = /^((.+):)?nil$/.match(attribute_key.to_s)
      return false unless match

      return true unless standards_profile

      prefix = match[2]
      return false unless prefix

      uri = scope[prefix] || scope[prefix.to_s]
      uri == XSI_NAMESPACE_URI
    end
  end
end
