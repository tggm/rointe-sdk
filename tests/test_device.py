"""Tests for the RointeDevice model."""

from copy import deepcopy
from datetime import datetime, timezone
from typing import Any
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from rointesdk.device import RointeDevice
from rointesdk.dto import EnergyConsumptionData
from rointesdk.model import RointeProduct, ScheduleMode
from tests.conftest import load_fixture

DEVICE_ID = "device-id-1"


@pytest.fixture
def energy_data() -> EnergyConsumptionData:
    """Energy consumption sample."""
    return EnergyConsumptionData(
        start=datetime(2022, 12, 10, 17, 0),
        end=datetime(2022, 12, 10, 18, 0),
        kwh=0.42,
        effective_power=420.0,
        created=datetime(2022, 12, 10, 18, 5),
    )


def build_device(
    payload: dict[str, Any],
    energy_data: EnergyConsumptionData,
    latest_fw: str | None = "2_0_3",
) -> RointeDevice:
    """Build a device from a payload."""
    return RointeDevice(DEVICE_ID, payload, energy_data, latest_fw)


@pytest.mark.parametrize(
    ("fixture_name", "name", "serialnumber", "firmware_version"),
    [
        pytest.param("device_1_data.json", "bedroom", "00000000000121", "2_0_1", id="device_1"),
        pytest.param("device_2_data.json", "office", "00000000000122", "2_0_2", id="device_2"),
    ],
)
def test_device_from_fixture(
    fixture_name: str,
    name: str,
    serialnumber: str,
    firmware_version: str,
    energy_data: EnergyConsumptionData,
) -> None:
    """Every attribute maps from the right JSON field."""
    payload = load_fixture(fixture_name)
    device = build_device(payload, energy_data)

    assert device.id == DEVICE_ID
    assert device.name == name
    assert device.serialnumber == serialnumber
    assert device.type == "radiator"
    assert device.product_version == "v2"
    assert device.rointe_product is RointeProduct.RADIATOR_V2
    assert device.nominal_power == 770
    assert device.power is False
    assert device.preset == "off"
    assert device.mode == "manual"
    assert device.temp == 20.5
    assert device.temp_calc == 21.0
    assert device.temp_probe == 21.5
    assert device.comfort_temp == 21.0
    assert device.eco_temp == 10.5
    assert device.ice_temp == 7.0
    assert device.ice_mode is False
    assert device.user_mode is False
    assert device.um_max_temp == 23.0
    assert device.um_min_temp == 17.0
    assert device.user_mode_supported() is True
    assert device.schedule == payload["data"]["schedule"]
    assert device.schedule_day == 4
    assert device.schedule_hour == 10
    assert device.energy_data is energy_data
    assert device.last_sync_datetime_app == datetime.fromtimestamp(1670694731.962)
    assert device.last_sync_datetime_device == datetime.fromtimestamp(1670694734.375)
    assert device.firmware_version == firmware_version
    assert device.latest_firmware_version == "2_0_3"
    assert device.hass_available is True


def test_numeric_fields_are_coerced(
    device_1_data: dict[str, Any], energy_data: EnergyConsumptionData
) -> None:
    """String and int values from the API are converted to the attribute types."""
    payload = deepcopy(device_1_data)
    payload["data"].update(
        {
            "nominal_power": "1000",
            "power": 1,
            "temp": "19",
            "comfort": 22,
            "ice_mode": 1,
            "last_sync_datetime_app": "1670694731962",
        }
    )

    device = build_device(payload, energy_data)

    assert device.nominal_power == 1000
    assert device.power is True
    assert device.temp == 19.0
    assert isinstance(device.temp, float)
    assert isinstance(device.comfort_temp, float)
    assert device.ice_mode is True
    assert device.last_sync_datetime_app == datetime.fromtimestamp(1670694731.962)


def test_product_version_is_lowercased(
    device_1_data: dict[str, Any], energy_data: EnergyConsumptionData
) -> None:
    """product_version is lowercased, so V2 still supports user mode."""
    payload = deepcopy(device_1_data)
    payload["data"]["product_version"] = "V2"
    payload["data"]["user_mode"] = True

    device = build_device(payload, energy_data)

    assert device.product_version == "v2"
    assert device.user_mode is True
    assert device.rointe_product is RointeProduct.RADIATOR_V2


def test_type_is_lowercased(
    device_1_data: dict[str, Any], energy_data: EnergyConsumptionData
) -> None:
    """type is lowercased like product_version, so the product is still found."""
    payload = deepcopy(device_1_data)
    payload["data"]["type"] = "Radiator"

    device = build_device(payload, energy_data)

    assert device.type == "radiator"
    assert device.rointe_product is RointeProduct.RADIATOR_V2


def test_update_data(
    device_1_data: dict[str, Any],
    device_2_data: dict[str, Any],
    energy_data: EnergyConsumptionData,
) -> None:
    """update_data refreshes the mutable attributes."""
    device = build_device(device_1_data, energy_data)

    payload = deepcopy(device_2_data)
    payload["data"].update(
        {
            "power": True,
            "mode": "auto",
            "status": "comfort",
            "temp": 22.5,
            "temp_calc": 22.0,
            "temp_probe": 21.0,
            "comfort": 22.5,
            "eco": 18,
            "ice": 6,
            "ice_mode": True,
            "user_mode": True,
            "um_max_temp": 25,
            "um_min_temp": 15,
            "nominal_power": 1000,
            "schedule": ["C" * 24] * 7,
            "schedule_day": 1,
            "schedule_hour": 7,
        }
    )
    new_energy = EnergyConsumptionData(
        start=datetime(2022, 12, 10, 18, 0),
        end=datetime(2022, 12, 10, 19, 0),
        kwh=1.0,
        effective_power=1000.0,
        created=datetime(2022, 12, 10, 19, 5),
    )
    device.hass_available = False

    device.update_data(payload, new_energy, "2_1_3")

    assert device.name == "office"
    assert device.power is True
    assert device.mode == "auto"
    assert device.preset == "comfort"
    assert device.temp == 22.5
    assert device.temp_calc == 22.0
    assert device.temp_probe == 21.0
    assert device.comfort_temp == 22.5
    assert device.eco_temp == 18.0
    assert device.ice_temp == 6.0
    assert device.ice_mode is True
    assert device.user_mode is True
    assert device.um_max_temp == 25.0
    assert device.um_min_temp == 15.0
    assert device.nominal_power == 1000
    assert device.schedule == ["C" * 24] * 7
    assert device.schedule_day == 1
    assert device.schedule_hour == 7
    assert device.energy_data is new_energy
    assert device.firmware_version == "2_0_2"
    assert device.latest_firmware_version == "2_1_3"
    assert device.hass_available is True


def test_update_data_keeps_identity_fields(
    device_1_data: dict[str, Any], energy_data: EnergyConsumptionData
) -> None:
    """Pin: id, type, product_version and serialnumber are only read in __init__."""
    device = build_device(device_1_data, energy_data)
    payload = deepcopy(device_1_data)
    payload["data"]["type"] = "towel"
    payload["data"]["product_version"] = "v1"
    payload["serialnumber"] = "other"

    device.update_data(payload, energy_data, None)

    assert device.type == "radiator"
    assert device.product_version == "v2"
    assert device.serialnumber == "00000000000121"


def test_missing_schedule_day_and_hour(
    device_1_data: dict[str, Any], energy_data: EnergyConsumptionData
) -> None:
    """Firmware 2_1_3 omits schedule_day/schedule_hour; they default to 0."""
    payload = deepcopy(device_1_data)
    payload["firmware"]["firmware_version_device"] = "2_1_3"
    del payload["data"]["schedule_day"]
    del payload["data"]["schedule_hour"]

    device = build_device(payload, energy_data)

    assert device.schedule_day == 0
    assert device.schedule_hour == 0
    assert device.firmware_version == "2_1_3"


def test_missing_user_mode_fields(
    device_1_data: dict[str, Any], energy_data: EnergyConsumptionData
) -> None:
    """A v2 device without the user mode fields gets defaults."""
    payload = deepcopy(device_1_data)
    for key in ("um_max_temp", "um_min_temp", "user_mode"):
        del payload["data"][key]

    device = build_device(payload, energy_data)

    assert device.um_max_temp == 0
    assert device.um_min_temp == 0
    assert device.user_mode is False


@pytest.mark.parametrize(
    "firmware",
    [
        pytest.param(None, id="firmware_none"),
        pytest.param({}, id="firmware_empty"),
        pytest.param({"firmware_collective_device": "end_user"}, id="no_version_key"),
    ],
)
def test_missing_firmware(
    device_1_data: dict[str, Any],
    energy_data: EnergyConsumptionData,
    firmware: dict[str, Any] | None,
) -> None:
    """Missing firmware info gives a None firmware_version."""
    payload = deepcopy(device_1_data)
    payload["firmware"] = firmware

    device = build_device(payload, energy_data, None)

    assert device.firmware_version is None
    assert device.latest_firmware_version is None


def test_no_firmware_key(
    device_1_data: dict[str, Any], energy_data: EnergyConsumptionData
) -> None:
    """A payload without a firmware key still parses."""
    payload = deepcopy(device_1_data)
    del payload["firmware"]

    device = build_device(payload, energy_data)

    assert device.firmware_version is None


@pytest.mark.parametrize(
    "key",
    [
        pytest.param("name", id="name"),
        pytest.param("status", id="status"),
        pytest.param("temp_probe", id="temp_probe"),
        pytest.param("ice_mode", id="ice_mode"),
        pytest.param("schedule", id="schedule"),
        pytest.param("last_sync_datetime_device", id="last_sync_datetime_device"),
    ],
)
def test_missing_required_field_raises(
    device_1_data: dict[str, Any], energy_data: EnergyConsumptionData, key: str
) -> None:
    """Pin: fields read with [] raise KeyError when absent."""
    payload = deepcopy(device_1_data)
    del payload["data"][key]

    with pytest.raises(KeyError):
        build_device(payload, energy_data)


@pytest.mark.parametrize(
    ("mode", "power", "status"),
    [
        pytest.param("manual", False, "off", id="manual_off"),
        pytest.param("manual", True, "none", id="manual_heat"),
        pytest.param("manual", True, "comfort", id="manual_comfort"),
        pytest.param("manual", True, "eco", id="manual_eco"),
        pytest.param("manual", True, "ice", id="manual_ice"),
        pytest.param("auto", True, "comfort", id="auto_comfort"),
        pytest.param("auto", False, "off", id="auto_off"),
    ],
)
def test_mode_power_preset(
    device_1_data: dict[str, Any],
    energy_data: EnergyConsumptionData,
    mode: str,
    power: bool,
    status: str,
) -> None:
    """mode, power and preset are taken verbatim from mode, power and status."""
    payload = deepcopy(device_1_data)
    payload["data"].update({"mode": mode, "power": power, "status": status})

    device = build_device(payload, energy_data)

    assert device.mode == mode
    assert device.power is power
    assert device.preset == status


# Monday: comfort at 08, eco at 09, none elsewhere.
# Sunday: all comfort. Other days: none until 15, then eco.
SCHEDULE = [
    "O" * 8 + "CE" + "O" * 14,
    *["OOOOOOOOOOOOOOOEEEEEEEEE"] * 5,
    "C" * 24,
]


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        pytest.param(datetime(2022, 12, 12, 8, 30), ScheduleMode.COMFORT, id="monday_08"),
        pytest.param(datetime(2022, 12, 12, 9, 0), ScheduleMode.ECO, id="monday_09"),
        pytest.param(datetime(2022, 12, 12, 0, 0), ScheduleMode.NONE, id="monday_00"),
        pytest.param(datetime(2022, 12, 13, 14, 59), ScheduleMode.NONE, id="tuesday_14"),
        pytest.param(datetime(2022, 12, 13, 15, 0), ScheduleMode.ECO, id="tuesday_15"),
        pytest.param(datetime(2022, 12, 17, 23, 59), ScheduleMode.ECO, id="saturday_23"),
        pytest.param(datetime(2022, 12, 18, 3, 0), ScheduleMode.COMFORT, id="sunday_03"),
    ],
)
def test_get_current_schedule_mode(
    device_1_data: dict[str, Any],
    energy_data: EnergyConsumptionData,
    now: datetime,
    expected: ScheduleMode,
) -> None:
    """Schedule rows are indexed by weekday (Monday=0) and hour."""
    payload = deepcopy(device_1_data)
    payload["data"]["schedule"] = SCHEDULE
    device = build_device(payload, energy_data)

    with patch("rointesdk.utils.now", return_value=now):
        assert device.get_current_schedule_mode() is expected


@pytest.mark.parametrize(
    ("letter", "expected"),
    [
        pytest.param("C", ScheduleMode.COMFORT, id="comfort"),
        pytest.param("E", ScheduleMode.ECO, id="eco"),
        pytest.param("O", ScheduleMode.NONE, id="none"),
        pytest.param("X", ScheduleMode.NONE, id="unknown_letter"),
    ],
)
def test_schedule_letters(
    device_1_data: dict[str, Any],
    energy_data: EnergyConsumptionData,
    letter: str,
    expected: ScheduleMode,
) -> None:
    """C is comfort, E is eco, anything else is no schedule."""
    payload = deepcopy(device_1_data)
    payload["data"]["schedule"] = [letter * 24] * 7
    device = build_device(payload, energy_data)

    with patch("rointesdk.utils.now", return_value=datetime(2022, 12, 14, 12, 0)):
        assert device.get_current_schedule_mode() is expected


def test_schedule_defaults_to_utc_clock(
    device_1_data: dict[str, Any], energy_data: EnergyConsumptionData
) -> None:
    """Without a time zone the schedule is read at the UTC hour."""
    payload = deepcopy(device_1_data)
    payload["data"]["gmt"] = 2
    payload["data"]["schedule"] = ["O" * 10 + "C" + "O" * 13] * 7
    device = build_device(payload, energy_data)
    fixed = datetime(2022, 12, 14, 10, 30, tzinfo=timezone.utc)

    with patch("rointesdk.utils.dt.datetime") as mock_datetime:
        mock_datetime.now.return_value = fixed
        mode = device.get_current_schedule_mode()

    mock_datetime.now.assert_called_once_with(timezone.utc)
    assert mode is ScheduleMode.COMFORT


@pytest.mark.parametrize(
    "schedule",
    [
        pytest.param(["C" * 24] * 6, id="six_days"),
        pytest.param(["C" * 12] * 7, id="twelve_hours"),
    ],
)
def test_short_schedule_has_no_mode(
    device_1_data: dict[str, Any],
    energy_data: EnergyConsumptionData,
    schedule: list[str],
) -> None:
    """A schedule shorter than 7x24 gives no schedule mode instead of failing."""
    payload = deepcopy(device_1_data)
    payload["data"]["schedule"] = schedule
    device = build_device(payload, energy_data)

    with patch("rointesdk.utils.now", return_value=datetime(2022, 12, 18, 20, 0)):
        assert device.get_current_schedule_mode() is ScheduleMode.NONE


@pytest.mark.parametrize(
    ("product", "user_mode_supported"),
    [
        pytest.param(RointeProduct.RADIATOR_V1, False, id="RADIATOR_V1"),
        pytest.param(RointeProduct.RADIATOR_V2, True, id="RADIATOR_V2"),
        pytest.param(RointeProduct.RADIATOR_B_V2, True, id="RADIATOR_B_V2"),
        pytest.param(RointeProduct.TOWEL_RAIL_V1, False, id="TOWEL_RAIL_V1"),
        pytest.param(RointeProduct.TOWEL_RAIL_V2, True, id="TOWEL_RAIL_V2"),
        pytest.param(RointeProduct.WATER_HEATER_V1, False, id="WATER_HEATER_V1"),
        pytest.param(RointeProduct.WATER_HEATER_V2, True, id="WATER_HEATER_V2"),
        pytest.param(RointeProduct.THERMO_V2, True, id="THERMO_V2"),
        pytest.param(RointeProduct.OVAL_TOWEL, True, id="OVAL_TOWEL"),
    ],
)
def test_products(
    device_1_data: dict[str, Any],
    energy_data: EnergyConsumptionData,
    product: RointeProduct,
    user_mode_supported: bool,
) -> None:
    """Each product maps from type/product_version; user mode is v2-only."""
    payload = deepcopy(device_1_data)
    payload["data"]["type"] = product.device_type
    payload["data"]["product_version"] = product.version
    payload["data"]["user_mode"] = True

    device = build_device(payload, energy_data)

    assert device.rointe_product is product
    assert device.user_mode_supported() is user_mode_supported
    assert device.user_mode is user_mode_supported


def test_products_parametrisation_is_complete() -> None:
    """test_products covers every RointeProduct member."""
    assert len(RointeProduct) == 9


@pytest.mark.parametrize(
    "product",
    [
        pytest.param(RointeProduct.RADIATOR_V1, id="RADIATOR_V1"),
        pytest.param(RointeProduct.TOWEL_RAIL_V1, id="TOWEL_RAIL_V1"),
        pytest.param(RointeProduct.WATER_HEATER_V1, id="WATER_HEATER_V1"),
    ],
)
def test_v1_user_mode_values_ignored(
    device_1_data: dict[str, Any],
    energy_data: EnergyConsumptionData,
    product: RointeProduct,
) -> None:
    """v1 products ignore the user mode temperatures in the payload."""
    payload = deepcopy(device_1_data)
    payload["data"]["type"] = product.device_type
    payload["data"]["product_version"] = product.version

    device = build_device(payload, energy_data)

    assert device.um_max_temp == 0
    assert device.um_min_temp == 0


@pytest.mark.parametrize(
    ("device_type", "product_version"),
    [
        pytest.param("radiator", "v3", id="unknown_version"),
        pytest.param("heat_pump", "v2", id="unknown_type"),
        pytest.param("oval_towel", "v1", id="oval_towel_v1"),
    ],
)
def test_unknown_product(
    device_1_data: dict[str, Any],
    energy_data: EnergyConsumptionData,
    device_type: str,
    product_version: str,
) -> None:
    """Unknown type/version combinations have no product."""
    payload = deepcopy(device_1_data)
    payload["data"]["type"] = device_type
    payload["data"]["product_version"] = product_version

    device = build_device(payload, energy_data)

    assert device.rointe_product is None


@pytest.mark.parametrize(
    ("utc_time", "expected"),
    [
        pytest.param(
            datetime(2026, 1, 14, 6, 30, tzinfo=timezone.utc),
            ScheduleMode.COMFORT,
            id="winter_utc_plus_1",
        ),
        pytest.param(
            datetime(2026, 7, 14, 5, 30, tzinfo=timezone.utc),
            ScheduleMode.COMFORT,
            id="summer_utc_plus_2",
        ),
        pytest.param(
            datetime(2026, 1, 14, 5, 30, tzinfo=timezone.utc),
            ScheduleMode.ECO,
            id="before_comfort_starts",
        ),
    ],
)
def test_schedule_uses_given_time_zone(
    device_1_data: dict[str, Any],
    energy_data: EnergyConsumptionData,
    utc_time: datetime,
    expected: ScheduleMode,
) -> None:
    """The schedule slot is read at the local hour of the given time zone."""
    madrid = ZoneInfo("Europe/Madrid")
    payload = deepcopy(device_1_data)
    # Eco until 07:00 local time, comfort from 07:00.
    payload["data"]["schedule"] = ["E" * 7 + "C" * 17] * 7
    device = build_device(payload, energy_data)

    with patch("rointesdk.utils.dt.datetime") as mock_datetime:
        mock_datetime.now.return_value = utc_time.astimezone(madrid)
        mode = device.get_current_schedule_mode(madrid)

    mock_datetime.now.assert_called_once_with(madrid)
    assert mode is expected


@pytest.mark.parametrize(
    ("payload_value", "expected"),
    [
        pytest.param(0, 0, id="idle"),
        pytest.param(1, 1, id="warming"),
        pytest.param("2", 2, id="string"),
    ],
)
def test_status_warming(
    energy_data: EnergyConsumptionData, payload_value: Any, expected: int
) -> None:
    """status_warming is read as an integer."""
    payload = load_fixture("device_1_data.json")
    payload["data"]["status_warming"] = payload_value

    assert build_device(payload, energy_data).status_warming == expected


def test_status_warming_missing(energy_data: EnergyConsumptionData) -> None:
    """Devices that don't report status_warming have None."""
    payload = load_fixture("device_1_data.json")
    payload["data"].pop("status_warming", None)

    assert build_device(payload, energy_data).status_warming is None


@pytest.mark.parametrize(
    "field",
    ["block_local", "block_remote", "windows_open_mode", "windows_open_status"],
)
@pytest.mark.parametrize("value", [True, False])
def test_panel_locks(
    energy_data: EnergyConsumptionData, field: str, value: bool
) -> None:
    """Panel locks and open window fields are read as booleans."""
    payload = load_fixture("device_1_data.json")
    payload["data"][field] = value

    assert getattr(build_device(payload, energy_data), field) is value


@pytest.mark.parametrize(
    "field",
    ["block_local", "block_remote", "windows_open_mode", "windows_open_status"],
)
def test_panel_locks_missing(energy_data: EnergyConsumptionData, field: str) -> None:
    """Devices that don't report one of these fields have None."""
    payload = load_fixture("device_1_data.json")
    payload["data"].pop(field, None)

    assert getattr(build_device(payload, energy_data), field) is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        pytest.param("error_heating", True, id="error_heating"),
        pytest.param("error_low_wifi", False, id="error_low_wifi"),
        pytest.param("error_temperature_probe", True, id="error_temperature_probe"),
        pytest.param("backlight", 0, id="backlight"),
        pytest.param("backlight_on", 10, id="backlight_on"),
        pytest.param("color", "#ffa600", id="color"),
        pytest.param("buzzer", True, id="buzzer"),
        pytest.param("offset_probe", 3.5, id="offset_probe"),
    ],
)
def test_errors_and_display(
    energy_data: EnergyConsumptionData, field: str, value: bool | int | str
) -> None:
    """Error flags and display fields are read, or None when not reported."""
    payload = load_fixture("device_1_data.json")
    payload["data"][field] = value
    assert getattr(build_device(payload, energy_data), field) == value

    del payload["data"][field]
    assert getattr(build_device(payload, energy_data), field) is None
