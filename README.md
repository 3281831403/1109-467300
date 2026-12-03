# Base64

The Base64 module provides for the encoding (`#encode64`, `#strict_encode64`,
`#urlsafe_encode64`) and decoding (`#decode64`, `#strict_decode64`,
`#urlsafe_decode64`) of binary data using a Base64 representation.

## Installation

Add this line to your application's Gemfile:

```ruby
gem 'base64'
```

And then execute:

    $ bundle install

Or install it yourself as:

    $ gem install base64

## Usage

A simple encoding and decoding.

```ruby
require "base64"

enc   = Base64.encode64('Send reinforcements')
                    # -> "U2VuZCByZWluZm9yY2VtZW50cw==\n"
plain = Base64.decode64(enc)
                    # -> "Send reinforcements"
```

The purpose of using base64 to encode data is that it translates any
binary data into purely printable characters.

## Streaming repackaging

For large attachments that arrive in arbitrary-sized character chunks,
`Base64::Transfer` repackages a URL-safe or strict Base64 *character stream*
into the newline-wrapped standard Base64 produced by `Base64.encode64`,
without ever holding the whole attachment in memory.

The original bytes are read once, validated and decoded a quartet at a time,
digested, and spooled as finished 60-character lines into a staging IO.
Nothing is published until `finish` certifies the tail; an invalid tail (for
example a one-character unpadded residual) keeps the confirmed prefix staged
but never commits the artifact, and reports the first uncertifiable supplied
byte offset.

```ruby
require "base64/transfer"

receiver = Base64::Transfer::Receiver.new(
  mode: Base64::Transfer::URLSAFE_UNPADDED, # or Base64::Transfer::STRICT
  entry: "attachment-12"
)
supplier = Base64::Transfer::Supplier.new(source_io, entry: "attachment-12")

while (chunk = supplier.send_chunk(4096)) && !chunk.empty?
  receiver.push(chunk)
  if receiver.line_boundary?
    token = receiver.confirm!             # credential for the confirmed prefix
    supplier.confirm!(token.source_offset)
  end
end

committed = receiver.finish              # raises Base64::Transfer::InvalidInput
committed.read                           # == Base64.encode64(original_bytes)
committed.digest_hex                     # digest of the decoded original bytes
```

After an interruption, `rollback!` discards an unconfirmed partial line, or
`resume(token)` continues from a confirmed whole line using credentials that
carry the real target offset, the body-side read position, and a signature
over the confirmed prefix. Credentials that name another staged entry raise
`Base64::Transfer::Conflict`.

## Development

After checking out the repo, run `bin/setup` to install dependencies. Then, run `rake test` to run the tests. You can also run `bin/console` for an interactive prompt that will allow you to experiment.

To install this gem onto your local machine, run `bundle exec rake install`. To release a new version, update the version number in `version.rb`, and then run `bundle exec rake release`, which will create a git tag for the version, push git commits and tags, and push the `.gem` file to [rubygems.org](https://rubygems.org).

## Contributing

Bug reports and pull requests are welcome on GitHub at https://github.com/ruby/base64.

