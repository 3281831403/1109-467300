require_relative '../certification'

module RDF
  class Repository
    # The certification port is implemented by {RDF::Certification::Registry};
    # this path is provided for callers that require the feature from the
    # repository namespace.
    Certification = RDF::Certification::Registry unless const_defined?(:Certification)
  end
end
