"""Tests for utils, model enums and DTOs."""

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from packaging.version import InvalidVersion

from rointesdk import utils
from rointesdk.dto import EnergyConsumptionData
from rointesdk.model import DeviceMode, RointeProduct, ScheduleMode

FIRMWARE_DATA: dict[str, Any] = {
    "radiator": {
        "v2": {
            "end_user": {
                "2.0.1": {"firmware_new_version": "2.0.2"},
                "2.0.2": {"firmware_new_version": "2.10.0"},
                "2.10.0": {},
            }
        },
        "v1": {"end_user": {"1.0.0": {"firmware_new_version": None}}},
    },
    "towel": {"v2": {"end_user": {"3.0.0": {"firmware_new_version": "3.1.0"}}}},
}


def test_now_default_is_utc() -> None:
    """now() returns an aware UTC datetime by default."""
    result = utils.now()

    assert result.tzinfo is timezone.utc
    assert abs(datetime.now(timezone.utc) - result) < timedelta(seconds=5)


def test_now_with_time_zone() -> None:
    """now() honours the given time zone."""
    tz = timezone(timedelta(hours=2))

    assert utils.now(tz).tzinfo is tz


@pytest.mark.parametrize(
    ("device_class", "product_version", "expected"),
    [
        pytest.param("radiator", "v2", "2.10.0", id="semantic_max"),
        pytest.param("towel", "v2", "3.0.0", id="single_entry"),
        pytest.param("radiator", "v3", None, id="unknown_version"),
        pytest.param("acs", "v2", None, id="unknown_class"),
    ],
)
def test_find_max_fw_version(
    device_class: str, product_version: str, expected: str | None
) -> None:
    """The highest version is picked by version order, not string order."""
    assert utils.find_max_fw_version(FIRMWARE_DATA, device_class, product_version) == expected


def test_find_max_fw_version_without_end_user() -> None:
    """A product without end_user firmware has no max version."""
    data: dict[str, Any] = {"radiator": {"v2": {"beta": {"2.0.0": {}}}}}

    assert utils.find_max_fw_version(data, "radiator", "v2") is None


@pytest.mark.xfail(reason="Empty end_user returns the string 'None'", strict=True)
def test_find_max_fw_version_empty_end_user() -> None:
    """An empty end_user list should give no version."""
    data: dict[str, Any] = {"radiator": {"v2": {"end_user": {}}}}

    assert utils.find_max_fw_version(data, "radiator", "v2") is None


def test_find_max_fw_version_underscore_versions() -> None:
    """Pin: device-style versions such as 2_0_1 are not parseable."""
    data: dict[str, Any] = {"radiator": {"v2": {"end_user": {"2_0_1": {}}}}}

    with pytest.raises(InvalidVersion):
        utils.find_max_fw_version(data, "radiator", "v2")


@pytest.mark.parametrize(
    ("product", "expected"),
    [
        pytest.param(
            RointeProduct.RADIATOR_V2,
            {"2.0.1": "2.0.2", "2.0.2": "2.10.0"},
            id="entries_without_new_version_skipped",
        ),
        pytest.param(RointeProduct.RADIATOR_V1, {}, id="null_new_version"),
        pytest.param(RointeProduct.TOWEL_RAIL_V2, {"3.0.0": "3.1.0"}, id="towel"),
        pytest.param(RointeProduct.TOWEL_RAIL_V1, None, id="unknown_version"),
        pytest.param(RointeProduct.THERMO_V2, None, id="unknown_type"),
    ],
)
def test_build_product_fw_map(
    product: RointeProduct, expected: dict[str, str] | None
) -> None:
    """The upgrade map links each current version to its next version."""
    assert utils.build_product_fw_map(product, FIRMWARE_DATA) == expected


def test_build_product_fw_map_without_end_user() -> None:
    """Pin: unlike find_max_fw_version, a missing end_user raises KeyError."""
    data: dict[str, Any] = {"radiator": {"v2": {"beta": {}}}}

    with pytest.raises(KeyError):
        utils.build_product_fw_map(RointeProduct.RADIATOR_V2, data)


def test_build_update_map() -> None:
    """The update map has an entry for every product."""
    fw_map = utils.build_update_map(FIRMWARE_DATA)

    assert set(fw_map) == set(RointeProduct)
    assert fw_map[RointeProduct.RADIATOR_V2] == {"2.0.1": "2.0.2", "2.0.2": "2.10.0"}
    assert fw_map[RointeProduct.TOWEL_RAIL_V2] == {"3.0.0": "3.1.0"}
    assert fw_map[RointeProduct.OVAL_TOWEL] is None


@pytest.mark.parametrize(
    ("product_type", "product_version", "expected"),
    [
        pytest.param("radiator", "v1", RointeProduct.RADIATOR_V1, id="radiator_v1"),
        pytest.param("radiator", "v2", RointeProduct.RADIATOR_V2, id="radiator_v2"),
        pytest.param("radiatorb", "v2", RointeProduct.RADIATOR_B_V2, id="radiatorb_v2"),
        pytest.param("towel", "v1", RointeProduct.TOWEL_RAIL_V1, id="towel_v1"),
        pytest.param("towel", "v2", RointeProduct.TOWEL_RAIL_V2, id="towel_v2"),
        pytest.param("acs", "v1", RointeProduct.WATER_HEATER_V1, id="acs_v1"),
        pytest.param("acs", "v2", RointeProduct.WATER_HEATER_V2, id="acs_v2"),
        pytest.param("therm", "v2", RointeProduct.THERMO_V2, id="therm_v2"),
        pytest.param("oval_towel", "v2", RointeProduct.OVAL_TOWEL, id="oval_towel_v2"),
        pytest.param("therm", "v1", None, id="therm_v1"),
        pytest.param("radiator", "V2", None, id="case_sensitive"),
    ],
)
def test_get_product_by_type_version(
    product_type: str, product_version: str, expected: RointeProduct | None
) -> None:
    """Products are found by exact type and version."""
    assert utils.get_product_by_type_version(product_type, product_version) is expected


@pytest.mark.parametrize(
    ("product", "product_name", "device_type", "version"),
    [
        pytest.param(RointeProduct.RADIATOR_V1, "DeltaUltimate Radiator", "radiator", "v1", id="RADIATOR_V1"),
        pytest.param(RointeProduct.RADIATOR_V2, "D-Series Radiator", "radiator", "v2", id="RADIATOR_V2"),
        pytest.param(RointeProduct.RADIATOR_B_V2, "Belize/Olympia Radiator", "radiatorb", "v2", id="RADIATOR_B_V2"),
        pytest.param(RointeProduct.TOWEL_RAIL_V1, "Towel v1", "towel", "v1", id="TOWEL_RAIL_V1"),
        pytest.param(RointeProduct.TOWEL_RAIL_V2, "Towel Rail", "towel", "v2", id="TOWEL_RAIL_V2"),
        pytest.param(RointeProduct.WATER_HEATER_V1, "Water Heater v1", "acs", "v1", id="WATER_HEATER_V1"),
        pytest.param(RointeProduct.WATER_HEATER_V2, "Water Heater v2", "acs", "v2", id="WATER_HEATER_V2"),
        pytest.param(RointeProduct.THERMO_V2, "Thermostat", "therm", "v2", id="THERMO_V2"),
        pytest.param(RointeProduct.OVAL_TOWEL, "Oval Towel", "oval_towel", "v2", id="OVAL_TOWEL"),
    ],
)
def test_rointe_product_attributes(
    product: RointeProduct, product_name: str, device_type: str, version: str
) -> None:
    """Each product exposes its name, device type and version."""
    assert product.product_name == product_name
    assert product.device_type == device_type
    assert product.version == version


@pytest.mark.parametrize(
    ("member", "value"),
    [
        pytest.param(DeviceMode.AUTO, "auto", id="auto"),
        pytest.param(DeviceMode.MAN, "manual", id="manual"),
        pytest.param(ScheduleMode.COMFORT, "C", id="comfort"),
        pytest.param(ScheduleMode.ECO, "E", id="eco"),
        pytest.param(ScheduleMode.NONE, "O", id="none"),
    ],
)
def test_enum_values(member: DeviceMode | ScheduleMode, value: str) -> None:
    """Enum values match the strings the API uses."""
    assert member.value == value


def test_energy_consumption_data() -> None:
    """EnergyConsumptionData stores its constructor values."""
    start = datetime(2022, 12, 10, 17, 0)
    end = datetime(2022, 12, 10, 18, 0)
    created = datetime(2022, 12, 10, 18, 5)

    data = EnergyConsumptionData(
        start=start, end=end, kwh=0.42, effective_power=420.0, created=created
    )

    assert data.start == start
    assert data.end == end
    assert data.kwh == 0.42
    assert data.effective_power == 420.0
    assert data.created == created
