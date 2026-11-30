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

## Synthesizing a chapter table

`Feedjira::ChapterTable` rebuilds the chapter index shown when original
programs overlap. It only consumes the original feed chapters and the editing
work order — no audio is needed.

The work order splits each track into finite, half-open intervals `[s, e)`.
Inside an interval the source timeline and the display weight are affine:

- source time: `origin + slope * (t - start)`
- weight: `weight_origin + weight_slope * (t - start)`

All coefficients are rational (`Rational`), so comparisons such as an exact
weight tie never float. At every point the active track with the greatest
weight wins; exact ties follow work-order track order. With no active track
the result is empty rather than a continuation of the previous chapter.

```ruby
chapter_table = Feedjira::ChapterTable

a = chapter_table::Interval.new(
  track_index: 0, start_time: 4000, end_time: 4002,
  origin: 0, slope: 1, weight_origin: 1, weight_slope: 0
)
b = chapter_table::Interval.new(
  track_index: 1, start_time: 4000, end_time: 4002,
  origin: Rational(37, 4), slope: 1,
  weight_origin: Rational(3, 4), weight_slope: 1
)

chapters = [
  [chapter_table::SourceChapter.new(
    source_index: 0, chapter_index: 0, start_time: 0, title: "A 开场")],
  [chapter_table::SourceChapter.new(
     source_index: 1, chapter_index: 0, start_time: 0, title: "B 前章"),
   chapter_table::SourceChapter.new(
     source_index: 1, chapter_index: 1, start_time: 10, title: "B 后章")]
]

result = chapter_table::Builder.new(
  range: [4000, 4002], intervals: [a, b], chapters: chapters
).build

result.chapter_at(4000).title # => "A 开场"
result.chapter_at(4001).title # => "B 后章"
```

`result.rows` are the segments a display client can actually reopen: integer
millisecond spans plus exact continuous-axis bounds and full provenance
(`source_index`, `chapter_index`, `source_start_time`). State changes are
found as event points instead of per-millisecond scans, so production ranges
stay cheap. `result.hidden_ranges` lists chapters that were genuinely in force
on the continuous axis but owned no integer display time, and
`result.empty_ranges` lists spans with no active track.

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
