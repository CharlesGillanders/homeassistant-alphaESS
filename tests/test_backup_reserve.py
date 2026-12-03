"""The Self-Consumption reserve uses only the confirmed legacy discharge value."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.alphaess import _async_service_backup_reserve
from custom_components.alphaess.const import (
    CONF_CONTROL_PROFILE,
    CONF_SERIAL_NUMBER,
    PROFILE_SELF_CONSUMPTION_RESERVE,
)
from custom_components.alphaess.number import AlphaBackupReserveNumber, async_setup_entry

from .conftest import FakeEntry
from .test_periodic_schedule import (
    SERIAL,
    _api_error,
    _daily_schedule,
    _legacy_charge,
    _legacy_discharge,
    _weekly_schedule,
)

EMPTY = dict.fromkeys(_daily_schedule())


@pytest.fixture
def reserve(make_coordinator, mock_hass, mock_api):
    inverter = SimpleNamespace(
        subentry_id="one", subentry_type="inverter",
        data={CONF_SERIAL_NUMBER: SERIAL, CONF_CONTROL_PROFILE: PROFILE_SELF_CONSUMPTION_RESERVE},
    )
    entry = FakeEntry(subentries={"one": inverter})
    coordinator = make_coordinator(entry=entry)
    coordinator.data = {SERIAL: {"Model": "SMILE-G3"}}
    entry.runtime_data = coordinator
    mock_hass.config_entries.async_entries.return_value = [entry]
    mock_api.getTimeChargeBySn.return_value = EMPTY
    mock_api.getChargeConfigInfo.return_value = _legacy_charge(enabled=0)
    mock_api.getDisChargeConfigInfo.return_value = _legacy_discharge(limit=10, enabled=0)
    return coordinator


@pytest.mark.parametrize(
    "periodic", ["empty", "disabled_daily", "disabled_weekly", "no_windows", "one_side_empty", "denied"],
)
async def test_action_changes_only_legacy_reserve_and_reads_back(reserve, mock_api, mock_hass, periodic):
    if periodic == "denied":
        mock_api.getTimeChargeBySn.side_effect = _api_error(6017)
    elif periodic != "empty":
        schedule = _weekly_schedule() if periodic == "disabled_weekly" else _daily_schedule()
        if periodic == "no_windows":
            schedule.update(chargeTimeList=[], dischargeTimeList=[])
        elif periodic == "one_side_empty":
            schedule.update(dischargeTimeList=[])
        mock_api.getTimeChargeBySn.return_value = {**schedule, "ctrDisCycle": 0, "gridChargeCycle": 0}
    discharge = _legacy_discharge(limit=10, enabled=0, begin2="22:30", end2="23:45")
    expected = {**discharge, "batUseCap": 25}
    mock_api.getDisChargeConfigInfo.side_effect = [discharge, deepcopy(expected)]
    await _async_service_backup_reserve(SimpleNamespace(hass=mock_hass, data={"serial": SERIAL, "reserve": 25}))
    mock_api.updateDisChargeConfigInfo.assert_awaited_once_with(sysSn=SERIAL, **expected)
    mock_api.updateChargeConfigInfo.assert_not_awaited()
    mock_api.setTimeChargeBySn.assert_not_awaited()
    assert reserve.backup_reserve_value(SERIAL) == 25


@pytest.mark.parametrize(
    ("endpoint", "payload"),
    [
        ("getTimeChargeBySn", None),
        ("getTimeChargeBySn", {key: None for key in EMPTY if key != "ctrDisCycle"}),
        ("getTimeChargeBySn", _daily_schedule()),
        ("getTimeChargeBySn", _daily_schedule(grid_charge=0, discharge_enabled=None)),
        ("getTimeChargeBySn", _daily_schedule(grid_charge=0, discharge_enabled=0, discharge=[{}])),
        ("getChargeConfigInfo", None),
        ("getChargeConfigInfo", _legacy_charge(enabled=1)),
        ("getDisChargeConfigInfo", _legacy_discharge(enabled=1)),
        ("getDisChargeConfigInfo", _legacy_discharge(limit="abc", enabled=0)),
        ("getDisChargeConfigInfo", _legacy_discharge(limit=10, enabled=0, begin1="xx:00")),
        ("getDisChargeConfigInfo", {"ctrDis": 0, "batUseCap": 10}),
    ],
)
async def test_incomplete_or_enabled_settings_never_write(reserve, mock_api, endpoint, payload):
    getattr(mock_api, endpoint).return_value = payload
    with pytest.raises(HomeAssistantError):
        await reserve.async_set_backup_reserve(SERIAL, 30)
    mock_api.updateDisChargeConfigInfo.assert_not_awaited()
    mock_api.setTimeChargeBySn.assert_not_awaited()
    assert reserve.backup_reserve_value(SERIAL) is None


@pytest.mark.parametrize(("key", "value"), [("beginTime", "25:00"), ("weeks", [8])])
async def test_malformed_period_rejected(reserve, mock_api, key, value):
    periodic = _weekly_schedule()
    periodic.update(gridChargeCycle=0, ctrDisCycle=0)
    periodic["chargeTimeList"][0][key] = value
    mock_api.getTimeChargeBySn.return_value = periodic
    with pytest.raises(HomeAssistantError, match="periodic API response"):
        await reserve.async_set_backup_reserve(SERIAL, 30)
    mock_api.updateDisChargeConfigInfo.assert_not_awaited()


async def test_readback_mismatch_exposes_actual_value(reserve, mock_api):
    with pytest.raises(HomeAssistantError, match="readback differs"):
        await reserve.async_set_backup_reserve(SERIAL, 30)
    assert reserve.backup_reserve_value(SERIAL) == 10
    assert mock_api.updateDisChargeConfigInfo.await_count == 1
    mock_api.setTimeChargeBySn.assert_not_awaited()


@pytest.mark.parametrize("store", ["_periodic_enable_intent", "_periodic_enable_sent"])
async def test_zero_periodic_flags_do_not_override_a_known_enabled_switch(reserve, mock_api, store):
    mock_api.getTimeChargeBySn.return_value = _daily_schedule(grid_charge=0, discharge_enabled=0)
    getattr(reserve, store)[SERIAL] = {"ctrDisCycle": 1}
    with pytest.raises(HomeAssistantError, match="disabled timed schedules"):
        await reserve.async_set_backup_reserve(SERIAL, 30)
    mock_api.updateDisChargeConfigInfo.assert_not_awaited()


async def test_profile_value_and_api_errors(reserve, mock_api):
    with pytest.raises(HomeAssistantError, match="profile"):
        await reserve.async_set_backup_reserve("another-inverter", 20)
    with pytest.raises(HomeAssistantError, match="whole percentage"):
        await reserve.async_set_backup_reserve(SERIAL, 20.9)
    mock_api.getTimeChargeBySn.assert_not_awaited()
    mock_api.getTimeChargeBySn.side_effect = _api_error(6009)
    with pytest.raises(HomeAssistantError, match="6009"):
        await reserve.async_set_backup_reserve(SERIAL, 20)
    mock_api.updateDisChargeConfigInfo.assert_not_awaited()


async def test_reconfiguring_during_reads_prevents_write(reserve, mock_api):
    def change_profile(serial):
        reserve.entry.subentries["one"].data.pop(CONF_CONTROL_PROFILE)
        return _legacy_discharge(enabled=0)

    mock_api.getDisChargeConfigInfo.side_effect = change_profile
    with pytest.raises(HomeAssistantError, match="profile changed"):
        await reserve.async_set_backup_reserve(SERIAL, 30)
    mock_api.updateDisChargeConfigInfo.assert_not_awaited()


async def test_number_reads_live_value_and_never_overlays_periodic_state(reserve, mock_api, add_entities):
    # A model-specific exclusion for legacy timed controls does not establish
    # whether the independent reserve can be read and confirmed on this device.
    reserve.data[SERIAL]["Model"] = "VT1000"
    await async_setup_entry(reserve.hass, reserve.entry, add_entities)
    number = next(entity for entity in add_entities.entities if isinstance(entity, AlphaBackupReserveNumber))
    assert number.native_value is None
    assert not number.available
    await reserve.async_probe_periodic_readable(SERIAL)
    polled = await reserve._fetch_inverter_data(SERIAL, {"minv": "SMILE-G3"}, 0)
    assert "DisChargeConfig" not in polled
    assert "ChargeConfig" not in polled
    assert number.available
    assert number.native_value == 10
    await number.async_set_native_value(10)
    mock_api.updateDisChargeConfigInfo.assert_not_awaited()
    reserve.cloud_available = False
    assert not number.available
    mock_api.getChargeConfigInfo.return_value = None
    await reserve._fetch_inverter_data(SERIAL, {"minv": "SMILE-G3"}, 0)
    assert number.native_value is None
