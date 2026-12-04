# frozen_string_literal: true
require 'http/cookie'
require 'time'
require 'uri'

class HTTP::CookieJar
  # A local, deterministic replayer for historical Set-Cookie
  # receipts.
  #
  # A receipt is a triple of a Set-Cookie header value, its request
  # origin and the fixed time at which it was received.  Receipts are
  # replayed through the very same parsing (HTTP::Cookie.parse) and jar
  # recording (HTTP::CookieJar#add/#delete) code paths as ordinary
  # responses, while every effective attribute change is kept in an
  # event log so that any later cookie selection can be traced back to
  # the response header and the exact attribute ranges that produced
  # it, including rejected and unknown attributes.
  #
  # Each receipt carries an arbitrary, caller-assigned +occurrence+
  # identifier (an "occurrence number").  Replaying a receipt with an
  # occurrence that has already been processed is a no-op and returns
  # the original receipt, so replaying history never rewrites it; the
  # same header text under a new occurrence number is still recorded
  # as a genuine update.
  class Replay
    # One parsed cookie definition within a Receipt and the effect it
    # actually had on the jar.
    class Event
      # :call-seq:
      #   new(replay, receipt, index, cookie, action, replaces, cookie_origin)
      def initialize(replay, receipt, index, cookie, action, replaces, cookie_origin)
        @replay = replay
        @receipt = receipt
        @index = index
        @cookie = cookie
        @action = action
        @replaces = replaces
        @cookie_origin = cookie_origin
      end

      # Sequence number of the receipt this event belongs to, starting
      # at one.
      def sequence
        @receipt.sequence
      end

      # Zero-based position of this cookie definition within its
      # receipt's Set-Cookie header.
      attr_reader :index

      # The caller-assigned occurrence identifier of the receipt.
      def occurrence
        @receipt.occurrence
      end

      # The fixed receive time of the receipt.
      def received_at
        @receipt.received_at
      end

      # The origin URI of the response that produced the event.
      def origin
        @receipt.origin
      end

      # The HTTP::Cookie object as parsed and recorded.
      attr_reader :cookie

      # What happened to the jar slot identified by
      # [cookie.domain, cookie.path, cookie.name]:
      #
      # :added:: a new slot was created
      # :replaced:: a live cookie in the slot was overwritten;
      #             #replaces points at the displaced event
      # :deleted:: the slot's live cookie was expired and removed;
      #            #replaces points at the removed event
      attr_reader :action

      # The previous Event in the same slot when #action is :replaced
      # or :deleted, otherwise nil.
      attr_reader :replaces

      # Trace hash of the cookie definition inside the original
      # Set-Cookie header, as produced by HTTP::Cookie::Scanner:
      #
      #   { range: byte range, raw: source substring,
      #     attributes: [ { name:, range:, raw:, known:, accepted: } ] }
      attr_reader :cookie_origin

      # The Receipt this event belongs to.
      attr_reader :receipt

      # Returns the attribute trace hash named +aname+ (downcased), or
      # nil if the cookie definition did not carry such an attribute.
      # A returned hash with <code>accepted: false</code> is an
      # attribute that lost out; one with <code>known: false</code> is
      # an unknown attribute.
      def attribute_origin(aname)
        return nil unless @cookie_origin
        @cookie_origin[:attributes].find { |attr| attr[:name] == aname.to_s.downcase }
      end

      # All attribute trace hashes of this cookie definition.
      def attribute_origins
        @cookie_origin ? @cookie_origin[:attributes] : []
      end

      # Every event ever recorded for this cookie's slot
      # (domain/path/name), in receipt order.
      def history
        @replay.events_for(@cookie.domain, @cookie.path, @cookie.name)
      end

      def inspect
        '#<%s seq=%d occurrence=%p action=%s cookie=%s>' % [
          self.class, sequence, occurrence, action, cookie
        ]
      end
    end

    # A recorded reception: header value, origin, fixed receive time
    # and the events its cookies produced.
    class Receipt
      def initialize(sequence, occurrence, received_at, origin, set_cookie, events, cookie_origins)
        @sequence = sequence
        @occurrence = occurrence
        @received_at = received_at
        @origin = origin
        @set_cookie = set_cookie
        @events = events
        @cookie_origins = cookie_origins
      end

      # One-based sequence number in replay order.
      attr_reader :sequence

      # The caller-assigned occurrence identifier.
      attr_reader :occurrence

      # The fixed receive time (a Time).
      attr_reader :received_at

      # The parsed origin URI.
      attr_reader :origin

      # The original Set-Cookie header value.
      attr_reader :set_cookie

      # Event objects produced by this receipt, in header order.
      attr_reader :events

      # Per-cookie scanner trace hashes, aligned with #events.
      attr_reader :cookie_origins

      # Returns the source substring of the whole header covered by
      # the given trace hash's range.
      def slice(origin_trace)
        @set_cookie[origin_trace[:range]]
      end

      # Flat list of every attribute trace hash found in this receipt,
      # each paired with its owning event.
      def attribute_origins
        @events.flat_map { |event|
          event.attribute_origins.map { |attr| [event, attr] }
        }
      end

      def inspect
        '#<%s seq=%d occurrence=%p events=%d>' % [
          self.class, sequence, occurrence, events.size
        ]
      end
    end

    # A cookie chosen by Replay#cookies, paired with the Event that
    # currently occupies its slot so the selection is traceable.
    class Selection
      def initialize(event)
        @event = event
      end

      # The Event whose cookie occupies the slot.
      attr_reader :event
      alias source event

      # The selected HTTP::Cookie object.
      def cookie
        @event.cookie
      end

      # The full slot history behind this selection.
      def history
        @event.history
      end

      # Trace hash of the winning cookie definition.
      def cookie_origin
        @event.cookie_origin
      end

      # Attribute traces of the winning cookie.
      def attribute_origins
        @event.attribute_origins
      end

      # Attribute trace named +aname+ on the winning cookie.
      def attribute_origin(aname)
        @event.attribute_origin(aname)
      end

      # Convenience readers delegated to the selected cookie.
      def name; cookie.name; end
      def value; cookie.value; end
      def domain; cookie.domain; end
      def path; cookie.path; end
      def expires; cookie.expires; end
      def max_age; cookie.max_age; end
      def created_at; cookie.created_at; end
      def secure?; cookie.secure?; end
      def httponly?; cookie.httponly?; end
      def for_domain?; cookie.for_domain?; end
      def cookie_value; cookie.cookie_value; end
      alias to_s cookie_value

      def inspect
        '#<%s cookie=%s event=%s>' % [self.class, cookie, event]
      end
    end

    # Generates a replayer.  If +jar+ is given it is used as the
    # backing jar (and mutated as receipts are replayed); otherwise a
    # fresh HTTP::CookieJar with the default hash store is created.
    def initialize(jar = nil)
      @jar = jar || HTTP::CookieJar.new
      @receipts = []
      @events = []
      @occurrences = {}
      # [domain, path, name] => Event currently occupying the slot
      @slots = {}
    end

    # The backing HTTP::CookieJar, which reflects the state after all
    # replayed receipts.
    attr_reader :jar

    # All receipts in replay order.
    attr_reader :receipts

    # All events in replay order.
    attr_reader :events

    # Replays one Set-Cookie +set_cookie+ header received from
    # +origin+ at the fixed time +received_at+ (a Time), tagged with
    # the caller-assigned +occurrence+ identifier.
    #
    # The header is parsed with HTTP::Cookie.parse using the same
    # scanner and acceptance rules as HTTP::CookieJar#parse, with
    # +received_at+ used as the creation time, and the resulting
    # cookies are recorded into the backing jar.  Every effective
    # change (add, replacement or expiration-driven deletion) is
    # logged as an Event with scanner-level origin traces.
    #
    # If +occurrence+ was already replayed, the recorded Receipt is
    # returned without touching the jar or the log.
    def replay(set_cookie, origin, received_at:, occurrence:)
      if (receipt = @occurrences[occurrence])
        return receipt
      end

      time = Replay.coerce_time(received_at)
      origin_uri = HTTP::Cookie::URIParser.parse(origin)
      cookie_origins = []
      cookies = HTTP::Cookie.parse(
        set_cookie, origin,
        :created_at => time, :origins => cookie_origins
      )

      sequence = @receipts.size + 1
      receipt_events = []

      cookies.each_with_index { |cookie, index|
        key = slot_key(cookie)
        previous = @slots[key]
        if cookie.expired?(time)
          action = :deleted
          if previous
            @jar.delete(previous.cookie)
            @slots.delete(key)
          end
        else
          action = previous ? :replaced : :added
          @jar.add(cookie)
        end
        event = Event.new(
          self, nil, index, cookie, action, previous,
          cookie_origins[index]
        )
        receipt_events << event
        @events << event
        @slots[key] = event unless action == :deleted
      }

      receipt = Receipt.new(
        sequence, occurrence, time, origin_uri, set_cookie,
        receipt_events, cookie_origins
      )
      receipt_events.each { |event| event.instance_variable_set(:@receipt, receipt) }

      @receipts << receipt
      @occurrences[occurrence] = receipt
      receipt
    end

    # Selects the cookies that would really be sent to +url+ at the
    # fixed time +time+ (defaults to Time.now).  Only receipts
    # received at or before +time+ are taken into account; their
    # cookies are recorded into a fresh jar through the ordinary
    # HTTP::CookieJar#add/#delete entry points and selection is then
    # performed by HTTP::CookieJar#cookies with +time+ as the fixed
    # clock, so the real store recording, expiry, domain/path/security
    # matching and path-length/creation-time ordering are all used as
    # the reference.  Each selected cookie is paired with the Event
    # that occupied its slot at that point in time.
    #
    # Returns an array of Selection objects.
    def cookies(url, time = Time.now)
      time = Replay.coerce_time(time)
      jar, slots = materialize(time)
      jar.cookies(url, time: time).map { |cookie|
        event = slots[slot_key(cookie)]
        Selection.new(event) if event
      }.compact
    end

    # Returns the Receipt recorded under the given occurrence
    # identifier, or nil if no receipt carries it.
    def receipt(occurrence)
      @occurrences[occurrence]
    end

    # Tells whether a receipt with the given occurrence identifier has
    # already been replayed.
    def replayed?(occurrence)
      @occurrences.key?(occurrence)
    end

    # Replays every receipt received at or before +time+ into a fresh
    # jar and returns the jar together with a map of slot keys to the
    # Event occupying each slot at that point in time.
    def materialize(time)
      jar = HTTP::CookieJar.new
      slots = {}
      @events.each { |event|
        next if event.received_at > time
        key = slot_key(event.cookie)
        if event.action == :deleted
          jar.delete(event.cookie)
          slots.delete(key)
        else
          jar.add(event.cookie)
          slots[key] = event
        end
      }
      [jar, slots]
    end

    # Events recorded for the slot identified by +domain+, +path+ and
    # +name+, in replay order.
    def events_for(domain, path, name)
      @events.select { |event|
        cookie = event.cookie
        cookie.domain == domain && cookie.path == path &&
          cookie.name == name
      }
    end

    # All events for cookies named +name+, optionally restricted to a
    # +domain+ and/or +path+.
    def history(name, domain: nil, path: nil)
      @events.select { |event|
        cookie = event.cookie
        cookie.name == name &&
          (domain.nil? || cookie.domain == domain) &&
          (path.nil? || cookie.path == path)
      }
    end

    # The event currently occupying the slot of +cookie+ (or of the
    # given domain/path/name), or nil if the slot is empty.
    def current_event(domain, path, name)
      @slots[[domain, path, name]]
    end

    def self.coerce_time(time)
      case time
      when Time
        time
      when DateTime
        time.to_time
      else
        Time.parse(time)
      end
    end

    private

    def slot_key(cookie)
      [cookie.domain, cookie.path, cookie.name]
    end
  end
end
