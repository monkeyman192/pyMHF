Container Structs
=================

A "Container Struct" or "Run-time Struct" as we are calling them is essentially just a struct with a number of fields which need to be found at runtime based on a byte pattern.

These are not truly structs in any real sense, however they exist to contain a number of fields (whether they are that way in binary in question or not).

The best way to understand this is with an example:

.. code-block:: python

    from typing import Annotated
    from pymhf.core.structs import ContainerStruct, Pattern

    class GlobalData(ContainerStruct):
        memory_manager: Annotated[MemManager, Pattern("48 8D 0D ? ? ? ? 44 88 35 ? ? ? ? C7 05")]
        ui_manager: Annotated[UIManager, Pattern("48 8D 0D ? ? ? ? E8 ? ? ? ? B2 ? 48 8D 0D")]

In the above example ``MemManager`` and ``UIManager`` would be classes which subclass from :py:class:`~pymhf.core.structs.PartialStruct` (which itself just subclasses from ``ctypes.Structure``).

The byte pattern for each field generally will have the following structure:

.. code-block::

    48 8D 0D      ? ? ? ?               44 88 35 ? ? ? ? C7 05
    Operator      Relative offset       Extra bytes

As with the byte patterns for functions, this can be found using one of a few plugins for Ghidra or IDA.

pyMHF will analyze the first non-wildcard bytes of the pattern (so in the above example ``"48 8D 0D"``), and disassemble the bytes to determine the actual length of the instruction the location of the destination, as well as whether the jump is relative or not.
This info is then used to automatically get the offset and store it in the offset cache.

That being said, if the opcode is not at the immediate start of the byte pattern you can specify the ``opcode_offset: int`` argument of ``Pattern``. You can also specify the ``address_size: int`` argument which will be used in case the opcode can't be resolved. This is not recommnded however.
