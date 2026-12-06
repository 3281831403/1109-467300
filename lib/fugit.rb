
module Fugit

  VERSION = '1.14.1'.freeze

  MAX_INPUT_LENGTH = 256
end

require 'time'
require 'stringio'

require 'raabro'
require 'et-orbi'

require 'fugit/misc'
require 'fugit/zone_time'
require 'fugit/cron'
require 'fugit/duration'
require 'fugit/nat'
require 'fugit/at'
require 'fugit/downtime'
require 'fugit/work_order'
require 'fugit/batch'
require 'fugit/parse'

module Fugit

  class << self

    def parse_downtime(s, opts={})

      ::Fugit::Downtime.parse(s, opts || {})
    end

    def parse_work_order(h, opts={})

      ::Fugit::WorkOrder.parse(h, opts || {})
    end

    def parse_batch(h, opts={})

      ::Fugit::Batch.parse(h, opts || {})
    end
  end
end

