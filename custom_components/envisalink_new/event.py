"""Support for events."""

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN, LOGGER
from .controller import EnvisalinkController
from .models import EnvisalinkDevice
from .pyenvisalink.const import PANEL_TYPE_HONEYWELL, PANEL_TYPE_UNO

EVENT_TYPE = "ContactID"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Envisalink Contact ID events."""
    controller = hass.data[DOMAIN][entry.entry_id]

    panel_type = controller.controller.panel_type
    if panel_type in [PANEL_TYPE_HONEYWELL, PANEL_TYPE_UNO]:
        async_add_entities([EnvisalinkRealtimeCIDEvent(controller)])


class EnvisalinkRealtimeCIDEvent(EnvisalinkDevice, EventEntity):
    """Representation of realtime CID event."""

    _attr_event_types = [EVENT_TYPE]

    def __init__(
        self,
        controller: EnvisalinkController,
    ) -> None:
        """Initialize the realtime CID event entity."""
        name = "Contact ID"
        self._attr_unique_id = f"{controller.unique_id}_event_contact_id"
        self._attr_has_entity_name = True
        LOGGER.debug("Setting up event entity: %s", name)

        super().__init__(name, controller, None, None)
        controller.realtime_cid_event_callback = self._process_event

    @callback
    def _process_event(self, event: dict) -> None:
        """Handle an event from the coordinator."""
        self._trigger_event(
            EVENT_TYPE,
            event,
        )
        self.async_write_ha_state()
