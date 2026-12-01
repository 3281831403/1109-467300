require_relative "ledger/order_key"
require_relative "ledger/records"
require_relative "ledger/optimizer"
require_relative "ledger/matcher"
require_relative "ledger/source"

# Two-ledger alignment for Kiba jobs.
#
# The arrival ledger (到货簿) and the signature ledger (签收簿) are each read
# in their original ascending work-order order.  Correction sheets can let a
# signature reach one adjacent work order (either additionally or exclusively).
# Connected ranges are collected, globally optimized (most pairs first, then
# most original work-order pairs, then arrival-order/earliest-receipt
# alignment), and released in arrival original order as soon as a range is
# complete.  Unmatched arrivals become 缺签回执 markers.
#
# Public entry points:
#   Kiba::Ledger.match(arrivals, signatures) -> Kiba::Ledger::Report
#   Kiba::Ledger::Matcher                     -> streaming push engine
#   Kiba::Ledger::Driver                      -> lazy two-book merge driver
#   Kiba::Ledger::MatchingSource              -> Kiba source wiring both books
#   Kiba::Ledger::PairingTransform            -> tagged single-stream transform
module Kiba
  module Ledger
  end

  # Short top-level alias for the streaming two-book alignment engine.
  LedgerMatcher = Ledger::Matcher
end
