require 'mustache/context_miss'
require 'mustache/data_pin'

class Mustache

  # A Context represents the context which a Mustache template is
  # executed within. All Mustache tags reference keys in the Context.
  #
  # When a FragmentStream is bound, each first-time lookup claims the
  # next fragment from the stream exactly once. The claim, including the
  # stack depth it was hit at, is pinned in a journal. A retry of the
  # same row replays that journal position by position; only lookups at
  # positions never reached before may claim further fragments.
  #
  class Context

    # Initializes a Mustache::Context.
    #
    # @param [Mustache] mustache A Mustache instance.
    #
    def initialize(mustache)
      @stack = [mustache]
      @partial_template_cache = {}
      @fragment_stream = nil
      @journal = []
      @replay_cursor = 0
      @replaying = false
      @row_base_depth = @stack.length
    end

    # A {{>partial}} tag translates into a call to the context's
    # `partial` method, which would be this sucker right here.
    #
    # If the Mustache view handling the rendering (e.g. the view
    # representing your profile page or some other template) responds
    # to `partial`, we call it and render the result.
    #
    def partial(name, indentation = '')
      # Look for the first Mustache in the stack.
      mustache = mustache_in_stack

      # Indent the partial template by the given indentation.
      part = mustache.partial(name).to_s.gsub(/^/, indentation)

      # Get a template object for the partial and render the result.
      template_for_partial(part).render(self)
    end

    def template_for_partial(partial)
      @partial_template_cache[partial] ||= Template.new(partial)
    end

    # Find the first Mustache in the stack.
    #
    # If we're being rendered inside a Mustache object as a context,
    # we'll use that one.
    #
    # @return [Mustache] First Mustache in the stack.
    #
    def mustache_in_stack
      @mustache_in_stack ||= @stack.find { |frame| frame.is_a?(Mustache) }
    end

    # Allows customization of how Mustache escapes things.
    #
    # @param [Object] value Value to escape.
    #
    # @return [String] Escaped string.
    #
    def escape(value)
      mustache_in_stack.escape(value)
    end

    # Adds a new object to the context's internal stack.
    #
    # @param [Object] new_obj Object to be added to the internal stack.
    #
    # @return [Context] Returns the Context.
    #
    def push(new_obj)
      @stack.unshift(new_obj)
      @mustache_in_stack = nil
      self
    end

    # Removes the most recently added object from the context's
    # internal stack.
    #
    # @return [Context] Returns the Context.
    #
    def pop
      @stack.shift
      @mustache_in_stack = nil
      self
    end

    # Can be used to add a value to the context in a hash-like way.
    #
    # context[:name] = "Chris"
    def []=(name, value)
      push(name => value)
    end

    # Alias for `fetch`.
    def [](name)
      fetch(name, nil)
    end

    # Do we know about a particular key? In other words, will calling
    # `context[key]` give us a result that was set. Basically.
    def has_key?(key)
      fetch(key, false)
    rescue ContextMiss
      false
    end

    # Similar to Hash#fetch, finds a value by `name` in the context's
    # stack. You may specify the default return value by passing a
    # second parameter.
    #
    # If no second parameter is passed (or raise_on_context_miss is
    # set to true), will raise a ContextMiss exception on miss.
    def fetch(name, default = :__raise)
      entry = replay_entry(name)

      if entry
        push(entry[:fragment]) if entry[:fragment]

        if entry.key?(:value)
          return entry[:value]
        elsif default == :__raise || mustache_in_stack.raise_on_context_miss?
          raise ContextMiss.new("Can't find #{name} in #{@stack.inspect}")
        else
          return entry[:default]
        end
      end

      fetch_depth = @stack.length
      claimed_frame = claim_fragment_frame

      @stack.each_with_index do |frame, depth|
        # Prevent infinite recursion.
        next if frame == self

        value = find(frame, name, :__missing)
        next if :__missing == value

        pin_hit(name, fetch_depth, depth, value, claimed_frame)
        return value
      end

      pin_miss(name, fetch_depth, default, claimed_frame)

      if default == :__raise || mustache_in_stack.raise_on_context_miss?
        raise ContextMiss.new("Can't find #{name} in #{@stack.inspect}")
      else
        default
      end
    end

    # Finds a key in an object, using whatever method is most
    # appropriate. If the object is a hash, does a simple hash lookup.
    # If it's an object that responds to the key as a method call,
    # invokes that method. You get the idea.
    #
    # @param [Object] obj The object to perform the lookup on.
    # @param [String,Symbol] key The key whose value you want
    # @param [Object] default An optional default value, to return if the key is not found.
    #
    # @return [Object] The value of key in object if it is found, and default otherwise.
    #
    def find(obj, key, default = nil)
      return find_in_hash(obj.to_hash, key, default) if obj.respond_to?(:to_hash)

      unless obj.respond_to?(key)
        # no match for the key, but it may include a hyphen, so try again replacing hyphens with underscores.
        key = key.to_s.tr('-', '_')
        return default unless obj.respond_to?(key)
      end

      meth = obj.method(key) rescue proc { obj.send(key) }
      meth.arity == 1 ? meth.to_proc : meth.call
    end

    def current
      @stack.first
    end

    # Binds a read-once FragmentStream to this context and opens the
    # first row. The same context (and its compiled partial cache) can
    # then be reused across every row of the batch. Frames pushed before
    # the binding are treated as outer frames and stay in place.
    def bind_fragment_stream(stream)
      @fragment_stream = stream
      @row_base_depth = @stack.length
      @journal = []
      @replay_cursor = 0
      @replaying = false
      self
    end

    def fragment_stream
      @fragment_stream
    end

    # The pinned lookup journal for the row currently being rendered.
    attr_reader :journal

    # Opens a new row. Claims from previous rows stay consumed on the
    # stream, but the pinning journal starts empty.
    def begin_row
      restore_row_stack
      @row_base_depth = @stack.length
      @journal = []
      @replay_cursor = 0
      @replaying = false
      self
    end

    # Re-attempts the current row after a failure. Every lookup already
    # visited is replayed from the journal with its original value and
    # hit depth; the stream is only touched by genuinely new positions.
    def retry_row
      restore_row_stack
      @replay_cursor = 0
      @replaying = true
      self
    end

    # Gives the current row back to the caller. Its claimed fragments
    # stay consumed on the stream, but their pins are discarded so the
    # next row claims fresh fragments. Frames leaked by the failed
    # inner render are removed and can't take part in later lookups.
    def return_row
      restore_row_stack
      @journal = []
      @replay_cursor = 0
      @replaying = false
      self
    end

    # Finishes a successful row. Retries must consume the whole pinned
    # journal; a changed branch that skips a visited lookup position is
    # a ReplayConflict.
    def complete_row
      if @replaying && @replay_cursor < @journal.length
        entry = @journal[@replay_cursor]
        raise ReplayConflict.new(
          @replay_cursor, entry[:key], entry[:fetch_depth],
          :__row_completed, @stack.length
        )
      end
      restore_row_stack
      @replaying = false
      self
    end

    # Unbinds the stream and drops every pin, leaving the ordinary
    # context behavior in place.
    def unbind_fragment_stream
      restore_row_stack
      @fragment_stream = nil
      @journal = []
      @replay_cursor = 0
      @replaying = false
      @row_base_depth = @stack.length
      self
    end

    private

    # While a row is being replayed, returns the pinned journal entry
    # for the next lookup position, or nil when the position has never
    # been visited before. A mismatched key or stack depth means the
    # retry walked a different lookup position or branch, which is a
    # locatable ReplayConflict.
    def replay_entry(name)
      return nil unless @replaying
      return nil if @replay_cursor >= @journal.length

      entry = @journal[@replay_cursor]
      if entry[:key] != name.to_sym || entry[:fetch_depth] != @stack.length
        raise ReplayConflict.new(
          @replay_cursor, entry[:key], entry[:fetch_depth],
          name.to_sym, @stack.length
        )
      end

      @replay_cursor += 1
      entry
    end

    # First touch of a new lookup position: claim the next stream
    # fragment, if any, and push it as the top frame. A fragment whose
    # hash does not register the key simply fails through to the outer
    # frames, exactly like any other frame. When the stream is
    # exhausted nothing is claimed and the lookup uses the outer frames.
    def claim_fragment_frame
      return nil if @fragment_stream.nil?

      fragment = @fragment_stream.next_fragment
      push(fragment)
      fragment
    rescue FragmentExhausted
      nil
    end

    def pin_hit(name, fetch_depth, hit_depth, value, fragment)
      return if @fragment_stream.nil?

      @journal << {
        key: name.to_sym,
        fetch_depth: fetch_depth,
        hit_depth: hit_depth,
        value: value,
        fragment: fragment
      }
      @replay_cursor += 1
    end

    def pin_miss(name, fetch_depth, default, fragment)
      return if @fragment_stream.nil?

      @journal << {
        key: name.to_sym,
        fetch_depth: fetch_depth,
        hit_depth: nil,
        default: default,
        fragment: fragment
      }
      @replay_cursor += 1
    end

    def restore_row_stack
      while @stack.length > @row_base_depth
        pop
      end
    end

    # Fetches a hash key if it exists, or returns the given default.
    def find_in_hash(obj, key, default)
      return obj[key]      if obj.has_key?(key)
      return obj[key.to_s] if obj.has_key?(key.to_s)
      return obj[key]      if obj.respond_to?(:default_proc) && obj.default_proc && obj[key]

      # If default is :__missing then we are from #fetch which is hunting through the stack
      # If default is nil then we are reducing dot notation
      if :__missing != default && mustache_in_stack.raise_on_context_miss?
        raise ContextMiss.new("Can't find #{key} in #{obj}")
      else
        obj.fetch(key, default)
      end
    end
  end
end
