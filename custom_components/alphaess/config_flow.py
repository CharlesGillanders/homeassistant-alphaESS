"""Config flow for AlphaEss integration."""
from __future__ import annotations

import ipaddress
import logging
from collections.abc import Mapping
from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlowWithReload,
    SubentryFlowResult,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig

from alphaess import alphaess
from alphaess.alphaess import AlphaESSApiError

from .const import (
    AUTH_FAILURE_CODES,
    CONF_ALT_POLLING_MODE,
    CONF_ASSUME_SCHEDULE_FLAGS,
    CONF_CONTROL_PROFILE,
    CONF_DISABLE_NOTIFICATIONS,
    CONF_FAST_SCAN_INTERVAL_SECONDS,
    CONF_INVERTER_MODEL,
    CONF_IP_ADDRESS,
    CONF_SCAN_INTERVAL_SECONDS,
    CONF_SERIAL_NUMBER,
    DEFAULT_FAST_SCAN_INTERVAL_SECONDS,
    DEFAULT_SCAN_INTERVAL_SECONDS,
    DOMAIN,
    MAX_FAST_SCAN_INTERVAL_SECONDS,
    MAX_SCAN_INTERVAL_SECONDS,
    MIN_FAST_SCAN_INTERVAL_SECONDS,
    MIN_SCAN_INTERVAL_SECONDS,
    PROFILE_AUTOMATIC,
    PROFILE_LEGACY_SCHEDULE_ON_NULL,
    PROFILE_PRICE_BASED,
    PROFILE_SELF_CONSUMPTION_PLUS,
    PROFILE_SELF_CONSUMPTION_RESERVE,
    SUBENTRY_TYPE_INVERTER,
)

_LOGGER = logging.getLogger(__name__)


async def _notify(hass: HomeAssistant, message: str, title: str = "AlphaESS") -> None:
    """Create a persistent notification."""
    await hass.services.async_call(
        "persistent_notification",
        "create",
        {"title": title, "message": message},
        blocking=True,
    )


STEP_USER_DATA_SCHEMA = vol.Schema({
    vol.Required("AppID", description="AppID"): str,
    vol.Required("AppSecret", description="AppSecret"): str,
    vol.Optional("Verify SSL Certificate", default=True): bool
})

async def validate_input(hass: HomeAssistant, data: dict[str, Any]) -> dict[str, Any]:
    """Validate the user input and return discovered systems."""

    # raise_on_error so a rejected sign check is reported as such. Without it
    # the API answers 6007 with an empty body, the call returns None, and an
    # entry gets created around credentials that will never work.
    client = alphaess.alphaess(
        data["AppID"], data["AppSecret"],
        session=async_get_clientsession(hass),
        verify_ssl=data.get("Verify SSL Certificate", True),
        raise_on_error=True,
    )

    try:
        # authenticate() itself calls getESSList(); calling both back-to-back
        # can trigger 6053. With raise_on_error, one direct read distinguishes
        # rejected credentials from a valid account with no bound systems.
        ess_list = await client.getESSList()

    except AlphaESSApiError as e:
        if e.code in AUTH_FAILURE_CODES:
            raise InvalidAuth from e
        raise CannotConnect from e
    except aiohttp.ClientResponseError as e:
        if e.status == 401:
            raise InvalidAuth from e
        raise CannotConnect from e
    except (aiohttp.ClientError, TimeoutError):
        raise CannotConnect

    return {"title": data["AppID"], "ess_list": ess_list or []}


class AlphaESSConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Alpha ESS."""

    VERSION = 2

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> AlphaESSOptionsFlowHandler:
        return AlphaESSOptionsFlowHandler()

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return subentry types supported by this integration."""
        return {SUBENTRY_TYPE_INVERTER: AlphaESSInverterSubentryFlowHandler}

    async def async_step_user(
            self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""

        errors = {}

        if user_input:
            await self.async_set_unique_id(user_input["AppID"])
            self._abort_if_unique_id_configured()

            try:
                result = await validate_input(self.hass, user_input)
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            else:
                # Build subentries for discovered inverters and EV chargers
                subentries = []

                for unit in result["ess_list"]:
                    serial = unit.get("sysSn")
                    if not serial:
                        continue

                    model = unit.get("minv", "Unknown")

                    subentries.append({
                        "subentry_type": SUBENTRY_TYPE_INVERTER,
                        "title": f"{model} ({serial})",
                        "unique_id": f"{SUBENTRY_TYPE_INVERTER}_{serial}",
                        "data": {
                            CONF_SERIAL_NUMBER: serial,
                            CONF_INVERTER_MODEL: model,
                            CONF_IP_ADDRESS: "",
                            CONF_DISABLE_NOTIFICATIONS: True,
                        },
                    })

                return self.async_create_entry(
                    title=user_input["AppID"],
                    data={
                        "AppID": user_input["AppID"],
                        "AppSecret": user_input["AppSecret"],
                        "Verify SSL Certificate": user_input.get("Verify SSL Certificate", True),
                    },
                    subentries=subentries,
                )

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_DATA_SCHEMA,
            errors=errors,
            description_placeholders={
                "open_api_url": "https://open.alphaess.com/",
                "issues_url": "https://github.com/CharlesGillanders/homeassistant-alphaESS?tab=readme-ov-file#issues-with-registering-systems-to-the-alphaess-openapi",
            },
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Handle reauthentication when credentials are rejected."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new AppSecret and validate it."""
        errors = {}
        reauth_entry = self._get_reauth_entry()

        if user_input is not None:
            candidate = {
                "AppID": reauth_entry.data["AppID"],
                "AppSecret": user_input["AppSecret"],
                "Verify SSL Certificate": reauth_entry.data.get(
                    "Verify SSL Certificate", True
                ),
            }
            try:
                await validate_input(self.hass, candidate)
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            else:
                return self.async_update_reload_and_abort(
                    reauth_entry,
                    data_updates={"AppSecret": user_input["AppSecret"]},
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required("AppSecret"): str}),
            errors=errors,
            description_placeholders={
                "app_id": reauth_entry.data["AppID"],
            },
        )


class InvalidAuth(HomeAssistantError):
    """Error to indicate there is invalid auth."""


class CannotConnect(HomeAssistantError):
    """Error to indicate there is a problem connecting."""


class AlphaESSOptionsFlowHandler(OptionsFlowWithReload):
    """AlphaESS options flow.

    Inherits OptionsFlowWithReload so HA reloads the entry automatically when
    options change; the integration must not also register an update listener.
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            # Preserve internal flags (keys starting with '_') across option saves
            merged = {
                k: v
                for k, v in self.config_entry.options.items()
                if k.startswith("_")
            }
            merged.update(user_input)
            return self.async_create_entry(title="", data=merged)

        schema = {
            vol.Optional(
                "Verify SSL Certificate",
                default=self.config_entry.options.get(
                    "Verify SSL Certificate",
                    self.config_entry.data.get("Verify SSL Certificate", True),
                ),
            ): bool,
            vol.Optional(
                CONF_SCAN_INTERVAL_SECONDS,
                default=self.config_entry.options.get(
                    CONF_SCAN_INTERVAL_SECONDS,
                    DEFAULT_SCAN_INTERVAL_SECONDS,
                ),
            ): vol.All(
                vol.Coerce(int),
                vol.Range(min=MIN_SCAN_INTERVAL_SECONDS, max=MAX_SCAN_INTERVAL_SECONDS),
            ),
            vol.Optional(
                CONF_ALT_POLLING_MODE,
                default=self.config_entry.options.get(
                    CONF_ALT_POLLING_MODE,
                    False,
                ),
            ): bool,
            vol.Optional(
                CONF_FAST_SCAN_INTERVAL_SECONDS,
                default=self.config_entry.options.get(
                    CONF_FAST_SCAN_INTERVAL_SECONDS,
                    DEFAULT_FAST_SCAN_INTERVAL_SECONDS,
                ),
            ): vol.All(
                vol.Coerce(int),
                vol.Range(min=MIN_FAST_SCAN_INTERVAL_SECONDS, max=MAX_FAST_SCAN_INTERVAL_SECONDS),
            ),
            # Systems in the UK/EU read gridChargeCycle/ctrDisCycle back as
            # 0/0 whatever the app shows, so a fresh install has no record of
            # the pair and every one-sided write is refused until the two
            # switches have been set once. This sends 1 for an unknown flag
            # instead; it never overrides a switch the user has set.
            vol.Optional(
                CONF_ASSUME_SCHEDULE_FLAGS,
                default=self.config_entry.options.get(CONF_ASSUME_SCHEDULE_FLAGS, False),
            ): bool,
        }

        return self.async_show_form(step_id="init", data_schema=vol.Schema(schema))


class AlphaESSInverterSubentryFlowHandler(ConfigSubentryFlow):
    """Handle inverter subentry flow for bind/unbind."""

    def __init__(self) -> None:
        """Initialize the subentry flow."""
        super().__init__()
        self._sysSn: str | None = None

    def _get_coordinator(self):
        """Get the loaded coordinator so subentry calls share its API gate."""
        entry = self._get_entry()
        return entry.runtime_data

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Step 1: Ask for serial number and check code to request verification."""
        errors = {}

        if user_input is not None:
            sys_sn = user_input["serial_number"].strip()
            check_code = user_input["check_code"].strip()

            try:
                coordinator = self._get_coordinator()
                result = await coordinator.async_request_verification_code(
                    sys_sn, check_code
                )
                _LOGGER.info(
                    "Requested verification code for %s - Result: %s",
                    sys_sn, result,
                )
            except Exception as e:
                _LOGGER.error("Failed to get verification code for %s: %s", sys_sn, e)
                errors["base"] = "verification_request_failed"
                await _notify(self.hass, f"Failed to request verification code for {sys_sn}: {e}", "AlphaESS Bind Failed")
            else:
                # Successful mutation endpoints return data:null, which the
                # library exposes as None. With raise_on_error enabled, success
                # is therefore "no exception", not a non-None payload.
                await _notify(self.hass, f"Verification code requested for {sys_sn}. Please check your email or phone for the code.", "AlphaESS Verification Sent")
                self._sysSn = sys_sn
                return await self.async_step_verify()

        schema = vol.Schema({
            vol.Required("serial_number"): str,
            vol.Required("check_code"): str,
        })

        return self.async_show_form(
            step_id="user",
            data_schema=schema,
            errors=errors,
        )

    async def async_step_verify(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Step 2: Ask for verification code and bind the system."""
        errors = {}

        if user_input is not None:
            code = user_input["verification_code"].strip()
            accepted = False

            try:
                coordinator = self._get_coordinator()
                result = await coordinator.async_bind_system(self._sysSn, code)
                _LOGGER.info(
                    "Bind system %s - Result: %s",
                    self._sysSn, result,
                )
                accepted = True
            except AlphaESSApiError as e:
                if e.code == 6003:
                    # The requested end state already exists. Treat this as an
                    # idempotent success and create the HA subentry.
                    _LOGGER.info("System %s was already bound", self._sysSn)
                    accepted = True
                else:
                    _LOGGER.error("Failed to bind system %s: %s", self._sysSn, e)
                    errors["base"] = "bind_failed"
                    await _notify(self.hass, f"Failed to bind inverter {self._sysSn}: {e}", "AlphaESS Bind Failed")
            except Exception as e:
                _LOGGER.error("Failed to bind system %s: %s", self._sysSn, e)
                errors["base"] = "bind_failed"
                await _notify(self.hass, f"Failed to bind inverter {self._sysSn}: {e}", "AlphaESS Bind Failed")
            if accepted:
                await _notify(self.hass, f"Inverter {self._sysSn} has been successfully bound to your account. The integration will reload to discover the new system.", "AlphaESS Bind Successful")

                # Schedule reload so the new system is discovered
                entry = self._get_entry()
                self.hass.config_entries.async_schedule_reload(entry.entry_id)

                return self.async_create_entry(
                    title=f"Inverter ({self._sysSn})",
                    unique_id=f"{SUBENTRY_TYPE_INVERTER}_{self._sysSn}",
                    data={
                        CONF_SERIAL_NUMBER: self._sysSn,
                        CONF_INVERTER_MODEL: "Unknown",
                        CONF_IP_ADDRESS: "",
                        CONF_DISABLE_NOTIFICATIONS: True,
                    },
                )

        schema = vol.Schema({
            vol.Required("verification_code"): str,
        })

        return self.async_show_form(
            step_id="verify",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "serial_number": self._sysSn or "",
            },
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Handle reconfiguration (IP, notifications) and unbinding of an inverter."""
        subentry = self._get_reconfigure_subentry()
        serial = subentry.data.get(CONF_SERIAL_NUMBER, "")
        errors = {}

        if user_input is not None:
            # If unbind is requested, handle that first
            if user_input.get("confirm_unbind"):
                accepted = False
                try:
                    coordinator = self._get_coordinator()
                    result = await coordinator.async_unbind_system(serial)
                    _LOGGER.info(
                        "Unbind system %s - Result: %s",
                        serial, result,
                    )
                    accepted = True
                except AlphaESSApiError as e:
                    if e.code == 6005:
                        # Already unbound is the requested end state; remove the
                        # stale HA subentry instead of trapping the user in it.
                        _LOGGER.info("System %s was already unbound", serial)
                        accepted = True
                    else:
                        _LOGGER.error("Failed to unbind system %s: %s", serial, e)
                        errors["base"] = "unbind_failed"
                        await _notify(self.hass, f"Failed to unbind inverter {serial}: {e}", "AlphaESS Unbind Failed")
                except Exception as e:
                    _LOGGER.error("Failed to unbind system %s: %s", serial, e)
                    errors["base"] = "unbind_failed"
                    await _notify(self.hass, f"Failed to unbind inverter {serial}: {e}", "AlphaESS Unbind Failed")
                if accepted:
                    await _notify(self.hass, f"Inverter {serial} has been successfully unbound from your account. The integration will reload.", "AlphaESS Unbind Successful")

                    entry = self._get_entry()
                    self.hass.config_entries.async_remove_subentry(
                        entry, subentry.subentry_id
                    )
                    self.hass.config_entries.async_schedule_reload(entry.entry_id)

                    return self.async_abort(reason="unbind_successful")
            else:
                # Save IP address and notification settings
                ip = (user_input.get(CONF_IP_ADDRESS) or "").strip()
                if ip and ip != "0":
                    try:
                        ipaddress.ip_address(ip)
                    except ValueError:
                        errors["base"] = "invalid_ip"

                if not errors:
                    return self.async_update_reload_and_abort(
                        self._get_entry(),
                        subentry,
                        data={
                            **subentry.data,
                            CONF_IP_ADDRESS: ip,
                            CONF_DISABLE_NOTIFICATIONS: user_input.get(CONF_DISABLE_NOTIFICATIONS, True),
                            CONF_CONTROL_PROFILE: user_input.get(
                                CONF_CONTROL_PROFILE, subentry.data.get(CONF_CONTROL_PROFILE, PROFILE_AUTOMATIC)
                            ),
                        },
                        reload_even_if_entry_is_unchanged=False,
                    )

        schema = vol.Schema({
            vol.Optional(
                CONF_IP_ADDRESS,
                default=subentry.data.get(CONF_IP_ADDRESS, ""),
            ): str,
            vol.Optional(
                CONF_DISABLE_NOTIFICATIONS,
                default=subentry.data.get(CONF_DISABLE_NOTIFICATIONS, True),
            ): bool,
            vol.Optional(
                CONF_CONTROL_PROFILE, default=subentry.data.get(CONF_CONTROL_PROFILE, PROFILE_AUTOMATIC)
            ): SelectSelector(SelectSelectorConfig(
                options=[
                    PROFILE_AUTOMATIC,
                    PROFILE_PRICE_BASED,
                    PROFILE_SELF_CONSUMPTION_PLUS,
                    PROFILE_SELF_CONSUMPTION_RESERVE,
                    PROFILE_LEGACY_SCHEDULE_ON_NULL,
                ],
                translation_key="control_profile",
            )),
            vol.Optional("confirm_unbind", default=False): bool,
        })

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "serial_number": serial,
            },
        )
