# frozen_string_literal: true

require "json"

module Feedjira
  # Reconciles feed attachments against locally kept publication materials.
  #
  # A ledger is loaded from an on-disk directory and never fetches media
  # itself. Releases and evidence are HMAC signed, so a tampered or forged
  # local claim cannot steer an assignment.
  class AttachmentLedger
    attr_reader :root, :key, :releases, :pages, :evidence, :handoffs, :candidates

    def self.load(root, key: nil)
      new(root, key: key).tap(&:reload)
    end

    def initialize(root, key: nil)
      @root = root.to_s
      @key = key
      @releases = {}
      @pages = {}
      @evidence = []
      @handoffs = []
      @candidates = CandidateIndex.new([])
    end

    def reload
      load_key
      load_releases
      load_pages
      load_evidence
      load_handoffs
      load_candidates
      @solver = nil
      @report = nil

      self
    end

    # Adds observations parsed from a live feed so they can be reconciled with
    # the registered originals on the same page. Parsing never reaches out to
    # the network.
    def observe_feed(feed, page_id:)
      page_id = page_id.to_s
      page = @pages[page_id] ||= Page.from_material("id" => page_id)
      index = 0

      feed.entries.each do |entry|
        attachments_for(entry).each do |attachment|
          page.add(
            Observation.from_attachment(
              page.id,
              entry.id || entry.entry_id || entry.url || "entry-#{index}",
              attachment,
              position: index
            )
          )
          index += 1
        end
      end

      @solver = nil
      @report = nil
      page
    end

    def page(id)
      @pages[id.to_s]
    end

    def solver
      @solver ||= Solver.new(
        releases: @releases,
        pages: @pages.values,
        evidence: valid_evidence,
        handoffs: valid_handoffs,
        candidates: @candidates
      )
    end

    def report
      @report ||= Report.new(self)
    end

    def release(id)
      @releases[id.to_s]
    end

    private

    def attachments_for(entry)
      entry.respond_to?(:attachments) ? entry.attachments : []
    end

    def load_key
      return if @key

      path = File.join(@root, "key")
      @key = File.read(path).strip
    end

    def load_releases
      material("releases").each do |entry|
        release = Release.from_material(entry)
        verify!(release.payload, release.signature, "release #{release.id}")
        @releases[release.id.to_s] = release
      end
    end

    def load_pages
      material("pages").each do |entry|
        page = Page.from_material(entry)
        @pages[page.id.to_s] = page
      end
    end

    def load_evidence
      material("evidence").each do |entry|
        evidence = Evidence.from_material(entry)
        verify!(evidence.payload, evidence.signature, "evidence #{evidence.id}")
        @evidence << evidence
      end
    end

    def load_candidates
      @candidates = CandidateIndex.new(material("candidates"))
    end

    def load_handoffs
      material("handoffs").each do |entry|
        handoff = Handoff.from_material(entry)
        verify!(handoff.payload, handoff.signature, "handoff #{handoff.id}")
        @handoffs << handoff
      end
    end

    def valid_evidence
      @evidence.select do |evidence|
        page = @pages[evidence.page_id.to_s]
        page && @releases.key?(evidence.release_id.to_s) && page.observation(evidence.key)
      end
    end

    def valid_handoffs
      @handoffs.select do |handoff|
        handoff.occurrences.any? do |ref|
          page = @pages[ref.page_id.to_s]
          page && page.observation(ref.key)
        end
      end
    end

    def verify!(payload, signature, label)
      return if Signature.verify(@key, payload, signature)

      raise InvalidSignature, "signature verification failed for #{label}"
    end

    def material(name)
      path = File.join(@root, "#{name}.json")
      return [] unless File.exist?(path)

      JSON.parse(File.read(path))
    rescue JSON::ParserError => e
      raise MaterialError, "malformed material #{path}: #{e.message}"
    end
  end
end
