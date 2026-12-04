require "gyoku/hash"
require "gyoku/intake/contract"
require "gyoku/intake/reader"
require "gyoku/intake/provenance"
require "gyoku/intake/manifest"
require "gyoku/intake/pipeline"

module Gyoku
  # Optional, contract-aware intake layer for legacy Gyoku documents.
  #
  # The ordinary Gyoku hash-to-XML path is untouched; this module adds an
  # opt-in export that:
  #   1. generates the real Gyoku XML,
  #   2. reads it with a namespace-correct XML reader and resolves each
  #      attribute's identity from the bindings actually in scope at its node
  #      (prefix literals never determine identity; unprefixed attributes have
  #      no namespace),
  #   3. applies the existing :attributes! versus "@" override precedence while
  #      preserving every physical occurrence as evidence,
  #   4. maps resolved identities through versioned field contracts and applies
  #      the declared type permissions,
  #   5. rejects a node when the same source/identity repeats without an
  #      approved selection, and parks a public column as +pending+ when two
  #      distinct valid attributes map to it with conflicting values and no
  #      explicit choice.
  module Intake
  end
end
