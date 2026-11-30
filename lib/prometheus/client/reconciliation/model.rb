# encoding: UTF-8

module Prometheus
  module Client
    module Reconciliation
      # A workstation and the single clock offset shared by all of its readings.
      #
      # The offset is defined as `written_at - true_time`. It is one value per
      # worker per batch: two labels reported by the same worker cannot use
      # different offsets.
      class Worker
        attr_reader :name, :offset_min, :offset_max

        def initialize(name:, offset_min:, offset_max:)
          @name = name.to_s
          raise InputError, "worker name is blank" if @name.empty?

          @offset_min = Number.parse(offset_min, "worker #{@name} offset minimum")
          @offset_max = Number.parse(offset_max, "worker #{@name} offset maximum")
        end

        def range
          offset_min..offset_max
        end

        def to_h
          {
            name: name,
            offset_min: Number.format(offset_min),
            offset_max: Number.format(offset_max),
          }
        end
      end

      # One row from a worker's archive.
      #
      # `written_at` is the reading on that worker's clock. `value` is the
      # remaining amount stored by the normal Prometheus gauge; zero is a real
      # observation, not a missing one.
      class Observation
        attr_reader :id, :label, :worker, :written_at, :value, :source

        def initialize(id:, label:, worker:, written_at:, value:, source: nil)
          @id = id.to_s
          @label = label.to_s
          @worker = worker.to_s
          @written_at = Number.parse(written_at, "observation #{@id} written_at")
          raise InputError, "observation #{@id} value is required (zero is a value, not missing)" if value.nil?
          @value = Number.parse(value, "observation #{@id} value")
          @source = source

          raise InputError, "observation id is blank" if @id.empty?
          raise InputError, "observation label is blank" if @label.empty?
          raise InputError, "observation worker is blank" if @worker.empty?
        end

        # The true time of this reading under a particular worker offset.
        def true_time(offset)
          written_at - offset
        end

        def to_h
          {
            id: id,
            label: label,
            worker: worker,
            written_at: Number.format(written_at),
            value: Number.format(value),
          }
        end
      end

      # A field-confirmed ordering. `before` happened strictly before `after`
      # in true time, regardless of what the two workers' clocks displayed.
      class Evidence
        attr_reader :id, :before, :after, :signature, :source, :kind

        def initialize(id:, before:, after:, signature: nil, source: nil, kind: :evidence)
          @id = id.to_s
          @before = before.to_s
          @after = after.to_s
          @signature = signature
          @source = source
          @kind = kind

          raise InputError, "evidence id is blank" if @id.empty?
          raise InputError, "evidence #{@id} needs a before observation" if @before.empty?
          raise InputError, "evidence #{@id} needs an after observation" if @after.empty?
          raise InputError, "evidence #{@id} cannot order an observation against itself" if @before == @after
        end

        def to_h
          {
            id: id,
            before: before,
            after: after,
            signature: signature,
            kind: kind,
          }.reject { |_key, value| value.nil? }
        end
      end
    end
  end
end
