# Main functionality for loading mods.
# Mods will consist of a single file which will generally contain a number of
# hooks.
import ctypes
import importlib
import inspect
import json
import logging
import os
import os.path as op
import platform
import sys
import traceback
from abc import ABC
from dataclasses import dataclass, fields
from enum import IntEnum
from functools import partial
from types import MethodType, ModuleType
from typing import TYPE_CHECKING, Any, ClassVar, Type, TypeVar, cast, overload

import keyboard
from packaging.version import InvalidVersion
from packaging.version import parse as parse_version

import pymhf.core._internal as _internal
from pymhf.core._types import CustomTriggerProtocol, HookProtocol, KeyPressProtocol
from pymhf.core.errors import NoSaveError
from pymhf.core.hooking import HookManager

if TYPE_CHECKING:
    from pymhf.core.http_api import (
        APIEndpointProtocol,
        CleanableAPIRouter,
        EndpointData,
        api_app,
        router_mapping,
    )

try:
    from pymhf.core.http_api import (
        APIEndpointProtocol,
        CleanableAPIRouter,
        EndpointData,
        api_app,
        router_mapping,
    )

    HTTP_API_ALLOWED = True
except ImportError:
    HTTP_API_ALLOWED = False
    router_mapping = None
from pymhf.core.importing import ModInfo, get_mod_infos, import_file, parse_file_for_mod
from pymhf.core.memutils import get_addressof, map_struct
from pymhf.core.utils import does_pid_have_focus, saferun
from pymhf.gui.proxy import _GUIProxy
from pymhf.gui.widget_data import (
    CustomWidgetData,
    GroupWidgetData,
    GUIElementProtocol,
    VariableWidgetData,
    WidgetData,
)

if TYPE_CHECKING:
    from pymhf.gui.gui import GUI


logger = logging.getLogger(__name__)


def _is_mod_predicate(obj, ref_module) -> bool:
    if inspect.getmodule(obj) == ref_module and inspect.isclass(obj):
        return issubclass(obj, Mod)
    return False


def _mod_infos_from_file(fpath: str) -> list[ModInfo]:
    """Determine the mods defined in the provided file, and whether they are disabled, without importing it.

    An empty list is returned if the file cannot be read or parsed, or if it contains no mods. In this case
    the file will be imported as usual so that any issue with it is reported by the normal loading process.
    """
    try:
        with open(fpath, "r", encoding="utf-8") as f:
            return get_mod_infos(f.read())
    except (OSError, SyntaxError, ValueError):
        return []


def _is_mod_state_predicate(obj) -> bool:
    return isinstance(obj, ModState)


def _funchook_predicate(value: Any) -> bool:
    return getattr(value, "_is_funchook", False)


def _callback_predicate(value: Any) -> bool:
    return hasattr(value, "_custom_trigger")


def _has_hotkey_predicate(value: Any) -> bool:
    """Determine if the object has the _is_main_loop_func property.
    This will only be methods on Mod classes which are decorated with either
    @main_loop.before or @main_loop.after
    """
    return getattr(value, "_hotkey", False)


def _gui_widget_predicate(value) -> bool:
    return getattr(value, "_widget_type", None) is not None


def _gui_button_predicate(value) -> bool:
    return getattr(value, "_is_button", False)


def _gui_combobox_predicate(value) -> bool:
    return getattr(value, "_is_combobox", False)


def _gui_variable_predicate(value) -> bool:
    # Variables are properties which have the .fset function defined with
    # _is_variable and _label_text attributes, and a .fset function too.
    if isinstance(value, property):
        return (
            getattr(value.fget, "_is_variable", False)
            and hasattr(value.fget, "_label_text")
            and hasattr(value.fget, "_variable_type")
        )
    return False


class StructEncoder(json.JSONEncoder):
    def default(self, o: Any):
        if hasattr(o, "__json__"):
            return {
                "struct": o.__class__.__qualname__,
                "module": o.__class__.__module__,
                "fields": o.__json__(),
            }
        return json.JSONEncoder.default(self, o)


class StructDecoder(json.JSONDecoder):
    def __init__(self):
        json.JSONDecoder.__init__(self, object_hook=self.object_hook)

    def object_hook(self, obj: dict):  # type: ignore
        if (module := obj.get("module")) is not None:
            if module == "__main__":
                return globals()[obj["struct"]](**obj["fields"])
            else:
                try:
                    module_ = importlib.import_module(module)
                    return getattr(module_, obj["struct"])(**obj["fields"])
                except ImportError:
                    logger.error(f"Cannot import {module}")
                    return
                except AttributeError:
                    logger.error(f"Cannot find {obj['struct']} in {module}")
                    return
        return obj


class ModState(ABC):
    """A class which is used as a base class to indicate that the class is to be used as a mod state.

    Mod State classes will persist across mod reloads so any variables set in it
    will have the same value after the mod has been reloaded.
    """

    _save_fields_: tuple[str]
    __dataclass_fields__: ClassVar[dict[str, Any]]

    def save(self, name: str):
        """Save the current mod state to a file.

        Parameters
        ----------
        name:
            The name of the file this ``ModState`` will be saved to.
            Note that this will be a json file saved within the ``MOD_SAVE_DIR`` directory.
        """
        _data = {}
        if hasattr(self, "_save_fields_") and self._save_fields_:
            for field in self._save_fields_:
                _data[field] = getattr(self, field)
        else:
            try:
                for f in fields(self):
                    _data[f.name] = getattr(self, f.name)
            except TypeError:
                logger.error(
                    "To save a mod state it must either be a dataclass or "
                    "have the _save_fields_ attribute. State was not saved"
                )
                return
        if not _internal.MOD_SAVE_DIR:
            _internal.MOD_SAVE_DIR = op.join(_internal.MODULE_PATH, "MOD_SAVES")
            logger.warning(
                f"No mod_save_dir config value set. Please set one. Falling back to {_internal.MOD_SAVE_DIR}"
            )
        if not op.exists(_internal.MOD_SAVE_DIR):
            os.makedirs(_internal.MOD_SAVE_DIR)
        with open(op.join(_internal.MOD_SAVE_DIR, name), "w") as fobj:
            json.dump(_data, fobj, cls=StructEncoder, indent=1)

    def load(self, name: str):
        """Load the mod state from a file.

        Parameters
        ----------
        name:
            The name of the file this ``ModState`` will be loaded from.
            Note that this will be a json file loaded from the ``MOD_SAVE_DIR`` directory.
        """
        try:
            with open(op.join(_internal.MOD_SAVE_DIR, name), "r") as f:
                data = json.load(f, cls=StructDecoder)
        except FileNotFoundError as e:
            raise NoSaveError from e
        for key, value in data.items():
            setattr(self, key, value)


@dataclass
class ModSettings:
    """Various settings used to configure how a mod behaves."""

    class HookNotFound(IntEnum):
        IGNORE = 0  # Ignore the failed hook and initialise anyway.
        DISABLE = 1  # Don't initialise the mod.

    # How the mod should behave when one of the hooks in it can't be found.
    handle_hook_not_found: HookNotFound = HookNotFound.IGNORE
    # Minimum required pyMHF version for this mod.
    required_pymhf: str | None = None
    # Minimum version of python required for the mod.
    required_python: str | None = None


class Mod(ABC):
    __author__: str | list[str] | None = None
    __description__: str | None = None
    __version__: str | None = None
    __settings__: ModSettings | None = None
    __dependencies__: tuple[str] | None = None

    _custom_callbacks: set[CustomTriggerProtocol]
    _gui_widgets: list[GUIElementProtocol[WidgetData] | GroupWidgetData]
    _disabled: bool = False
    _no_gui: bool

    def __init__(self):
        self._abc_initialised = True
        # Find all the hooks defined for the mod.
        self.hooks: set[HookProtocol] = self.get_members(_funchook_predicate)
        self._custom_callbacks = self.get_members(_callback_predicate)
        self._hotkey_funcs: set[KeyPressProtocol] = self.get_members(_has_hotkey_predicate)

        # Traverse the mod __dict__ and find all properties and bound methods which are registered as needing
        # to be bound to a UI element.
        self._gui_widgets = []
        group_data: dict[str, GroupWidgetData] = {}
        # Also keep track of any API endpoints which are declared.
        self._http_endpoints: dict[str, list[APIEndpointProtocol]] = {"GET": [], "PUT": [], "WEBSOCKET": []}
        self._has_invalid_http_endpoints = False

        for obj in type(self).__dict__.values():
            if isinstance(obj, property):
                if obj.fget and hasattr(obj.fget, "_widget_data"):
                    fget = cast(GUIElementProtocol, obj.fget)
                    if isinstance(fget._widget_data, CustomWidgetData):
                        func = cast(GUIElementProtocol[CustomWidgetData], MethodType(obj.fget, self))
                        func._widget_data.is_property = True
                        func._widget_data.has_setter = obj.fset is not None
                    else:
                        func = cast(GUIElementProtocol[VariableWidgetData], MethodType(obj.fget, self))
                        func._widget_data.has_setter = obj.fset is not None
                    self._handle_widget_data(func, group_data)
                if obj.fget and hasattr(obj.fget, "_api_endpoint"):
                    if not HTTP_API_ALLOWED:
                        self._has_invalid_http_endpoints = True
                    fget = cast(APIEndpointProtocol, MethodType(obj.fget, self))
                    if (method := fget._api_endpoint.method) is None:
                        # If we haven't specified a method, then set it automatically depending on the object.
                        # For a getter, this MUST be a GET request.
                        method = "GET"
                        setattr(
                            obj.fget,
                            "_api_endpoint",
                            EndpointData(fget._api_endpoint.route, method, fget._api_endpoint.dont_extend),
                        )
                    self._http_endpoints[method].append(fget)
                    if obj.fset is not None:
                        if not fget._api_endpoint.dont_extend:
                            # If we haven't explicitly been told not to create a PUT request for the setter,
                            # do so.
                            fset = cast(APIEndpointProtocol, MethodType(obj.fset, self))
                            setattr(
                                obj.fset,
                                "_api_endpoint",
                                EndpointData(fget._api_endpoint.route, "PUT", False),
                            )
                            self._http_endpoints["PUT"].append(fset)
            else:
                if hasattr(obj, "_widget_data"):
                    func = cast(GUIElementProtocol[WidgetData], MethodType(obj, self))
                    self._handle_widget_data(func, group_data)
                if hasattr(obj, "_api_endpoint"):
                    if not HTTP_API_ALLOWED:
                        self._has_invalid_http_endpoints = True
                    # Also need to handle the case of endpoints not being properties.
                    func = cast(APIEndpointProtocol, MethodType(obj, self))
                    if (method := func._api_endpoint.method) is None:
                        # If we haven't specified a method, then set it automatically depending on the object.
                        # We'll inspect the function. If we have no args, go with a GET, otherwise go with
                        # a PUT request.
                        sig = set(inspect.signature(obj).parameters.keys()) - {"self"}
                        if len(sig) == 0:
                            method = "GET"
                        else:
                            method = "PUT"
                        setattr(
                            obj,
                            "_api_endpoint",
                            EndpointData(func._api_endpoint.route, method, func._api_endpoint.dont_extend),
                        )
                    self._http_endpoints[method].append(func)

        self._pymhf_gui: "GUI | None" = None

    @property
    def pymhf_gui(self) -> "GUI":
        if self._pymhf_gui is not None:
            return self._pymhf_gui
        raise RuntimeError(
            "dearpygui not installed. If you are on 32bit python there is nothing you can do. "
            "On 64bit python, add `gui` as an optional dependency to pymhf like `pymhf[gui]`."
        )

    @property
    def _mod_name(self):
        return self.__class__.__name__

    def get_members(self, predicate):
        return {x[1] for x in inspect.getmembers(self, predicate)}

    def _handle_widget_data(
        self,
        func: GUIElementProtocol[WidgetData],
        group_data: dict[str, GroupWidgetData],
    ):
        # Read the widget data for the particular function and add it to the widget data for the mod.
        wd = func._widget_data
        if wd.group is not None:
            # Iterate over the group data, going upwards from the bottom, adding any groups that weren't
            # already found to the group data.
            _current_group = wd.group
            _prev_group = None
            while _current_group is not None:
                if (group_id := _current_group.group_id) in group_data:
                    # If the group id is already in the group data, then we can stop since everything else
                    # above it also will be.
                    if _prev_group is not None:
                        group_data[group_id].child_widgets.append(group_data[_prev_group.group_id])
                    break
                # Create a new group and add the previous group to it if there was one.
                group_data[group_id] = GroupWidgetData(group_id, _current_group.group_label, [])
                if _prev_group is not None:
                    group_data[group_id].child_widgets.append(group_data[_prev_group.group_id])

                # If we are at the top level, add the group to the list of widgets.
                if _current_group.parent is None:
                    self._gui_widgets.append(group_data[group_id])

                _prev_group = _current_group
                _current_group = _current_group.parent
            # Add the widget to the actual group. We know from the above that it must exist.
            group_data[wd.group.group_id].child_widgets.append(func)
        else:
            self._gui_widgets.append(func)


ModClass = TypeVar("ModClass", bound=Mod)


class _Proxy:
    """A dummy class which is just used for mocking calls to a mod which hasn't been loaded."""

    def __init__(self, class_name):
        self.mod_class_name = class_name

    def __getattr__(self, name):
        return lambda *args, **kwargs: logger.warning(
            f"Called {self.mod_class_name}.{name} with args: {args} and kwargs: {kwargs}"
        )


class ModManager:
    hook_manager: HookManager
    _gui: "GUI | _GUIProxy"

    def __init__(self):
        # Internal mapping of mods.
        # TODO: Probably change datatype
        self._preloaded_mods: dict[str, type[Mod]] = {}
        # Actual mapping of mods.
        self.mods: dict[str, Mod] = {}
        self._mod_hooks: dict[str, list] = {}
        self.mod_states: dict[str, list[tuple[str, ModState]]] = {}
        # Mod path mapping is to enable dependency checking between mods.
        self._mod_paths: dict[str, ModuleType] = {}
        # Keep a mapping of the hotkey callbacks
        self.hotkey_callbacks: dict[tuple[str, str], Any] = {}
        # Keep track of whether we have any mods when mods are initially loaded that require the http server.
        self.any_http_endpoints = False
        self._disabled_mods: set[str] = set()

    @overload
    def __getitem__(self, key: str) -> _Proxy: ...

    @overload
    def __getitem__(self, key: Type[ModClass]) -> ModClass: ...

    def __getitem__(self, key):
        # If the key is a string then we are using it as a placeholder in the case of wanting to run a mod
        # which has dependencies, without the dependencies.
        # In this case we'll return a fake object which will just log what was called on it.
        if isinstance(key, str):
            return _Proxy(key)
        if not issubclass(key, Mod):
            raise TypeError("The lookup object must be the class type")
        # Set the fallback return object to be a proxy in the case of the mod not having been loaded by pyMHF.
        return self.mods.get(key.__name__, _Proxy(key.__name__))

    def _load_module(self, module: ModuleType, from_gui: bool = False) -> bool:
        """Load a mod from the provided module.

        This will be called when initially loading the mods, and also when we
        wish to reload a mod.
        """
        mods_in_file: dict[str, type[Mod]] = dict(
            inspect.getmembers(module, partial(_is_mod_predicate, ref_module=module))
        )
        if len(mods_in_file) == 0:
            # No mod in the file. Just return
            return False
        elif len(mods_in_file) > 1:
            logger.error(
                f"The file {module.__file__} has more than one mod defined in it. "
                "Only define one mod per file."
            )
        mod_name = list(mods_in_file.keys())[0]
        mod = mods_in_file[mod_name]
        if mod._disabled and not from_gui:
            # Note down that we have tried to import a disabled mod and then return False.
            # If we have had this called from the GUI then we don't want to do this so that we can enable mods
            # which have a @disabled decorator on them.
            self._mod_paths[mod_name] = module
            self._disabled_mods.add(mod_name)
            return False

        # Do some initial checks to see if we can load the mod based on the mod settings.
        preload_mod = True

        if (mod_settings := mod.__settings__) is not None:
            # Compare the required pyMHF version to the currently installed one.
            if mod_settings.required_pymhf:
                from pymhf import __version__ as _pymhf_version

                try:
                    pymhf_version = parse_version(_pymhf_version)
                except InvalidVersion:
                    pymhf_version = None
                try:
                    required_version = parse_version(mod_settings.required_pymhf)
                except InvalidVersion:
                    logger.warning(
                        f"Required_pymhf value ({mod_settings.required_pymhf}) for mod {mod.__name__} is not "
                        "a valid version string"
                    )
                    required_version = None
                if pymhf_version:
                    if required_version and required_version > pymhf_version:
                        logger.error(
                            f"Mod {mod.__name__} requires a newer verison of "
                            f"pyMHF ({required_version} ≥ {pymhf_version})! "
                            "Please update"
                        )
                        preload_mod = False
            # Compare the required python version to the currently used one.
            # Note: this code will likely never actually get hit since we won't be able to import a file which
            # uses syntax from a later python version.
            if mod_settings.required_python is not None:
                running_python_version = parse_version(platform.python_version())
                try:
                    required_version = parse_version(mod_settings.required_python)
                except InvalidVersion:
                    required_version = None
                if required_version and required_version > running_python_version:
                    # Required python version is higher than the current running version so we cannot load the
                    # mod.
                    preload_mod = False

        if preload_mod:
            self._preloaded_mods[mod_name] = mod
        # Only get mod states if the mod name doesn't already have a cached
        # state, otherwise it will override it.
        if mod_name not in self.mod_states:
            mod_states = list(inspect.getmembers(mod, _is_mod_state_predicate))
            self.mod_states[mod_name] = mod_states
        if not mod_name.startswith("_INTERNAL_"):
            self._mod_paths[mod_name] = module
        return True

    def load_mod(self, fpath: str, from_gui: bool = False) -> ModuleType | None:
        """Load a mod from the given filepath.

        This returns the loaded module if it contains a valid mod and can be loaded correctly.
        """
        module = import_file(fpath)
        if module is None:
            return None
        if self._load_module(module, from_gui):
            return module

    # TODO: Can probably move the duplicated functionality between this and the next method into a single
    # function.
    def load_single_mod(self, fpath: str, bind: bool = True) -> tuple[int, int]:
        """Load a single mod file.

        Parameters
        ----------
        folder
            The path of the folder to be loaded. All mod files within this directory will be loaded and
            installed.
        bind
            Whether or not to actual bind and initialize the hooks within the mod.
            This should almost always be True except when loading the internal mods initially since it's not
            necessary.
            If this function is called with False, then it MUST be called again with True before the hooks
            are enabled.

        Returns
        -------
        A tuple of 2 ints. The first value is the number of mods loaded, and the second is the number of hooks
        loaded.
        """
        self.load_mod(fpath)
        # Once all the mods in the folder have been loaded, then parse the mod
        # for function hooks and register then with the hook loader.
        loaded_mods = len(self._preloaded_mods)
        for _mod in self._preloaded_mods.values():
            self.instantiate_mod(_mod)

        self._preloaded_mods.clear()

        bound_hooks = 0
        if bind:
            bound_hooks = self.hook_manager.initialize_hooks()

        return loaded_mods, bound_hooks

    def load_mod_folder(
        self,
        folder: str,
        bind: bool = True,
        deep_search: bool = False,
        disabled_mods: set[str] | None = None,
    ) -> tuple[int, int]:
        """Load the mod folder.

        Parameters
        ----------
        folder
            The path of the folder to be loaded. All mod files within this directory will be loaded and
            installed.
        bind
            Whether or not to actual bind and initialize the hooks within the mod.
            This should almost always be True except when loading the internal mods initially since it's not
            necessary.
            If this function is called with False, then it MUST be called again with True before the hooks
            are enabled.
        deep_search
            Whether to search down into sub-folders.
        disabled_mods
            An optional collection of mod names (ie. the name of the class which subclasses ``Mod``) which
            are not to be loaded. Mods decorated with ``@disable`` are also not loaded. If every mod in a
            file is disabled then the file isn't imported at all, so no code within it is run.

        Returns
        -------
        A tuple of 2 ints. The first value is the number of mods loaded, and the second is the number of hooks
        loaded.
        """
        disabled_names = set(disabled_mods or ())
        folder_name = op.basename(folder)
        if folder_name.startswith(".") or folder_name.lower() == "__pycache__":
            # Skip hidden folders (eg. `.git`) and the pycache folder.
            return 0, 0
        for file in os.listdir(folder):
            fullpath = op.join(folder, file)
            if file.lower().endswith(".py"):
                # Determine what mods are in the file, and whether they are disabled, without importing it.
                # This way the file only has to be imported if something in it will actually be loaded.
                mod_infos = _mod_infos_from_file(fullpath)
                self._disabled_mods.update(info.name for info in mod_infos if info.name in disabled_names)
                skipped = [info for info in mod_infos if info.disabled or info.name in disabled_names]
                # Only skip the file if every mod in it is disabled, otherwise it still has to be imported
                # for the mods which aren't. Any disabled mod within it is skipped when the module is loaded.
                if mod_infos and len(skipped) == len(mod_infos):
                    for info in skipped:
                        reason = "is decorated with `@disable`" if info.disabled else "has been disabled"
                        logger.debug(f"Not loading mod {info.name!r} ({fullpath}) as it {reason}")
                    continue
                self.load_mod(fullpath)
            elif deep_search:
                # Search down one more layer for mods and then stop.
                # Don't bind any since we'll always call bind later.
                if op.isdir(fullpath):
                    self.load_mod_folder(fullpath, False, False, disabled_names)

        # Once all the mods in the folder have been loaded, then parse the mod for function hooks and register
        # then with the hook loader.
        # We only do this if we are also binding the mods since we only want to do this once.
        loaded_mods = len(self._preloaded_mods)
        bound_hooks = 0

        if bind:
            # This is the outer-most call, so every folder has been searched by now and we can tell whether
            # any of the configured mod names didn't match a mod.
            if unmatched := disabled_names - self._disabled_mods:
                logger.warning(
                    f"The following mods are configured to be disabled but weren't found: {sorted(unmatched)}"
                )
            self._disabled_mods.clear()
            for _mod in self._preloaded_mods.values():
                self.instantiate_mod(_mod)
            self._preloaded_mods.clear()

            bound_hooks = self.hook_manager.initialize_hooks()

        return loaded_mods, bound_hooks

    def instantiate_mod(self, mod: type[Mod], quiet: bool = False) -> Mod | None:
        """Register all the functions within the mod as hooks."""
        _mod = mod()
        # Detect whether or not the mod has called __init__ on the parent class.
        if not getattr(_mod, "_abc_initialised", False):
            logger.error(
                f"The mod {mod} has an __init__ statement which doesn't call super().__init__\n"
                "This mod will not be loaded until this is fixed."
            )
            return None
        # Register each of the methods which are detours.
        for hook in _mod.hooks:
            if not self.hook_manager.register_hook(hook):
                # Determine what to do. If we need to stop, then we stop processing hooks and rollback those
                # which have been added.
                if (mod_settings := mod.__settings__) is not None:
                    if mod_settings.handle_hook_not_found == ModSettings.HookNotFound.DISABLE:
                        logger.error(
                            f"Unable to find the hook for {hook.__func__.__qualname__}. Due to the mod "
                            f"settings for {_mod._mod_name} no hooks will be enabled and the mod will be "
                            "disabled."
                        )
                        self._disable(_mod)
                        # Break out of the loop which is registering hooks so we don't try and enable any
                        # more.
                        break
                    elif mod_settings.handle_hook_not_found == ModSettings.HookNotFound.IGNORE:
                        pass

        # Add any custom callbacks which may be defined by the calling library.
        self.hook_manager._add_custom_callbacks(_mod._custom_callbacks)
        # Set up any keyboard bindings.
        for hotkey_func in _mod._hotkey_funcs:
            # Don't need to tell the hook manager, register the keyboard
            # hotkey here...
            # NOTE: The below is a "hack"/"solution" to an issue that the
            # keyboard library has.
            # cf. https://github.com/boppreh/keyboard/issues/584
            # NOTE: This solution breaks for keybindings where multiple keys
            # Are required. Will need a better solution for this case.

            cb = keyboard.hook(
                lambda e, func=hotkey_func, name=hotkey_func._hotkey, event_type=hotkey_func._hotkey_press: (
                    e.name == name
                    and e.event_type == event_type
                    and does_pid_have_focus(_internal.PID)
                    and saferun(func)
                )
            )
            self.hotkey_callbacks[(hotkey_func._hotkey, hotkey_func._hotkey_press)] = cb
        # Check for HTTP endpoints.
        if not self.any_http_endpoints and sum(len(x) for x in _mod._http_endpoints.values()) != 0:
            self.any_http_endpoints = True
        self.mods[_mod._mod_name] = _mod
        return _mod

    def _assign_mod_instances(self, specific_mod: str | None = None):
        """Assign the types of the mod classes in each mod to all of the mods which are loaded."""
        # Loop over the loaded mods. If it has any dependencies, get the module it belongs to and assign those
        # dependencies to it.
        if specific_mod is not None:
            iter_ = [(specific_mod, self.mods[specific_mod])]
        else:
            iter_ = self.mods.items()
        for _mod_name, mod in iter_:
            if dependencies := getattr(mod, "__dependencies__"):
                if not isinstance(dependencies, (tuple, list)):
                    logger.warning(
                        f"Invalid type for dependencies: {type(dependencies)}. It will be ignored."
                    )
                module = self._mod_paths[_mod_name]
                for dependency in dependencies:
                    if dependency in self.mods:
                        setattr(module, dependency, self.mods[dependency].__class__)
                    else:
                        logger.warning(
                            f"Dependency {dependency!r} is unsatisfied. There may be issues when running."
                        )

    def reload(self, name: str):
        """Reload a mod with the given name."""
        try:
            if (mod := self.mods.get(name)) is not None:
                # First, remove everything.
                self._disable(mod)

                # Then, reload the module.
                modules_reloaded = self._enable(name)

                # TODO: Add ability to check whether the attributes of the mod state have changed. If so,
                # remove or add these attributes as required. Might want to have some kind of "copy" method to
                # actually create a new instance each time but persist the data across.

                if self._gui.submodule_reload_enabled is True:
                    msg = f"Finished reloading {name} and {modules_reloaded} related module(s)"
                else:
                    msg = f"Finished reloading {name}"
                logger.info(msg)
            else:
                logger.error(f"Cannot find mod {name}")
        except Exception:
            logger.error(traceback.format_exc())

    def enable(self, name: str, enable_submodules: bool = False, from_gui: bool = False):
        """Enable the mod with the specified name."""
        if name in self.mods:
            logger.debug(f"Enabling mod {name}")
            self._enable(name, enable_submodules, from_gui)
        else:
            raise ValueError(f"Cannot enable mod {name} - it doesn't exist")

    def _enable(self, name: str, enable_submodules: bool = False, from_gui: bool = False) -> int:
        module = self._mod_paths[name]
        del sys.modules[module.__name__]
        if not module.__file__:
            return 0

        modules_to_reload = []
        if self._gui.submodule_reload_enabled is True or enable_submodules:
            logger.debug(f"reloading {module.__file__} and related modules")
            mod_dir = op.dirname(module.__file__)
            venv_dir = op.join(mod_dir, ".venv")
            # Loop through sys.modules and find any files in the same directory.
            for _module_name, _module_path in sys.modules.items():
                if hasattr(_module_path, "__file__"):
                    try:
                        # Check to make sure the file is in the same directory and isn't inside a venv
                        _module_fpath = _module_path.__file__
                        if (
                            _module_fpath
                            and op.commonpath([_module_fpath, mod_dir]) == mod_dir
                            and not op.commonpath([_module_fpath, venv_dir]) == venv_dir
                        ):
                            # Ignore files containing mods.
                            # This will probably be added as an optional feature in the future, but for now I
                            # think it's simpler to not reload them and log a warning instead.
                            with open(_module_fpath, "r") as f:
                                if parse_file_for_mod(f.read()):
                                    logger.warning(
                                        "Cannot reload file containing mod definitions currently. "
                                        f"{_module_fpath} is being skipped."
                                    )
                                    continue
                            # Remove the file from the system modules and reload it.
                            modules_to_reload.append((_module_name, _module_fpath))
                    except ValueError:
                        # Could be a couple of things, any of which we don't care about.
                        pass
            for _module_name, _module_fpath in modules_to_reload:
                del sys.modules[_module_name]
                import_file(_module_fpath)
                logger.debug(f"Reimported {_module_name} at {_module_fpath}")

        # Back up the set of disabled mods we have before reload so we can check if it has had any added.
        disabled_mods_before = set(self._disabled_mods)
        new_module = self.load_mod(module.__file__, from_gui)
        if diff := (self._disabled_mods - disabled_mods_before):
            if not isinstance(self._gui, _GUIProxy):
                for mod_name in diff:
                    self._gui.reload_tab(mod_name, is_enabled=False)
        else:
            for _mod in self._preloaded_mods.values():
                mod = self.instantiate_mod(_mod)
                if mod is None:
                    # If the mod isn't instantiated for any reason, skip it.
                    continue
                # Get the mod states for the mod if there are any and reapply them to the new mod instance.
                if mod_state := self.mod_states.get(name):
                    for ms in mod_state:
                        field, state = ms
                        member_req_reinst = {}
                        for x in inspect.getmembers(state):
                            member, member_type = x
                            if not member.startswith("__"):
                                if (
                                    _module := getattr(member_type.__class__, "__module__", None)
                                ) is not None and isinstance(member_type, ctypes.Structure):
                                    if module.__spec__ and _module == module.__spec__.name:
                                        # In this case, the instance of the attribute in the ModState was
                                        # defined in the module that is being reloaded. We need to
                                        # re-instantiate it so that we can get any potential changes to
                                        # it.
                                        member_req_reinst[member] = member_type
                                        logger.debug(f"{member}: {_module}")
                        logger.debug(
                            f"Reinstantiating the following members: {list(member_req_reinst.keys())}"
                        )
                        deleted_types = set()
                        for _name, type_ in member_req_reinst.items():
                            data_offset = get_addressof(type_)
                            new_obj_type_name = type_.__class__.__name__
                            logger.debug(f"{_name} is of type {new_obj_type_name}")
                            new_obj_type = getattr(new_module, new_obj_type_name)
                            new_obj = map_struct(data_offset, new_obj_type)
                            setattr(state, _name, new_obj)
                            if new_obj_type_name not in deleted_types:
                                del type_
                                deleted_types.add(new_obj_type_name)
                        setattr(mod, field, state)

                # Get the GUI to reload the tab if there is a GUI.
                if not isinstance(self._gui, _GUIProxy):
                    self._gui.reload_tab(mod, is_enabled=True)

                # Get the HTTP router if there is one for this mod.
                if router_mapping is not None and HTTP_API_ALLOWED:
                    if (mod_router := router_mapping.get(mod._mod_name)) is not None:
                        mod_router.load_routes(mod._http_endpoints)
                    else:
                        mod_router = CleanableAPIRouter(mod._mod_name, prefix=f"/{mod._mod_name}")
                        mod_router.load_routes(mod._http_endpoints)
                        api_app.include_router(mod_router, tags=[mod._mod_name])
                        router_mapping[mod._mod_name] = mod_router

                mod._disabled = False

        self._preloaded_mods.clear()
        self.hook_manager.initialize_hooks()

        return len(modules_to_reload)

    def disable(self, name: str):
        """Disable the mod with the specified name."""
        if (mod := self.mods.get(name)) is not None:
            logger.debug(f"Disabling mod {name}")
            self._disable(mod)
            if not isinstance(self._gui, _GUIProxy):
                self._gui.reload_tab(name, is_enabled=False)
        else:
            raise ValueError(f"Cannot disable mod {name} - it doesn't exist")

    def _disable(self, mod: Mod):
        for hook in mod.hooks:
            if (fh := self.hook_manager._get_funchook(hook)) is not None:
                logger.debug(f"Removing hook {hook}: {hook._hook_func_name}")
                fh.remove_detour(hook)
                # Tell the hook manager to try and remove the hook if it can.
                self.hook_manager.try_remove_hook(hook)

        self.hook_manager._remove_custom_callbacks(mod._custom_callbacks)
        for hotkey_func in mod._hotkey_funcs:
            cb = self.hotkey_callbacks.pop(
                (hotkey_func._hotkey, hotkey_func._hotkey_press),
                None,
            )
            if cb is not None:
                keyboard.unhook(cb)

        mod._disabled = True


mod_manager = ModManager()
