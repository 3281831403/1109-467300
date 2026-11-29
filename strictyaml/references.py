"""
Declarative cross-field references for schemas.

A :class:`Reference` is a schema annotation, not a YAML key.  It is normally
attached to the mapping which describes one item of a source collection::

    sources = Seq(
        Map(
            {
                "warehouse": Enum(["east", "west"]),
                "name": Enum(["daily", "raw", "events"]),
                Optional("partition_key"): Str(),
            },
            reference=Reference("targets", match=("warehouse", "name")),
        )
    )

The annotation is ignored by ``load`` (which keeps its fail-fast behaviour)
and is used by :func:`strictyaml.diagnostics.validate_all`.
"""


class Reference(object):
    """
    Declare that every item validated by the surrounding mapping refers to a
    unique item in *target*.

    ``match`` names the fields which have to be equal on both sides.  When the
    matched target is partitioned, each source also has to provide the
    ``require`` fields (``partition_key`` by default).
    """

    def __init__(self, target=None, match=None, require=None, **kwargs):
        # There are a few natural spellings for the same declaration.  Accept
        # them all rather than forcing callers to remember one particular one.
        if target is None:
            target = _first(
                kwargs, "targets", "target_path", "collection", "to", "path"
            )
        if match is None:
            match = _first(
                kwargs,
                "fields",
                "match_fields",
                "match_on",
                "match_by",
                "by",
                "on",
                "keys",
                "key",
                "lookup",
                "lookup_fields",
            )
        if require is None:
            require = _first(
                kwargs, "requires", "required", "required_fields", "conditions"
            )

        self._partitioned_field = kwargs.get(
            "partitioned_field",
            kwargs.get(
                "partition_switch_field", kwargs.get("enabled_field", "partitioned")
            ),
        )
        self._partition_key_field = kwargs.get(
            "partition_key_field", kwargs.get("partition_field", "partition_key")
        )
        self._default_partitioned = kwargs.get(
            "default_partitioned", kwargs.get("partitioned_default", True)
        )
        self._default_warehouse = kwargs.get(
            "default_warehouse", kwargs.get("warehouse_default", "east")
        )

        if target is None:
            raise ValueError("Reference requires a target collection")
        explicit_path = _first(kwargs, "target_path", "path", "target_collection")
        if isinstance(target, Targets):
            self._target_validator = target.validator
            self._target_path = (
                _normalize_path(explicit_path)
                if explicit_path is not None
                else ((target.name,) if target.name else None)
            )
        elif explicit_path is not None:
            self._target_path = _normalize_path(explicit_path)
            self._target_validator = (
                None if isinstance(target, (str, tuple, list)) else target
            )
        elif isinstance(target, (tuple, list)):
            self._target_path = _normalize_path(target)
            self._target_validator = None
        elif isinstance(target, str):
            self._target_path = _normalize_path(target)
            self._target_validator = None
        else:
            # A validator (for example ``Seq(...)``) can be supplied together
            # with ``path=`` when the path cannot be inferred.
            self._target_validator = target
            self._target_path = None

        if match is None:
            match = ("warehouse", "name")
        if isinstance(match, str):
            match = (match,)
        self._match = tuple(match)
        if not self._match:
            raise ValueError("Reference requires at least one match field")

        if require is None:
            require = ("partition_key",)
        if isinstance(require, str):
            require = (require,)
        if isinstance(require, dict):
            # ``require={"partition_key": {"partitioned": True}}``
            self._requirements = {}
            for field, condition in require.items():
                if isinstance(condition, dict):
                    when_field, when_value = _one(condition)
                else:
                    when_field, when_value = self._partitioned_field, condition
                self._requirements[field] = (when_field, when_value)
        else:
            self._requirements = dict(
                (field, (self._partitioned_field, True)) for field in require
            )

        self._warehouse_field = kwargs.get(
            "warehouse_field", "warehouse" if "warehouse" in self._match else None
        )
        self._name_field = kwargs.get(
            "name_field", "name" if "name" in self._match else None
        )
        self._unique = kwargs.get("unique", True)
        self._name = kwargs.get("name")
        self._message = kwargs.get("message")

        # ``when=...`` / ``when_field=...`` narrow which requirements apply.
        if "when" in kwargs and isinstance(kwargs["when"], dict):
            when_field, when_value = _one(kwargs["when"])
            for field in self._requirements:
                self._requirements[field] = (when_field, when_value)
        if "when_field" in kwargs:
            when_value = kwargs.get("when_value", True)
            for field in self._requirements:
                self._requirements[field] = (kwargs["when_field"], when_value)

    @property
    def target_path(self):
        return self._target_path

    @property
    def target_validator(self):
        return self._target_validator

    @property
    def match_fields(self):
        return self._match

    @property
    def requirements(self):
        return dict(self._requirements)

    @property
    def partitioned_field(self):
        return self._partitioned_field

    @property
    def partition_key_field(self):
        return self._partition_key_field

    @property
    def default_partitioned(self):
        return self._default_partitioned

    @property
    def default_warehouse(self):
        return self._default_warehouse

    @property
    def warehouse_field(self):
        return self._warehouse_field

    @property
    def name_field(self):
        return self._name_field

    @property
    def unique(self):
        return self._unique

    @property
    def name(self):
        return self._name

    @property
    def message(self):
        return self._message

    def requirement_for(self, field):
        return self._requirements[field]

    @property
    def requires(self):
        return self.requirements

    @property
    def fields(self):
        return self._match

    @property
    def target(self):
        return self._target_path

    @property
    def partitioned_default(self):
        return self._default_partitioned

    @property
    def warehouse_default(self):
        return self._default_warehouse

    @property
    def partition_key(self):
        return self._partition_key_field

    def __repr__(self):
        return "Reference({0!r}, match={1!r}, require={2!r})".format(
            self._target_path or self._target_validator,
            self._match,
            tuple(self._requirements),
        )


# A short alias reads nicely in schemas.
Ref = Reference


def _first(mapping, *names):
    for name in names:
        if name in mapping and mapping[name] is not None:
            return mapping[name]
    return None


def _normalize_path(path):
    if isinstance(path, str):
        if "/" in path:
            return tuple(part for part in path.split("/") if part != "")
        return tuple(part for part in path.split(".") if part != "")
    return tuple(path)


def _one(mapping):
    for key, value in mapping.items():
        return key, value
    raise ValueError("condition must contain one field")


class Targets(object):
    """
    Optional marker for a collection of reference targets.

    ``Targets(Seq(...), name="targets")`` can be used when a reference should
    point at a nested collection.  The wrapper delegates validation entirely.
    """

    def __init__(self, validator, name=None):
        self._validator = validator
        self._name = name

    @property
    def validator(self):
        return self._validator

    @property
    def name(self):
        return self._name

    def __call__(self, chunk):
        return self._validator(chunk)

    def validate(self, chunk):
        return self._validator.validate(chunk)

    def to_yaml(self, data):
        return self._validator.to_yaml(data)

    def __repr__(self):
        return "Targets({0!r})".format(self._validator)
