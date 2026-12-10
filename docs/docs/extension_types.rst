Extension types
===============

pyMHF provides a number of extra types which can be used to either extend the built-in python ctypes library, or interface with c++ code more easily.

.. note::
    These types should be considered experimental unless otherwise specified.


ctypes extensions
-----------------

:py:class:`~pymhf.extensions.ctypes.c_char_p`
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

This is an experimental override for ``ctypes.c_char_p`` which can take strings as the argument, as well as auotmatically convert string arguments to itself when calling functions.
This can make calling functions much cleaner and simpler:

.. code-block:: python

    # function definition:

    @partial_struct
    class cTkAudioManager(Structure):
        @function_hook("4C 89 44 24 ? 55 53 56 57 41 55 41 56 48 8D 6C 24")
        def RegisterNamedAudioObject(
            self,
            this: "c_arg_p[cTkAudioManager]",
            result: c_arg_p[TkAudioObject],
            lObject: Annotated[int, c_uint64],
            lpObjectName: Annotated[str, c_char_p],
        ) -> Annotated[int, c_uint64]: ...

    # Calling it in a mod:

    class AudioNames(Mod):
        @cTkAudioManager.RegisterNamedAudioObject.before
        def log_register(self, this, result: _Pointer[TkAudioObject], lObject: int, lpObjectName: str):
            logger.info(f"Registered audio object called {lpObjectName}")

        @gui_button("register")
        def register(self):
            if self.audio_manager is not None:
                res = nms.TkAudioObject()
                self.audio_manager.RegisterNamedAudioObject(ctypes.byref(res), 1234, "the name")

The above skips most of the actual details of the mod, but it hopefully makes clear how the function can be called with a plain python string (and the type checker will not complain about it!).

:py:class:`~pymhf.extensions.ctypes.c_arg_p[T]`
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

This type can be used to indicate that a function argument is a pointer.

This was introduced to get around a few issues:
 - The ``ctypes._Pointer`` type isn't normally a generic type.
 - The most efficient way to pass a pointer to an object in python is by using ``ctypes.byref``, but doing so causes issues with type checkers.

At runtime ``c_arg_p`` is a thin wrapper around a ``ctypes.POINTER`` object, and when type-checking it's a union of ``ctypes._Pointer[T] | _CArgObject | None``.
``None`` is included to enable passing in nullptrs without causing type errors.

**When to use**

``c_arg_p`` should *only* be used when annotating the argument type in a function hook definition as seen in the example above.

When you annotated the type of an argument for the detours (see the ``log_register`` function above) you should use a normal ``ctypes._Pointer``, as well as when you annotate the type of a field.

.. note::
    The generic type substituted in for ``T`` MUST be (or subclass) one of the following:

    - ``ctypes._SimpleCData`` (so things like ``ctypes.c_uint32``, ``ctypes.c_bool`` etc.)
    - ``ctypes.Structure``
    - ``ctypes._Pointer``
    - ``ctypes.Array``
    - ``ctypes.Union``
    - ``pymhf.extensions.ctypes.c_enum8``
    - ``pymhf.extensions.ctypes.c_enum16``
    - ``pymhf.extensions.ctypes.c_enum32``


:py:class:`~pymhf.extensions.ctypes.c_char_p32`
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

This class is a wrapper around the ``ctypes.c_uint32`` type to emulate the ``ctypes.c_char_p`` type. This is required because using ``ctypes.c_char_p`` as the type of a function argument can cause issues when the hooked function is called.

:py:class:`~pymhf.extensions.ctypes.c_char_p64`
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

This class is a wrapper around the ``ctypes.c_uint64`` type to emulate the ``ctypes.c_char_p`` type. This is required because using ``ctypes.c_char_p`` as the type of a function argument can cause issues when the hooked function is called.

Both of these above types have the ``__str__`` method defined on them, so the values can be logged directly (see example below).
The ``value`` property of these classes is still the original integer in case that is needed for passing in to other functions.

.. code-block:: python

    import ctypes
    import logging
    from pymhf import Mod
    from pymhf.extensions.ctypes import c_char_p64
    from pymhf.core.hooking import static_function_hook

    @static_function_hook("48 89 5C 24 ? 48 89 7C 24 ? 48 8B 05")
    @staticmethod
    def GetLookup(lpacName: c_char_p64) -> ctypes.c_uint64:
        ...

    class ExampleMod(Mod):
        @GetLookup.before
        def log_lookup(self, lpacName: c_char_p64):
            logger.info(f"Got the lookup {lpacName}")

:py:class:`~pymhf.extensions.ctypes.c_enum8`
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

This class is a wrapper around the ``ctypes.c_uint8`` type, but it's able to be subscripted to provide a concrete type based on the ``IntEnum`` used.


:py:class:`~pymhf.extensions.ctypes.c_enum16`
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

This class is a wrapper around the ``ctypes.c_uint16`` type, but it's able to be subscripted to provide a concrete type based on the ``IntEnum`` used.


:py:class:`~pymhf.extensions.ctypes.c_enum32`
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

This class is a wrapper around the ``ctypes.c_uint32`` type, but it's able to be subscripted to provide a concrete type based on the ``IntEnum`` used.

For example, consider the following code:

.. code-block:: python

    from pymhf.core.structs import partial_struct
    from pymhf.extensions.ctypes import c_enum32
    import ctypes
    from enum import IntEnum
    from typing import Annotated

    class States(IntEnum):
        OFF = 0
        ON = 1
        UNDEFINED = 2

    @partial_struct
    class Test(ctypes.Structure):
        a: Annotated[c_enum32[States], 0x0]
        b: Annotated[ctypes.c_uint32, 0x10]

In the above we have cretated an enum which is mapped to a ``ctypes.c_uint32`` variable. We can assign the value of ``a`` to an enum member after the struct has been instantiated with data, as well as being able to "see" the value of the int as an enum member instead.
