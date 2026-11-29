"""
Schema-aware configuration editor.

This module keeps apart two kinds of values inside a configuration document:

* ``manual``      -- values which were actually written by a human.
* ``schema_default`` -- values which were filled in from Optional() defaults
  declared on the schema.

Two YAML documents can be produced:

* the *manual* document contains only the human written values, together with
  the comments originally attached to them;
* the *published* document contains every effective value (manual values on
  top of schema defaults) and is plain StrictYAML that downstream consumers
  keep reading with an ordinary ``strictyaml.load``.

A JSON provenance document is saved next to the published document.  On
restart the editor is rebuilt from those two files alone: generated lines in
the published file are never mistaken for manual entries -- only paths marked
``manual`` in the provenance become editable human values again.
"""

from copy import deepcopy

from strictyaml import load
from strictyaml.compound import Map
from strictyaml.dumper import StrictYAMLDumper
from strictyaml.ruamel import dump
from strictyaml.ruamel.comments import CommentedMap
from strictyaml.yamllocation import YAMLChunk

MANUAL = "manual"
SCHEMA_DEFAULT = "schema_default"
MIXED = "mixed"

PROVENANCE_VERSION = 1

_MISSING = object()


def _is_map(validator):
    return isinstance(validator, Map)


def _eol_comment(commented_map, key):
    """Return the text of the end-of-line comment attached to ``key``."""
    comment_items = getattr(commented_map.ca, "items", {})
    entry = comment_items.get(key)
    if entry is not None and len(entry) > 2 and entry[2] is not None:
        return entry[2].value.rstrip("\n")
    return None


def _dig(tree, path):
    current = tree
    for key in path:
        current = current[key]
    return current


def _resolve_defaults(map_validator, prefix=()):
    """
    Walk a Map schema and build the fully resolved default tree.

    A nested mapping gets the defaults declared by its own inner Map schema,
    overlaid with the inline default dict declared on the parent Optional().
    The second element of the returned tuple records, for every leaf, where
    its default value came from.
    """
    defaults = {}
    sources = {}

    for key in map_validator._validator_dict:
        sub_validator = map_validator.get_validator(key)
        key_path = prefix + (key,)
        own_default = (
            map_validator._defaults[key]
            if key in map_validator._defaults
            else _MISSING
        )

        if _is_map(sub_validator):
            child_defaults, child_sources = _resolve_defaults(
                sub_validator, key_path
            )
            merged_defaults = dict(child_defaults)
            merged_sources = dict(child_sources)
            if own_default is not _MISSING and isinstance(own_default, dict):
                parent_label = ".".join(key_path)
                for child_key, child_value in own_default.items():
                    merged_defaults[child_key] = child_value
                    merged_sources[child_key] = (
                        "schema:{0}.default.{1}".format(
                            parent_label, child_key
                        )
                    )
            defaults[key] = merged_defaults
            sources[key] = merged_sources
        elif own_default is not _MISSING:
            defaults[key] = own_default
            sources[key] = "schema:{0}.default".format(".".join(key_path))

    return defaults, sources


def _coerce_scalar(validator, raw_value):
    """Run a raw scalar through its validator so that ints/bools stay typed."""
    return validator(YAMLChunk(validator.to_yaml(raw_value))).data


class ConfigDocument(object):
    """
    Editable configuration document with manual/default provenance.

    Instances are normally created with :meth:`from_source` or
    :meth:`restore` rather than instantiated directly.
    """

    def __init__(self, schema, manual=None, comments=None):
        self._schema = schema
        self._manual = dict(manual or {})
        self._comments = dict(comments or {})
        self._defaults, self._sources = _resolve_defaults(schema)

    # ------------------------------------------------------------------ #
    # Construction
    # ------------------------------------------------------------------ #

    @classmethod
    def from_source(cls, source_yaml, schema):
        """
        Read a hand written YAML file.

        Every line present in the file is a manual value; its end-of-line
        comments are captured so they follow the item on every re-export.
        """
        if not _is_map(schema):
            raise TypeError("the top level schema must be a Map")

        document = load(source_yaml)
        parsed = document.as_marked_up()
        if isinstance(parsed, str) and parsed == "":
            parsed = CommentedMap()

        manual = {}
        comments = {}
        cls._harvest(schema, parsed, (), manual, comments)
        return cls(schema, manual=manual, comments=comments)

    @classmethod
    def _harvest(cls, map_validator, commented_map, path, manual, comments):
        for key in commented_map.keys():
            if key not in map_validator._validator_dict:
                raise ValueError(
                    "key '{0}' is not declared in the schema".format(
                        ".".join(path + (key,))
                    )
                )
            sub_validator = map_validator.get_validator(key)
            key_path = path + (key,)
            value = commented_map[key]

            if isinstance(value, CommentedMap):
                if not _is_map(sub_validator):
                    raise ValueError(
                        "'{0}' is a mapping but the schema expects a scalar".format(
                            ".".join(key_path)
                        )
                    )
                cls._harvest(sub_validator, value, key_path, manual, comments)
            else:
                manual[key_path] = _coerce_scalar(sub_validator, value)
                comment = _eol_comment(commented_map, key)
                if comment is not None:
                    comments[key_path] = comment

    @classmethod
    def restore(cls, published_yaml, provenance, schema):
        """
        Rebuild an editor from a published file and its provenance document.

        Only paths explicitly marked ``manual`` in the provenance become
        human entries again.  Lines that the schema generated for the
        published file stay schema defaults, even though they are physically
        present in the YAML.
        """
        parsed = load(published_yaml).as_marked_up()
        if isinstance(parsed, str) and parsed == "":
            parsed = CommentedMap()

        if isinstance(provenance, str):
            import json

            provenance = json.loads(provenance)

        manual = {}
        comments = {}
        for record in provenance["records"]:
            if record["origin"] != MANUAL:
                continue
            path = tuple(record["path"])
            validator = cls._validator_for(schema, path)
            manual[path] = _coerce_scalar(validator, _dig(parsed, path))
            if record.get("comment"):
                comments[path] = record["comment"]

        return cls(schema, manual=manual, comments=comments)

    @classmethod
    def restore_from_files(cls, published_path, provenance_path, schema):
        import json

        with open(published_path, "r", encoding="utf-8") as handle:
            published_yaml = handle.read()
        with open(provenance_path, "r", encoding="utf-8") as handle:
            provenance = json.load(handle)
        return cls.restore(published_yaml, provenance, schema)

    @staticmethod
    def _validator_for(map_validator, path):
        current = map_validator
        for key in path:
            current = current.get_validator(key)
        return current

    # ------------------------------------------------------------------ #
    # Editing
    # ------------------------------------------------------------------ #

    def set_manual(self, path, value):
        """Record ``value`` at ``path`` as a human written value."""
        path = tuple(path)
        validator = self._validator_for(self._schema, path)
        if _is_map(validator):
            if not isinstance(value, dict):
                raise TypeError(
                    "'{0}' expects a mapping".format(".".join(path))
                )
            for child_key, child_value in value.items():
                self.set_manual(path + (child_key,), child_value)
            return
        self._manual[path] = _coerce_scalar(validator, value)

    def unset_manual(self, path):
        """
        Remove the human override at ``path`` (or underneath it).

        The value falls back to whatever the schema supplies.
        """
        path = tuple(path)
        for key_path in list(self._manual):
            if key_path == path or key_path[: len(path)] == path:
                del self._manual[key_path]
                self._comments.pop(key_path, None)

    def is_manual(self, path):
        path = tuple(path)
        return any(
            key_path == path or key_path[: len(path)] == path
            for key_path in self._manual
        )

    def set_comment(self, path, comment):
        """Attach (or replace) the end-of-line comment for a manual value."""
        path = tuple(path)
        if path not in self._manual:
            raise ValueError(
                "comments can only be attached to manual values: {0}".format(
                    ".".join(path)
                )
            )
        self._comments[path] = comment if comment is None else comment.rstrip("\n")

    # ------------------------------------------------------------------ #
    # Effective values and provenance
    # ------------------------------------------------------------------ #

    def _effective_map(self, map_validator, defaults, path):
        effective = {}
        for key in map_validator._validator_dict:
            key_path = path + (key,)
            sub_validator = map_validator.get_validator(key)

            if key_path in self._manual:
                if _is_map(sub_validator):
                    effective[key] = self._effective_map(
                        sub_validator, defaults.get(key, {}), key_path
                    )
                else:
                    effective[key] = self._manual[key_path]
            elif key in defaults:
                if _is_map(sub_validator):
                    effective[key] = self._effective_map(
                        sub_validator, defaults[key], key_path
                    )
                else:
                    effective[key] = defaults[key]

        return effective

    def effective_values(self):
        """All effective values: manual overrides on top of schema defaults."""
        return self._effective_map(self._schema, self._defaults, ())

    def _records(self, map_validator, tree, sources, path):
        records = []
        for key, value in tree.items():
            key_path = path + (key,)
            sub_validator = map_validator.get_validator(key)
            if _is_map(sub_validator):
                records.extend(
                    self._records(sub_validator, value, sources[key], key_path)
                )
                continue

            is_manual = key_path in self._manual
            records.append(
                {
                    "path": list(key_path),
                    "origin": MANUAL if is_manual else SCHEMA_DEFAULT,
                    "value": value,
                    "default_from": None if is_manual else sources.get(key),
                    "comment": self._comments.get(key_path),
                }
            )
        return records

    def provenance(self):
        """JSON-serialisable source information for the current document."""
        tree = self.effective_values()
        return {
            "version": PROVENANCE_VERSION,
            "records": self._records(self._schema, tree, self._sources, ()),
        }

    @staticmethod
    def _leaf_paths(map_validator, path):
        leaves = []
        for key in map_validator._validator_dict:
            key_path = path + (key,)
            sub_validator = map_validator.get_validator(key)
            if _is_map(sub_validator):
                leaves.extend(ConfigDocument._leaf_paths(sub_validator, key_path))
            else:
                leaves.append(key_path)
        return leaves

    def origin(self, path):
        """Origin of the value at ``path``: manual, schema_default or mixed."""
        path = tuple(path)
        validator = self._validator_for(self._schema, path)
        manual_leaves = [
            key_path
            for key_path in self._manual
            if key_path == path or key_path[: len(path)] == path
        ]
        if not manual_leaves:
            return SCHEMA_DEFAULT
        if not _is_map(validator):
            return MANUAL
        if all(
            leaf_path in self._manual
            for leaf_path in self._leaf_paths(validator, path)
        ):
            return MANUAL
        return MIXED

    def view(self):
        """
        Nested structure for an administration UI.

        Every entry states whether its value was entered by a human or filled
        in from the schema, and where a schema value comes from.
        """
        return self._view(self._schema, self._defaults, self._sources, ())

    def _view(self, map_validator, defaults, sources, path):
        entries = []
        for key in map_validator._validator_dict:
            key_path = path + (key,)
            sub_validator = map_validator.get_validator(key)
            if _is_map(sub_validator):
                entries.append(
                    {
                        "key": key,
                        "path": list(key_path),
                        "origin": self.origin(key_path),
                        "children": self._view(
                            sub_validator,
                            defaults.get(key, {}),
                            sources.get(key, {}),
                            key_path,
                        ),
                    }
                )
                continue

            is_manual = key_path in self._manual
            if is_manual:
                value = self._manual[key_path]
            elif key in defaults:
                value = defaults[key]
            else:
                value = None
            entries.append(
                {
                    "key": key,
                    "path": list(key_path),
                    "origin": MANUAL if is_manual else SCHEMA_DEFAULT,
                    "value": value,
                    "default": defaults.get(key),
                    "default_from": None if is_manual else sources.get(key),
                    "comment": self._comments.get(key_path),
                }
            )
        return entries

    # ------------------------------------------------------------------ #
    # YAML rendering
    # ------------------------------------------------------------------ #

    def _build_manual_map(self, map_validator, path):
        commented_map = CommentedMap()
        for key in map_validator._validator_dict:
            key_path = path + (key,)
            sub_validator = map_validator.get_validator(key)
            if _is_map(sub_validator):
                child = self._build_manual_map(sub_validator, key_path)
                if len(child) > 0:
                    commented_map[key] = child
            elif key_path in self._manual:
                commented_map[key] = sub_validator.to_yaml(self._manual[key_path])
                if key_path in self._comments:
                    commented_map.yaml_add_eol_comment(
                        self._comments[key_path], key
                    )
        return commented_map

    def manual_yaml(self):
        """YAML containing only the human written values and their comments."""
        commented_map = self._build_manual_map(self._schema, ())
        if len(commented_map) == 0:
            return ""
        return dump(
            commented_map, Dumper=StrictYAMLDumper, allow_unicode=True
        )

    def _build_published_map(self, map_validator, tree, path):
        commented_map = CommentedMap()
        for key, value in tree.items():
            key_path = path + (key,)
            sub_validator = map_validator.get_validator(key)
            if _is_map(sub_validator):
                commented_map[key] = self._build_published_map(
                    sub_validator, value, key_path
                )
            else:
                commented_map[key] = sub_validator.to_yaml(value)
                if key_path in self._comments:
                    commented_map.yaml_add_eol_comment(
                        self._comments[key_path], key
                    )
        return commented_map

    def published_yaml(self):
        """
        Full YAML with every effective value.

        The output is ordinary StrictYAML (no tags) which downstream consumers
        read with a plain ``strictyaml.load``.
        """
        tree = self.effective_values()
        commented_map = self._build_published_map(self._schema, tree, ())
        rendered = dump(
            commented_map, Dumper=StrictYAMLDumper, allow_unicode=True
        )
        # Round-trip through the schema once to fail loudly on invalid data.
        self._schema(YAMLChunk(deepcopy(commented_map)))
        return rendered

    # ------------------------------------------------------------------ #
    # Persistence
    # ------------------------------------------------------------------ #

    def save_bundle(self, published_path, provenance_path):
        """Write the published YAML and its provenance sidecar together."""
        import json

        published = self.published_yaml()
        with open(published_path, "w", encoding="utf-8") as handle:
            handle.write(published)
        with open(provenance_path, "w", encoding="utf-8") as handle:
            json.dump(
                self.provenance(),
                handle,
                ensure_ascii=False,
                indent=2,
                sort_keys=False,
            )
            handle.write("\n")
        return published
