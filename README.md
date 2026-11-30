# Feedjira

[![Build Status][actions-badge]][actions] [![Code Climate][code-climate-badge]][code-climate]

[actions-badge]: https://github.com/feedjira/feedjira/actions/workflows/ruby.yml/badge.svg?branch=main
[actions]: https://github.com/feedjira/feedjira/actions?query=branch%3Amain
[code-climate-badge]: https://codeclimate.com/github/feedjira/feedjira/badges/gpa.svg
[code-climate]: https://codeclimate.com/github/feedjira/feedjira
[gitter-badge]: https://badges.gitter.im/feedjira/feedjira.svg

Feedjira is a Ruby library designed to parse feeds.

## Installation

Add this line to your application's Gemfile:

```ruby
gem "feedjira"
```

## Parsing

An example of parsing a feed with Feedjira:

```ruby
xml = HTTParty.get(url).body
feed = Feedjira.parse(xml)
feed.entries.first.title
# => "Announcing version 3.0"
```

## Specifying parser

If you have the XML and just want to provide a parser class for one parse, you
can specify that using `parse` with the parser option:

```ruby
Feedjira.parse(xml, parser: MyAwesomeParser)
```

## Adding attributes to all feeds types / all entries types

```ruby
# Add the generator attribute to all feed types
Feedjira::Feed.add_common_feed_element("generator")
xml = HTTParty.get("http://www.pauldix.net/atom.xml").body
Feedjira.parse(xml).generator
# => "TypePad"
```

## Adding attributes to only one class

If you want to add attributes for only one class you simply have to declare them
in the class

```ruby
# Add some GeoRss information
class Feedjira::Parser::RSSEntry
  element "georss:elevation", as: :elevation
end

# Fetch a feed containing GeoRss info and print them
url = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/significant_week.atom"
xml = HTTParty.get(url).body
Feedjira.parse(xml).entries.each do |entry|
  puts "Elevation: #{entry.elevation}"
end
```

## Adding attributes to only one parse

The class-level declarations above change every parse. To read extra fields
without leaving anything behind, declare them for a single parse instead:

```ruby
feed = Feedjira.parse(xml, fields: {
  # Read the feed-level <forensic:rating> into feed.score
  feed: { "forensic:rating" => "score" },
  # Read the entry-level <forensic:rating> into entry.score
  entry: { "forensic:rating" => "score" }
})

feed.score                 # => "2"
feed.entries.first.score   # => "9"
```

Each declaration names the concrete XML tag (including its prefix), whether to
read it from the `feed` or the `entry`, and the name to expose on that result.
Tags can also be described with a namespace URI or prefix:

```ruby
Feedjira::Parser::Atom.parse(
  xml,
  entry: { namespace: "http://example.com/forensic", name: "rating", as: "score" }
)
```

A declaration only exists for that one result. It does not add methods to the
parser classes, entries parsed normally, or later parses. If an entry has no
matching tag, its extension value is `nil`; the feed-level value is never used
as a fallback. Use `extensions`, `extension(name)`, or `extension?(name)` to
inspect the values a parse produced.

Declaring an extension under a native name such as `title` does not replace the
ordinary accessor: `feed.title` and `entry.title` keep returning the native
title, while `feed.extension(:title)` returns the extension value.

When parsing entry fragments directly, the same declarations can be passed to
an entry class:

```ruby
Feedjira::Parser::AtomEntry.parse(entry_xml, fields: { "forensic:rating" => "score" })
```

For a parser class you can also build a one-off scoped class, which is useful
when several parses must proceed independently:

```ruby
entry_scorer = Feedjira::Parser::Atom.with_fields(entry: { "forensic:rating" => "score" })
feed_scorer = Feedjira::Parser::Atom.with_fields(feed: { "forensic:rating" => "score" })

first = entry_scorer.new
second = feed_scorer.new
first.parse(xml)
second.parse(xml)

first.entries.first.score # => "9"
second.score             # => "2"
```

## Configuration

### Parsers

#### Adding a custom parser

You can insert your own parser at the front of the available parser list by:

```ruby
Feedjira.configure do |config|
  config.parsers.unshift(MyAwesomeParser)
end
```

Now when you call `Feedjira.parse`, `MyAwesomeParser` will be the first one to
get a chance to parse the feed.

#### Explicitly set all available parsers

Feedjira can be configured to use a specific set of parsers and in a specific order:

```ruby
Feedjira.configure do |config|
  config.parsers = [
    Feedjira::Parser::ITunesRSS,
    MyAwesomeParser,
    Feedjira::Parser::RSS
  ]
end
```

#### Stripping whitespace from XML

Feedjira can be configured to strip all whitespace but defaults to lstrip only:

```ruby
Feedjira.configure do |config|
  config.strip_whitespace = true
end
```

## Contributing

Bug reports and pull requests are welcome on GitHub at
https://github.com/feedjira/feedjira. This project is intended to be a safe,
welcoming space for collaboration, and contributors are expected to adhere to
the [Contributor Covenant](http://contributor-covenant.org) code of conduct.

## Projects that use Feedjira

Feedjira is used in some awesome projects around the web - from RSS readers to
add-ons and everything in between. Here are some of them:

* [Feedbin][]: Feedbin bills itself as a fast, simple RSS reader that delivers a
  great reading experience. It's a paid RSS reader that integrates with mobile
  apps and it even has a fully featured API!

* [Stringer][]: Stringer is a self-hosted, anti-social RSS reader. It's an
  open-source project that's easy to deploy to any host, there's even a
  one-click button to deploy on Heroku.

* [BlogFeeder][]: BlogFeeder is a paid Shopify App that makes it easy for you to
  import any external blog into your Shopify store. It helps improve your
  store's SEO and keeps your blogs in sync, plus a lot more.

* [Feedbunch][]: Feedbunch is an open source feed reader built to fill the hole
  left by Google Reader. It aims to support all features of Google Reader and
  actually improve on others.

* [The Old Reader][old]: The Old Reader advertises as the ultimate social RSS
  reader. It's free to start and also has a paid premium version. There's an API
  and it integrates with many different mobile apps.

* [Solve for All][solve]: Solve for All combines search engine and feed parsing
  while protecting your privacy. It's even extendable by the community!
  
* [Feedi API][feedi]: Feedi simplifies how you handle RSS, Atom, or JSON feeds. You can add and keep track of your favourite           feed data with a simple and clean REST API. All entries are enriched by Machine Learning and Semantic engines.

* [Breaker][breaker]: The social podcast app

* [Huginn][huginn]: Huginn is a system for building agents that perform automated tasks for you online.

[Feedbin]: https://feedbin.com/
[Stringer]: https://github.com/swanson/stringer
[BlogFeeder]: https://apps.shopify.com/blogfeeder
[Feedbunch]: https://github.com/amatriain/feedbunch
[old]: http://theoldreader.com/
[solve]: https://solveforall.com/
[feedi]: https://github.com/davidesantangelo/feedi
[breaker]: https://breaker.audio
[huginn]: https://github.com/huginn/huginn

Note: to get your project on this list, simply [send an email](mailto:feedjira@gmail.com)
with your project's details.
