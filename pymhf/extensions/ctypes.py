# Some extenions to ctypes to add some extra functionality

import ctypes
import types
from enum import IntEnum
from typing import TYPE_CHECKING, Generic, Type, TypeVar

from typing_extensions import TypeAlias

_cenum_type_cache = {}

IE = TypeVar("IE", bound=IntEnum)

# Bypass hack to allow ctypes basic types to be subclassed.
# c/o https://github.com/python/cpython/issues/73456#issuecomment-1093737626
super_bypass: TypeAlias = super


class c_char_p(ctypes.c_char_p):
    """Overwritten version of the base ctypes.c_char_p to accept str value constructors as well as implicit
    casting from a string to a c_char_p when calling functions.

    Note: This will hopefully obsolete the following `c_char_p32` and `c_char_p64` types below."""

    @classmethod
    def from_param(cls, value: str | bytes):
        if value is None:
            return None
        if isinstance(value, str):
            value = value.encode("utf-8")
        return ctypes.c_char_p.from_param(value)

    def __str__(self) -> str:
        if self.value is not None:
            return self.value.decode()
        return ""

    def __format__(self, format_spec: str) -> str:
        return str(self)

    def __repr__(self) -> str:
        return str(self)

    @property
    def address(self) -> int:
        """Return the address in memory the string pointed to by this object exists at."""
        if (res := ctypes.cast(self, ctypes.c_void_p).value) is not None:
            return res
        return 0


class c_char_p64(ctypes.c_uint64):
    """This is a thin wrapper around the uint64 type because python has issues having char* <-> c_char_p as
    the function argument type and then accessing the value.
    This class avoids the issue by casting the underlying integer value to a ``ctypes.c_char_p`` and getting
    the value of this."""

    @property
    def _value(self) -> bytes:
        if val := super_bypass(c_char_p64, self).value:  # type: ignore
            return ctypes.c_char_p(val).value or b""
        return b""

    def __str__(self):
        return self._value.decode(errors="backslashreplace")

    def __bytes__(self):
        return self._value


class c_char_p32(ctypes.c_uint32):
    """This is a thin wrapper around the uint32 type because python has issues having char* <-> c_char_p as
    the function argument type and then accessing the value.
    This class avoids the issue by casting the underlying integer value to a ``ctypes.c_char_p`` and getting
    the value of this."""

    @property
    def _value(self) -> bytes:
        if val := super_bypass(c_char_p32, self).value:  # type: ignore
            return ctypes.c_char_p(val).value or b""
        return b""

    def __str__(self):
        return self._value.decode(errors="backslashreplace")

    def __bytes__(self):
        return self._value


class c_enum(Generic[IE]):
    """Base class for the different enum types.
    This doesn't have the full set of features an enum would normally have, but just enough to make it useful.
    """

    _enum_type: Type[IE]
    value: int

    @classmethod
    def _members(cls):
        return list(cls._enum_type.__members__.keys())

    @property
    def _enum_value(self) -> IE:
        return self._enum_type(self.value)

    @property
    def name(self) -> str:
        return self._enum_value.name

    def __str__(self) -> str:
        try:
            return self.name
        except ValueError:
            # In this case the value is probably invalid. Return a string...
            return f"INVALID ENUM VALUE: {self.value}"

    def __repr__(self) -> str:
        return self._enum_value.__repr__()

    def __eq__(self, other) -> bool:
        return other == self.value


class c_enum8(c_enum[IE], ctypes.c_uint8):
    """c_int8 wrapper for enums."""

    def __class_getitem__(cls: Type["c_enum8"], enum_type: Type[IE]):
        """Get the actual concrete type based on the enum_type provided.
        This will be cached so we only generate one instance of the type per IntEnum."""
        if not issubclass(enum_type, IntEnum):
            raise TypeError(f"Indexed type {enum_type!r} of type {enum_type} is not an IntEnum")
        if (max_enum_val := max(enum_type).value) > 0xFF:
            raise ValueError(
                f"Assigned enum has a value too big to fit into 1 byte: {max_enum_val}. "
                "Use a larger c_enum type."
            )
        if enum_type in _cenum_type_cache:
            return _cenum_type_cache[enum_type]
        else:
            _cls: Type[c_enum8[IE]] = types.new_class(f"c_enum8[{enum_type}]", (c_enum8,))
            _cls._enum_type = enum_type
            _cenum_type_cache[enum_type] = _cls
            return _cls


class c_enum16(c_enum[IE], ctypes.c_uint16):
    """c_int16 wrapper for enums."""

    def __class_getitem__(cls: Type["c_enum16"], enum_type: Type[IE]):
        """Get the actual concrete type based on the enum_type provided.
        This will be cached so we only generate one instance of the type per IntEnum."""
        if not issubclass(enum_type, IntEnum):
            raise TypeError(f"Indexed type {enum_type!r} of type {enum_type} is not an IntEnum")
        if (max_enum_val := max(enum_type).value) > 0xFFFF:
            raise ValueError(
                f"Assigned enum has a value too big to fit into 2 bytes: {max_enum_val}. "
                "Use a larger c_enum type."
            )
        if enum_type in _cenum_type_cache:
            return _cenum_type_cache[enum_type]
        else:
            _cls: Type[c_enum16[IE]] = types.new_class(f"c_enum16[{enum_type}]", (c_enum16,))
            _cls._enum_type = enum_type
            _cenum_type_cache[enum_type] = _cls
            return _cls


class c_enum32(c_enum[IE], ctypes.c_uint32):
    """c_int32 wrapper for enums."""

    def __class_getitem__(cls: Type["c_enum32"], enum_type: Type[IE]):
        """Get the actual concrete type based on the enum_type provided.
        This will be cached so we only generate one instance of the type per IntEnum."""
        if not issubclass(enum_type, IntEnum):
            raise TypeError(f"Indexed type {enum_type!r} of type {enum_type} is not an IntEnum")
        if (max_enum_val := max(enum_type).value) > 0xFFFFFFFF:
            raise ValueError(
                f"Assigned enum has a value too big to fit into 4 bytes: {max_enum_val}. "
                "Use a larger an unsigned 64bit integer instead."
            )
        if enum_type in _cenum_type_cache:
            return _cenum_type_cache[enum_type]
        else:
            _cls: Type[c_enum32[IE]] = types.new_class(f"c_enum32[{enum_type}]", (c_enum32,))
            _cls._enum_type = enum_type
            _cenum_type_cache[enum_type] = _cls
            return _cls


CTYPES = (
    ctypes._SimpleCData
    | ctypes.Structure
    | ctypes._Pointer
    | ctypes._Pointer_orig  # The original, un-monkeypatched ctypes._Pointer object  # type: ignore
    | ctypes.Array
    | ctypes.Union
    | c_enum8
    | c_enum16
    | c_enum32
)

T = TypeVar("T", bound=CTYPES)

if TYPE_CHECKING:
    from _ctypes import _CArgObject

    # For type checking purposes, we want to be able pointers which are used as arguments to accept
    # ctypes.byref(T) as a valid type.
    c_arg_p: TypeAlias = "ctypes._Pointer[T] | _CArgObject | None"
    c_arg_p.__doc__ = "A generic pointer type which should be used to type arguments which are pointers."
else:
    # At run time, we simply create a wrapper around returning a concrete pointer object.
    class c_arg_p:
        def __class_getitem__(cls, item):
            return ctypes.POINTER(item)
