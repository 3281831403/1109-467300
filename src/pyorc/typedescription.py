import copy
import re
from types import MappingProxyType

from collections.abc import Mapping

from pyorc._pyorc import _schema_from_string

from .enums import TypeKind


def _clone_type(typ: "TypeDescription") -> "TypeDescription":
    """Return an independent copy of a type description subtree.

    A TypeDescription tree may be used as a template and attached to several
    positions of the same root (or to several roots).  Each occurrence has to
    own its column id and attributes, otherwise a later column-id assignment
    or attribute update would overwrite the state of the shared template and
    of previously built roots.
    """
    return copy.deepcopy(typ)


def _resolve_path_step(
    node: "TypeDescription", name: str, dotted_key: str
) -> "TypeDescription":
    if isinstance(node, Array) and name == "_elem":
        return node.type
    if isinstance(node, Map) and name == "_key":
        return node.key
    if isinstance(node, Map) and name == "_value":
        return node.value
    if isinstance(node, Union) and name.isdigit():
        try:
            return node[int(name)]
        except IndexError:
            raise KeyError(dotted_key) from None
    # Array and map element types are anonymous, so a field name following
    # such a segment resolves against the innermost struct reached through the
    # contained type(s).
    while isinstance(node, (Array, Map)):
        if isinstance(node, Array):
            node = node.type
        else:
            node = node.value
    if isinstance(node, Struct):
        try:
            return node[name]
        except KeyError:
            raise KeyError(dotted_key) from None
    raise KeyError(dotted_key)


class TypeDescription:
    name = ""
    kind = -1

    def __init__(self) -> None:
        self._column_id = 0
        self._attributes: dict[str, str] = {}

    def __str__(self) -> str:
        return self.name

    @property
    def attributes(self) -> dict[str, str]:
        return self._attributes

    def set_attributes(self, val: dict[str, str]) -> None:
        if isinstance(val, dict):
            if all(
                isinstance(key, str) and isinstance(val, str)
                for key, val in val.items()
            ):
                self._attributes = val
            else:
                raise TypeError(
                    "The all keys and values in the attributes dictionary must be string"
                )
        else:
            raise TypeError("The attributes must be a dictionary")

    @property
    def column_id(self) -> int:
        return self._column_id

    def set_column_id(self, val: int) -> int:
        self._column_id = val
        return self._column_id

    def find_column_id(self, dotted_key: str) -> int:
        raise KeyError(dotted_key)

    @staticmethod
    def from_string(schema: str) -> "TypeDescription":
        return _schema_from_string(schema)


class Boolean(TypeDescription):
    name = "boolean"
    kind = TypeKind.BOOLEAN


class TinyInt(TypeDescription):
    name = "tinyint"
    kind = TypeKind.BYTE


class SmallInt(TypeDescription):
    name = "smallint"
    kind = TypeKind.SHORT


class Int(TypeDescription):
    name = "int"
    kind = TypeKind.INT


class BigInt(TypeDescription):
    name = "bigint"
    kind = TypeKind.LONG


class Float(TypeDescription):
    name = "float"
    kind = TypeKind.FLOAT


class Double(TypeDescription):
    name = "double"
    kind = TypeKind.DOUBLE


class String(TypeDescription):
    name = "string"
    kind = TypeKind.STRING


class Binary(TypeDescription):
    name = "binary"
    kind = TypeKind.BINARY


class Timestamp(TypeDescription):
    name = "timestamp"
    kind = TypeKind.TIMESTAMP


class TimestampInstant(TypeDescription):
    name = "timestamp with local time zone"
    kind = TypeKind.TIMESTAMP_INSTANT


class Date(TypeDescription):
    name = "date"
    kind = TypeKind.DATE


class Char(TypeDescription):
    name = "char"
    kind = TypeKind.CHAR

    def __init__(self, max_length: int) -> None:
        self.max_length = max_length
        super().__init__()

    def __str__(self) -> str:
        return "{name}({len})".format(name=Char.name, len=self.max_length)


class VarChar(TypeDescription):
    name = "varchar"
    kind = TypeKind.VARCHAR

    def __init__(self, max_length: int) -> None:
        super().__init__()
        self.max_length = max_length

    def __str__(self) -> str:
        return "{name}({len})".format(name=VarChar.name, len=self.max_length)


class Decimal(TypeDescription):
    name = "decimal"
    kind = TypeKind.DECIMAL

    def __init__(self, precision: int, scale: int) -> None:
        super().__init__()
        self.precision = precision
        self.scale = scale

    def __str__(self) -> str:
        return "{name}({prc},{scl})".format(
            name=Decimal.name, prc=self.precision, scl=self.scale
        )


class Union(TypeDescription):
    name = "uniontype"
    kind = TypeKind.UNION

    def __init__(self, *cont_types: TypeDescription) -> None:
        super().__init__()
        for c_types in cont_types:
            if not isinstance(c_types, TypeDescription):
                raise TypeError("Invalid container type for Union")
        self.__cont_types = tuple(_clone_type(c_type) for c_type in cont_types)
        self.set_column_id(0)

    def __str__(self) -> str:
        return "{name}<{types}>".format(
            name=Union.name,
            types=",".join(str(typ) for typ in self.__cont_types),
        )

    def __getitem__(self, idx: int) -> TypeDescription:
        return self.__cont_types[idx]

    def set_column_id(self, val: int) -> int:
        self._column_id = val
        for c_type in self.__cont_types:
            val = c_type.set_column_id(val + 1)
        return val

    @property
    def cont_types(self) -> tuple[TypeDescription, ...]:
        return self.__cont_types


class Array(TypeDescription):
    name = "array"
    kind = TypeKind.LIST

    def __init__(self, cont_type: TypeDescription) -> None:
        super().__init__()
        if not isinstance(cont_type, TypeDescription):
            raise TypeError("Array's container type must be a TypeDescription instance")
        self.__type = _clone_type(cont_type)
        self.set_column_id(0)

    def __str__(self) -> str:
        return "{name}<{type}>".format(name=Array.name, type=str(self.__type))

    def set_column_id(self, val: int) -> int:
        self._column_id = val
        val = self.__type.set_column_id(val + 1)
        return val

    @property
    def type(self) -> TypeDescription:
        return self.__type


class Map(TypeDescription):
    name = "map"
    kind = TypeKind.MAP

    def __init__(self, key: TypeDescription, value: TypeDescription) -> None:
        super().__init__()
        if not isinstance(key, TypeDescription):
            raise TypeError("Map's key type must be a TypeDescription instance")
        if not isinstance(value, TypeDescription):
            raise TypeError("Map's value type must be a TypeDescription instance")
        self.__key = _clone_type(key)
        self.__value = _clone_type(value)
        self.set_column_id(0)

    def __str__(self) -> str:
        return "{name}<{key},{val}>".format(
            name=Map.name, key=str(self.__key), val=str(self.__value)
        )

    def set_column_id(self, val: int) -> int:
        self._column_id = val
        val = self.__key.set_column_id(val + 1)
        val = self.__value.set_column_id(val + 1)
        return val

    @property
    def key(self) -> TypeDescription:
        return self.__key

    @property
    def value(self) -> TypeDescription:
        return self.__value


class Struct(TypeDescription):
    name = "struct"
    kind = TypeKind.STRUCT

    def __init__(self, **fields: TypeDescription) -> None:
        super().__init__()
        for fld in fields.values():
            if not isinstance(fld, TypeDescription):
                raise TypeError(
                    "Struct's field type must be a TypeDescription instance"
                )
        self.__fields = {
            field_name: _clone_type(field_type)
            for field_name, field_type in fields.items()
        }
        self.set_column_id(0)

    def __str__(self) -> str:
        return "{name}<{fields}>".format(
            name=Struct.name,
            fields=",".join(
                "{field}:{type}".format(field=key, type=str(val))
                for key, val in self.__fields.items()
            ),
        )

    def __getitem__(self, key: str) -> TypeDescription:
        return self.__fields[key]

    def set_column_id(self, val: int) -> int:
        self._column_id = val
        for fld in self.__fields.values():
            val = fld.set_column_id(val + 1)
        return val

    def find_column_id(self, dotted_key: str) -> int:
        this: TypeDescription = self
        # Allow to use backtick for escaping column names with dot.
        for key in re.findall(r"[^\.`]+|`[^`]*`", dotted_key):
            this = _resolve_path_step(
                this, key.replace("`", ""), dotted_key
            )
        return this.column_id

    @property
    def fields(self) -> Mapping[str, TypeDescription]:
        return MappingProxyType(self.__fields)
