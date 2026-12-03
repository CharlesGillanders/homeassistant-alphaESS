"""Exercise per-inverter legacy scheduling from full polls through HA writes."""

from types import SimpleNamespace
from unittest.mock import call

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.alphaess import _async_service_battery_charge
from custom_components.alphaess.const import (
    CONF_CONTROL_PROFILE,
    CONF_SERIAL_NUMBER,
    PROFILE_LEGACY_SCHEDULE_ON_NULL,
    PROFILE_PRICE_BASED,
    PROFILE_SELF_CONSUMPTION_PLUS,
    SUBENTRY_TYPE_INVERTER,
)
from custom_components.alphaess.coordinator import ScheduleConflictError, ScheduleWriteError
from custom_components.alphaess.enums import AlphaESSNames
from custom_components.alphaess.sensorlist import CHARGE_DISCHARGE_TIMES
from custom_components.alphaess.time import AlphaTime

from .conftest import FakeEntry
from .test_coordinator_polling import _configure_success_api
from .test_periodic_schedule import SERIAL, _api_error, _daily_schedule, _legacy_charge, _legacy_discharge

SECOND_SERIAL = "ALP654321"
PRICE_BASED_SERIAL = "ALP223344"
EMPTY_PERIODIC = dict.fromkeys(
    ("executeCycleType", "gridChargeCycle", "ctrDisCycle", "chargeTimeList", "dischargeTimeList")
)


@pytest.fixture
def system(make_coordinator, mock_api):
    """Normal HA polling with a bound inverter and populated older endpoints."""
    subentries = {}
    for serial, settings in (
        (SERIAL, {CONF_CONTROL_PROFILE: PROFILE_LEGACY_SCHEDULE_ON_NULL}),
        (SECOND_SERIAL, {}),
        (PRICE_BASED_SERIAL, {CONF_CONTROL_PROFILE: PROFILE_PRICE_BASED}),
    ):
        subentries[serial] = SimpleNamespace(
            subentry_type=SUBENTRY_TYPE_INVERTER, data={CONF_SERIAL_NUMBER: serial, **settings}
        )
    entry = FakeEntry(subentries=subentries)
    coordinator = make_coordinator(entry=entry)
    entry.runtime_data = coordinator
    coordinator.hass.config_entries.async_entries.return_value = [entry]
    _configure_success_api(mock_api, serial=SERIAL)
    mock_api.getTimeChargeBySn.return_value = EMPTY_PERIODIC
    mock_api.getChargeConfigInfo.return_value = _legacy_charge()
    mock_api.getDisChargeConfigInfo.return_value = _legacy_discharge()
    return coordinator


def _time_control(system, serial):
    return AlphaTime(system, serial, FakeEntry(), CHARGE_DISCHARGE_TIMES[0])


def _assert_no_schedule_posts(api):
    api.updateChargeConfigInfo.assert_not_awaited()
    api.updateDisChargeConfigInfo.assert_not_awaited()
    api.setTimeChargeBySn.assert_not_awaited()


async def test_removed_subentry_is_read_only_until_reload(system, mock_api):
    del system.entry.subentries[SERIAL]
    assert system.control_profile(SERIAL) is None
    with pytest.raises(ScheduleWriteError):
        await system.async_write_charge_config(SERIAL, grid_charge=1)
    _assert_no_schedule_posts(mock_api)


@pytest.mark.parametrize("rate_limited", [False, True])
@pytest.mark.parametrize("read_only_profile", [PROFILE_PRICE_BASED, PROFILE_SELF_CONSUMPTION_PLUS])
async def test_reconfigure_to_read_only_cancels_queued_write_and_retry(system, mock_api, rate_limited, read_only_profile):
    schedule = _daily_schedule()
    mock_api.getTimeChargeBySn.return_value = schedule
    await system._async_update_data()
    system.set_periodic_enable_intent(SERIAL, grid_charge=1, ctr_dis=1)

    def change_profile(*args, **kwargs):
        system.entry.subentries[SERIAL].data[CONF_CONTROL_PROFILE] = read_only_profile
        if rate_limited:
            raise _api_error(6053)
        return schedule

    if rate_limited:
        mock_api.setTimeChargeBySn.side_effect = change_profile
    else:
        mock_api.getTimeChargeBySn.side_effect = change_profile
    with pytest.raises(ScheduleConflictError, match="Battery controls changed"):
        await system.async_write_charge_config(SERIAL, bat_high_cap=80)
    assert mock_api.setTimeChargeBySn.await_count == int(rate_limited)
    mock_api.updateChargeConfigInfo.assert_not_awaited()
    mock_api.updateDisChargeConfigInfo.assert_not_awaited()


async def test_user_selection_is_per_inverter_and_charge_service_uses_legacy(system, mock_api):
    """Only the opted-in inverter is writable, even with identical API answers."""
    mock_api.getESSList.return_value.extend(
        {"sysSn": serial, "minv": "SMILE5-INV"} for serial in (SECOND_SERIAL, PRICE_BASED_SERIAL)
    )
    await system._async_update_data()

    assert system.get_periodic_read_state(SERIAL) == "no_schedule_data"
    assert _time_control(system, SERIAL).available
    assert system.schedule_diagnostics(SERIAL)["governing_store"] == "legacy-override"

    for serial in (SECOND_SERIAL, PRICE_BASED_SERIAL):
        assert not _time_control(system, serial).available
        with pytest.raises(ScheduleWriteError):
            await system.async_write_charge_config(serial, bat_high_cap=80)
    _assert_no_schedule_posts(mock_api)

    mock_api.reset_mock()
    await _async_service_battery_charge(SimpleNamespace(hass=system.hass, data={
        "serial": SERIAL, "chargestopsoc": 80, "enabled": True,
        "cp1start": "01:00", "cp1end": "05:00", "cp2start": "00:00", "cp2end": "00:00",
    }))
    mock_api.getTimeChargeBySn.assert_awaited_once_with(SERIAL)
    mock_api.getChargeConfigInfo.assert_awaited_once_with(SERIAL)
    mock_api.getDisChargeConfigInfo.assert_awaited_once_with(SERIAL)
    mock_api.updateChargeConfigInfo.assert_awaited_once_with(sysSn=SERIAL, **_legacy_charge(limit=80))
    mock_api.updateDisChargeConfigInfo.assert_not_awaited()
    mock_api.setTimeChargeBySn.assert_not_awaited()


async def test_discharge_draft_preserves_latest_other_settings(system, mock_api):
    await system._async_update_data()
    system.stage_schedule_change(SERIAL, discharge={"timeDisf1": "18:00"})
    _assert_no_schedule_posts(mock_api)

    # A charge-side edit made in the app is independent of the pending discharge change.
    mock_api.getChargeConfigInfo.return_value = _legacy_charge(limit=80)
    await system.async_apply_schedule_draft(SERIAL)

    mock_api.updateDisChargeConfigInfo.assert_awaited_once_with(
        sysSn=SERIAL, **_legacy_discharge(begin1="18:00")
    )
    mock_api.updateChargeConfigInfo.assert_not_awaited()
    mock_api.setTimeChargeBySn.assert_not_awaited()


@pytest.mark.parametrize("periodic_read", ["readable", "no_schedule_data", "unreadable"])
@pytest.mark.parametrize("read_only_profile", [PROFILE_PRICE_BASED, PROFILE_SELF_CONSUMPTION_PLUS])
async def test_read_only_profile_preserves_monitoring_and_protects_battery_settings(
    system, mock_api, periodic_read, read_only_profile,
):
    system.entry.subentries[SERIAL].data[CONF_CONTROL_PROFILE] = read_only_profile
    if periodic_read == "readable":
        mock_api.getTimeChargeBySn.return_value = _daily_schedule()
    elif periodic_read == "unreadable":
        mock_api.getTimeChargeBySn.side_effect = _api_error(6017)
    data = await system._async_update_data()
    assert data[SERIAL][AlphaESSNames.BatterySOC] == 50
    assert data[SERIAL][AlphaESSNames.PeriodicScheduleRead] == periodic_read
    diagnostics = system.diagnostics_schedule_snapshot()[SERIAL]
    assert diagnostics["control_profile"] == read_only_profile
    assert diagnostics["periodic_read"] == periodic_read
    assert (diagnostics["periodic_snapshot"] is not None) == (periodic_read == "readable")
    assert not diagnostics["capabilities"]["can_stage_schedule"]
    assert not _time_control(system, SERIAL).available
    assert not system.can_reset_schedule(SERIAL)
    assert not system.is_periodic_schedule_readable(SERIAL)
    with pytest.raises(ScheduleWriteError, match="disables timed schedule"):
        system.stage_schedule_change(SERIAL, charge={"gridCharge": 1})
    with pytest.raises(ScheduleWriteError):
        await system.reset_config(SERIAL)
    with pytest.raises(ScheduleWriteError):
        await system.async_write_discharge_config(SERIAL, bat_use_cap=20)
    with pytest.raises(HomeAssistantError, match="Self-Consumption"):
        await system.async_set_backup_reserve(SERIAL, 20)
    _assert_no_schedule_posts(mock_api)


@pytest.mark.parametrize("incomplete", [
    None, {"gridCharge": 1}, {**_legacy_charge(), "batHighCap": None},
    {**_legacy_charge(), "timeChaf1": "invalid"}, {**_legacy_charge(), "gridCharge": 2},
])
async def test_incomplete_legacy_poll_disables_controls_after_a_good_read(system, mock_api, incomplete):
    await system._async_update_data()
    assert _time_control(system, SERIAL).available

    mock_api.getChargeConfigInfo.return_value = incomplete
    await system._async_update_data()
    assert not _time_control(system, SERIAL).available
    assert "charge_timeChaf1" not in system.data[SERIAL]
    assert "discharge_timeDisf1" not in system.data[SERIAL]
    assert system.schedule_diagnostics(SERIAL)["legacy_snapshot"] is None
    with pytest.raises(ScheduleWriteError):
        await system.async_write_discharge_config(SERIAL, times={"timeDisf1": "18:00"})
    _assert_no_schedule_posts(mock_api)

    mock_api.getChargeConfigInfo.return_value = _legacy_charge()
    await system._async_update_data()
    assert _time_control(system, SERIAL).available


async def test_partial_legacy_read_during_write_blocks_even_the_complete_side(system, mock_api):
    await system._async_update_data()
    mock_api.getDisChargeConfigInfo.return_value = {"batUseCap": 10}

    with pytest.raises(ScheduleWriteError):
        await system.async_write_charge_config(SERIAL, bat_high_cap=80)
    _assert_no_schedule_posts(mock_api)


async def test_lost_legacy_read_during_write_invalidates_controls(system, mock_api):
    await system._async_update_data()
    mock_api.getDisChargeConfigInfo.side_effect = OSError("timed out")

    with pytest.raises(ScheduleWriteError):
        await system.async_write_charge_config(SERIAL, bat_high_cap=80)
    assert not _time_control(system, SERIAL).available
    _assert_no_schedule_posts(mock_api)


@pytest.mark.parametrize("partial", [None, {}, {"executeCycleType": None}, {**EMPTY_PERIODIC, "ctrDisCycle": 0}])
async def test_opt_in_never_treats_partial_periodic_reads_as_all_null(system, mock_api, partial):
    await system._async_update_data()
    mock_api.getTimeChargeBySn.return_value = partial

    with pytest.raises(ScheduleWriteError):
        await system.async_write_charge_config(SERIAL, bat_high_cap=80)
    _assert_no_schedule_posts(mock_api)


async def test_lost_periodic_reread_cannot_authorize_legacy_post(system, mock_api):
    await system._async_update_data()
    mock_api.getTimeChargeBySn.side_effect = OSError("timed out")

    with pytest.raises(ScheduleWriteError):
        await system.async_write_charge_config(SERIAL, bat_high_cap=80)
    _assert_no_schedule_posts(mock_api)


async def test_immediate_charge_update_requires_review_when_store_changes(system, mock_api):
    await system._async_update_data()
    mock_api.getTimeChargeBySn.return_value = _daily_schedule()
    # The periodic write would otherwise be possible with the recorded flags.
    system.set_periodic_enable_intent(SERIAL, grid_charge=1, ctr_dis=1)

    with pytest.raises(ScheduleConflictError):
        await system.async_write_charge_config(SERIAL, bat_high_cap=80)
    _assert_no_schedule_posts(mock_api)

    assert system.schedule_diagnostics(SERIAL)["governing_store"] == "periodic"
    await system.async_write_charge_config(SERIAL, bat_high_cap=80)
    mock_api.setTimeChargeBySn.assert_awaited_once()
    mock_api.updateChargeConfigInfo.assert_not_awaited()
    mock_api.updateDisChargeConfigInfo.assert_not_awaited()


async def test_immediate_charge_cannot_move_from_periodic_to_legacy(system, mock_api):
    mock_api.getTimeChargeBySn.return_value = _daily_schedule()
    await system._async_update_data()
    mock_api.getTimeChargeBySn.return_value = EMPTY_PERIODIC
    with pytest.raises(ScheduleConflictError):
        await system.async_write_charge_config(SERIAL, bat_high_cap=80)
    _assert_no_schedule_posts(mock_api)


@pytest.mark.parametrize("poll_before_apply", [False, True])
async def test_legacy_draft_cannot_move_into_populated_periodic_store(system, mock_api, poll_before_apply):
    await system._async_update_data()
    system.stage_schedule_change(SERIAL, charge={"timeChaf1": "02:00"})
    mock_api.getTimeChargeBySn.return_value = _daily_schedule()
    if poll_before_apply:
        await system._async_update_data()

    with pytest.raises(ScheduleConflictError):
        await system.async_apply_schedule_draft(SERIAL)
    _assert_no_schedule_posts(mock_api)
    assert mock_api.getTimeChargeBySn.await_args_list.count(call(SERIAL)) >= 2


async def test_periodic_draft_cannot_move_into_legacy_store(system, mock_api):
    mock_api.getTimeChargeBySn.return_value = _daily_schedule()
    await system._async_update_data()
    system.stage_schedule_change(SERIAL, charge={"timeChaf1": "02:00"})
    mock_api.getTimeChargeBySn.return_value = EMPTY_PERIODIC
    await system._async_update_data()

    with pytest.raises(ScheduleWriteError):
        await system.async_apply_schedule_draft(SERIAL)
    _assert_no_schedule_posts(mock_api)
