"""Contract tests for the translation files.

``translations/en.json`` mirrors ``strings.json``. A person maintains it by
hand, expanding each ``[%key:...%]`` reference to its English text.
hassfest does not compare the two files. These tests do. Every other
language file is held to the same keys and placeholders.

Source contracts also require declarations for literal entity, device,
and exception keys. File comparisons cannot catch a key missing from both
files, which leaves entities or errors without their intended text. In the
other direction, every declared entity, device, and exception key must be
one the code asks for, so a string outlives no entity and no error.

The source scans read literal keys alone. A key that reaches its call
through a variable, a module constant, or an f-string is invisible to
them, and so is an entity description built by a call whose name does not
end in ``Description``. When strings.json declares such a key, the reverse
contracts fail and name it. When it declares nothing, both directions
pass, and no test reports the missing string.

The service strings are held to ``services.yaml`` in both directions,
because hassfest checks them for core integrations alone.

The ``issues``, ``config``, and ``options`` sections are not compared,
because their keys reach Home Assistant through variables, module
constants, and core's own flow helpers, which a literal scan cannot read.
hassfest checks that a selector key ``services.yaml`` names is declared,
and nothing checks the reverse. Translation sub-keys, such as an entity's
``state`` children, are not compared either.
"""

import ast
import json
from pathlib import Path
import string
from typing import Any

import pytest
import yaml

from custom_components.ampio.const import PLATFORMS

ROOT = Path(__file__).parent.parent
STRINGS = ROOT / "custom_components/ampio/strings.json"
TRANSLATIONS = ROOT / "custom_components/ampio/translations"
ENGLISH = TRANSLATIONS / "en.json"
PLATFORM_DIR = ROOT / "custom_components/ampio"
SERVICES = PLATFORM_DIR / "services.yaml"

# A value of this shape points at a Home Assistant common string. The
# hand-maintained file carries the resolved English text, so the two
# legitimately differ there and nowhere else.
REFERENCE_PREFIX = "[%key:"

# Each language beside English, with the keys whose text reads the same as
# the English text. Any other value left identical is English copied in
# without a translation.
LANGUAGES: dict[str, frozenset[str]] = {
    "pl": frozenset(
        {
            "config.step.reauth_confirm.data.host",
            "config.step.reconfigure.data.host",
            "config.step.user.data.host",
            "entity.binary_sensor.alarm.name",
        }
    ),
}

# Exception keys that reach a raise through a variable rather than as a
# literal, so the source scan cannot see them. The list stands in for the
# scan: each key must be declared, and a declared key outside the list must
# be raised with a literal.
ROUTED_EXCEPTION_KEYS: frozenset[str] = frozenset(
    {
        # Each panel light sets _failure_key for the shared write path.
        "backlight_command_failed",
        "status_light_command_failed",
        # The touch lock and unlock presses pass the key to _send.
        "touch_lock_failed",
        "touch_unlock_failed",
    }
)


def _flatten(source: dict[str, Any], prefix: str = "") -> dict[str, str]:
    """The leaf strings of a nested translation file, by dotted path."""
    flat: dict[str, str] = {}
    for key, value in source.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            flat.update(_flatten(value, f"{path}."))
        else:
            assert isinstance(value, str), (
                f"{path} is a {type(value).__name__}, not a string; a "
                f"translation file holds only nested objects and strings"
            )
            flat[path] = value
    return flat


def _load(path: Path) -> dict[str, str]:
    """One translation file, flattened."""
    return _flatten(json.loads(path.read_text(encoding="utf-8")))


def _placeholders(value: str) -> set[str]:
    """The field names Home Assistant reads from a value.

    The parser is the one Home Assistant validates a translation with, so
    an escaped ``{{name}}`` names no field, and a stray brace raises.
    """
    return {
        field for _, field, _, _ in string.Formatter().parse(value) if field is not None
    }


def test_the_generated_translation_carries_every_key() -> None:
    """Neither file holds a key the other lacks."""
    strings = _load(STRINGS)
    english = _load(ENGLISH)

    missing = sorted(set(strings) - set(english))
    extra = sorted(set(english) - set(strings))

    assert not missing, (
        f"{ENGLISH} is missing {missing}; edit it in place to add them, "
        f"matching {STRINGS}"
    )
    assert not extra, (
        f"{ENGLISH} carries {extra}, which {STRINGS} does not declare; "
        f"edit it in place to remove them"
    )


def test_the_generated_translation_copies_every_literal() -> None:
    """A value that is not a common-string reference is copied through."""
    strings = _load(STRINGS)
    english = _load(ENGLISH)

    drifted = sorted(
        key
        for key, value in strings.items()
        if not value.startswith(REFERENCE_PREFIX)
        and key in english
        and english[key] != value
    )

    assert not drifted, (
        f"{ENGLISH} disagrees with {STRINGS} on {drifted}; edit {ENGLISH} "
        f"in place to match the {STRINGS} text"
    )


def test_the_generated_translation_resolves_every_reference() -> None:
    """A common-string reference is expanded, never copied through raw."""
    strings = _load(STRINGS)
    english = _load(ENGLISH)

    unexpanded = sorted(
        key
        for key, value in strings.items()
        if value.startswith(REFERENCE_PREFIX)
        and key in english
        and english[key].startswith(REFERENCE_PREFIX)
    )

    assert not unexpanded, (
        f"{ENGLISH} still carries the raw reference for {unexpanded}; edit "
        f"it in place and expand the [%key:...%] reference to its English "
        f"text"
    )


def test_every_translation_file_is_under_contract() -> None:
    """Each language file is English or a language the tests below check."""
    shipped = {path.stem for path in TRANSLATIONS.glob("*.json")}

    assert shipped == {"en", *LANGUAGES}, (
        f"{TRANSLATIONS} holds {sorted(shipped)}; add each language to "
        f"LANGUAGES so its keys and placeholders are checked"
    )


@pytest.mark.parametrize("language", sorted(LANGUAGES))
def test_a_translation_carries_every_key(language: str) -> None:
    """A language file holds exactly the keys that strings.json declares."""
    path = TRANSLATIONS / f"{language}.json"
    strings = _load(STRINGS)
    translated = _load(path)

    missing = sorted(set(strings) - set(translated))
    extra = sorted(set(translated) - set(strings))

    assert not missing, f"{path} is missing {missing}; translate them"
    assert not extra, (
        f"{path} carries {extra}, which {STRINGS} does not declare; remove them"
    )


@pytest.mark.parametrize("language", sorted(LANGUAGES))
def test_a_translation_keeps_every_placeholder(language: str) -> None:
    """A translated value names the same placeholders as the English one."""
    path = TRANSLATIONS / f"{language}.json"
    english = _load(ENGLISH)
    translated = _load(path)

    drifted = sorted(
        key
        for key, value in translated.items()
        if key in english and _placeholders(value) != _placeholders(english[key])
    )

    assert not drifted, (
        f"{path} names other placeholders than {ENGLISH} on {drifted}; keep "
        f"each {{name}} exactly as the English text spells it"
    )


@pytest.mark.parametrize("language", sorted(LANGUAGES))
def test_a_translation_resolves_every_reference(language: str) -> None:
    """A language file carries no raw common-string reference."""
    path = TRANSLATIONS / f"{language}.json"

    unexpanded = sorted(
        key for key, value in _load(path).items() if REFERENCE_PREFIX in value
    )

    assert not unexpanded, (
        f"{path} still carries a raw [%key:...%] reference for {unexpanded}; "
        f"write out the translated text, because Home Assistant does not "
        f"resolve references in a custom integration"
    )


@pytest.mark.parametrize("language", sorted(LANGUAGES))
def test_a_translation_translates_every_value(language: str) -> None:
    """A value reads like the English text only where the language agrees."""
    path = TRANSLATIONS / f"{language}.json"
    english = _load(ENGLISH)
    translated = _load(path)

    copied = sorted(
        key
        for key, value in translated.items()
        if english.get(key) == value and key not in LANGUAGES[language]
    )
    stale = sorted(
        key
        for key in LANGUAGES[language]
        if key not in translated or translated[key] != english.get(key)
    )

    assert not copied, (
        f"{path} copies the English text for {copied}; translate it, or list "
        f"the key in LANGUAGES if the language spells it the same way"
    )
    assert not stale, (
        f"LANGUAGES lists {stale} for {language}, but {path} translates them "
        f"or lacks them; remove them from the list"
    )


def _requested_translation_keys(source: str) -> dict[str, set[str]]:
    """Collect literal entity and exception keys from declarations and calls.

    Dynamic keys are outside this scan. Exception calls pass both
    ``translation_domain`` and a literal ``translation_key``. An entity
    key comes from a call whose name ends in ``Description``, which takes
    in an integration subclass such as ``AmpioCoverLockSensorDescription``,
    or from an ``_attr_translation_key`` assignment.
    """
    keys: dict[str, set[str]] = {"entity": set(), "exceptions": set()}
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            func = node.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else getattr(func, "id", "")
            )
            if any(kw.arg == "translation_domain" for kw in node.keywords):
                section = "exceptions"
            elif name.endswith("Description"):
                section = "entity"
            else:
                continue
            for kw in node.keywords:
                if (
                    kw.arg == "translation_key"
                    and isinstance(kw.value, ast.Constant)
                    and isinstance(kw.value.value, str)
                ):
                    keys[section].add(kw.value.value)
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            if not isinstance(node.value.value, str):
                continue
            for target in node.targets:
                if isinstance(target, ast.Name):
                    target_name = target.id
                elif isinstance(target, ast.Attribute):
                    target_name = target.attr
                else:
                    continue
                if target_name == "_attr_translation_key":
                    keys["entity"].add(node.value.value)
    return keys


def _declared(section: str) -> dict[str, Any]:
    """One top-level section of ``strings.json``."""
    declared: dict[str, Any] = json.loads(STRINGS.read_text(encoding="utf-8"))[section]
    return declared


def _requested_entity_keys(domain: str) -> set[str]:
    """The literal entity keys the platform module of one domain asks for."""
    path = PLATFORM_DIR / f"{domain}.py"
    if not path.exists():
        return set()
    return _requested_translation_keys(path.read_text(encoding="utf-8"))["entity"]


def _requested_exception_keys() -> set[str]:
    """The literal exception keys every module in the integration raises."""
    keys: set[str] = set()
    for path in sorted(PLATFORM_DIR.glob("*.py")):
        keys |= _requested_translation_keys(path.read_text(encoding="utf-8"))[
            "exceptions"
        ]
    return keys


def test_every_entity_translation_key_the_code_requests_is_declared() -> None:
    """A translation key a platform module asks for exists under its domain.

    Static: this parses each platform module's source text and never
    imports a platform module or builds an entity, which is what lets it
    see the entities the default test fixtures never construct, such as
    the administrator-only module entities (the Identify button, the
    module sensors, the buzzer, the panel entities). What it cannot see is
    a key assembled from anything other than a string literal; every
    entity translation key in this integration is a literal today.
    """
    declared = _declared("entity")

    missing: list[str] = []
    for platform in PLATFORMS:
        domain = platform.value
        undeclared = sorted(
            _requested_entity_keys(domain) - set(declared.get(domain, {}))
        )
        missing.extend(f"entity.{domain}.{key}" for key in undeclared)

    assert not missing, (
        f"strings.json declares no entity name for {missing}; add it under "
        f"'entity' so the entity does not fall back to showing its object id"
    )


def test_every_declared_entity_translation_key_is_requested() -> None:
    """Every entity name in strings.json is one its platform module asks for."""
    unused: list[str] = []
    for domain, names in _declared("entity").items():
        stale = sorted(set(names) - _requested_entity_keys(domain))
        unused.extend(f"entity.{domain}.{key}" for key in stale)

    assert not unused, (
        f"strings.json declares {unused}, but no {PLATFORM_DIR.name} platform "
        f"module asks for them with a literal key. Remove them from every "
        f"translation file, or extend the scan if a module asks for one in a "
        f"shape it does not read"
    )


def test_every_exception_translation_key_the_code_requests_is_declared() -> None:
    """Every literal error key has a declared exception message."""
    missing = sorted(_requested_exception_keys() - set(_declared("exceptions")))

    assert not missing, (
        f"strings.json declares no exception message for {missing}. "
        "Add each key under 'exceptions' so errors show their translated message."
    )


def test_every_declared_exception_translation_key_is_raised() -> None:
    """Every exception message is raised with a literal key or listed as routed."""
    unused = sorted(
        set(_declared("exceptions"))
        - _requested_exception_keys()
        - ROUTED_EXCEPTION_KEYS
    )

    assert not unused, (
        f"strings.json declares the exception messages {unused}, but no "
        f"module raises them with a literal key. Remove them from every "
        f"translation file, or list a key in ROUTED_EXCEPTION_KEYS if it "
        f"reaches the raise through a variable"
    )


def test_every_routed_exception_key_is_declared() -> None:
    """Every key in ROUTED_EXCEPTION_KEYS has a declared exception message."""
    missing = sorted(ROUTED_EXCEPTION_KEYS - set(_declared("exceptions")))

    assert not missing, (
        f"ROUTED_EXCEPTION_KEYS lists {missing}, but strings.json declares no "
        f"exception message for them. Declare each one, or remove it from the "
        f"list if no raise reaches it"
    )


def test_no_routed_exception_key_is_raised_with_a_literal() -> None:
    """A key the scan sees as a literal stays out of ROUTED_EXCEPTION_KEYS."""
    literal = sorted(ROUTED_EXCEPTION_KEYS & _requested_exception_keys())

    assert not literal, (
        f"ROUTED_EXCEPTION_KEYS lists {literal}, but the code raises them with "
        f"a literal key, which the scan already sees; remove them from the list"
    )


def _is_device_info(node: ast.expr) -> bool:
    """Whether an assignment target's owner is named ``device_info``.

    Narrows the attribute shape below to the variable this integration
    actually uses (``device_info.translation_key = ...``), so an unrelated
    object that happens to carry a ``translation_key`` attribute elsewhere
    in the package does not read as a device key.
    """
    if isinstance(node, ast.Name):
        return node.id.endswith("device_info")
    return isinstance(node, ast.Attribute) and node.attr.endswith("device_info")


def _requested_device_translation_keys(source: str) -> set[str]:
    """The literal device translation keys one module's source asks for.

    Matches a ``translation_key`` assigned on a variable named (or
    attributed) ``device_info`` (``device_info.translation_key = ...``),
    and a ``translation_key`` keyword passed to a call named
    ``DeviceInfo`` or ``ChildDeviceInfo``. A key built at run time from
    anything but a string literal is invisible to this scan.
    """
    keys: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            if not isinstance(node.value.value, str):
                continue
            for target in node.targets:
                if (
                    isinstance(target, ast.Attribute)
                    and target.attr == "translation_key"
                    and _is_device_info(target.value)
                ):
                    keys.add(node.value.value)
        elif isinstance(node, ast.Call):
            func = node.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else getattr(func, "id", "")
            )
            if name not in {"DeviceInfo", "ChildDeviceInfo"}:
                continue
            for kw in node.keywords:
                if (
                    kw.arg == "translation_key"
                    and isinstance(kw.value, ast.Constant)
                    and isinstance(kw.value.value, str)
                ):
                    keys.add(kw.value.value)
    return keys


def _requested_device_keys() -> set[str]:
    """The literal device keys every module in the integration asks for."""
    keys: set[str] = set()
    for path in sorted(PLATFORM_DIR.glob("*.py")):
        keys |= _requested_device_translation_keys(path.read_text(encoding="utf-8"))
    return keys


def test_every_device_translation_key_the_code_requests_is_declared() -> None:
    """A device translation key the code asks for exists under 'device'.

    The entity contract above is scoped to one platform module per domain,
    and a device translation key does not follow that shape, since
    ``entity.py`` sets one for an unnamed object's child device, on no
    platform of its own. This scans every module in the integration for
    the same two literal shapes, so it catches the one place this key is
    set today and any other module that starts setting one.
    """
    missing = sorted(
        f"device.{key}" for key in _requested_device_keys() - set(_declared("device"))
    )

    assert not missing, (
        f"strings.json declares no device name for {missing}; add it under "
        f"'device' so the device does not fall back to showing its raw id"
    )


def test_every_declared_device_translation_key_is_requested() -> None:
    """Every device name in strings.json is one a module asks for."""
    unused = sorted(
        f"device.{key}" for key in set(_declared("device")) - _requested_device_keys()
    )

    assert not unused, (
        f"strings.json declares {unused}, but no module asks for them; remove "
        f"them from every translation file"
    )


def _service_owners() -> set[str]:
    """Each service, field, and section ``services.yaml`` declares, by path.

    A field whose schema carries ``fields`` is a section. Its own fields
    are translated beside the plain ones, as Home Assistant reads them.
    """
    services: dict[str, Any] = yaml.safe_load(SERVICES.read_text(encoding="utf-8"))
    owners: set[str] = set()
    for service, schema in services.items():
        owners.add(f"services.{service}")
        for field, field_schema in (schema or {}).get("fields", {}).items():
            if "fields" in field_schema:
                owners.add(f"services.{service}.sections.{field}")
                owners.update(
                    f"services.{service}.fields.{inner}"
                    for inner in field_schema["fields"]
                )
            else:
                owners.add(f"services.{service}.fields.{field}")
    return owners


def test_every_service_in_services_yaml_is_translated() -> None:
    """Each service has a name and a description, and each field a name."""
    declared = set(_flatten(_declared("services"), "services."))
    required: set[str] = set()
    for owner in _service_owners():
        required.add(f"{owner}.name")
        # A service path is "services.<name>"; a field or a section is deeper.
        if owner.count(".") == 1:
            required.add(f"{owner}.description")

    missing = sorted(required - declared)

    assert not missing, (
        f"strings.json declares no {missing}; add each one, because "
        f"hassfest checks service strings for core integrations alone"
    )


def test_every_service_string_belongs_to_services_yaml() -> None:
    """No service, field, or section in strings.json is missing from services.yaml."""
    declared = _flatten(_declared("services"), "services.")
    owners = {path.rsplit(".", 1)[0] for path in declared}

    unused = sorted(owners - _service_owners())

    assert not unused, (
        f"strings.json translates {unused}, which services.yaml does not "
        f"declare; remove them from every translation file"
    )
