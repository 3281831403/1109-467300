# Mechanize

* https://www.rubydoc.info/gems/mechanize/
* https://github.com/sparklemotion/mechanize

[![Test suite](https://github.com/sparklemotion/mechanize/actions/workflows/ci.yml/badge.svg)](https://github.com/sparklemotion/mechanize/actions/workflows/ci.yml)


## Description

The Mechanize library is used for automating interaction with websites. Mechanize automatically stores and sends cookies, follows redirects, and can follow links and submit forms.  Form fields can be populated and submitted. Mechanize also keeps track of the sites that you have visited as a history.


## Dependencies

* Ruby >= 2.6
* Gems:
  * `addressable`
  * `domain_name`
  * `http-cookie`
  * `mime-types`
  * `net-http-digest_auth`
  * `net-http-persistent`
  * `nokogiri`
  * `rubyntlm`
  * `webrick`
  * `webrobots`


## Support:

The bug tracker is available here:

* https://github.com/sparklemotion/mechanize/issues


## Examples

If you are just starting, check out [GUIDE.rdoc](https://github.com/sparklemotion/mechanize/blob/main/GUIDE.rdoc) or [EXAMPLES.rdoc](https://github.com/sparklemotion/mechanize/blob/main/EXAMPLES.rdoc).


## Two-phase prepare/submit with charset negotiation

`Mechanize::Ledger` adds an optional prepare/submit workflow for URL-encoded
forms.  The same rendered body is sent to a validation desk (`prepare`) and,
with the returned prepare ticket, to a registration desk (`submit`).  Both
desks announce the charsets they currently accept (the registration desk's
order is the negotiation priority) and a body size limit.  The negotiator
picks the first charset that both desks approve and in which every
actually-successful control round-trips verbatim -- duplicate names keep
document order and the clicked submit button (including its own
`formaction` and name/value) is included; disabled controls are excluded.

```ruby
require 'mechanize'

agent  = Mechanize.new
client = Mechanize::Ledger::Client.new(agent)

page = agent.get('http://ledger.example/form.html')
form = page.forms.first
button = form.button_with(value: '普通')

# Fetches each desk's /ledger/capabilities, negotiates the common charset and
# renders the body once through the normal Mechanize form pipeline.
prepared = client.build_prepared(
  form, button,
  registration: 'http://registration.example',
  validation:   'http://validation.example'
)

client.prepare(prepared, validation_base: 'http://validation.example')
client.submit(prepared,   registration_base: 'http://registration.example')
```

A prepare ticket is bound to the protocol generation, charset and body
digest.  If the protocol generation changes before submit and the old ticket
is rejected (`Mechanize::Ledger::TicketRejected` with `ticket_superseded`),
discard the ticket and prepare a fresh body against the current
capabilities; the old receipt must never be reused with a different encoding.
Submitting a valid ticket repeatedly is idempotent on the double desks.
When no charset or limit can satisfy both desks,
`Mechanize::Ledger::NegotiationConflict` carries a structured report naming
the blocking control, approved charset or body limit.

The repository ships socket-free local doubles that record the exact bytes
each desk received, the fields read back per announced charset and the
reception generation:

```
bundle exec ruby examples/ledger_device_registry.rb
bundle exec ruby -Ilib test/test_mechanize_ledger_prepare_submit.rb
```

`Mechanize::Ledger::DoubleDesk#serve_webrick` provides the same double over a
real loopback WEBrick server when sockets are available.  Ordinary
`form.submit` / `agent.submit` usage is unchanged.


## Developers

Use bundler to install dependencies:

```
bundle install
```

Run all tests with:

```
bundle exec rake test
```

See also Mechanize::TestCase to read about the built-in testing infrastructure.


### Security and Vulnerability Reporting

Please report vulnerabilities at https://github.com/sparklemotion/mechanize/security

See [SECURITY.md](SECURITY.md) for full information and description of our security policy.


## Authors

* Eric Hodel
* Akinori MUSHA
* Aaron Patterson
* Lee Jarvis
* Mike Dalessio


## Acknowledgments

This library was heavily influenced by its namesake in the Perl world.  A big
thanks goes to [Andy Lester](http://petdance.com), the author of the original Perl module WWW::Mechanize which is available [here](http://search.cpan.org/dist/WWW-Mechanize/). Ruby Mechanize would not be around without you!

Thank you to Michael Neumann for starting the Ruby version. Thanks to everyone who's helped out in various ways. Finally, thank you to the people using this library!

## License

This library is distributed under the MIT license. Please see [LICENSE.txt](https://github.com/sparklemotion/mechanize/blob/main/LICENSE.txt).
