<!--- This file is synced from hanakai-rb/repo-sync -->

[actions]: https://github.com/dry-rb/dry-transformer/actions
[chat]: https://discord.gg/naQApPAsZB
[forum]: https://discourse.hanakai.org
[rubygem]: https://rubygems.org/gems/dry-transformer

# dry-transformer [![Gem Version](https://badge.fury.io/rb/dry-transformer.svg)][rubygem] [![CI Status](https://github.com/dry-rb/dry-transformer/workflows/CI/badge.svg)][actions]

[![Forum](https://img.shields.io/badge/Forum-dc360f?logo=discourse&logoColor=white)][forum]
[![Chat](https://img.shields.io/badge/Chat-717cf8?logo=discord&logoColor=white)][chat]

## Links

- [User documentation](https://dry-rb.org/gems/dry-transformer)
- [API documentation](http://rubydoc.info/gems/dry-transformer)
- [Forum](https://discourse.dry-rb.org)

## Pure conversions (per-run deduplication)

When the same source cell feeds several columns through `copy_keys` and the same
expensive, pure calibration runs on each copy, annotate the conversion once with
its fixed version and parameters and reference it with the DSL `pure` step.
Within a single `Pipe#call` run, usages sharing the same source cell, version and
effective parameters execute the conversion only once; different cells (even with
identical text), different parameters, or a fresh correction pass still compute
separately. Each usage receives a deep copy, so Hashes carrying Arrays can be
edited independently. Unregistered steps keep their original order and are never
deduplicated; unvisited conditional branches are not evaluated.

```ruby
Dry::Transformer::Pure.register(
  :parse_cell, version: "cal-2026.11", params: { scale: 1 }
) do |raw, params|
  { readings: raw.split(",").map { |part| part.to_f * params[:scale] } }
end

class SupplyCleaning < Dry::Transformer::Pipe
  import Dry::Transformer::HashTransformations

  define! do
    copy_keys "08" => %i[warehouse_value display_value]
    map_value :warehouse_value, pure(:parse_cell)
    map_value :display_value, pure(:parse_cell, params: { scale: 2 })
  end
end

recorder = Dry::Transformer::Pure::Recorder.new
SupplyCleaning.new.call({ "08" => "12.5,13.5" }, recorder: recorder)
recorder.events # ordered Event records with cell/version/params and
                # :computed vs :shared status
```

A runnable end-to-end sample that records every pure conversion and executed
downstream function and cross-checks output against the original composition
lives at `examples/supply_cleaning_demo.rb`:

```
BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby examples/supply_cleaning_demo.rb
```

## License

See `LICENSE` file.

